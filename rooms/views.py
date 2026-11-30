from django.conf import settings
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import ChatMessage, DeviceToken, RoomMembership
from .serializers import (
    ChatMessageSerializer,
    JoinRoomSerializer,
    RoomSerializer,
)

MESSAGES_DEFAULT_LIMIT = 50
MESSAGES_MAX_LIMIT = 100


class RoomCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            room = services.create_room(request.user)
        except services.RoomError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(RoomSerializer(room).data, status=status.HTTP_201_CREATED)


class RoomJoinView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = JoinRoomSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            room = services.join_room(
                request.user, serializer.validated_data["invite_code"]
            )
        except services.RoomError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(RoomSerializer(room).data, status=status.HTTP_200_OK)


class RoomCurrentView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        room = services.get_current_room(request.user)
        if room is None:
            return Response(
                {"detail": "You are not in a room."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(RoomSerializer(room).data)


class RoomLeaveView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            services.leave_room(request.user)
        except services.RoomError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_204_NO_CONTENT)


class IceServersView(APIView):
    """ICE server config for the WebRTC peer connection.

    Returns STUN now; TURN is added automatically once TURN_* env vars are set.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        ice_servers = [
            {"urls": "stun:stun.l.google.com:19302"},
        ]

        # --- TURN placeholder -------------------------------------------
        # When coturn is deployed, set TURN_URL / TURN_USER / TURN_PASS in the
        # environment and this block starts returning the relay automatically.
        # Long-distance / symmetric-NAT calls need TURN; STUN alone won't cut it.
        if settings.TURN_URL:
            ice_servers.append(
                {
                    "urls": settings.TURN_URL,
                    "username": settings.TURN_USER,
                    "credential": settings.TURN_PASS,
                }
            )
        # ----------------------------------------------------------------

        return Response({"iceServers": ice_servers})


class DeviceRegisterView(APIView):
    """Register or update an FCM device token for push notifications."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        token = (request.data.get("token") or "").strip()
        platform = request.data.get("platform", "android")

        if not token:
            return Response(
                {"detail": "'token' is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Upsert: if another user had this token, reassign it.
        DeviceToken.objects.update_or_create(
            token=token,
            defaults={"user": request.user, "platform": platform},
        )
        return Response({"status": "ok"}, status=status.HTTP_200_OK)


class RoomMessagesView(APIView):
    """Chat history, newest first, cursor-paginated via ?before=<iso>.

    Pass the oldest `created_at` you've received back as `before` to page
    further into the past. `next_before` is the cursor for the following page,
    or null when the start of history is reached.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, room_id):
        if not RoomMembership.objects.filter(
            room_id=room_id, user=request.user
        ).exists():
            # Don't leak whether the room exists to non-members.
            return Response(
                {"detail": "You are not a member of this room."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            limit = int(request.query_params.get("limit", MESSAGES_DEFAULT_LIMIT))
        except (TypeError, ValueError):
            limit = MESSAGES_DEFAULT_LIMIT
        limit = max(1, min(limit, MESSAGES_MAX_LIMIT))

        qs = ChatMessage.objects.filter(room_id=room_id).select_related(
            "sender__profile"
        )

        before_raw = request.query_params.get("before")
        if before_raw:
            before_dt = parse_datetime(before_raw)
            if before_dt is None:
                return Response(
                    {"detail": "Invalid 'before' timestamp; expected ISO 8601."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            qs = qs.filter(created_at__lt=before_dt)

        # Fetch one extra to know whether another page exists.
        messages = list(qs.order_by("-created_at")[: limit + 1])
        has_more = len(messages) > limit
        messages = messages[:limit]

        next_before = (
            messages[-1].created_at.isoformat() if has_more and messages else None
        )
        return Response(
            {
                "results": ChatMessageSerializer(messages, many=True).data,
                "next_before": next_before,
            }
        )
