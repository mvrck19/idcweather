#!/bin/bash
# Sets up or updates the weather API and the static sites on the Lightsail server (the one that also
# runs the jobs board). deploy.ps1 uploads the bundle and runs:  sudo bash setup.sh
#
#   api/            the API's code       -> /opt/weather/releases/<time>/, with its own Python venv;
#                                           /opt/weather/current points to the live one, which
#                                           weather-api.service runs on 127.0.0.1:8090
#   sites/<name>/   each static site     -> /srv/sites/<name>
#   sites.caddy     their Caddy config   -> /etc/caddy/sites/panoulis.caddy
#
# The jobs board's own config stays in /etc/caddy/Caddyfile, which its jobs-login rewrites whole.
# So Caddy is started from /etc/caddy/main.caddy instead, which imports that file and these sites.
# The previous API release and site versions are kept; a failed health check puts the API's back.
set -euo pipefail
cd "$(dirname "$0")"
export DEBIAN_FRONTEND=noninteractive
apt-get() { command apt-get -o DPkg::Lock::Timeout=300 "$@"; }  # unattended-upgrades may hold the lock

PORT=8090
CADDY=$(command -v caddy)

# Moves $1.new into place as $1, keeping the current one as $1.old
swap() {
  rm -rf "$1.old"
  if [ -e "$1" ]; then mv "$1" "$1.old"; fi
  mv "$1.new" "$1"
}

echo "== the weather API"
if ! dpkg -s python3-venv >/dev/null 2>&1; then
  apt-get update
  apt-get install -y python3-venv
fi
id weather >/dev/null 2>&1 || useradd --system --home-dir /opt/weather --create-home --shell "$(command -v nologin)" weather
if ss -ltnp "sport = :$PORT" | grep -q LISTEN && ! ss -ltnp "sport = :$PORT" | grep -q uvicorn; then
  echo "port $PORT is taken by something else" >&2
  exit 1
fi

# A venv can't be moved once made, so each release is built where it will run
release=/opt/weather/releases/$(date +%Y%m%d-%H%M%S)
mkdir -p "$release"
cp -r api "$release/app"
python3 -m venv "$release/venv"
"$release/venv/bin/pip" install --quiet --no-cache-dir --disable-pip-version-check "$release/app[api]"
chown -R weather:weather /opt/weather

cat > /etc/systemd/system/weather-api.service <<EOF
[Unit]
Description=weather model accuracy API
After=network-online.target
Wants=network-online.target

[Service]
User=weather
WorkingDirectory=/opt/weather/current/app
# No access log: it would keep each visitor's IP address with the coordinates they looked up
ExecStart=/opt/weather/current/venv/bin/uvicorn weather_api:app --host 127.0.0.1 --port $PORT --no-access-log
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=on-failure
RestartSec=5
# No swap on this server: if memory runs out, the kernel stops this before the jobs board
OOMScoreAdjust=500
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable weather-api >/dev/null 2>&1

previous=$(readlink -f /opt/weather/current 2>/dev/null || true)
point() { ln -sfn "$1" /opt/weather/current.new && mv -T /opt/weather/current.new /opt/weather/current; }
point "$release"
systemctl restart weather-api
up=0
for _ in $(seq 1 20); do
  if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/openapi.json"; then up=1; break; fi
  sleep 1
done
if [ "$up" != 1 ]; then
  echo "the new API didn't start; putting the previous one back" >&2
  journalctl -u weather-api -n 30 --no-pager >&2 || true
  if [ -n "$previous" ] && [ -d "$previous" ]; then point "$previous"; systemctl restart weather-api || true
  else systemctl stop weather-api || true; fi
  rm -rf "$release"
  exit 1
fi
# Keep the live release and the one before it
ls -1dt /opt/weather/releases/* | tail -n +3 | xargs -r rm -rf
echo "API up on 127.0.0.1:$PORT ($(basename "$release"))"

echo "== the static sites"
install -d -m 755 /srv/sites
for site in sites/*/; do
  name=$(basename "$site")
  rm -rf "/srv/sites/$name.new"
  cp -r "$site" "/srv/sites/$name.new"
  chmod -R a+rX "/srv/sites/$name.new"
  swap "/srv/sites/$name"
  echo "/srv/sites/$name"
