#!/bin/bash
# Usage: run_system.sh [start|restart|stop|status]
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../../.." && pwd -P)
cd "$ROOT"

APP=app.main:create_app
APP_HOST=${APP_HOST:-0.0.0.0}
APP_PORT=${APP_PORT:-8000}
OLLAMA_LISTEN=${OLLAMA_LISTEN:-0.0.0.0:11434}
OLLAMA_PORT=${OLLAMA_LISTEN##*:}
OLLAMA_LOCAL=127.0.0.1:$OLLAMA_PORT

PYTHON=voice_agent_venv/bin/python
CERT=certs/server.crt
KEY=certs/server.key
CONSOLE=logs/server-console.log

SERVICE=local.ollama.serve
DOMAIN=gui/$(id -u)
PLIST=$HOME/Library/LaunchAgents/$SERVICE.plist
SERVICE_LOG=$HOME/.ollama/logs/service.log

say() { printf '==> %s\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

env_value() { sed -n "s/^$1=//p" .env | tail -1 | tr -d "\"'\r"; }

wait_until() {
  local seconds=$1 i
  shift
  for ((i = 0; i < seconds * 2; i++)); do
    "$@" && return 0
    sleep 0.5
  done
  return 1
}

preflight() {
  local tool
  [ -x "$PYTHON" ] || die "virtual environment missing: $PYTHON"
  [ -f .env ] || die ".env missing; copy .env.example and fill it in"
  for tool in ollama curl openssl lsof launchctl; do
    command -v "$tool" >/dev/null || die "$tool is not installed"
  done
  configure_scheme
}

# Secure cookies need HTTPS, so the app's COOKIE_SECURE setting decides how it is served.
configure_scheme() {
  case $(env_value COOKIE_SECURE | tr '[:upper:]' '[:lower:]') in
    false | 0 | no | off | f | n)
      SCHEME=http
      TLS_ARGS=()
      CURL_TLS=()
      ;;
    *)
      SCHEME=https
      TLS_ARGS=(--ssl-keyfile "$KEY" --ssl-certfile "$CERT")
      CURL_TLS=(--cacert "$CERT")
      ;;
  esac
}

lan_addresses() { ifconfig | awk '$1 == "inet" && $2 !~ /^127\./ {print $2}'; }

port_listeners() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null || true; }

port_free() { [ -z "$(port_listeners "$1")" ]; }

# --- Ollama ---------------------------------------------------------------

ollama_up() { curl -sf -m 3 "http://$OLLAMA_LOCAL/api/version" >/dev/null; }

service_plist() {
  cat <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$SERVICE</string>
  <key>ProgramArguments</key>
  <array><string>$(command -v ollama)</string><string>serve</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>OLLAMA_HOST</key><string>$OLLAMA_LISTEN</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ProcessType</key><string>Interactive</string>
  <key>StandardOutPath</key><string>$SERVICE_LOG</string>
  <key>StandardErrorPath</key><string>$SERVICE_LOG</string>
</dict>
</plist>
EOF
}

service_loaded() { launchctl print "$DOMAIN/$SERVICE" >/dev/null 2>&1; }

service_unloaded() { ! service_loaded; }

service_pid() { launchctl print "$DOMAIN/$SERVICE" 2>/dev/null | awk '$1 == "pid" {print $3; exit}' || true; }

# True when the process holding the port is the one launchd manages.
service_serving() {
  local pid
  pid=$(service_pid)
  [ -n "$pid" ] && port_listeners "$OLLAMA_PORT" | grep -qxF "$pid" && ollama_up
}

service_current() { [ -f "$PLIST" ] && [ "$(service_plist)" = "$(cat "$PLIST")" ] && service_serving; }

ollama_processes() { pgrep -f 'Ollama\.app/Contents/(MacOS/Ollama|Resources/ollama serve)|ollama serve' || true; }

ollama_stopped() { [ -z "$(ollama_processes)" ]; }

# Models held by the server being replaced, so they can be reloaded afterwards.
loaded_models() {
  local pid address
  # Only the server: the desktop app listens on a port of its own.
  for pid in $(pgrep -f 'ollama serve' || true); do
    address=$(lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN -Fn 2>/dev/null | sed -n 's/^n//p' | head -1 || true)
    [ -n "$address" ] || continue
    OLLAMA_HOST=${address/\*/127.0.0.1} ollama ps 2>/dev/null | awk 'NR > 1 {print $1}' || true
    return 0
  done
}

ensure_ollama() {
  if service_current; then
    say "Ollama service already running on $OLLAMA_LISTEN"
    return
  fi
  local models model keep_alive
  models=$(loaded_models)
  say "starting the Ollama service on $OLLAMA_LISTEN"
  if service_loaded; then
    launchctl bootout "$DOMAIN/$SERVICE"
    wait_until 30 service_unloaded || die "could not unload the Ollama service"
  fi
  if ! ollama_stopped; then
    say "stopping the Ollama instance that is not managed by the service"
    kill -TERM $(ollama_processes) 2>/dev/null || true
    wait_until 20 ollama_stopped || die "Ollama did not stop; quit it and run again"
  fi
  port_free "$OLLAMA_PORT" || die "port $OLLAMA_PORT is used by another process: $(port_listeners "$OLLAMA_PORT")"
  mkdir -p "$(dirname "$PLIST")" "$(dirname "$SERVICE_LOG")"
  service_plist >"$PLIST"
  # A value left in the login session would redirect the ollama command line and the desktop app.
  launchctl unsetenv OLLAMA_HOST
  launchctl enable "$DOMAIN/$SERVICE"
  launchctl bootstrap "$DOMAIN" "$PLIST" || die "launchd rejected $PLIST"
  wait_until 60 service_serving || die "the Ollama service is not answering; see $SERVICE_LOG"
  keep_alive=$(env_value OLLAMA_KEEP_ALIVE)
  for model in $models; do
    say "reloading model $model"
    OLLAMA_HOST=$OLLAMA_LOCAL ollama run "$model" --keepalive "${keep_alive:--1m}" </dev/null >/dev/null 2>&1 ||
      echo "warning: could not reload $model; start it from the portal" >&2
  done
}

