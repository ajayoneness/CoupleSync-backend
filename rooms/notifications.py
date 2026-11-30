"""FCM push notification service.

Sends push notifications to the partner when they're offline (not connected
to the WebSocket) and a new chat message arrives.
"""
import logging
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, messaging

from . import presence
from .models import DeviceToken, RoomMembership

logger = logging.getLogger(__name__)

# Initialize Firebase Admin SDK once.
_app = None


def _ensure_firebase():
    global _app
    if _app is not None:
        return
    # Look for the service account key file.
    sa_path = Path(__file__).resolve().parent.parent / "firebase-sa.json"
    if not sa_path.exists():
        logger.warning("Firebase SA key not found at %s — push disabled", sa_path)
        return
    cred = credentials.Certificate(str(sa_path))
    _app = firebase_admin.initialize_app(cred)
    logger.info("Firebase Admin SDK initialized")


def send_chat_notification(
    room_id: str,
    sender_id: int,
    sender_name: str,
    text: str,
) -> None:
    """Send push notification to the partner if they are offline."""
    _ensure_firebase()
    if _app is None:
        return

    # Find partner's user ID.
    partner_ids = list(
        RoomMembership.objects.filter(room_id=room_id)
        .exclude(user_id=sender_id)
        .values_list("user_id", flat=True)
    )
    if not partner_ids:
        return

    partner_id = partner_ids[0]

    # Get partner's FCM tokens.
    tokens = list(
        DeviceToken.objects.filter(user_id=partner_id).values_list(
            "token", flat=True
        )
    )
    if not tokens:
        return

    # Build the notification message.
    notification = messaging.Notification(
        title=sender_name,
        body=text[:200],
    )
    # Data payload for the app to handle when tapped.
    data = {
        "type": "chat_message",
        "room_id": str(room_id),
        "sender_id": str(sender_id),
        "sender_name": sender_name,
    }

    # Send to all registered devices of the partner.
    for token in tokens:
        try:
            message = messaging.Message(
                notification=notification,
                data=data,
                token=token,
                android=messaging.AndroidConfig(
                    priority="high",
                    notification=messaging.AndroidNotification(
                        channel_id="couplesync_chat",
                        sound="default",
                    ),
                ),
            )
            messaging.send(message)
        except messaging.UnregisteredError:
            # Token is stale — remove it.
            DeviceToken.objects.filter(token=token).delete()
            logger.info("Removed stale FCM token for user %s", partner_id)
        except Exception as e:
            logger.error("FCM send failed: %s", e)