done

echo "== DDCBright's latest release"
# The DDCBright page shows the latest release's version and download links. This server fetches them
# from GitHub, so visitors' browsers never contact GitHub; Caddy serves the copy as
# bright.panoulis.dev/release.json. It lives outside /srv/sites, which each deploy replaces.
install -d -m 755 /var/lib/bright-release
cat > /etc/systemd/system/bright-release.service <<'EOF'
[Unit]
Description=Fetch DDCBright's latest release details from GitHub for bright.panoulis.dev
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/curl -fsS --max-time 30 -o /var/lib/bright-release/release.json.new https://api.github.com/repos/mvrck19/ddcbright/releases/latest
ExecStart=/bin/mv /var/lib/bright-release/release.json.new /var/lib/bright-release/release.json
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/bright-release
ProtectHome=true
PrivateTmp=true
EOF
cat > /etc/systemd/system/bright-release.timer <<'EOF'
[Unit]
Description=Fetch DDCBright's latest release details every hour

[Timer]
# GitHub answers 60 requests an hour per address without a login; this uses one of them
OnCalendar=hourly
Persistent=true

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now bright-release.timer >/dev/null 2>&1
# Fetched now too, so a new release shows straight after a deploy; the page works without it
systemctl start bright-release.service || echo "couldn't fetch DDCBright's release from GitHub; the timer tries again" >&2

echo "== Caddy"
install -d -m 755 /etc/caddy/sites
if [ -e /etc/caddy/sites/panoulis.caddy ]; then cp /etc/caddy/sites/panoulis.caddy /etc/caddy/sites/panoulis.caddy.old; fi
install -o root -g caddy -m 640 sites.caddy /etc/caddy/sites/panoulis.caddy
cat > /etc/caddy/main.caddy.new <<'EOF'
# Caddy's entry point (see /etc/systemd/system/caddy.service.d/sites.conf):
# the jobs board's file, which jobs-login rewrites whole, and the other sites.
{
	# No record of visits: no site has an access log, and this drops Caddy's line for a failed
	# request, which would hold the visitor's IP address and the address they asked for
	log default {
		exclude http.log.error
	}
}
import /etc/caddy/Caddyfile
import /etc/caddy/sites/*.caddy
EOF
if ! "$CADDY" validate --config /etc/caddy/main.caddy.new --adapter caddyfile >/dev/null 2>&1; then
  "$CADDY" validate --config /etc/caddy/main.caddy.new --adapter caddyfile || true
  echo "Caddy refused the new configuration; nothing changed for Caddy" >&2
  rm -f /etc/caddy/main.caddy.new
  if [ -e /etc/caddy/sites/panoulis.caddy.old ]; then mv /etc/caddy/sites/panoulis.caddy.old /etc/caddy/sites/panoulis.caddy
  else rm -f /etc/caddy/sites/panoulis.caddy; fi
  exit 1
fi
install -o root -g caddy -m 640 /etc/caddy/main.caddy.new /etc/caddy/main.caddy
rm -f /etc/caddy/main.caddy.new /etc/caddy/sites/panoulis.caddy.old

# Caddy only assumes its own config format for files named Caddyfile, so main.caddy needs --adapter
dropin=/etc/systemd/system/caddy.service.d/sites.conf
want="[Service]
ExecStart=
ExecStart=$CADDY run --environ --config /etc/caddy/main.caddy --adapter caddyfile
ExecReload=
ExecReload=$CADDY reload --config /etc/caddy/main.caddy --adapter caddyfile --force"
if [ "$(cat "$dropin" 2>/dev/null)" != "$want" ]; then
  install -d -m 755 "$(dirname "$dropin")"
  printf '%s\n' "$want" > "$dropin"
  systemctl daemon-reload
  # A new start command needs a restart. If Caddy won't start this way, go back to the jobs board's
  # own Caddyfile at once, so it isn't left offline.
  if ! systemctl restart caddy; then
    echo "Caddy didn't start with main.caddy; going back to /etc/caddy/Caddyfile" >&2
    rm -f "$dropin"
    systemctl daemon-reload
    systemctl restart caddy || true
    exit 1
  fi
else
  systemctl reload caddy
fi
sleep 2
systemctl is-active caddy
echo "== done"
