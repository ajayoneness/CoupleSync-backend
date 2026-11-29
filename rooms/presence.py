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


# Delete the field only if it still points at the disconnecting socket.
_COMPARE_AND_DELETE = """
if redis.call('HGET', KEYS[1], ARGV[1]) == ARGV[2] then
    return redis.call('HDEL', KEYS[1], ARGV[1])
end
return 0
"""


async def remove_channel(room_id, user_id, channel_name: str) -> None:
    """Unregister *channel_name* for this member.

    On a quick reconnect the NEW socket registers before the OLD socket's
    disconnect runs; an unconditional delete would then erase the live entry
    and the member would look offline (signaling to them silently fails).
    So only remove the entry if it still belongs to the closing socket.
    """
    key = _PRESENCE_KEY.format(room_id=room_id)
    try:
        await get_redis().eval(
            _COMPARE_AND_DELETE, 1, key, str(user_id), channel_name
        )
        return
    except Exception:
        members = _local.get(str(room_id), {})
        if members.get(str(user_id)) == channel_name:
            members.pop(str(user_id), None)


async def is_online(room_id, user_id) -> bool:
    """Whether *user_id* still has a registered socket in the room."""
    key = _PRESENCE_KEY.format(room_id=room_id)
    try:
        return bool(await get_redis().hexists(key, str(user_id)))
    except Exception:
        return str(user_id) in _local.get(str(room_id), {})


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
