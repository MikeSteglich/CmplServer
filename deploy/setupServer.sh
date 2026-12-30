#!/usr/bin/env bash
# Sets up a Linux server (Ubuntu 22.04/24.04, Debian 12) for CMPL: the web version of Cmpl Studio and the CMPL server
# (REST, one uvicorn worker, CMPL with HiGHS and SCIP) - both behind nginx.
#
#   browser                   --https--> nginx --+-- /      the web app (static files of flutter build web)
#   cmpl, pyCmpl, Cmpl Studio --https-->         +-- /v1/   proxy to uvicorn 127.0.0.1:8008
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
#   --web DIR          a web app built elsewhere (flutter build web) - without it the web app is built here, with
#                      Flutter in /opt/cmplServer/flutter
#   --web-branch B     branch or tag of CmplIde for this build (default main)
#   --flutter-version V  the Flutter of this build (default as in the workflow of CmplIde)
#   --no-web           only the REST server, without the web app
#   --max-problems N   problems solved at the same time (default: cores / solverThreads)
#   --max-memory M     memory of the CMPL server with all solvers, e.g. 12G or 60% (default: 75% of the memory)
#   --max-tasks N      processes and threads of the CMPL server with all solvers (default: 200 + 100 per problem that can
#                      be solved at the same time)
#   --port N           local port of the REST server behind nginx (default 8008, later the one of the last setup)
#   --site-domain NAME also a website with a name of its own in its own nginx site with its
#                      own certificate; several times for several names - the others redirect to the first. Without it
#                      no website, one set up earlier stays as it is
#   --site DIR         the files of the website (static, with index.html) - without it the directory website/ of CmplIde
#   --take-name        use the name although another site of nginx answers for all names (see below)
#   --check            only check whether the setup is possible, without changing anything
#
# Other programs on the same server: before the first change the script checks ports, names, directories and
# certificates and stops if something belongs to another program. Sites, certificates and settings of others are never
# changed, and installed packages are not updated.
#
# Everybody needs an API key. A first one (admin) is created and shown at the end.
#
# Afterwards:
#   systemctl status cmplserver        journalctl -u cmplserver -f
#   /etc/cmplServer/                   configuration (cmplServer.yml) and API keys (apiKeys.yml)
#   /etc/cmplServer/legal/             legal notice and privacy policy of the web version (see deploy/README.md)
#   /etc/cmplServer/legal/site/        the same for the website
#   /var/log/cmplServer/               logs
#   cmplserver-keys add NAME           further API keys (also list, disable, enable, remove)

set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BASE=/opt/cmplServer
CONF=/etc/cmplServer
LOGS=/var/log/cmplServer
USER_NAME=cmplserver
PORT=""
SERVICE=/etc/systemd/system/cmplserver.service
MARKER=$BASE/.setupServer            # these directories belong to this script
WWW=/var/www/cmplserver
SITE_WWW=/var/www/cmplserver_site
FLUTTER_DIR=$BASE/flutter            # not shared with other programs, e.g. LogisticsLab on the same server

DOMAINS=() EMAIL="" TLS=1 CMPL="" CMPL_BRANCH=DevCmpl3 MAX_PROBLEMS="" MAX_MEMORY="" MAX_TASKS=""
USE_WEB=1 WEB="" WEB_BRANCH=main FLUTTER_VERSION=""
CHECK=0 TAKE_NAME=0
SITE_DOMAINS=() SITE_DIR=""

log()  { printf '\n==> %s\n' "$*"; }
fail() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --domain|--email|--cmpl|--cmpl-branch|--web|--web-branch|--flutter-version|--max-problems|--max-memory|--max-tasks|--port|--site|--site-domain) [ $# -gt 1 ] || fail "$1 needs a value" ;;
  esac
  case "$1" in
    --domain)       DOMAINS+=("$2"); shift 2 ;;
    --email)        EMAIL="$2"; shift 2 ;;
    --no-tls)       TLS=0; shift ;;
    --cmpl)         CMPL="$2"; shift 2 ;;
    --cmpl-branch)  CMPL_BRANCH="$2"; shift 2 ;;
    --web)          WEB="$2"; shift 2 ;;
    --web-branch)   WEB_BRANCH="$2"; shift 2 ;;
    --flutter-version) FLUTTER_VERSION="$2"; shift 2 ;;
    --no-web)       USE_WEB=0; shift ;;
    --max-problems) MAX_PROBLEMS="$2"; shift 2 ;;
    --max-memory)   MAX_MEMORY="$2"; shift 2 ;;
    --max-tasks)    MAX_TASKS="$2"; shift 2 ;;
    --port)         PORT="$2"; shift 2 ;;
    --site)         SITE_DIR="$2"; shift 2 ;;
    --site-domain)  SITE_DOMAINS+=("${2,,}"); shift 2 ;;
    --take-name)    TAKE_NAME=1; shift ;;
    --check)        CHECK=1; shift ;;
    -h|--help)      sed -n '2,48p' "$0"; exit 0 ;;
    *)              fail "unknown option $1 (--help)" ;;
  esac
