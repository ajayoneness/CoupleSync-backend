#!/usr/bin/env bash
# CoupleSync deploy: pull latest main, install deps, migrate, restart Daphne.
set -euo pipefail
APP_DIR=/var/www/CoupleSync
cd "$APP_DIR"
export HOME=/root
git() { command git -c safe.directory="$APP_DIR" "$@"; }

echo "==> [$(date -u +%FT%TZ)] Deploy start"
git fetch --quiet origin main
git reset --hard origin/main

.venv/bin/pip install --quiet -r requirements.txt
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput --verbosity 0
.venv/bin/python manage.py check --deploy --fail-level ERROR

chown -R www-data:www-data "$APP_DIR"
systemctl restart couplesync

# Health check
for i in $(seq 1 15); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -H 'Host: gf.codeaj.com' -H 'X-Forwarded-Proto: https' http://127.0.0.1:8010/api/me/ || true)
  if [[ "$code" == "401" || "$code" == "200" ]]; then
    echo "==> Healthy (HTTP $code) at $(git rev-parse --short HEAD)"; exit 0
  fi
  sleep 1
done
echo "!! Health check failed (last HTTP $code)"; journalctl -u couplesync -n 30 --no-pager; exit 1
