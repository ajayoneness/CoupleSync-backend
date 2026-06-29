# CoupleSync — Project Context

Private 2-person app: synced YouTube music, real-time chat, push-to-talk voice.
Long-distance couple use case. Backend Django, mobile Flutter.

## Stack
- Backend: Django + DRF + Django Channels (ASGI/Daphne), Redis channel layer, SimpleJWT, SQLite3
- Mobile: Flutter, Riverpod (state), dio (REST), web_socket_channel (WS),
  flutter_secure_storage (token)
- Audio: just_audio + just_audio_background, youtube_explode_dart (search + stream resolve)
- Voice: flutter_webrtc (P2P), Django Channels as signaling relay, STUN now / TURN later

## Core model
- A Room holds exactly 2 members (creator + partner via invite code).
- All real-time traffic (chat, playback sync, WebRTC signaling) flows over ONE
  WebSocket per room: ws/room/<room_id>/, authed via ?token= in query string.
- Server owns playback state: { videoId, isPlaying, positionMs, updatedAtServerMs }.
  Clients resolve the same videoId locally and align to positionMs using a
  clockOffset estimated via WS ping/pong (keep min-RTT sample).

## Conventions
- No TypeScript anywhere. Python: PEP8, type hints on services.
- Keep WS message protocol in one shared schema doc; every message is
  { "type": "<namespace.action>", "payload": {...} }.
- Optimistic local updates, server is authoritative on rebroadcast.
- Never commit secrets. Flag exposed keys immediately.

## WS message types (single protocol)
chat.message | playback.play | playback.pause | playback.seek |
playback.track_change | playback.sync_request | playback.state (server->client) |
clock.ping | clock.pong | webrtc.offer | webrtc.answer | webrtc.ice |
presence.join | presence.leave

## Build order (phases)
1 Auth + Room/pairing (REST)
2 Channels WS infra + Chat
3 Playback sync + clock sync (server state machine)
4 WebRTC signaling relay
5 Flutter scaffold + auth + room
6 Flutter player (background + sync engine + search)
7 Flutter chat UI
8 Flutter push-to-talk voice