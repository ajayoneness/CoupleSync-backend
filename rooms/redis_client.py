"""Shared async Redis client for the rooms app (playback state + presence).

Centralises connection config so every caller gets the same fail-fast timeouts.
"""
from django.conf import settings

_redis_client = None


def get_redis():
    global _redis_client
    if _redis_client is None:
        import redis.asyncio as aioredis

        # Short timeouts so a down/slow Redis fails fast to a fallback path
        # instead of stalling the WS handler.
        _redis_client = aioredis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )
    return _redis_client
