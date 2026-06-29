# CoupleSync WebSocket Protocol

One WebSocket per room: `ws/room/<room_id>/`, authenticated via `?token=<access_jwt>`
in the query string. An invalid/missing token closes the socket with code **4401**;
a valid token for a non-member closes with **4403**.

Every message — inbound and outbound — is a single JSON envelope:

```json
{ "type": "<namespace.action>", "payload": { ... } }
```

Field naming on the wire is **camelCase**. Timestamps in `clock.*` / `playback.*`
are **epoch milliseconds** (integers).

---

## Connection lifecycle

On a successful connect the server sends, in order:

1. `presence.join` (broadcast to the group — includes the joiner)
2. `playback.state` (to the new socket only) — current room playback, so a
   reconnecting client immediately knows what should be on screen.

On disconnect the server broadcasts `presence.leave` to the group.

---

## Presence (server → client, broadcast)

```json
{ "type": "presence.join",  "payload": { "user_id": 1, "sender_name": "Alice" } }
{ "type": "presence.leave", "payload": { "user_id": 1, "sender_name": "Alice" } }
```

---

## Chat

Inbound (client → server):
```json
{ "type": "chat.message", "payload": { "text": "hi" } }
```

Outbound (server → group):
```json
{
  "type": "chat.message",
  "payload": {
    "id": 42,
    "sender_id": 1,
    "sender_name": "Alice",
    "text": "hi",
    "created_at": "2026-06-29T06:01:47.352338+00:00"
  }
}
```

History (REST, not WS): `GET /api/rooms/<room_id>/messages/?before=<iso>&limit=50`
(newest first; URL-encode the `before` cursor — it contains `+`).

---

## Playback

Server owns the authoritative state. **Any member may control playback.** After
every mutating command the server stamps `updatedAtServerMs` (server epoch millis
at the moment of change) and broadcasts the **full** state object.

### The state object (the `playback.state` payload)

```json
{
  "videoId": "dQw4w9WgXcQ",
  "title": "Some Song",
  "isPlaying": true,
  "positionMs": 42000,
  "updatedAtServerMs": 1751177000123
}
```

A room that has never played anything reports:
```json
{ "videoId": null, "title": null, "isPlaying": false, "positionMs": 0, "updatedAtServerMs": 0 }
```

### Inbound commands (client → server)

```json
{ "type": "playback.track_change", "payload": { "videoId": "dQw4w9WgXcQ", "title": "Some Song" } }
```
→ sets videoId/title, `positionMs = 0`, `isPlaying = true`, stamps `updatedAtServerMs`.

```json
{ "type": "playback.play",  "payload": { "positionMs": 42000 } }
```
→ `isPlaying = true`, `positionMs = given`, stamps `updatedAtServerMs`.

```json
{ "type": "playback.pause", "payload": { "positionMs": 42000 } }
```
→ `isPlaying = false`, `positionMs = given`, stamps `updatedAtServerMs`.

```json
{ "type": "playback.seek",  "payload": { "positionMs": 90000 } }
```
→ `positionMs = given`, stamps `updatedAtServerMs`; **`isPlaying` unchanged**.

```json
{ "type": "playback.sync_request", "payload": {} }
```
→ server replies `playback.state` **to the requesting socket only** (no broadcast,
no state change).

### Outbound (server → group, after any mutating command)

```json
{ "type": "playback.state", "payload": { /* full state object, see above */ } }
```

`positionMs` is the position **at `updatedAtServerMs`**. To render the live
position while `isPlaying` is true, extrapolate:

```
livePositionMs = positionMs + (nowServerMs - updatedAtServerMs)
nowServerMs    = Date.now() + clockOffsetMs        // see clock sync below
```

---

## WebRTC / voice signaling

The server is a **dumb relay**: it never touches media, only forwards signaling
to the room's **other** member (point-to-point, never echoed to the sender,
never broadcast). Each forwarded message gains a `from` field (the sender's
`user_id`). Get ICE servers first from `GET /api/webrtc/ice-servers/`.

### Inbound (client → server) → Relayed (server → the other member)

```json
// client sends:            // peer receives:
{ "type": "webrtc.offer",  "payload": { "sdp": "..." } }
{ "type": "webrtc.offer",  "payload": { "sdp": "...", "from": 1 } }

{ "type": "webrtc.answer", "payload": { "sdp": "..." } }
{ "type": "webrtc.answer", "payload": { "sdp": "...", "from": 1 } }

{ "type": "webrtc.ice",    "payload": { "candidate": { ... } } }
{ "type": "webrtc.ice",    "payload": { "candidate": { ... }, "from": 1 } }

{ "type": "voice.call_request", "payload": {} }
{ "type": "voice.incoming_call", "payload": { "from": 1 } }

{ "type": "voice.call_end", "payload": {} }
{ "type": "voice.call_ended", "payload": { "from": 1 } }
```

### Peer offline

If the other member is not connected, the **sender** receives instead of the
relay:
```json
{ "type": "voice.peer_unavailable", "payload": {} }
```

### ICE servers (REST)

`GET /api/webrtc/ice-servers/` (JWT-protected):
```json
{
  "iceServers": [
    { "urls": "stun:stun.l.google.com:19302" }
    // once TURN_URL/TURN_USER/TURN_PASS are configured, also:
    // { "urls": "turn:...", "username": "...", "credential": "..." }
  ]
}
```

---

## Clock sync

```json
// client → server
{ "type": "clock.ping", "payload": { "clientSentMs": 1751177000000 } }

// server → that socket only
{ "type": "clock.pong", "payload": { "clientSentMs": 1751177000000, "serverMs": 1751177000050 } }
```

Client math (keep the sample with the smallest RTT):
```
recvMs      = Date.now()                              // when pong arrives
rttMs       = recvMs - clientSentMs
clockOffset = serverMs + rttMs / 2 - recvMs          // add to local Date.now() => server time
```

---

## Errors (server → that socket only)

Malformed JSON, unknown `type`, or invalid payloads:
```json
{ "type": "error", "payload": { "detail": "human-readable reason" } }
```
