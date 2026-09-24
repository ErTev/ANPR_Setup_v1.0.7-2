#!/usr/bin/env bash
set -Eeuo pipefail

# Windows başlatıcısıyla aynı kullanıcı deneyimini Linux üzerinde sağlar:
# doğrulanmış tek backend, tek uygulama penceresi ve son pencere kapandığında
# güvenli backend kapanışı. Dinamik kapanış anahtarı yalnızca child environment
# üzerinden backend'e geçer; diske, URL'ye veya tarayıcı sürecine yazılmaz.

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
URL="http://127.0.0.1:8000"
RELEASE_VERSION="1.0.7"
PYTHON="$APP_DIR/.venv/bin/python"
DATA_DIR="$APP_DIR/data"
LOG_DIR="$APP_DIR/logs"
PID_FILE="$DATA_DIR/backend.pid"
BACKEND_LOG="$LOG_DIR/backend.log"
BACKEND_ERROR_LOG="$LOG_DIR/backend_error.log"
LAUNCHER_LOG="$LOG_DIR/launcher.log"
PROFILE_DIR="$DATA_DIR/browser-profile-linux"
START_LOCK="$DATA_DIR/backend-start.lock"
WINDOW_LOCK="$DATA_DIR/window-open.lock"
STARTUP_TIMEOUT_SECONDS=600
NO_BROWSER=0

if [ "${1:-}" = "--no-browser" ]; then
  NO_BROWSER=1
  shift
fi
if [ "$#" -ne 0 ]; then
  echo "Kullanım: $0 [--no-browser]" >&2
  exit 2
fi

mkdir -p "$DATA_DIR" "$LOG_DIR"

log_launcher() {
  printf '%s %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$1" >> "$LAUNCHER_LOG" 2>/dev/null || true
}

show_message() {
  local message="$1"
  log_launcher "$message"
  if [ "$NO_BROWSER" = "0" ] && command -v notify-send >/dev/null 2>&1; then
    notify-send "Plaka Tespit Sistemi" "$message" >/dev/null 2>&1 || true
  fi
  printf '%s\n' "$message" >&2
}

if [ ! -x "$PYTHON" ]; then
  show_message "ANPR sanal ortamı bulunamadı: $PYTHON"
  exit 1
fi
if ! command -v curl >/dev/null 2>&1; then
  show_message "ANPR başlatıcısı curl paketini bulamadı."
  exit 1
fi
if ! command -v flock >/dev/null 2>&1; then
  show_message "ANPR başlatıcısı flock aracını bulamadı (util-linux paketi gerekli)."
  exit 1
fi

read_pid_record() {
  [ -r "$PID_FILE" ] || return 1
  "$PYTHON" - "$PID_FILE" <<'PY'
import json
import sys
from pathlib import Path
from uuid import UUID

try:
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="ascii"))
    pid = int(payload["pid"])
    launch_id = str(UUID(str(payload["launch_id"])))
    if pid <= 1 or launch_id != payload["launch_id"]:
        raise ValueError
    print(f"{pid}\t{launch_id}")
except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit(1)
PY
}

