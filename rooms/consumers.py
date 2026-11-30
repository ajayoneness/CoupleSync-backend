"""Single WebSocket consumer for everything that happens inside a room.

All traffic (chat now; playback.* and webrtc.* later) flows over one socket per
room and uses the shared envelope { "type": "<namespace.action>", "payload":{} }.

Inbound messages are routed through `self.handlers`, a dict keyed on message
type. To add a feature later, write an `async def handle_*` method and register
it in `_build_handlers()` — no changes to `receive()` needed.
"""
import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

from . import playback, presence
from . import notifications

# Application close codes (4000-4999 reserved for app use).
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_FORBIDDEN = 4403


def _coerce_position(value) -> int | None:
    """Validate an inbound positionMs: a non-negative number (not a bool)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0:
        return None
    return int(value)


class RoomConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.user = self.scope.get("user")
        self.room_id = self.scope["url_route"]["kwargs"]["room_id"]
        self.group_name = f"room_{self.room_id}"
        self._joined = False

        # Middleware should have rejected anonymous sockets already; belt-and-braces.
        if self.user is None or not self.user.is_authenticated:
            await self.close(code=WS_CLOSE_UNAUTHORIZED)
            return

        self.display_name = await self._membership_display_name(
            self.room_id, self.user.id
        )
        if self.display_name is None:
            # Authenticated, but not a member of THIS room.
            await self.close(code=WS_CLOSE_FORBIDDEN)
            return

        self.handlers = self._build_handlers()

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        # Register this socket so the peer's WebRTC signaling can target it.
        await presence.set_channel(self.room_id, self.user.id, self.channel_name)
        self._joined = True
        await self.accept()

        await self._group_broadcast(
            "presence.join",
            {"user_id": self.user.id, "sender_name": self.display_name},
        )

        # Bring the freshly connected socket up to date with current playback.
        state = await playback.get_state(self.room_id)
        await self._send_message("playback.state", state)

        # Inform the new socket about peers already online so the UI shows
        # partner presence immediately (without waiting for a reconnect).
        online_peers = await presence.get_online_peer_ids(
            self.room_id, self.user.id
        )
        for peer_id in online_peers:
            peer_name = await self._membership_display_name(
                self.room_id, peer_id
            )
            await self._send_message(
                "presence.join",
                {"user_id": peer_id, "sender_name": peer_name or "Partner"},
            )

    async def disconnect(self, code):
        if not getattr(self, "_joined", False):
            return
        await self.channel_layer.group_discard(self.group_name, self.channel_name)
        await presence.remove_channel(self.room_id, self.user.id, self.channel_name)
        # A stale socket closing after the member already reconnected must not
        # announce them as gone.
        if not await presence.is_online(self.room_id, self.user.id):
            await self._group_broadcast(
                "presence.leave",
                {"user_id": self.user.id, "sender_name": self.display_name},
            )

    async def receive(self, text_data=None, bytes_data=None):
        try:
            message = json.loads(text_data or "")
        except json.JSONDecodeError:
            await self._send_error("Malformed JSON.")
            return

        msg_type = message.get("type")
        payload = message.get("payload") or {}

        handler = self.handlers.get(msg_type)
        if handler is None:
            await self._send_error(f"Unsupported message type: {msg_type!r}")
            return
        await handler(payload)

    # --- Handler registry -------------------------------------------------
    def _build_handlers(self) -> dict:
        return {
            "chat.message": self.handle_chat_message,
            "chat.typing": self.handle_chat_typing,
            "chat.reaction": self.handle_chat_reaction,
            "chat.read": self.handle_chat_read,
            "playback.track_change": self.handle_playback_track_change,
            "playback.play": self.handle_playback_play,
            "playback.pause": self.handle_playback_pause,
            "playback.seek": self.handle_playback_seek,
            "playback.sync_request": self.handle_playback_sync_request,
            "clock.ping": self.handle_clock_ping,
            # WebRTC signaling — the server is a dumb relay to the OTHER member.
            "webrtc.offer": self.handle_webrtc_offer,
            "webrtc.answer": self.handle_webrtc_answer,
            "webrtc.ice": self.handle_webrtc_ice,
            "voice.call_request": self.handle_voice_call_request,
            "voice.call_end": self.handle_voice_call_end,
        }

    async def handle_chat_message(self, payload: dict) -> None:
        text = (payload.get("text") or "").strip()
        if not text:
            await self._send_error("chat.message requires non-empty 'text'.")
            return

        saved = await self._save_message(self.room_id, self.user.id, text)
        await self._group_broadcast(
            "chat.message",
            {
                "id": saved["id"],
                "sender_id": self.user.id,
                "sender_name": self.display_name,
                "text": saved["text"],
                "created_at": saved["created_at"],
            },
        )
        # Send FCM push notification to partner (runs in background).
        await database_sync_to_async(notifications.send_chat_notification)(
            room_id=str(self.room_id),
            sender_id=self.user.id,
            sender_name=self.display_name,
            text=text,
        )

    async def handle_chat_typing(self, payload: dict) -> None:
        """Relay typing indicator to the partner (not back to sender)."""
        is_typing = bool(payload.get("is_typing", False))
        await self._relay_to_peer(
            "chat.typing",
            {"user_id": self.user.id, "is_typing": is_typing},
        )

    async def handle_chat_reaction(self, payload: dict) -> None:
        """Relay an emoji reaction on a message to the room."""
        message_id = payload.get("message_id")
        emoji = payload.get("emoji", "")
        if not message_id or not emoji:
            await self._send_error("chat.reaction requires 'message_id' and 'emoji'.")
            return
        await self._group_broadcast(
            "chat.reaction",
            {
                "message_id": message_id,
                "emoji": emoji,
                "sender_id": self.user.id,
            },
        )

    async def handle_chat_read(self, payload: dict) -> None:
        """Relay read receipt to partner — sender says they've read up to a message."""
        last_read_id = payload.get("last_read_id")
        if last_read_id is None:
            return
        await self._relay_to_peer(
            "chat.read",
            {"user_id": self.user.id, "last_read_id": last_read_id},
        )

    # --- Playback state machine ------------------------------------------
    # Any member may control playback. Each mutating handler updates the
    # shared state (stamping updatedAtServerMs) and broadcasts the FULL state.
    async def handle_playback_track_change(self, payload: dict) -> None:
        video_id = payload.get("videoId")
        if not video_id:
            await self._send_error("playback.track_change requires 'videoId'.")
            return
        state = await playback.get_state(self.room_id)
        state.update(
            {
                "videoId": video_id,
                "title": payload.get("title"),
                "positionMs": 0,
                "isPlaying": True,
                "updatedAtServerMs": playback.now_ms(),
            }
        )
        await self._commit_state(state)

    async def handle_playback_play(self, payload: dict) -> None:
        await self._set_position("playback.play", payload, is_playing=True)

    async def handle_playback_pause(self, payload: dict) -> None:
        await self._set_position("playback.pause", payload, is_playing=False)

    async def handle_playback_seek(self, payload: dict) -> None:
        # Seek leaves isPlaying untouched (None = keep current).
        await self._set_position("playback.seek", payload, is_playing=None)

    async def handle_playback_sync_request(self, payload: dict) -> None:
        # Targeted reply: only the requesting socket gets the current state.
        state = await playback.get_state(self.room_id)
        await self._send_message("playback.state", state)

    async def handle_clock_ping(self, payload: dict) -> None:
        # Echo the client's send time and stamp the server time; the client
        # derives clock offset + RTT from (clientSentMs, serverMs, recvMs).
        await self._send_message(
            "clock.pong",
            {
                "clientSentMs": payload.get("clientSentMs"),
                "serverMs": playback.now_ms(),
            },
        )

    async def _set_position(self, msg_type, payload, *, is_playing) -> None:
        position_ms = _coerce_position(payload.get("positionMs"))
        if position_ms is None:
            await self._send_error(
                f"{msg_type} requires a non-negative integer 'positionMs'."
            )
            return
        state = await playback.get_state(self.room_id)
        state["positionMs"] = position_ms
        state["updatedAtServerMs"] = playback.now_ms()
        if is_playing is not None:
            state["isPlaying"] = is_playing
        await self._commit_state(state)

    async def _commit_state(self, state: dict) -> None:
        await playback.set_state(self.room_id, state)
        await self._group_broadcast("playback.state", state)

    # --- WebRTC / voice signaling (dumb relay to the other member) --------
    async def handle_webrtc_offer(self, payload: dict) -> None:
        sdp = payload.get("sdp")
        if not sdp:
            await self._send_error("webrtc.offer requires 'sdp'.")
            return
        await self._relay_to_peer("webrtc.offer", {"sdp": sdp, "from": self.user.id})

    async def handle_webrtc_answer(self, payload: dict) -> None:
        sdp = payload.get("sdp")
        if not sdp:
            await self._send_error("webrtc.answer requires 'sdp'.")
            return
        await self._relay_to_peer("webrtc.answer", {"sdp": sdp, "from": self.user.id})

    async def handle_webrtc_ice(self, payload: dict) -> None:
        candidate = payload.get("candidate")
        if candidate is None:
            await self._send_error("webrtc.ice requires 'candidate'.")
            return
        await self._relay_to_peer(
            "webrtc.ice", {"candidate": candidate, "from": self.user.id}
        )

    async def handle_voice_call_request(self, payload: dict) -> None:
        await self._relay_to_peer("voice.incoming_call", {"from": self.user.id})

    async def handle_voice_call_end(self, payload: dict) -> None:
        await self._relay_to_peer("voice.call_ended", {"from": self.user.id})

    async def _relay_to_peer(self, msg_type: str, payload: dict) -> None:
        """Forward one message to the room's other member only.

        If the peer isn't connected, tell the sender instead of silently
        dropping the signal.
        """
        channel = await presence.get_other_channel(self.room_id, self.user.id)
        if channel is None:
            await self._send_message("voice.peer_unavailable", {})
            return
        await self.channel_layer.send(
            channel,
            {"type": "relay", "message": {"type": msg_type, "payload": payload}},
        )

    async def relay(self, event: dict) -> None:
        """Channel-layer handler: deliver a point-to-point relay to this socket."""
        await self.send(text_data=json.dumps(event["message"]))

    # --- Group plumbing ---------------------------------------------------
    async def _group_broadcast(self, msg_type: str, payload: dict) -> None:
        await self.channel_layer.group_send(
            self.group_name,
            {"type": "broadcast", "message": {"type": msg_type, "payload": payload}},
        )

    async def broadcast(self, event: dict) -> None:
        """Channel-layer handler: deliver a broadcast to this socket."""
        await self.send(text_data=json.dumps(event["message"]))

    async def _send_message(self, msg_type: str, payload: dict) -> None:
        """Send one enveloped message to THIS socket only."""
        await self.send(
            text_data=json.dumps({"type": msg_type, "payload": payload})
        )

    async def _send_error(self, detail: str) -> None:
        await self._send_message("error", {"detail": detail})

    # --- DB access (sync, wrapped) ---------------------------------------
    @database_sync_to_async
    def _membership_display_name(self, room_id, user_id) -> str | None:
        """Return the member's display name, or None if not a member."""
        from .models import RoomMembership

        membership = (
            RoomMembership.objects.select_related("user__profile")
            .filter(room_id=room_id, user_id=user_id)
            .first()
        )
        if membership is None:
            return None
        profile = getattr(membership.user, "profile", None)
        return profile.display_name if profile else membership.user.username

    @database_sync_to_async
    def _save_message(self, room_id, user_id, text) -> dict:
        from .models import ChatMessage

        msg = ChatMessage.objects.create(
            room_id=room_id, sender_id=user_id, text=text
        )
        return {
            "id": msg.id,
            "text": msg.text,
            "created_at": msg.created_at.isoformat(),
        }
