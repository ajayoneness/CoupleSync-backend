"""Per-room playback state storage.

Authoritative hot store is Redis (key ``playback:<room_id>``, JSON). Every
write also mirrors to the ``PlaybackState`` model so state survives a Redis
restart and is readable on reconnect. If Redis is unavailable, reads/writes
degrade gracefully to the DB mirror (the room still works, just without the
hot-path cache).

The dict shape used everywhere here is the wire form (camelCase):
    { videoId, title, isPlaying, positionMs, updatedAtServerMs }
"""
import json
import time

from channels.db import database_sync_to_async

from .redis_client import get_redis

_REDIS_KEY = "playback:{room_id}"


def now_ms() -> int:
    """Current server time as epoch milliseconds."""
    return int(time.time() * 1000)


def default_state() -> dict:
    """State for a room that has never played anything."""
    return {
        "videoId": None,
        "title": None,
        "isPlaying": False,
        "positionMs": 0,
        "updatedAtServerMs": 0,
    }


async def _redis_get(room_id) -> dict | None:
    try:
        raw = await get_redis().get(_REDIS_KEY.format(room_id=room_id))
    except Exception:
        return None
    return json.loads(raw) if raw else None


async def _redis_set(room_id, state: dict) -> None:
    try:
        await get_redis().set(_REDIS_KEY.format(room_id=room_id), json.dumps(state))
    except Exception:
        # DB mirror still holds the truth; don't fail the WS handler.
        pass


@database_sync_to_async
def _db_load(room_id) -> dict | None:
    from .models import PlaybackState

    obj = PlaybackState.objects.filter(room_id=room_id).first()
    return obj.as_dict() if obj else None


@database_sync_to_async
def _db_save(room_id, state: dict) -> None:
    from .models import PlaybackState

    PlaybackState.objects.update_or_create(
        room_id=room_id,
        defaults={
            "video_id": state["videoId"],
            "title": state["title"],
            "is_playing": state["isPlaying"],
            "position_ms": state["positionMs"],
            "updated_at_server_ms": state["updatedAtServerMs"],
        },
    )


async def get_state(room_id) -> dict:
    """Current playback state: Redis first, then DB mirror, then default.

    A DB-sourced state is written back into Redis to warm the cache.
    """
    state = await _redis_get(room_id)
    if state is not None:
        return state

    state = await _db_load(room_id)
    if state is None:
        return default_state()

    await _redis_set(room_id, state)
    return state


async def set_state(room_id, state: dict) -> None:
    """Persist state to both Redis (hot) and the DB mirror (durable)."""
    await _redis_set(room_id, state)
    await _db_save(room_id, state)