# --- Application ----------------------------------------------------------

certificate_current() {
  local address
  [ -f "$CERT" ] && [ -f "$KEY" ] && openssl x509 -in "$CERT" -noout -checkend 86400 >/dev/null || return 1
  for address in 127.0.0.1 $(lan_addresses); do
    openssl x509 -in "$CERT" -noout -checkip "$address" | grep -q 'does match' || return 1
  done
}

create_certificate() {
  local names=DNS:localhost,IP:127.0.0.1 address
  for address in $(lan_addresses); do names=$names,IP:$address; done
  say "creating a self-signed certificate for $names"
  mkdir -p certs
  chmod 700 certs
  (umask 077 && openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 365 \
    -keyout "$KEY" -out "$CERT" -subj "/CN=localhost" \
    -addext "subjectAltName=$names" -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature" -addext "extendedKeyUsage=serverAuth" 2>/dev/null) ||
    die "certificate creation failed"
  openssl x509 -in "$CERT" -noout -fingerprint -sha256
}

# Reloader processes of this project only.
app_pids() {
  local pid
  for pid in $(pgrep -f "uvicorn $APP" || true); do
    if lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | grep -qxF "n$ROOT"; then echo "$pid"; fi
  done
}

app_stopped() { [ -z "$(app_pids)" ] && port_free "$APP_PORT"; }

app_healthy() {
  curl -sf -m 3 ${CURL_TLS[@]+"${CURL_TLS[@]}"} "$SCHEME://127.0.0.1:$APP_PORT/api/v1/health" >/dev/null 2>&1
}

app_arguments() {
  echo "--host $APP_HOST --port $APP_PORT --workers 1 --reload" ${TLS_ARGS[@]+"${TLS_ARGS[@]}"}
}

app_current() {
  local pids
  pids=$(app_pids)
  # The arguments must end the command line, so a leftover TLS option counts as a mismatch.
  [ -n "$pids" ] && ps -ww -o command= -p $pids | awk -v want="$(app_arguments)" \
    'substr($0, length($0) - length(want) + 1) == want {found = 1} END {exit !found}' &&
    app_healthy
}

stop_app() {
  local pids
  pids=$(app_pids)
  if [ -z "$pids" ]; then
    say "application not running"
    return
  fi
  say "stopping the application"
  kill -INT $pids
  wait_until 30 app_stopped || die "the application did not stop (pid $(echo $pids))"
}

ensure_app() {
  if [ "$SCHEME" = https ] && ! certificate_current; then
    # A running server keeps the old certificate until it restarts.
    [ -z "$(app_pids)" ] || stop_app
    create_certificate
  fi
  if app_current; then
    say "application already running on $APP_HOST:$APP_PORT"
    return
  fi
  [ -z "$(app_pids)" ] || stop_app
  port_free "$APP_PORT" || die "port $APP_PORT is used by another process: $(port_listeners "$APP_PORT")"
  say "starting the application on $SCHEME://$APP_HOST:$APP_PORT in reload mode"
  mkdir -p logs
  (umask 077 && : >>"$CONSOLE")
  env -u OLLAMA_HOST nohup "$PYTHON" -m uvicorn "$APP" --factory $(app_arguments) >>"$CONSOLE" 2>&1 </dev/null &
  disown
  if ! wait_until 60 app_healthy; then
    tail -30 "$CONSOLE" >&2
    die "the application is not healthy; see $CONSOLE"
  fi
}

# --- Actions --------------------------------------------------------------

addresses() {
  local address
  for address in 127.0.0.1 $(lan_addresses); do
    echo "portal:  $SCHEME://$address:$APP_PORT/portal"
  done
  echo "ollama:  $OLLAMA_LISTEN (all clients), $OLLAMA_LOCAL (this machine)"
}

status() {
  local pids
  pids=$(app_pids)
  if [ -z "$pids" ]; then
    echo "application: stopped"
  elif app_healthy; then
    echo "application: healthy (pid $(echo $pids))"
  else
    echo "application: running but not healthy (pid $(echo $pids))"
  fi
  if service_serving; then
    echo "ollama:      running as service $SERVICE (pid $(service_pid))"
  elif ollama_up; then
    echo "ollama:      running, but not as the service"
  else
    echo "ollama:      not answering on $OLLAMA_LOCAL"
  fi
  lsof -nP -iTCP:"$APP_PORT" -iTCP:"$OLLAMA_PORT" -sTCP:LISTEN 2>/dev/null | awk 'NR > 1 {print "listening:   " $9}' |
    sort -u
  if ollama_up; then OLLAMA_HOST=$OLLAMA_LOCAL ollama ps; fi
}

start() {
  ensure_ollama
  ensure_app
  say "ready"
  addresses
}

action=${1:-start}
case $action in
  start) preflight && start ;;
  restart) preflight && stop_app && start ;;
  stop) preflight && stop_app ;;
  status) preflight && status ;;
  *) die "usage: $0 [start|restart|stop|status]" ;;
esac
