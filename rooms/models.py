import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

# A Room is a private space for exactly one couple.
MAX_ROOM_MEMBERS = 2


class Room(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invite_code = models.CharField(max_length=6, unique=True, db_index=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="rooms_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Room({self.invite_code})"

    @property
    def member_count(self) -> int:
        return self.memberships.count()

    @property
    def is_full(self) -> bool:
        return self.member_count >= MAX_ROOM_MEMBERS


class RoomMembership(models.Model):
    room = models.ForeignKey(
        Room,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="room_memberships",
    )
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("room", "user")
        ordering = ["joined_at"]

    def __str__(self) -> str:
        return f"{self.user.username} in {self.room.invite_code}"

    def clean(self) -> None:
        """Model-level guard: a room must never exceed MAX_ROOM_MEMBERS.

        Runs regardless of how the membership is created (service, admin,
        shell), so the 2-member invariant cannot be bypassed.
        """
        super().clean()
        existing = RoomMembership.objects.filter(room=self.room)
        if self.pk:
            existing = existing.exclude(pk=self.pk)
        if existing.count() >= MAX_ROOM_MEMBERS:
            raise ValidationError(
                f"Room already has the maximum of {MAX_ROOM_MEMBERS} members."
            )

    def save(self, *args, **kwargs):
        # Enforce validation on every write path, not just ModelForms.
        self.full_clean()
        return super().save(*args, **kwargs)


class ChatMessage(models.Model):
    room = models.ForeignKey(
        Room,
        on_delete=models.CASCADE,
        related_name="messages",
    )
    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="chat_messages",
    )
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        # History is always queried newest-first within a room, optionally
        # bounded by a `before` cursor — this index serves exactly that.
        indexes = [models.Index(fields=["room", "-created_at"])]

    def __str__(self) -> str:
        return f"ChatMessage({self.sender_id} @ {self.created_at:%Y-%m-%d %H:%M})"


class DeviceToken(models.Model):
    """FCM device token for push notifications."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="device_tokens",
    )
    token = models.TextField(unique=True)
    platform = models.CharField(max_length=10, default="android")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["user"])]

    def __str__(self) -> str:
        return f"DeviceToken({self.user_id}, {self.platform})"


class PlaybackState(models.Model):
    """Durable mirror of a room's live playback state.

    Redis (key ``playback:<room_id>``) is the authoritative hot store the
    consumer reads/writes on every event; this row is updated alongside it so
    state survives a Redis flush / restart and is available on reconnect.
    Field names here are snake_case; the wire/JSON form is camelCase (see
    ``as_dict`` and PROTOCOL.md).
    """

    room = models.OneToOneField(
        Room,
        on_delete=models.CASCADE,
        related_name="playback_state",
    )
    video_id = models.CharField(max_length=64, null=True, blank=True)
    title = models.CharField(max_length=300, null=True, blank=True)
    is_playing = models.BooleanField(default=False)
    position_ms = models.BigIntegerField(default=0)
    # Server epoch millis of the last mutation; the client's clock-offset
    # anchor for extrapolating the current position.
    updated_at_server_ms = models.BigIntegerField(default=0)

    def __str__(self) -> str:
        return f"PlaybackState(room={self.room_id}, video={self.video_id})"

    def as_dict(self) -> dict:
        return {
            "videoId": self.video_id,
            "title": self.title,
            "isPlaying": self.is_playing,
            "positionMs": self.position_ms,
            "updatedAtServerMs": self.updated_at_server_ms,
        }
