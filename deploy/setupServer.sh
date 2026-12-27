#!/usr/bin/env bash
# Sets up a Linux server (Ubuntu 22.04/24.04, Debian 12) as CMPL server: CMPL with HiGHS and SCIP and the REST server
# (one uvicorn worker, systemd) behind nginx.
#
#   cmpl -url, pyCmpl, Cmpl Studio --https--> nginx --- /v1/ --> uvicorn 127.0.0.1:8008
#
# Usage (as root, from a checkout of this repository; for an update: git pull and the same command again - the
# configuration and the API keys are kept):
#
#   sudo deploy/setupServer.sh --domain cmpl.example.org --email admin@example.org
#
#   --domain NAME      name of the server (DNS), also for the certificate; several times for several names - the first
#                      is the main name. Without it: only http, reached by the IP address
#   --email ADDRESS    for Let's Encrypt (certbot); without it only http
#   --no-tls           no certificate (e.g. behind another proxy, or for a test in the local network)
#   --cmpl DIR         a CMPL distribution for this system (bin/, Thirdparty/) - without it CMPL is built here
#   --cmpl-branch B    branch or tag of Cmpl2 for this build (default DevCmpl3)
#   --max-problems N   problems solved at the same time (default: cores / solverThreads)
#
# Everybody needs an API key. A first one (admin) is created and shown at the end.
#
# Afterwards:
#   systemctl status cmplserver        journalctl -u cmplserver -f
#   /etc/cmplServer/                   configuration (cmplServer.yml) and API keys (apiKeys.yml)
#   /var/log/cmplServer/               logs
#   cmplserver-keys add NAME           further API keys (also list, disable, enable, remove)

set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE=/opt/cmplServer
CONF=/etc/cmplServer
LOGS=/var/log/cmplServer
USER_NAME=cmplserver
PORT=8008

DOMAINS=() EMAIL="" TLS=1 CMPL="" CMPL_BRANCH=DevCmpl3 MAX_PROBLEMS=""

log()  { printf '\n==> %s\n' "$*"; }
fail() { printf '\nFEHLER: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --domain|--email|--cmpl|--cmpl-branch|--max-problems) [ $# -gt 1 ] || fail "$1 braucht einen Wert" ;;
  esac
  case "$1" in
    --domain)       DOMAINS+=("$2"); shift 2 ;;
    --email)        EMAIL="$2"; shift 2 ;;
    --no-tls)       TLS=0; shift ;;
    --cmpl)         CMPL="$2"; shift 2 ;;
    --cmpl-branch)  CMPL_BRANCH="$2"; shift 2 ;;
    --max-problems) MAX_PROBLEMS="$2"; shift 2 ;;
    -h|--help)      sed -n '2,28p' "$0"; exit 0 ;;
    *)              fail "unbekannte Option $1 (--help)" ;;
  esac
done

[ "$(id -u)" = 0 ] || fail "bitte als root starten (sudo)"
command -v apt-get >/dev/null || fail "nur fuer Debian/Ubuntu (apt)"
[ -z "$CMPL" ] || [ -x "$CMPL/bin/cmpl" ] || fail "$CMPL/bin/cmpl fehlt"
[[ "$MAX_PROBLEMS" =~ ^[0-9]*$ ]] || fail "--max-problems braucht eine Zahl"
DOMAIN="${DOMAINS[0]:-}"
SERVER_NAME="${DOMAINS[*]:-_}"
[ -n "$DOMAIN" ] && [ -n "$EMAIL" ] || TLS=0

# ------------------------------------------------------------------ packages, user, directories
log "Pakete"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q nginx curl ca-certificates bubblewrap procps util-linux python3 python3-venv
[ -n "$CMPL" ] || apt-get install -y -q git make g++ cmake
[ "$TLS" = 0 ] || apt-get install -y -q certbot python3-certbot-nginx

log "Benutzer $USER_NAME und Verzeichnisse"
id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$BASE" --shell /usr/sbin/nologin "$USER_NAME"
mkdir -p "$BASE" "$CONF" "$LOGS"
chown "$USER_NAME:$USER_NAME" "$LOGS"; chmod 750 "$LOGS"
chown "root:$USER_NAME" "$CONF"; chmod 750 "$CONF"