done

[ "$(id -u)" = 0 ] || fail "please run as root (sudo)"
command -v apt-get >/dev/null || fail "only for Debian/Ubuntu (apt)"
[ -z "$CMPL" ] || [ -x "$CMPL/bin/cmpl" ] || fail "$CMPL/bin/cmpl not found"
[ -z "$WEB" ] || [ -f "$WEB/index.html" ] || fail "$WEB/index.html not found - give the directory of flutter build web"
[ -z "$WEB" ] || [ "$USE_WEB" = 1 ] || fail "--web and --no-web exclude each other"
[[ "$MAX_PROBLEMS" =~ ^[0-9]*$ ]] || fail "--max-problems needs a number"
isMemory() { [[ "$1" =~ ^[1-9][0-9]*[MG]$ || "$1" =~ ^[1-9][0-9]?%$ ]]; }
[ -z "$MAX_MEMORY" ] || isMemory "$MAX_MEMORY" || fail "--max-memory needs a size like 12G or 6000M or a part like 60%"
[[ "$MAX_TASKS" =~ ^([1-9][0-9]*)?$ ]] || fail "--max-tasks needs a number"
[[ "$PORT" =~ ^[0-9]*$ ]] || fail "--port needs a number"
DOMAIN="${DOMAINS[0]:-}"
SERVER_NAME="${DOMAINS[*]:-_}"
[ -n "$DOMAIN" ] && [ -n "$EMAIL" ] || TLS=0
SITE_DOMAIN="${SITE_DOMAINS[0]:-}"
if [ -n "$SITE_DOMAIN" ]; then
  [ -n "$DOMAIN" ] || fail "--site-domain needs --domain, because the website and the CMPL server are told apart by their names"
  for d in "${SITE_DOMAINS[@]}"; do
    [[ "$d" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || fail "--site-domain needs a name like www.example.org, not $d"
    for n in "${DOMAINS[@]}"; do
      [ "$d" != "${n,,}" ] || fail "$d is given with --domain and --site-domain - the website needs a name of its own"
    done
  done
fi
if [ -n "$SITE_DIR" ]; then
  [ -n "$SITE_DOMAIN" ] || fail "--site needs --site-domain"
  [ -f "$SITE_DIR/index.html" ] || fail "$SITE_DIR/index.html not found - give the directory of the website"
  SITE_DIR="$(cd "$SITE_DIR" && pwd)"
fi

# tar as root takes the owners of the archive - in a container they may not exist and tar fails (Flutter)
export TAR_OPTIONS=--no-same-owner
# git never asks for a user and a password
export GIT_TERMINAL_PROMPT=0

# clones or updates a repository: name branch
updateSource() {
  if [ ! -d "$BASE/src/$1/.git" ]; then
    mkdir -p "$BASE/src"
    git clone -q "https://github.com/MikeSteglich/$1.git" "$BASE/src/$1"
  fi
  git -C "$BASE/src/$1" fetch -q origin "$2"
  git -C "$BASE/src/$1" checkout -q --detach FETCH_HEAD
}

# ------------------------------------------------------------------ checks without any change
log "Checks"
[ -n "$PORT" ] || PORT=$(sed -nE 's/^ExecStart=.* --port ([0-9]+) .*/\1/p' "$SERVICE" 2>/dev/null || true)
PORT=${PORT:-8008}

# Requests whose name no site has go to the first site that nginx reads, in the order of the file names, unless a site
# has default_server. The sites of other programs keep them, therefore zz-. A site of an earlier version of this script
# keeps its file name, so that an update changes nothing for the others: siteFile directory name
siteFile() { if [ -e "$1/$2" ]; then echo "$1/$2"; else echo "$1/zz-$2"; fi; }
# the site in sites-available as in Debian and Ubuntu, else (nginx of nginx.org) in conf.d
if [ ! -d /etc/nginx ] || grep -qs 'sites-enabled' /etc/nginx/nginx.conf; then
  SITE=/etc/nginx/sites-available/cmplserver; SITE_LINK=$(siteFile /etc/nginx/sites-enabled cmplserver)
  WEBSITE=/etc/nginx/sites-available/cmplserver_site; WEBSITE_LINK=$(siteFile /etc/nginx/sites-enabled cmplserver_site)
else
  SITE=$(siteFile /etc/nginx/conf.d cmplserver.conf); SITE_LINK=""
  WEBSITE=$(siteFile /etc/nginx/conf.d cmplserver_site.conf); WEBSITE_LINK=""
fi

# directories and files of the same name that this script has not created
if [ ! -f "$MARKER" ]; then
  for f in "$BASE" "$CONF" "$WWW" "$SERVICE" "$SITE" "$SITE_LINK" /usr/local/sbin/cmplserver-keys; do
    [ -z "$f" ] || [ ! -e "$f" ] || fail "$f exists already, but not from this script"
  done
fi

if [ -n "$SITE_DOMAIN" ] && [ -f "$WEBSITE" ] && ! grep -q 'written by setupServer.sh' "$WEBSITE"; then
  fail "$WEBSITE exists already, but not from this script"
fi

# programs that listen on a TCP port, e.g. nginx - without duplicates
listeners() {
  ss -Hltnp "sport = :$1" | sed -E 's/.*users:\(\("([^"]+)".*/\1/; t; s/.*/unknown/' | sort -u | tr '\n' ' '
}
command -v ss >/dev/null || fail "ss is missing (apt-get install iproute2)"
for p in 80 443; do
  used=$(listeners "$p")
  [ -z "${used//nginx /}" ] || fail "port $p is used by: $used- only nginx can share it with other sites"
done
used=$(listeners "$PORT")
if [ -n "$used" ] && ! { [ -f "$MARKER" ] && systemctl is-active -q cmplserver && grep -qs -- "--port $PORT " "$SERVICE"; }; then
  fail "port $PORT is used by: $used- choose another one with --port"
fi

# names of the other sites of nginx: "file name" for each name, "file *" for a site that answers for all names
otherSites() {
  # the website of an earlier run is another site, if this run does not write it: its names stay taken
  local own3="" own4=""
  [ -z "$SITE_DOMAIN" ] || { own3=$WEBSITE; own4=${WEBSITE_LINK:-$WEBSITE}; }
  nginx -T 2>/dev/null | awk -v own1="$SITE" -v own2="${SITE_LINK:-$SITE}" -v own3="$own3" -v own4="$own4" -v skip="$1" '
    /^# configuration file / { file = $4; sub(/:$/, "", file); inName = 0; next }
    file == own1 || file == own2 || file == own3 || file == own4 || file == skip { next }
    { sub(/#.*/, ""); gsub(/;/, " ; "); gsub(/[{}]/, " & ") }
    { for (i = 1; i <= NF; i++) {
        if (inName) {
          if ($i == ";") inName = 0
          else { n = tolower($i); gsub(/"/, "", n); print file, (n == "_" || n == "" ? "*" : n) }
        }
        else if ($i == "server_name") inName = 1
        else if ($i ~ /^default(_server)?$/ && $0 ~ /(^|[ \t])listen[ \t]/) print file, "*"
      } }' | sort -u
}
if command -v nginx >/dev/null; then
  nginx -t 2>/dev/null || fail "the present configuration of nginx has errors - see nginx -t"
  # the default site of the package may be there, it only shows the welcome page of nginx
  DEFAULT_SITE=/etc/nginx/sites-enabled/default PRISTINE=""
  sum=$(dpkg-query -W -f='${Conffiles}\n' nginx-common 2>/dev/null | awk '$1 == "/etc/nginx/sites-available/default" { print $2 }')
  if [ -e "$DEFAULT_SITE" ] && [ -n "$sum" ] && [ "$(md5sum < "$DEFAULT_SITE" | cut -d' ' -f1)" = "$sum" ]; then
    PRISTINE=$DEFAULT_SITE
  fi
  others=$(otherSites "$PRISTINE")
  if [ -n "$others" ]; then
    echo "    other sites of nginx, they stay unchanged (* = all names):"
    printf '%s\n' "$others" | sed 's/^/      /'
    [ -n "$DOMAIN" ] || fail "there are other sites, therefore --domain is necessary"
  fi
  for d in "${DOMAINS[@]}" "${SITE_DOMAINS[@]}"; do
    used=$(printf '%s\n' "$others" | awk -v d="${d,,}" '$2 == d { print $1 }')
    [ -z "$used" ] || fail "$d belongs to another site: $used - remove the name there first or choose another name"
  done
  # names of sites that this run creates
  newNames=()
  [ -f "$SITE" ] || newNames+=("${DOMAINS[@]}")
  [ -f "$WEBSITE" ] || newNames+=("${SITE_DOMAINS[@]}")
  if [ "$TAKE_NAME" = 0 ] && [ ${#newNames[@]} -gt 0 ]; then
    used=$(printf '%s\n' "$others" | while read -r f n; do
      for d in "${newNames[@]}"; do
        case "$n" in
          "*")        echo "$f" ;;
          "~"*)       echo "$f" ;;
          "*."*|.*)   [[ ".${d,,}" != *"${n#\*}" ]] || echo "$f" ;;
        esac
      done
    done | sort -u | tr '\n' ' ')
    [ -z "$used" ] || fail "at present ${newNames[*]} may be answered by another site: $used
If the CMPL server may have the name: --take-name. The other site then no longer answers for it."
  fi
fi

if [ "$TLS" = 1 ]; then
  for d in "${DOMAINS[@]}" "${SITE_DOMAINS[@]}"; do
    getent ahosts "$d" >/dev/null || fail "the name $d is not known (DNS) - necessary for the certificate"
  done
  # an installed certbot (e.g. by snap) is used as it is
  if command -v certbot >/dev/null && ! grep -q '^\* nginx' <<< "$(certbot plugins 2>/dev/null)"; then
    fail "the installed certbot has no plugin for nginx"
  fi
fi

if [ ! -f "$MARKER" ]; then
  free=$(df -Pm /opt | awk 'NR == 2 { print $4 }')
  [ "$free" -ge 6000 ] || fail "only $free MB free in /opt, 6000 MB are necessary"
fi
echo "    ok - port $PORT, nginx site $SITE"
[ -z "$SITE_DOMAIN" ] || echo "    website ${SITE_DOMAINS[*]}, nginx site $WEBSITE"
if [ "$CHECK" = 1 ]; then log "Nothing has been changed (--check)"; exit 0; fi

# ------------------------------------------------------------------ packages, user, directories
log "Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
PACKAGES=(curl ca-certificates rsync bubblewrap procps util-linux python3 python3-venv)
command -v nginx >/dev/null || PACKAGES+=(nginx)
[ -n "$CMPL" ] || PACKAGES+=(git make g++ cmake)
[ "$USE_WEB" = 0 ] || [ -n "$WEB" ] || PACKAGES+=(git unzip xz-utils)
[ -z "$SITE_DOMAIN" ] || [ -n "$SITE_DIR" ] || PACKAGES+=(git)
[ "$TLS" = 0 ] || command -v certbot >/dev/null || PACKAGES+=(certbot python3-certbot-nginx)
# installed packages stay as they are, and needrestart does not restart the services of others
NEEDRESTART_SUSPEND=1 apt-get install -y -q --no-upgrade "${PACKAGES[@]}"

log "User $USER_NAME and directories"
id "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$BASE" --shell /usr/sbin/nologin "$USER_NAME"
mkdir -p "$BASE" "$CONF" "$LOGS"
touch "$MARKER"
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
    fail "/etc/apparmor.d already contains another profile for /usr/bin/bwrap that prevents the sandbox"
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
sandboxWorks || fail "bubblewrap does not work for the user $USER_NAME:
$(runuser -u "$USER_NAME" -- bwrap --unshare-all --unshare-user --ro-bind / / --proc /proc true 2>&1)"
echo "    ok"

# ------------------------------------------------------------------ CMPL with HiGHS and SCIP
if [ -n "$CMPL" ]; then
  log "CMPL from $CMPL"
  rm -rf "$BASE/cmpl.new"
  cp -a "$CMPL" "$BASE/cmpl.new"
else
  log "Building CMPL ($CMPL_BRANCH) with HiGHS and SCIP"
  updateSource Cmpl2 "$CMPL_BRANCH"
  # pandoc for the manual, which the web app shows - from PyPI, because the one of the system is too old
  [ -x "$BASE/tools/bin/python" ] || python3 -m venv "$BASE/tools"
  "$BASE/tools/bin/pip" install -q --upgrade pypandoc_binary || echo "    no pandoc - the web app gets no manual"
  "$BASE/tools/bin/python" "$BASE/src/Cmpl2/dist/buildDist.py" --no-ide --no-archive --stage "$BASE/cmpl.new"
fi
rm -rf "$BASE/cmpl.old"
[ ! -d "$BASE/cmpl" ] || mv "$BASE/cmpl" "$BASE/cmpl.old"
mv "$BASE/cmpl.new" "$BASE/cmpl"
rm -rf "$BASE/cmpl.old"

# ------------------------------------------------------------------ Python environment
log "Python environment $BASE/venv"
[ -x "$BASE/venv/bin/python" ] || python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -q --upgrade pip
# from a copy: pip leaves its build files in the sources, they would get into the next installation
SRC_COPY=$(mktemp -d)
cp -R "$REPO/pyproject.toml" "$REPO/README.md" "$REPO/cmplServer" "$SRC_COPY/"
"$BASE/venv/bin/pip" install -q --upgrade --force-reinstall --no-deps "$SRC_COPY"
"$BASE/venv/bin/pip" install -q "$SRC_COPY"
rm -rf "$SRC_COPY"
chown -R root:root "$BASE"; chmod -R a+rX,go-w "$BASE"

# ------------------------------------------------------------------ configuration and API keys
log "Configuration in $CONF"
[ -f "$CONF/cmplServer.yml" ] || cp "$REPO/confs/cmplServer.yml" "$CONF/cmplServer.yml"
# setting value: replaces the line of the setting, also a commented one, or appends it
setting() {
  if grep -qE "^#?$1:" "$CONF/cmplServer.yml"; then
    sed -i -E "s|^#?$1:.*|$1: $2|" "$CONF/cmplServer.yml"
  else
    printf '%s: %s\n' "$1" "$2" >> "$CONF/cmplServer.yml"
  fi
}
# value of a setting, empty: not set
settingOf() { sed -nE "s/^$1:[[:space:]]*[\"']?([0-9]+[MG%]?).*/\1/p" "$CONF/cmplServer.yml" | tail -n 1; }
[ -z "$MAX_PROBLEMS" ] || setting maxProblems "$MAX_PROBLEMS"
[ -z "$MAX_MEMORY" ] || setting totalMemory "$MAX_MEMORY"
[ -z "$MAX_TASKS" ] || setting totalProcesses "$MAX_TASKS"

cat > /usr/local/sbin/cmplserver-keys <<EOF
#!/bin/sh
# API keys of the CMPL server - written by setupServer.sh
export CMPLSERVER_CONF_DIR=$CONF
cd / && exec $BASE/venv/bin/python -m cmplServer.manageKeys "\$@"
EOF
chmod 755 /usr/local/sbin/cmplserver-keys

ADMINKEY="$CONF/admin.key"
if [ ! -s "$CONF/apiKeys.yml" ]; then
  log "First API key (admin)"
  key=$(cmplserver-keys add admin | tail -n 1)
  [ -n "$key" ] || fail "no API key created"
  (umask 077; printf '%s\n' "$key" > "$ADMINKEY")
fi
chown "root:$USER_NAME" "$CONF"/*; chmod 640 "$CONF"/*
# legal notice and privacy policy of the operator: not part of the web app, copied into it below
LEGAL="$CONF/legal"
mkdir -p "$LEGAL/site"; chown -R root:root "$LEGAL"; chmod 755 "$LEGAL" "$LEGAL/site"
for f in {,site/}{impressum,impressum_en,datenschutz,datenschutz_en}; do
  if [ -f "$LEGAL/$f.html" ] && grep -qF '[[' "$LEGAL/$f.html"; then
    fail "$LEGAL/$f.html still contains placeholders in [[ ]]"
  fi
done
[ ! -f "$ADMINKEY" ] || { chown root:root "$ADMINKEY"; chmod 600 "$ADMINKEY"; }

# ------------------------------------------------------------------ web app
if [ "$USE_WEB" = 1 ] && [ -z "$WEB" ]; then
  log "Web app: Cmpl Studio ($WEB_BRANCH)"
  updateSource CmplIde "$WEB_BRANCH"
  IDE="$BASE/src/CmplIde"
  if [ -f "$IDE/web/index.html" ]; then
    if [ -z "$FLUTTER_VERSION" ]; then
      FLUTTER_VERSION=$(sed -nE 's/^ *flutter-version: *"?([0-9.]+)"?.*/\1/p' "$IDE/.github/workflows/desktop.yml" | head -n 1)
      [ -n "$FLUTTER_VERSION" ] || fail "no Flutter version found in CmplIde - give it with --flutter-version"
    fi
    # Flutter as a checkout of the release tag (also on arm64) - only the web part
    if [ "$(git -C "$FLUTTER_DIR" describe --tags --exact-match 2>/dev/null)" != "$FLUTTER_VERSION" ]; then
      log "Flutter $FLUTTER_VERSION in $FLUTTER_DIR"
      rm -rf "$FLUTTER_DIR"
      git clone -q --depth 1 --branch "$FLUTTER_VERSION" https://github.com/flutter/flutter.git "$FLUTTER_DIR"
    fi
    export PATH="$FLUTTER_DIR/bin:$PATH" FLUTTER_SUPPRESS_ANALYTICS=true CI=true   # CI: no question as root
    flutter config --no-analytics >/dev/null
    flutter precache --web
    log "Building the web app"
    rm -rf "$IDE/build/web"
    if [ -f "$IDE/tool/buildWeb.sh" ]; then
      (cd "$IDE" && bash tool/buildWeb.sh)
    else
      # --no-web-resources-cdn: CanvasKit from this server, not from www.gstatic.com (privacy)
      (cd "$IDE" && flutter clean && flutter pub get && flutter build web --release --no-web-resources-cdn)
    fi
    [ -f "$IDE/build/web/index.html" ] || fail "the build of the web app has no result in $IDE/build/web"
    WEB="$IDE/build/web"
  else
    echo "    CmplIde ($WEB_BRANCH) has no web version yet - only the REST server is set up"
  fi
fi
if [ -n "$WEB" ]; then
  log "Web app in $WWW"
  mkdir -p "$WWW"
  rsync -a --delete "$WEB/" "$WWW/"
  for f in impressum impressum_en datenschutz datenschutz_en; do
    [ ! -f "$LEGAL/$f.html" ] || cp "$LEGAL/$f.html" "$WWW/"
  done
  # manual of CMPL (HTML), the app shows a menu item if it is there
  if [ -f "$BASE/cmpl/doc/cmpl-manual.html" ]; then
    cp "$BASE/cmpl/doc/cmpl-manual.html" "$WWW/"
  else
    echo "    no cmpl-manual.html in the CMPL package - the web app shows no link to it"
  fi
  for f in impressum datenschutz; do
    [ -f "$WWW/$f.html" ] || echo "    no $f.html in $LEGAL - the web app shows no link to it (see deploy/README.md)"
  done
  chown -R root:root "$WWW"; chmod -R a+rX "$WWW"
fi

# ------------------------------------------------------------------ systemd
MAX_MEMORY=$(settingOf totalMemory); MAX_MEMORY=${MAX_MEMORY:-75%}
isMemory "$MAX_MEMORY" || fail "totalMemory in $CONF/cmplServer.yml needs a size like 12G or a part like 60%"
MAX_TASKS=$(settingOf totalProcesses)
if [ -z "$MAX_TASKS" ]; then
  # at most as many problems as cores, if nothing else is set
  n=$(settingOf maxProblems)
  MAX_TASKS=$((200 + 100 * ${n:-$(nproc)}))
fi
[[ "$MAX_TASKS" =~ ^[0-9]+$ ]] || fail "totalProcesses in $CONF/cmplServer.yml needs a number"
log "Service cmplserver (memory $MAX_MEMORY, $MAX_TASKS processes)"
cat > "$SERVICE" <<EOF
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
# no access log: nginx logs the requests and deletes its logs after some time, the journal would keep the IP addresses
# exactly one worker: the queue and the results are kept in its memory
ExecStart=$BASE/venv/bin/uvicorn cmplServer.main:app --host 127.0.0.1 --port $PORT --workers 1 --no-access-log --proxy-headers --forwarded-allow-ips 127.0.0.1
Restart=on-failure
RestartSec=5
# a solver that needs too much memory must not end the server
OOMPolicy=continue
# limits for the server with all solvers, so that other programs on this machine can go on working
MemoryMax=$MAX_MEMORY
MemorySwapMax=0
TasksMax=$MAX_TASKS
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
# IPv6 only if the system has it - nginx would not start
LISTEN6=""; [ ! -s /proc/net/if_inet6 ] || LISTEN6="listen [::]:80;"
if [ -n "$WEB" ]; then
  # a new version at once: the browser asks every time (ETag, 304 if unchanged), because the files of the app keep
  # their names. Older versions of nginx do not know the types of .wasm and .mjs
  WEB_LOCATIONS=$(cat <<'EOF'
    location ~* \.(html|js|json|css)$ {
        add_header Cache-Control "no-cache";
        try_files $uri =404;
    }
    location ~* \.wasm$ {
        default_type application/wasm;
        add_header Cache-Control "no-cache";
        try_files $uri =404;
    }
    location ~* \.mjs$ {
        default_type application/javascript;
        add_header Cache-Control "no-cache";
        try_files $uri =404;
    }
    # fonts for characters missing in the fonts of the app - none here: 404, not the app
    location /fonts/fallback/ { return 404; }
    location / {
        add_header Cache-Control "no-cache";
        try_files $uri $uri/ /index.html;
    }
EOF
)
else
  WEB_LOCATIONS="    location / { return 404; }"
fi
# if something goes wrong, the previous state comes back, so that nginx works on for the other sites
OLD_SITE=$(mktemp)
[ ! -f "$SITE" ] || cp "$SITE" "$OLD_SITE"
restoreSite() {
  if [ -s "$OLD_SITE" ]; then
    cp "$OLD_SITE" "$SITE"
  else
    rm -f "$SITE"; [ -z "$SITE_LINK" ] || rm -f "$SITE_LINK"
  fi
  if nginx -t 2>/dev/null; then systemctl reload-or-restart nginx; fi
}
# without TLS the site on port 80 - certbot adds 443 and the redirect afterwards
cat > "$SITE" <<EOF
# CMPL server - written by setupServer.sh (certbot adds the certificate)
limit_req_zone \$binary_remote_addr zone=cmplserver:10m rate=10r/s;

server {
    listen 80;
    $LISTEN6
    server_name $SERVER_NAME;

    root $WWW;
    index index.html;

    client_max_body_size $((SIZE + 5))m;
    gzip on;
    gzip_types text/css application/javascript application/json application/wasm image/svg+xml;
    gzip_proxied any;

    location ^~ /v1/ {
        limit_req zone=cmplserver burst=40 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 60s;
    }
$WEB_LOCATIONS
}
EOF
[ -z "$SITE_LINK" ] || ln -sf "$SITE" "$SITE_LINK"
# without a name the site answers for every address, like the welcome page of nginx (there are no other sites then)
[ -n "$DOMAIN" ] || rm -f /etc/nginx/sites-enabled/default
nginx -t || { restoreSite; fail "nginx does not accept the site, the previous state is restored"; }
systemctl reload-or-restart nginx

if [ "$TLS" = 1 ]; then
  log "Certificate (Let's Encrypt) for ${DOMAINS[*]}"
  certargs=(); for d in "${DOMAINS[@]}"; do certargs+=(-d "$d"); done
  # a certificate of its own - one of another program for the same name stays unchanged
  certbot --nginx --cert-name cmplserver "${certargs[@]}" -m "$EMAIL" --agree-tos --non-interactive --redirect \
          --keep-until-expiring --expand ||
    { restoreSite; fail "no certificate, the previous state of nginx is restored - see /var/log/letsencrypt"; }
fi
rm -f "$OLD_SITE"

# ------------------------------------------------------------------ test
log "Test: server behind nginx"
scheme=http; [ "$TLS" = 0 ] || scheme=https
host="${DOMAIN:-127.0.0.1}"
resolve=(); [ -z "$DOMAIN" ] || resolve=(--resolve "$DOMAIN:443:127.0.0.1" --resolve "$DOMAIN:80:127.0.0.1")
for i in $(seq 20); do
  # without a key: the server refuses the request itself
  answer=$(curl -s --noproxy '*' "${resolve[@]}" "$scheme://$host/v1/info" || true)
  case "$answer" in *'API key is missing'*) echo "    ok"; break ;; esac
  [ "$i" -lt 20 ] || fail "unexpected answer: $answer - journalctl -u cmplserver -n 50"
  sleep 1
done

if [ -n "$WEB" ]; then
  log "Test: web app"
  code=$(curl -s -o /dev/null -w '%{http_code}' --noproxy '*' "${resolve[@]}" "$scheme://$host/" || true)
  [ "$code" = 200 ] || fail "web app: expected 200, answer $code - nginx -t, /var/log/nginx/error.log"
  echo "    ok"
fi

# ------------------------------------------------------------------ website (optional)
# after the CMPL server and its test: whatever goes wrong here, the server and the web app are ready
if [ -n "$SITE_DOMAIN" ]; then
  log "Website ${SITE_DOMAINS[*]}"
  siteFail() { fail "website: $*
The CMPL server itself is set up and works."; }
  if [ -z "$SITE_DIR" ]; then
    updateSource CmplIde "$WEB_BRANCH"
    SITE_DIR="$BASE/src/CmplIde/website"
    [ -f "$SITE_DIR/index.html" ] || siteFail "CmplIde ($WEB_BRANCH) has no website/index.html - give the files with --site"
  fi
  # complete in a new directory first, so that visitors never see a half finished website
  SITE_NEW=$(mktemp -d)
  rsync -a --exclude=.git --exclude=/README.md "$SITE_DIR/" "$SITE_NEW/"
  for f in cmpl-manual pycmpl-manual; do
    [ -f "$SITE_NEW/$f.html" ] || [ ! -f "$BASE/cmpl/doc/$f.html" ] || cp "$BASE/cmpl/doc/$f.html" "$SITE_NEW/"
  done
  # the addresses are only known here
  find "$SITE_NEW" -type f \( -name '*.html' -o -name '*.xml' -o -name '*.txt' \) -exec \
    sed -i -e "s|@SITE_URL@|$scheme://$SITE_DOMAIN|g" -e "s|@APP_URL@|$scheme://$DOMAIN|g" {} +
  # the operator is the same, but the privacy policy of the web app does not fit the website
  for f in impressum impressum_en; do
    [ ! -f "$LEGAL/$f.html" ] || cp "$LEGAL/$f.html" "$SITE_NEW/"
  done
  for f in impressum impressum_en datenschutz datenschutz_en; do
    [ ! -f "$LEGAL/site/$f.html" ] || cp "$LEGAL/site/$f.html" "$SITE_NEW/"
  done
  for f in impressum datenschutz; do
    [ -f "$SITE_NEW/$f.html" ] || echo "    no $f.html for the website in $LEGAL/site (see deploy/README.md)"
  done
  chown -R root:root "$SITE_NEW"; chmod -R a+rX,go-w "$SITE_NEW"
  mkdir -p "$SITE_WWW"
  # download/ may be filled on the server directly - kept if the files of the website do not contain it
  rsync -a --delete --filter='P /download/***' "$SITE_NEW/" "$SITE_WWW/"
  rm -rf "$SITE_NEW"

  OLD_WEBSITE=$(mktemp)
  [ ! -f "$WEBSITE" ] || cp "$WEBSITE" "$OLD_WEBSITE"
  restoreWebsite() {
    if [ -s "$OLD_WEBSITE" ]; then
      cp "$OLD_WEBSITE" "$WEBSITE"
    else
      rm -f "$WEBSITE"; [ -z "$WEBSITE_LINK" ] || rm -f "$WEBSITE_LINK"
    fi
    if nginx -t 2>/dev/null; then systemctl reload-or-restart nginx; fi
  }
  cat > "$WEBSITE" <<EOF
# website beside the CMPL server - written by setupServer.sh (certbot adds the certificate)
server {
    listen 80;
    $LISTEN6
    server_name ${SITE_DOMAINS[*]};

    # the other names (e.g. www.) lead to the main name
    if (\$host != $SITE_DOMAIN) { return 301 \$scheme://$SITE_DOMAIN\$request_uri; }

    root $SITE_WWW;
    index index.html;
    error_page 404 /404.html;

    gzip on;
    gzip_types text/css application/javascript application/json image/svg+xml;

    # a new version at once: the browser asks every time (304 if unchanged)
    location / {
        add_header Cache-Control "no-cache";
        try_files \$uri \$uri/ =404;
    }
}
EOF
  [ -z "$WEBSITE_LINK" ] || ln -sf "$WEBSITE" "$WEBSITE_LINK"
  nginx -t || { restoreWebsite; siteFail "nginx does not accept the site, the previous state is restored"; }
  systemctl reload-or-restart nginx
  if [ "$TLS" = 1 ]; then
    log "Certificate (Let's Encrypt) for ${SITE_DOMAINS[*]}"
    certargs=(); for d in "${SITE_DOMAINS[@]}"; do certargs+=(-d "$d"); done
    certbot --nginx --cert-name cmplserver_site "${certargs[@]}" -m "$EMAIL" --agree-tos --non-interactive --redirect \
            --keep-until-expiring --expand ||
      { restoreWebsite; siteFail "no certificate, the previous state of nginx is restored - do all names point to this server? See /var/log/letsencrypt"; }
  fi
  rm -f "$OLD_WEBSITE"

  log "Test: website"
  code=$(curl -s -o /dev/null -w '%{http_code}' --noproxy '*' --resolve "$SITE_DOMAIN:443:127.0.0.1" \
         --resolve "$SITE_DOMAIN:80:127.0.0.1" "$scheme://$SITE_DOMAIN/" || true)
  [ "$code" = 200 ] || siteFail "expected 200, answer $code - nginx -t, /var/log/nginx/error.log"
  echo "    ok"
fi

url="$scheme://${DOMAIN:-$(hostname -I | awk '{print $1}')}"
if [ -s "$ADMINKEY" ]; then
  log "API key admin (also in $ADMINKEY, readable only by root)"
  echo "    $(cat "$ADMINKEY")"
fi
log "Done: $url"
[ -z "$SITE_DOMAIN" ] || echo "    website: $scheme://$SITE_DOMAIN"
[ -z "$WEB" ] || echo "    in the browser: $url - the web app asks for an API key"
echo "    on your own computer: cmpl -url $url -save-key, then cmpl <model>.cmpl -onServer"
[ "$TLS" = 1 ] || echo "    without a certificate models and API keys are sent unencrypted"
