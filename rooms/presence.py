"""Per-room presence registry: which channel each member is connected on.

Used by the WebRTC relay to find the OTHER member's channel so signaling can be
sent point-to-point (never back to the sender, never to the whole group).

Primary store is a Redis hash ``presence:<room_id>`` mapping user_id ->
channel_name, so it is shared across Daphne worker processes. If Redis is
unavailable it degrades to a process-local dict — correct for single-process
dev, and the room still functions (multi-worker prod requires Redis, which is
already required for the channel layer itself).
"""
from .redis_client import get_redis

_PRESENCE_KEY = "presence:{room_id}"
# Fallback for when Redis is down: {room_id: {user_id: channel_name}}.
_local: dict[str, dict[str, str]] = {}


async def set_channel(room_id, user_id, channel_name: str) -> None:
    key = _PRESENCE_KEY.format(room_id=room_id)
    try:
        await get_redis().hset(key, str(user_id), channel_name)
        return
    except Exception:
        _local.setdefault(str(room_id), {})[str(user_id)] = channel_name


async def remove_channel(room_id, user_id) -> None:
    key = _PRESENCE_KEY.format(room_id=room_id)
    try:
        await get_redis().hdel(key, str(user_id))
        return
    except Exception:
        _local.get(str(room_id), {}).pop(str(user_id), None)


async def get_other_channel(room_id, user_id) -> str | None:
    """Return the channel of the room's *other* member, or None if offline."""
    key = _PRESENCE_KEY.format(room_id=room_id)
    try:
        mapping = await get_redis().hgetall(key)
    except Exception:
        mapping = _local.get(str(room_id), {})

    for uid, channel in mapping.items():
        if str(uid) != str(user_id):
            return channel
    return None


async def get_online_peer_ids(room_id, exclude_user_id) -> list[int]:
    """Return user IDs of all connected members except *exclude_user_id*."""
    key = _PRESENCE_KEY.format(room_id=room_id)
    try:
        mapping = await get_redis().hgetall(key)
    except Exception:
        mapping = _local.get(str(room_id), {})

    peers = []
    for uid in mapping:
        if str(uid) != str(exclude_user_id):
            try:
                peers.append(int(uid))
            except (ValueError, TypeError):
                pass
    return peers
