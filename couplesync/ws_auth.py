"""WebSocket JWT authentication middleware.

Reads a SimpleJWT access token from the connection's query string
(`?token=...`), validates it, and attaches the resolved user to
`scope["user"]`. An invalid/missing token rejects the handshake with the
application-defined close code 4401 (the consumer never runs).
"""
from urllib.parse import parse_qs

from channels.db import database_sync_to_async

# Close codes (4000-4999 are reserved for application use by the WS spec).
WS_CLOSE_UNAUTHORIZED = 4401


@database_sync_to_async
def _user_from_token(raw_token: str | None):
    if not raw_token:
        return None
    # Imported lazily so this module is import-safe before Django is set up.
    from django.contrib.auth.models import User
    from rest_framework_simplejwt.exceptions import TokenError
    from rest_framework_simplejwt.tokens import AccessToken

    try:
        token = AccessToken(raw_token)  # validates signature + expiry
        user_id = token["user_id"]
    except (TokenError, KeyError):
        return None
    return User.objects.filter(id=user_id, is_active=True).first()


def _token_from_scope(scope) -> str | None:
    query_string = scope.get("query_string", b"").decode()
    return (parse_qs(query_string).get("token") or [None])[0]


class JWTAuthMiddleware:
    """Channels middleware: authenticate WS connections via ?token=."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            return await self.app(scope, receive, send)

        user = await _user_from_token(_token_from_scope(scope))
        if user is None:
            # Consume the connect event, then reject with our close code.
            await receive()
            await send({"type": "websocket.close", "code": WS_CLOSE_UNAUTHORIZED})
            return

        scope["user"] = user
        return await self.app(scope, receive, send)