# ------------------------------------------------------------------ sandbox
# Each problem runs in bubblewrap with a user namespace of its own. Ubuntu allows them since 23.10 only to programs
# with an AppArmor profile.
log "Sandbox (bubblewrap)"
sandboxWorks() {
  runuser -u "$USER_NAME" -- bwrap --unshare-all --unshare-user --die-with-parent --cap-drop ALL \
    --ro-bind / / --proc /proc --dev /dev true 2>/dev/null
}
if ! sandboxWorks && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ]; then
  if grep -qs '/usr/bin/bwrap' /etc/apparmor.d/* && [ ! -f /etc/apparmor.d/cmplserver-bwrap ]; then
    fail "in /etc/apparmor.d gibt es schon ein anderes Profil fuer /usr/bin/bwrap, das den Betrieb verhindert"
  fi
  cat > /etc/apparmor.d/cmplserver-bwrap <<'EOF'
# bubblewrap may create user namespaces - written by setupServer.sh of the CMPL server
abi <abi/4.0>,
include <tunables/global>

profile cmplserver-bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
}
EOF
  apparmor_parser -r /etc/apparmor.d/cmplserver-bwrap
fi
sandboxWorks || fail "bubblewrap laeuft nicht fuer den Benutzer $USER_NAME:
$(runuser -u "$USER_NAME" -- bwrap --unshare-all --unshare-user --ro-bind / / --proc /proc true 2>&1)"
echo "    ok"

# ------------------------------------------------------------------ CMPL with HiGHS and SCIP
if [ -n "$CMPL" ]; then
  log "CMPL aus $CMPL"
  rm -rf "$BASE/cmpl.new"
  cp -a "$CMPL" "$BASE/cmpl.new"
else
  log "CMPL ($CMPL_BRANCH) mit HiGHS und SCIP bauen"
  if [ ! -d "$BASE/src/Cmpl2/.git" ]; then
    mkdir -p "$BASE/src"
    git clone -q https://github.com/MikeSteglich/Cmpl2.git "$BASE/src/Cmpl2"
  fi
  git -C "$BASE/src/Cmpl2" fetch -q origin "$CMPL_BRANCH"
  git -C "$BASE/src/Cmpl2" checkout -q --detach FETCH_HEAD
  python3 "$BASE/src/Cmpl2/dist/buildDist.py" --no-ide --no-archive --stage "$BASE/cmpl.new"
fi
rm -rf "$BASE/cmpl.old"
[ ! -d "$BASE/cmpl" ] || mv "$BASE/cmpl" "$BASE/cmpl.old"
mv "$BASE/cmpl.new" "$BASE/cmpl"
rm -rf "$BASE/cmpl.old"

# ------------------------------------------------------------------ Python environment
log "Python-Umgebung $BASE/venv"
[ -x "$BASE/venv/bin/python" ] || python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -q --upgrade pip
# from a copy: pip leaves its build files in the sources, they would get into the next installation
SRC_COPY=$(mktemp -d)
cp -r "$REPO/pyproject.toml" "$REPO/README.md" "$REPO/cmplServer" "$SRC_COPY/"
"$BASE/venv/bin/pip" install -q --upgrade --force-reinstall --no-deps "$SRC_COPY"
"$BASE/venv/bin/pip" install -q "$SRC_COPY"
rm -rf "$SRC_COPY"
chown -R root:root "$BASE"; chmod -R a+rX,go-w "$BASE"

# ------------------------------------------------------------------ configuration and API keys
log "Konfiguration in $CONF"
[ -f "$CONF/cmplServer.yml" ] || cp "$REPO/confs/cmplServer.yml" "$CONF/cmplServer.yml"
[ -z "$MAX_PROBLEMS" ] || sed -i -E "s|^#?maxProblems:.*|maxProblems: $MAX_PROBLEMS|" "$CONF/cmplServer.yml"

cat > /usr/local/sbin/cmplserver-keys <<EOF
#!/bin/sh
# API keys of the CMPL server - written by setupServer.sh
export CMPLSERVER_CONF_DIR=$CONF
cd / && exec $BASE/venv/bin/python -m cmplServer.manageKeys "\$@"
EOF
chmod 755 /usr/local/sbin/cmplserver-keys

ADMINKEY="$CONF/admin.key"
if [ ! -s "$CONF/apiKeys.yml" ]; then
  log "erster API-Key (admin)"
  key=$(cmplserver-keys add admin | tail -n 1)
  [ -n "$key" ] || fail "kein API-Key erzeugt"
  (umask 077; printf '%s\n' "$key" > "$ADMINKEY")
fi
chown "root:$USER_NAME" "$CONF"/*; chmod 640 "$CONF"/*
[ ! -f "$ADMINKEY" ] || { chown root:root "$ADMINKEY"; chmod 600 "$ADMINKEY"; }

# ------------------------------------------------------------------ systemd
log "Dienst cmplserver"
cat > /etc/systemd/system/cmplserver.service <<EOF
[Unit]
Description=CMPL server
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
Group=$USER_NAME
WorkingDirectory=/
Environment=CMPLHOME=$BASE/cmpl
Environment=CMPLSERVER_CONF_DIR=$CONF
Environment=CMPLSERVER_LOG_DIR=$LOGS
# exactly one worker: the queue and the results are kept in its memory
ExecStart=$BASE/venv/bin/uvicorn cmplServer.main:app --host 127.0.0.1 --port $PORT --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=on-failure
RestartSec=5
# a solver that needs too much memory must not end the server
OOMPolicy=continue
# bubblewrap protects the system from the models. NoNewPrivileges would prevent its AppArmor profile, ProtectKernel*,
# ProtectProc and ProcSubset its own /proc
ProtectSystem=full
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable cmplserver >/dev/null
systemctl restart cmplserver

# ------------------------------------------------------------------ nginx
log "nginx"
# the largest request the server accepts and a bit more, so that its own message arrives
SIZE=$(sed -nE 's/^maxRequestSize:[[:space:]]*([0-9]+).*/\1/p' "$CONF/cmplServer.yml"); SIZE=${SIZE:-20}
SITE=/etc/nginx/sites-available/cmplserver
# IPv6 only if the system has it - nginx would not start
LISTEN6=""; [ ! -s /proc/net/if_inet6 ] || LISTEN6="listen [::]:80;"
# without TLS the site on port 80 - certbot adds 443 and the redirect afterwards
cat > "$SITE" <<EOF
# CMPL server - written by setupServer.sh (certbot adds the certificate)
limit_req_zone \$binary_remote_addr zone=cmplserver:10m rate=10r/s;

