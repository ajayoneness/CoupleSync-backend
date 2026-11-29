"""Shared async Redis client for the rooms app (playback state + presence).

Centralises connection config so every caller gets the same fail-fast timeouts.
"""
from django.conf import settings

# One client per event loop: an asyncio Redis connection is bound to the loop
# that created it (matters for tests / management commands that spin up
# several loops; Daphne itself runs a single loop).
_clients: dict[int, object] = {}


def get_redis():
    import asyncio

    import redis.asyncio as aioredis

    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    client = _clients.get(loop_id)
    if client is None:
        # Short timeouts so a down/slow Redis fails fast to a fallback path
        # instead of stalling the WS handler.
        client = aioredis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )
        _clients[loop_id] = client
    return client
