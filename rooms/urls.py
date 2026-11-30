from django.urls import path

from .audio_proxy import audio_stream_view
from .views import (
    DeviceRegisterView,
    IceServersView,
    RoomCreateView,
    RoomCurrentView,
    RoomJoinView,
    RoomLeaveView,
    RoomMessagesView,
)

urlpatterns = [
    path("webrtc/ice-servers/", IceServersView.as_view(), name="ice-servers"),
    path("rooms/", RoomCreateView.as_view(), name="room-create"),
    path("rooms/join/", RoomJoinView.as_view(), name="room-join"),
    path("rooms/current/", RoomCurrentView.as_view(), name="room-current"),
    path("rooms/leave/", RoomLeaveView.as_view(), name="room-leave"),
    path(
        "rooms/<uuid:room_id>/messages/",
        RoomMessagesView.as_view(),
        name="room-messages",
    ),
    path("audio/<str:video_id>/", audio_stream_view, name="audio-proxy"),
    path("devices/register/", DeviceRegisterView.as_view(), name="device-register"),
]
