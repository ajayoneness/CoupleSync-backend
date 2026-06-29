"""Room domain services.

All membership mutations go through here so the invariants — one active room
per user, at most two members per room — live in one place rather than being
re-implemented per view.
"""
import secrets
import string

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction

from .models import MAX_ROOM_MEMBERS, Room, RoomMembership

# Unambiguous alphabet: no 0/O/1/I/L to keep codes easy to read aloud.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 6


class RoomError(Exception):
    """Domain-level error. Views translate these into HTTP 400 responses."""


def generate_invite_code() -> str:
    """Return a unique 6-char invite code (retries on the rare collision)."""
    for _ in range(20):
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
        if not Room.objects.filter(invite_code=code).exists():
            return code
    raise RoomError("Could not generate a unique invite code; try again.")


def get_current_room(user: User) -> Room | None:
    """The single room a user currently belongs to, or None."""
    membership = (
        RoomMembership.objects.select_related("room")
        .filter(user=user)
        .first()
    )
    return membership.room if membership else None


def _assert_not_in_room(user: User) -> None:
    if RoomMembership.objects.filter(user=user).exists():
        raise RoomError("You are already in a room. Leave it before joining another.")


@transaction.atomic
def create_room(user: User) -> Room:
    """Create a room and add the creator as its first member."""
    _assert_not_in_room(user)
    room = Room.objects.create(
        invite_code=generate_invite_code(),
        created_by=user,
    )
    _add_member(room, user)
    return room


@transaction.atomic
def join_room(user: User, invite_code: str) -> Room:
    """Join an existing room by invite code if there is space."""
    _assert_not_in_room(user)

    code = (invite_code or "").strip().upper()
    if not code:
        raise RoomError("An invite code is required.")

    try:
        # Lock the row so two simultaneous joins can't both pass the full check.
        room = Room.objects.select_for_update().get(invite_code=code)
    except Room.DoesNotExist:
        raise RoomError("No room found for that invite code.")

    if room.is_full:
        raise RoomError("That room is already full.")

    _add_member(room, user)
    return room


@transaction.atomic
def leave_room(user: User) -> None:
    """Remove the user's membership from their current room."""
    deleted, _ = RoomMembership.objects.filter(user=user).delete()
    if not deleted:
        raise RoomError("You are not in a room.")


def _add_member(room: Room, user: User) -> RoomMembership:
    """Create a membership, surfacing the model-level cap as a RoomError."""
    if room.member_count >= MAX_ROOM_MEMBERS:
        raise RoomError(f"A room can have at most {MAX_ROOM_MEMBERS} members.")
    try:
        return RoomMembership.objects.create(room=room, user=user)
    except DjangoValidationError as exc:
        # The model's full_clean() guard fired (e.g. a race we lost).
        raise RoomError("; ".join(exc.messages))