server {
    listen 80;
    $LISTEN6
    server_name $SERVER_NAME;

    client_max_body_size $((SIZE + 5))m;
    gzip on;
    gzip_types application/json;
    gzip_proxied any;

    location /v1/ {
        limit_req zone=cmplserver burst=40 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
    }
    location / {
        return 404;
    }
}
EOF
ln -sf "$SITE" /etc/nginx/sites-enabled/cmplserver
# without a name the site answers for every address, like the default site of nginx
[ -n "$DOMAIN" ] || rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload-or-restart nginx

if [ "$TLS" = 1 ]; then
  log "Zertifikat (Let's Encrypt) fuer ${DOMAINS[*]}"
  certargs=(); for d in "${DOMAINS[@]}"; do certargs+=(-d "$d"); done
  certbot --nginx --cert-name "$DOMAIN" "${certargs[@]}" -m "$EMAIL" --agree-tos --non-interactive --redirect \
          --keep-until-expiring --expand
fi

# ------------------------------------------------------------------ test
log "Test: Server ueber nginx"
scheme=http; [ "$TLS" = 0 ] || scheme=https
host="${DOMAIN:-127.0.0.1}"
resolve=(); [ -z "$DOMAIN" ] || resolve=(--resolve "$DOMAIN:443:127.0.0.1" --resolve "$DOMAIN:80:127.0.0.1")
for i in $(seq 20); do
  # without a key: the server refuses the request itself
  answer=$(curl -s --noproxy '*' "${resolve[@]}" "$scheme://$host/v1/info" || true)
  case "$answer" in *'API key is missing'*) echo "    ok"; break ;; esac
  [ "$i" -lt 20 ] || fail "unerwartete Antwort: $answer - journalctl -u cmplserver -n 50"
  sleep 1
done

url="$scheme://${DOMAIN:-$(hostname -I | awk '{print $1}')}"
if [ -s "$ADMINKEY" ]; then
  log "API-Key admin (auch in $ADMINKEY, nur fuer root lesbar)"
  echo "    $(cat "$ADMINKEY")"
fi
log "Fertig: $url"
echo "    auf dem eigenen Rechner: cmpl -url $url -save-key, dann cmpl <modell>.cmpl -url $url"
[ "$TLS" = 1 ] || echo "    ohne Zertifikat gehen Modelle und API-Keys unverschluesselt durchs Netz"
