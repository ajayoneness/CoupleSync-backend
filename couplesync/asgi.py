"""
ASGI config for couplesync.

Routes HTTP through Django and WebSocket through Channels. The websocket branch
is wrapped in JWTAuthMiddleware (authenticates ?token=) before reaching the
URLRouter / RoomConsumer.
"""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "couplesync.settings")

# Initialise Django (populates the app registry) BEFORE importing anything that
# touches models/consumers.
django_asgi_app = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402

import rooms.routing  # noqa: E402
from couplesync.ws_auth import JWTAuthMiddleware  # noqa: E402

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        "websocket": JWTAuthMiddleware(
            URLRouter(rooms.routing.websocket_urlpatterns)
        ),
    }
)