process_is_exact_backend() {
  local pid="$1"
  [ -d "/proc/$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null || return 1

  "$PYTHON" - "$pid" "$APP_DIR" "$PYTHON" "$PID_FILE" <<'PY'
import os
import sys
from pathlib import Path

pid = int(sys.argv[1])
app_dir = Path(sys.argv[2]).resolve()
python = Path(sys.argv[3]).resolve()
pid_file = str(Path(sys.argv[4]).resolve())
proc = Path("/proc") / str(pid)

try:
    status = (proc / "status").read_text(encoding="ascii", errors="replace")
    uid_line = next(line for line in status.splitlines() if line.startswith("Uid:"))
    process_uid = int(uid_line.split()[1])
    executable = (proc / "exe").resolve()
    cwd = (proc / "cwd").resolve()
    arguments = (proc / "cmdline").read_bytes().split(b"\0")
    arguments = [item.decode("utf-8", errors="surrogateescape") for item in arguments if item]
except (OSError, StopIteration, ValueError):
    raise SystemExit(1)

expected_tail = [
    "-m",
    "anpr.cli",
    "window-server",
    "--host",
    "127.0.0.1",
    "--port",
    "8000",
    "--pid-file",
    pid_file,
]
if (
    process_uid != os.getuid()
    or executable != python
    or cwd != app_dir
    or arguments[1:] != expected_tail
):
    raise SystemExit(1)
PY
}

health_active_windows() {
  local expected_launch_id="$1"
  local nonce
  nonce="$(date +%s%N)"
  curl -fsS --max-time 2 "$URL/health?t=$nonce" 2>/dev/null |
    "$PYTHON" -c '
import json
import sys

expected = sys.argv[1]
try:
    value = json.load(sys.stdin)
    valid = (
        value.get("status") == "ok"
        and value.get("version") == sys.argv[2]
        and value.get("service") == "anpr"
        and value.get("window_bound") is True
        and value.get("shutting_down") is False
        and value.get("instance_id") == expected
        and isinstance(value.get("active_windows"), int)
        and value["active_windows"] >= 0
    )
    if not valid:
        raise ValueError
    print(value["active_windows"])
except (KeyError, TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit(1)
' "$expected_launch_id" "$RELEASE_VERSION"
}

port_in_use() {
  "$PYTHON" - <<'PY'
import socket

with socket.socket() as client:
    client.settimeout(0.5)
    raise SystemExit(0 if client.connect_ex(("127.0.0.1", 8000)) == 0 else 1)
PY
}

stop_exact_backend() {
  local pid="$1"
  process_is_exact_backend "$pid" || return 0
  kill -TERM "$pid" 2>/dev/null || true
  for _attempt in $(seq 1 40); do
    kill -0 "$pid" 2>/dev/null || return 0
    sleep 0.25
  done
  if process_is_exact_backend "$pid"; then
    kill -KILL "$pid" 2>/dev/null || true
  fi
}

wait_for_backend() {
  local pid="$1"
  local launch_id="$2"
  local active_windows
  local attempt

  for attempt in $(seq 1 "$STARTUP_TIMEOUT_SECONDS"); do
    if active_windows="$(health_active_windows "$launch_id")"; then
      printf '%s\n' "$active_windows"
      return 0
    fi
    if ! process_is_exact_backend "$pid"; then
      return 1
    fi
    if [ "$attempt" -eq 10 ] || [ $((attempt % 30)) -eq 0 ]; then
      log_launcher "Backend hazırlanıyor ($attempt saniye)."
    fi
    sleep 1
  done
  return 1
}

ensure_backend() {
  local record=""
  local pid=""
  local launch_id=""
  local generated=""
  local token=""

  exec 9>"$START_LOCK"
  if ! flock -w 10 9; then
    show_message "ANPR backend başlatma kilidi 10 saniye içinde alınamadı."
    return 1
  fi

  if record="$(read_pid_record 2>/dev/null)"; then
    IFS=$'\t' read -r pid launch_id <<< "$record"
    if process_is_exact_backend "$pid"; then
      if wait_for_backend "$pid" "$launch_id" >/dev/null; then
        printf '%s\n' "$launch_id"
        flock -u 9
        return 0
      fi
    fi
  fi

  rm -f -- "$PID_FILE"
  if port_in_use; then
    show_message "8000 portu doğrulanmamış başka bir süreç tarafından kullanılıyor; süreç durdurulmadı."
    flock -u 9
    return 1
  fi

  generated="$("$PYTHON" -c 'import secrets, uuid; print(secrets.token_hex(32)); print(uuid.uuid4())')"
  token="$(printf '%s\n' "$generated" | sed -n '1p')"
  launch_id="$(printf '%s\n' "$generated" | sed -n '2p')"
  if [ "${#token}" -ne 64 ] || [ -z "$launch_id" ]; then
    show_message "Güvenli backend kimliği üretilemedi."
    flock -u 9
    return 1
  fi

  log_launcher "Pencereye bağlı Linux backend başlatılıyor: $launch_id"
  (
    cd "$APP_DIR"
    ANPR_WINDOW_SHUTDOWN_TOKEN="$token" \
    ANPR_WINDOW_LAUNCH_ID="$launch_id" \
      nohup "$PYTHON" -m anpr.cli window-server \
        --host 127.0.0.1 \
        --port 8000 \
        --pid-file "$PID_FILE" \
        9>&- >>"$BACKEND_LOG" 2>>"$BACKEND_ERROR_LOG" </dev/null &
    printf '%s\n' "$!"
  ) > "$DATA_DIR/backend.spawn.pid"
  token=""
  pid="$(sed -n '1p' "$DATA_DIR/backend.spawn.pid")"
  rm -f -- "$DATA_DIR/backend.spawn.pid"

  if ! wait_for_backend "$pid" "$launch_id" >/dev/null; then
    stop_exact_backend "$pid"
    show_message "ANPR backend hazır olmadı. Günlük: $BACKEND_ERROR_LOG"
    flock -u 9
    return 1
  fi

  printf '%s\n' "$launch_id"
  flock -u 9
}

find_app_browser() {
  local candidate
  for candidate in \
    microsoft-edge-stable microsoft-edge \
    google-chrome-stable google-chrome \
    chromium chromium-browser \
    brave-browser; do
    if command -v "$candidate" >/dev/null 2>&1; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

open_browser_window() {
  local app_url="$1"
  local browser=""

  if browser="$(find_app_browser)"; then
    mkdir -p "$PROFILE_DIR"
    nohup "$browser" \
      "--app=$app_url" \
      "--user-data-dir=$PROFILE_DIR" \
      --new-window \
      --no-first-run \
      --no-default-browser-check \
      --disable-background-mode \
      --disable-extensions \
      8>&- 9>&- >/dev/null 2>&1 </dev/null &
    return 0
  fi

  # Chromium tabanlı bir tarayıcı yoksa panel yine çalışır; mevcut masaüstü
  # tarayıcısında açılır ve aynı WebSocket yaşam döngüsünü kullanır.
  if command -v gio >/dev/null 2>&1 && gio open "$app_url" >/dev/null 2>&1; then
    return 0
  fi
  if command -v xdg-open >/dev/null 2>&1 && xdg-open "$app_url" >/dev/null 2>&1; then
    return 0
  fi
  if command -v sensible-browser >/dev/null 2>&1; then
    nohup sensible-browser "$app_url" 8>&- 9>&- >/dev/null 2>&1 </dev/null &
    return 0
  fi
  return 1
}

launch_id="$(ensure_backend)" || exit 1
if [ "$NO_BROWSER" = "1" ]; then
  exit 0
fi

exec 8>"$WINDOW_LOCK"
if ! flock -w 20 8; then
  show_message "Uygulama penceresi açma işlemi başka bir başlatıcı tarafından yürütülüyor."
  exit 1
fi

active_windows="$(health_active_windows "$launch_id" 2>/dev/null || true)"
if [ -z "$active_windows" ]; then
  show_message "ANPR backend pencere durumu doğrulanamadı."
  exit 1
fi
if [ "$active_windows" -gt 0 ]; then
  show_message "Şu an aktif bir oturum var. Aynı anda birden fazla Plaka Tespit Sistemi penceresi kullanamazsınız."
  exit 0
fi

APP_URL="$URL/?v=$RELEASE_VERSION&t=$(date +%s)"
if ! open_browser_window "$APP_URL"; then
  show_message "Tarayıcı otomatik açılamadı. Şu adresi açın: $URL"
  exit 1
fi

for _attempt in $(seq 1 100); do
  sleep 0.2
  active_windows="$(health_active_windows "$launch_id" 2>/dev/null || true)"
  if [ -n "$active_windows" ] && [ "$active_windows" -gt 0 ]; then
    log_launcher "Tek ANPR uygulama penceresi etkin."
    exit 0
  fi
done

log_launcher "Tarayıcı açıldı ancak pencere WebSocket kaydı 20 saniye içinde doğrulanamadı."
exit 0
