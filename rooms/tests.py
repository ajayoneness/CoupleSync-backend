"""End-to-end WebSocket tests for playback sync and presence.

Uses an in-memory channel layer; presence/playback use Redis when reachable
and fall back to process-local storage otherwise, so these run either way.
"""
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import User
from django.test import TransactionTestCase, override_settings
from rest_framework_simplejwt.tokens import AccessToken

from couplesync.asgi import application
from rooms import presence
from rooms.models import Room, RoomMembership

IN_MEMORY_LAYER = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


@database_sync_to_async
def _make_room():
    alice = User.objects.create_user("alice_t", password="pw-123456-xyz")
    bob = User.objects.create_user("bob_t", password="pw-123456-xyz")
    room = Room.objects.create(**_room_kwargs(alice))
    RoomMembership.objects.get_or_create(room=room, user=alice)
    RoomMembership.objects.get_or_create(room=room, user=bob)
    return room, alice, bob


def _room_kwargs(creator):
    fields = {f.name for f in Room._meta.get_fields()}
    kwargs = {}
    for name in ("created_by", "creator", "owner"):
        if name in fields:
            kwargs[name] = creator
    return kwargs


async def _connect(room, user):
    token = str(AccessToken.for_user(user))
    comm = WebsocketCommunicator(application, f"/ws/room/{room.id}/?token={token}")
    connected, _ = await comm.connect()
    assert connected
    return comm


async def _drain_until(comm, msg_type, timeout=2):
    while True:
        msg = await comm.receive_json_from(timeout=timeout)
        if msg["type"] == msg_type:
            return msg


@override_settings(CHANNEL_LAYERS=IN_MEMORY_LAYER)
class PlaybackSyncTests(TransactionTestCase):
    async def test_track_change_reaches_both_members(self):
        room, alice, bob = await _make_room()
        a = await _connect(room, alice)
        b = await _connect(room, bob)

        await a.send_json_to(
            {"type": "playback.track_change",
             "payload": {"videoId": "abc123", "title": "Song"}}
        )
        for comm in (a, b):
            msg = await _drain_until(comm, "playback.state")
            # Skip the initial empty state pushed on connect.
            while msg["payload"]["videoId"] is None:
                msg = await _drain_until(comm, "playback.state")
            self.assertEqual(msg["payload"]["videoId"], "abc123")
            self.assertTrue(msg["payload"]["isPlaying"])
            self.assertGreater(msg["payload"]["updatedAtServerMs"], 0)

        await b.send_json_to({"type": "playback.pause", "payload": {"positionMs": 4200}})
        msg = await _drain_until(a, "playback.state")
        self.assertFalse(msg["payload"]["isPlaying"])
        self.assertEqual(msg["payload"]["positionMs"], 4200)

        # A late joiner (sync_request) gets the current state.
        await b.send_json_to({"type": "playback.sync_request", "payload": {}})
        msg = await _drain_until(b, "playback.state")
        self.assertEqual(msg["payload"]["videoId"], "abc123")

        await a.disconnect()
        await b.disconnect()

    async def test_stale_disconnect_keeps_reconnected_member_online(self):
        room, alice, bob = await _make_room()
        b = await _connect(room, bob)
        old = await _connect(room, alice)
        new = await _connect(room, alice)  # reconnect before old closes

        await old.disconnect()
        # Bob must still be able to signal Alice's new socket.
        self.assertIsNotNone(await presence.get_other_channel(room.id, bob.id))
        await b.send_json_to({"type": "voice.call_request", "payload": {}})
        msg = await _drain_until(new, "voice.incoming_call")
        self.assertEqual(msg["payload"]["from"], bob.id)

        await new.disconnect()
        await b.disconnect()
