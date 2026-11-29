# CoupleSync Backend — Deployment Guide

Production deployment of the Django + Channels backend (REST + one WebSocket per
room). This guide targets a single Linux VPS (Ubuntu 22.04/24.04) running
**Daphne** (ASGI) behind **Nginx** (TLS), with **Redis** as the channel layer
and playback/presence hot store. An optional **coturn** section enables voice
across strict NATs.

> The app is a private 2-person service. A modest VM (1 vCPU / 1 GB RAM) is
> plenty. SQLite is fine at this scale (see [Database](#7-database-notes)).

---

## 1. Architecture at a glance

```
                         ┌────────────────────────────────────────┐
   Flutter app  ──HTTPS──▶│ Nginx  (TLS termination, :443)         │
   (REST + WSS) ──WSS────▶│   /        → Daphne (HTTP, 127.0.0.1)   │
                         │   /ws/     → Daphne (WebSocket upgrade) │
                         │   /static/ → files on disk             │
                         └───────────────┬────────────────────────┘
                                         │
                              ┌──────────▼──────────┐      ┌─────────┐
                              │ Daphne ASGI         │◀────▶│  Redis  │
                              │ couplesync.asgi     │      │ channel │
                              │  (Django + Channels)│      │ layer + │
                              └──────────┬──────────┘      │ state   │
                                         │                 └─────────┘
                                   ┌─────▼─────┐
                                   │  SQLite   │
                                   └───────────┘

   Voice (WebRTC P2P) ── media flows phone↔phone, NOT through the server.
   The server only relays SDP/ICE over the WebSocket. STUN suffices on most
   networks; long-distance / symmetric NAT needs coturn (see §9).
```

**What must be running in production:**

| Component | Required? | Why |
|-----------|-----------|-----|
| Daphne (ASGI) | ✅ | Serves HTTP **and** WebSocket. Do not use a WSGI server — WS needs ASGI. |
| Redis | ✅ | Channel layer (cross-message delivery, presence registry, playback hot state). Without it, real-time features break. |
| Nginx + TLS | ✅ | The WS token is passed in the query string — it **must** be `wss://` (encrypted). Also serves static files. |
| coturn (TURN) | ⬜ optional | Only needed for voice between peers behind strict/symmetric NAT. STUN-only works otherwise. |

---

## 2. Prerequisites

- A domain name pointing at the server (e.g. `api.couplesync.example`).
- Ports 80/443 open.
- Ubuntu with sudo access.

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip redis-server nginx git
sudo systemctl enable --now redis-server
redis-cli ping        # → PONG
```

---

## 3. Get the code

```bash
sudo mkdir -p /opt/couplesync
sudo chown "$USER" /opt/couplesync
cd /opt/couplesync
git clone <your-repo-url> .          # repo root containing backend/ and mobile/
cd backend                            # all backend commands run from here
```

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
pip install gunicorn                  # optional, not used (we run daphne)
```

`requirements.txt` already pins Django 4.2, DRF, SimpleJWT, django-environ,
channels, channels-redis, daphne, redis.

---

## 4. Production settings additions

The default `couplesync/settings.py` reads `SECRET_KEY`, `DEBUG`, `REDIS_URL`,
`TURN_*`, and `ALLOWED_HOSTS` from the environment via django-environ. For
production you also need **`STATIC_ROOT`** (for `collectstatic`) and a few
security flags. Add this block near the bottom of `settings.py`:

```python
# --- Production hardening (safe defaults; tune per environment) ---------
STATIC_ROOT = BASE_DIR / "staticfiles"

if not DEBUG:
    # Behind Nginx terminating TLS:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = False  # Nginx already redirects 80→443
    CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
```

> `ALLOWED_HOSTS` is already env-driven and defaults to `[]` when `DEBUG=False`,
> so you **must** set it (next step) or Django will reject every request.

---

## 5. Environment file (`.env`)

Create `/opt/couplesync/backend/.env` (never commit it — it's git-ignored):

```ini
# Generate with the command below — do NOT reuse the dev key.
SECRET_KEY=__paste_generated_key__
DEBUG=False
ALLOWED_HOSTS=api.couplesync.example
CSRF_TRUSTED_ORIGINS=https://api.couplesync.example

REDIS_URL=redis://127.0.0.1:6379/0

# Voice relay — leave blank for STUN-only; fill in once coturn is up (see §9).
# TURN_URL=turn:turn.couplesync.example:3478
# TURN_USER=couplesync
# TURN_PASS=__strong_secret__
```

Generate a real secret key:

```bash
python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
```

Lock the file down:

```bash
chmod 600 .env
```

---

## 6. Migrate, static, superuser

```bash
source .venv/bin/activate
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser      # optional, for /admin/
```

Quick local sanity check before fronting with Nginx:

```bash
daphne -b 127.0.0.1 -p 8000 couplesync.asgi:application
# in another shell:
curl -s -X POST http://127.0.0.1:8000/api/auth/register/ \
  -H 'Content-Type: application/json' \
  -d '{"username":"smoke","password":"s3cretpass!23","display_name":"Smoke"}'
# → 201 with {user, tokens}.  Ctrl-C to stop.
```

---

## 7. Database notes

The project uses **SQLite**, which is appropriate for a 2-person app **provided
you run a single Daphne process** (the default below). To reduce write-lock
contention under concurrent WS + REST access, enable WAL once:

```bash
python manage.py shell -c "from django.db import connection; connection.cursor().execute('PRAGMA journal_mode=WAL;')"
```

Back up by copying `db.sqlite3` (stop the service first, or use
`sqlite3 db.sqlite3 ".backup backup.db"`).

> **Scaling note:** if you ever run multiple Daphne workers, switch to
> PostgreSQL (`DATABASES` engine → `django.db.backends.postgresql`, add
> `psycopg[binary]` to requirements). Redis already handles cross-process WS
> fan-out, so only the DB needs changing.

---

## 8. Run Daphne as a service (systemd)

Create `/etc/systemd/system/couplesync.service`:

```ini
[Unit]
Description=CoupleSync ASGI (Daphne)
After=network.target redis-server.service
Requires=redis-server.service

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/couplesync/backend
ExecStart=/opt/couplesync/backend/.venv/bin/daphne \
    -b 127.0.0.1 -p 8000 \
    couplesync.asgi:application
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo chown -R www-data:www-data /opt/couplesync        # so www-data can read code, .env, write db.sqlite3
sudo systemctl daemon-reload
sudo systemctl enable --now couplesync
sudo systemctl status couplesync       # should be active (running)
journalctl -u couplesync -f            # live logs
```

`couplesync.asgi:application` is a `ProtocolTypeRouter` (HTTP + WebSocket); the
WS branch is wrapped in JWT auth middleware. One Daphne process handles both.

---

## 9. Nginx + TLS

Create `/etc/nginx/sites-available/couplesync`:

```nginx
server {
    listen 80;
    server_name api.couplesync.example;
    location / { return 301 https://$host$request_uri; }
}

server {
    listen 443 ssl;
    server_name api.couplesync.example;

    # ssl_certificate / ssl_certificate_key are filled in by certbot below.

    client_max_body_size 5m;

    # Static files (admin/DRF browsable API assets).
    location /static/ {
        alias /opt/couplesync/backend/staticfiles/;
    }

    # WebSocket: ws/room/<id>/  — needs the Upgrade dance + long timeouts.
    location /ws/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 3600s;   # keep idle sockets alive (PTT pauses, etc.)
        proxy_send_timeout 3600s;
    }

    # Everything else → Django (REST + admin).
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Enable it and obtain a certificate:

```bash
sudo ln -s /etc/nginx/sites-available/couplesync /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d api.couplesync.example   # injects ssl_certificate lines + auto-renew
```

**Point the Flutter app at it** (build-time):

```bash
flutter build apk \
  --dart-define=BASE_URL=https://api.couplesync.example \
  --dart-define=WS_BASE_URL=wss://api.couplesync.example
```

> Because the JWT is sent as `?token=` on the WebSocket URL, it must only ever
> travel over `wss://`. Never expose the WS endpoint over plain `ws://` in prod.

---

## 10. Voice (TURN / coturn) — optional

WebRTC media is peer-to-peer; the server only relays signaling. STUN (Google's
public server, already returned by `GET /api/webrtc/ice-servers/`) is enough on
most networks. For long-distance couples behind symmetric NAT, deploy coturn:

```bash
sudo apt install -y coturn
sudo sed -i 's/#TURNSERVER_ENABLED=1/TURNSERVER_ENABLED=1/' /etc/default/coturn
```

Minimal `/etc/turnserver.conf`:

```ini
listening-port=3478
fingerprint
lt-cred-mech
user=couplesync:__strong_secret__
realm=turn.couplesync.example
# external-ip=<public-ip>     # set if the server is behind NAT
```

```bash
sudo systemctl enable --now coturn
```

Then set the TURN vars in `.env` and restart — no app update needed, the
backend serves them from `/api/webrtc/ice-servers/`:

```ini
TURN_URL=turn:turn.couplesync.example:3478
TURN_USER=couplesync
TURN_PASS=__strong_secret__
```

```bash
sudo systemctl restart couplesync
curl -s https://api.couplesync.example/api/webrtc/ice-servers/ \
  -H "Authorization: Bearer <access_token>"
# → iceServers now includes the turn: entry
```

> For production-grade TURN auth, prefer coturn's time-limited credentials
> (`use-auth-secret` + a shared secret) over a static user/pass.

---

## 11. Post-deploy smoke test

```bash
BASE=https://api.couplesync.example

# REST: register + login
curl -s -X POST $BASE/api/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"s3cretpass!23","display_name":"Alice"}'
ATOK=$(curl -s -X POST $BASE/api/auth/login/ -H 'Content-Type: application/json' \
  -d '{"username":"alice","password":"s3cretpass!23"}' | python3 -c "import sys,json;print(json.load(sys.stdin)['access'])")
curl -s $BASE/api/me/ -H "Authorization: Bearer $ATOK"
ROOM=$(curl -s -X POST $BASE/api/rooms/ -H "Authorization: Bearer $ATOK")
echo "$ROOM"          # note the invite_code + room id

# WebSocket (needs: npm i -g wscat). Use the room id + token:
ROOM_ID=<uuid-from-above>
wscat -c "wss://api.couplesync.example/ws/room/$ROOM_ID/?token=$ATOK"
# → on connect you receive presence.join then playback.state
```

A bad/missing token closes the socket with code **4401**; a valid token for a
non-member closes with **4403**.

---

## 12. Operations

```bash
# Logs
journalctl -u couplesync -f
sudo tail -f /var/log/nginx/error.log

# Restart after a code change
cd /opt/couplesync/backend && git pull
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
sudo systemctl restart couplesync

# Health checks
redis-cli ping                 # PONG
systemctl is-active couplesync nginx redis-server
```

**Checklist before going live**
- [ ] `DEBUG=False` and a freshly generated `SECRET_KEY` in `.env` (chmod 600).
- [ ] `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS` set to your domain.
- [ ] Redis running and reachable (`REDIS_URL`).
- [ ] TLS valid; app built with `https://` + `wss://` dart-defines.
- [ ] `collectstatic` run; `/static/` served by Nginx.
- [ ] Single Daphne process (SQLite) **or** Postgres if you scale out.
- [ ] db.sqlite3 backups scheduled.
- [ ] (Optional) coturn up and TURN vars set for cross-NAT voice.
```

---

## 13. Live deployment (gf.codeaj.com) & CI/CD

| Item | Value |
|------|-------|
| Code | `/var/www/CoupleSync` (secrets in `.env`, chmod 600, not in git) |
| App service | `couplesync.service` → Daphne on `127.0.0.1:8010` (`deploy/couplesync.service`) |
| Nginx | `/etc/nginx/sites-available/gf.codeaj.com` (`deploy/nginx-gf.codeaj.com.conf`) |
| TLS | Let's Encrypt via certbot, auto-renewed by `certbot.timer` |
| Redis | `redis://127.0.0.1:6379/5` (own DB index) |
| Deploy hook | `couplesync-webhook.service` on `127.0.0.1:9002`, exposed as `POST https://gf.codeaj.com/__deploy` (HMAC-signed) |

**Pipeline** (`.github/workflows/deploy.yml`): every push/PR to `main` runs
`check`, a migrations check, `migrate` and `test`. When a push to `main` passes,
the workflow calls the signed webhook. The server then runs `deploy/deploy.sh`:
it pulls `main`, runs pip install, migrate and collectstatic, restarts Daphne
and runs a health check. If the health check fails, the workflow job fails.

GitHub secret required: `DEPLOY_WEBHOOK_SECRET` (must match the secret in
`/etc/webhook/couplesync-hooks.json`).

Manual deploy on the server: `sudo /var/www/CoupleSync/deploy/deploy.sh`
