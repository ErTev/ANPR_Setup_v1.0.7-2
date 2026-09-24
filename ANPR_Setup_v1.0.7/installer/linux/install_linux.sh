#!/usr/bin/env bash
set -Eeuo pipefail

# ANPR Linux setup/update. Supported targets are systemd based Debian/Ubuntu,
# Fedora/RHEL and Arch derivatives on x86_64 or aarch64.
APP_NAME="Plaka Tespit Sistemi"
INSTALL_DIR="/opt/anpr-system"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
SERVICE_NAME="anpr.service"
URL="http://127.0.0.1:8000"
RELEASE_VERSION="1.0.7"
TMP_BACKUP=""
TMP_ENV=""

info() { printf '\n[ANPR] %s\n' "$1"; }
die() { printf '\n[ANPR] HATA: %s\n' "$1" >&2; exit 1; }

cleanup() {
  local exit_status=$?
  if [ -n "$TMP_ENV" ]; then
    rm -f -- "$TMP_ENV" 2>/dev/null || true
  fi
  if [ -n "$TMP_BACKUP" ] && [ -d "$TMP_BACKUP" ]; then
    if [ "$exit_status" -eq 0 ]; then
      rm -rf -- "$TMP_BACKUP"
    else
      printf '\n[ANPR] Kurtarma yedegi korundu: %s\n' "$TMP_BACKUP" >&2
    fi
  fi
}
trap cleanup EXIT
trap 'die "Kurulum ${LINENO}. satırda durdu. Yukarıdaki hata mesajını kontrol edin."' ERR

if [ "$(id -u)" -eq 0 ]; then
  as_root() { "$@"; }
else
  command -v sudo >/dev/null 2>&1 || die "Bu kurulum yönetici yetkisi için sudo gerektirir."
  as_root() { sudo "$@"; }
  sudo -v
fi

# sudo ile başlatılmış olsa bile masaüstü kısayolu gerçek oturum kullanıcısına
# yazılmalı ve systemd servisi root yerine bu kullanıcıyla çalışmalıdır.
if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != "root" ]; then
  RUN_USER="$SUDO_USER"
  CREATE_DESKTOP_SHORTCUT=1
else
  RUN_USER="$(id -un)"
  CREATE_DESKTOP_SHORTCUT=1
fi

# Bir yönetici hesabından doğrudan kurulan sunucularda uygulamayı root olarak
# çalıştırmak yerine, oturum açamayan ayrı bir servis hesabı oluştur.
if [ "$RUN_USER" = "root" ]; then
  if ! id anpr >/dev/null 2>&1; then
    as_root useradd --system --home-dir /var/lib/anpr --create-home --shell /usr/sbin/nologin anpr
  fi
  RUN_USER="anpr"
  CREATE_DESKTOP_SHORTCUT=0
fi
RUN_GROUP="$(id -gn "$RUN_USER")"
RUN_UID="$(id -u "$RUN_USER")"
RUN_HOME="$(getent passwd "$RUN_USER" 2>/dev/null | cut -d: -f6)"
RUN_HOME="${RUN_HOME:-${HOME:-/root}}"

run_as_user() {
  if [ "$(id -un)" = "$RUN_USER" ]; then
    "$@"
  elif command -v runuser >/dev/null 2>&1; then
    runuser -u "$RUN_USER" -- env HOME="$RUN_HOME" "$@"
  else
    sudo -u "$RUN_USER" -H "$@"
  fi
}

# sudo/runuser grafik oturum değişkenlerini her dağıtımda korumaz. Tarayıcıyı
# masaüstündeki gerçek kullanıcı oturumunda açmak için oturum veri yolunu açıkça ver.
run_in_desktop_session() {
  local runtime_dir="/run/user/$RUN_UID"
  local display_value="${DISPLAY:-:0}"
  local wayland_value="${WAYLAND_DISPLAY:-}"
  local bus_address="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$runtime_dir/bus}"

  run_as_user env \
    HOME="$RUN_HOME" \
    USER="$RUN_USER" \
    LOGNAME="$RUN_USER" \
    DISPLAY="$display_value" \
    WAYLAND_DISPLAY="$wayland_value" \
    XDG_RUNTIME_DIR="$runtime_dir" \
    DBUS_SESSION_BUS_ADDRESS="$bus_address" \
    "$@"
}

remove_old_desktop_entries() {
  local desktop_dir
  for desktop_dir in "$RUN_HOME/Desktop" "$RUN_HOME/Masaüstü"; do
    [ -d "$desktop_dir" ] || continue
    run_as_user rm -f -- \
      "$desktop_dir/Plaka Tespit Sistemi.desktop" \
      "$desktop_dir/ANPR.desktop" \
      "$desktop_dir/ANPR Sistemi.desktop"
  done
  run_as_user rm -f -- \
    "$RUN_HOME/.config/autostart/plaka-tespit-sistemi.desktop" \
    "$RUN_HOME/.config/autostart/anpr.desktop" \
    "$RUN_HOME/.local/share/applications/plaka-tespit-sistemi.desktop"
}

wait_for_apt_locks() {
  # Ubuntu'nun unattended-upgrades servisi ilk açılışta dpkg kilidini uzun süre
  # tutabilir. Kilidi silmek yerine güvenli biçimde serbest kalmasını bekle.
  command -v fuser >/dev/null 2>&1 || return 0

  local attempt
  local lock_files=(
    /var/lib/dpkg/lock-frontend
    /var/lib/dpkg/lock
    /var/lib/apt/lists/lock
    /var/cache/apt/archives/lock
  )

  for attempt in $(seq 1 180); do
    if ! as_root fuser -s "${lock_files[@]}" 2>/dev/null; then
      return 0
    fi

    if [ "$attempt" -eq 1 ] || [ $((attempt % 6)) -eq 0 ]; then
      echo "Ubuntu otomatik güncellemesi devam ediyor; paket kilidi bekleniyor ($((attempt * 10)) sn)..."
    fi
    sleep 10
  done

  die "Paket yöneticisi kilidi 30 dakika içinde serbest kalmadı. Kilit dosyasını silmeden çalışan apt/dpkg işlemini kontrol edin."
}

prepare_usb_camera_support() {
  info "USB kamera desteği hazırlanıyor"

  if command -v modprobe >/dev/null 2>&1; then
    if as_root modprobe uvcvideo 2>/dev/null; then
      as_root mkdir -p /etc/modules-load.d
      printf 'uvcvideo\n' | as_root tee /etc/modules-load.d/anpr-camera.conf >/dev/null
      echo "USB webcam sürücüsü hazır: uvcvideo"
    else
      echo "UYARI: uvcvideo sürücüsü yüklenemedi; özel kamera sürücüsü gerekebilir."
    fi
  else
    echo "UYARI: modprobe bulunamadı; USB webcam sürücüsü otomatik yüklenemedi."
  fi

  local device_group
  for device_group in video render; do
    if getent group "$device_group" >/dev/null 2>&1; then
      as_root usermod -a -G "$device_group" "$RUN_USER"
    fi
  done
}

is_virtualbox_guest() {
  [ -r /sys/class/dmi/id/product_name ] &&
    grep -qi "virtualbox" /sys/class/dmi/id/product_name
}

report_usb_camera_status() {
  info "USB kameralar kontrol ediliyor"

  local devices=()
  local device
  while IFS= read -r device; do
    devices+=("$device")
  done < <(find /dev -maxdepth 1 -type c -name 'video*' -print 2>/dev/null | sort -V)

  if [ "${#devices[@]}" -eq 0 ]; then
    echo "USB/webcam aygıtı bulunamadı (/dev/video* yok)."
    if is_virtualbox_guest; then
      echo "UYARI: VirtualBox algılandı. Windows'taki VirtualBox menüsünden Aygıtlar > Web Kameraları bölümünde kamerayı sanal makineye bağlayın."
      echo "Bu host güvenlik izni Linux içindeki kurulum dosyasından otomatik verilemez. Kamera bağlandıktan sonra panelde Kameraları Yenile'ye basmanız yeterlidir."
    else
      echo "Kamerayı bağladıktan sonra panelde Kameraları Yenile'ye basmanız yeterlidir."
    fi
    return 0
  fi

  echo "Video aygıtları bulundu: ${devices[*]}"
  local usb_json
  usb_json="$(curl -fsS --max-time 60 "$URL/api/v1/usb-cameras" 2>/dev/null || true)"
  if [ -n "$usb_json" ] && [ "$usb_json" != "[]" ]; then
    echo "ANPR tarafından algılanan USB kameralar: $usb_json"
  else
    echo "UYARI: Video aygıtı var ancak ANPR henüz görüntü alamadı. Başka kamera uygulamalarını kapatıp panelde Kameraları Yenile'ye basın."
  fi
}

install_system_packages() {
  info "Sistem paketleri kuruluyor"
  if command -v apt-get >/dev/null 2>&1; then
    wait_for_apt_locks
    as_root dpkg --configure -a
    as_root apt-get -o DPkg::Lock::Timeout=600 update
    as_root apt-get -o DPkg::Lock::Timeout=600 install -y python3 python3-venv python3-pip rsync ffmpeg libgl1 libglib2.0-0 curl xdg-utils sqlite3 ca-certificates v4l-utils util-linux
    local candidate
    for candidate in python3.13 python3.12 python3.11; do
      if apt-cache show "$candidate" >/dev/null 2>&1; then
        as_root apt-get -o DPkg::Lock::Timeout=600 install -y "$candidate" "$candidate-venv"
        break
      fi
    done
  elif command -v dnf >/dev/null 2>&1; then
    as_root dnf install -y python3 python3-pip rsync mesa-libGL glib2 curl xdg-utils sqlite ca-certificates v4l-utils util-linux
    local candidate
    for candidate in python3.13 python3.12 python3.11; do
      if dnf --quiet list --available "$candidate" >/dev/null 2>&1; then
        as_root dnf install -y "$candidate" "$candidate-pip"
        break
      fi
    done
    as_root dnf install -y ffmpeg-free || as_root dnf install -y ffmpeg || \
      echo "UYARI: ffmpeg paket deposunda bulunamadı; RTSP akışları için sonradan kurulması gerekebilir."
  elif command -v pacman >/dev/null 2>&1; then
    as_root pacman -Syu --needed --noconfirm python python-pip rsync ffmpeg mesa glib2 curl xdg-utils sqlite v4l-utils util-linux
  else
    die "Desteklenen paket yöneticisi bulunamadı (apt-get, dnf veya pacman gerekli)."
  fi
}

python_is_compatible() {
  "$1" -c 'import sys, venv, ensurepip, ssl; raise SystemExit(0 if (3, 11) <= sys.version_info < (3, 14) else 1)' >/dev/null 2>&1
}

find_python() {
  local candidate
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1 && python_is_compatible "$candidate"; then
      command -v "$candidate"
      return 0
    fi
  done
  return 1
}

make_pepper() {
  "$PYTHON_BIN" -c 'import secrets; print(secrets.token_hex(32))'
}

validate_camera_config() {
  as_root "$PYTHON_BIN" - "$1" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
value = json.loads(path.read_text(encoding="utf-8-sig"))
if not isinstance(value, dict):
    raise SystemExit("camera config root must be an object")
sources = value.get("rtsp_sources")
if not isinstance(sources, list) or not all(isinstance(item, dict) for item in sources):
    raise SystemExit("camera config rtsp_sources must be an array of objects")
PY
}

ensure_env_default() {
  local key="$1"
  local value="$2"
  if ! grep -Eq "^[[:space:]]*${key}[[:space:]]*=" "$TMP_ENV"; then
    printf '%s=%s\n' "$key" "$value" >> "$TMP_ENV"
  fi
}

stop_existing_desktop_backend() {
  # Güncellemeden önce yalnız tam olarak kurulu ANPR window-server komutuyla,
  # aynı kullanıcıyla ve aynı çalışma dizininde çalışan süreci durdur.
  as_root "$PYTHON_BIN" - "$INSTALL_DIR" "$RUN_UID" <<'PY'
import json
import os
import signal
import sys
import time
from pathlib import Path

app_dir = Path(sys.argv[1]).resolve()
expected_uid = int(sys.argv[2])
pid_file = app_dir / "data" / "backend.pid"
if not pid_file.is_file():
    raise SystemExit(0)

try:
    record = json.loads(pid_file.read_text(encoding="ascii"))
    pid = int(record["pid"])
except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
    raise SystemExit("Mevcut backend PID kaydı geçersiz; güvenli güncelleme durduruldu.")

proc = Path("/proc") / str(pid)
if not proc.exists():
    pid_file.unlink(missing_ok=True)
    raise SystemExit(0)

expected_python = (app_dir / ".venv" / "bin" / "python").resolve()
expected_arguments = [
    "-m",
    "anpr.cli",
    "window-server",
    "--host",
    "127.0.0.1",
    "--port",
    "8000",
    "--pid-file",
    str(pid_file),
]


def identity() -> tuple[str, int] | None:
    try:
        status = (proc / "status").read_text(encoding="ascii", errors="replace")
        uid_line = next(line for line in status.splitlines() if line.startswith("Uid:"))
        process_uid = int(uid_line.split()[1])
        executable = (proc / "exe").resolve()
        cwd = (proc / "cwd").resolve()
        arguments = [
            item.decode("utf-8", errors="surrogateescape")
            for item in (proc / "cmdline").read_bytes().split(b"\0")
            if item
        ]
        start_time = (proc / "stat").read_text(encoding="ascii").split()[21]
    except (OSError, StopIteration, ValueError):
        return None
    if (
        process_uid != expected_uid
        or executable != expected_python
        or cwd != app_dir
        or arguments[1:] != expected_arguments
    ):
        return None
    return start_time, process_uid


original_identity = identity()
if original_identity is None:
    raise SystemExit(
        "PID kaydındaki canlı süreç tam ANPR backend olarak doğrulanamadı; süreç durdurulmadı."
    )

os.kill(pid, signal.SIGTERM)
for _ in range(60):
    if not proc.exists():
        pid_file.unlink(missing_ok=True)
        raise SystemExit(0)
    time.sleep(0.25)

if identity() != original_identity:
    raise SystemExit("Backend PID kimliği değişti; zorunlu durdurma uygulanmadı.")
os.kill(pid, signal.SIGKILL)
for _ in range(20):
    if not proc.exists():
        break
    time.sleep(0.1)
if proc.exists():
    raise SystemExit("Doğrulanmış eski ANPR backend durdurulamadı.")
pid_file.unlink(missing_ok=True)
PY
}

ensure_port_8000_free() {
  if ! as_root "$PYTHON_BIN" - <<'PY'
import socket

with socket.socket() as client:
    client.settimeout(0.5)
    raise SystemExit(0 if client.connect_ex(("127.0.0.1", 8000)) != 0 else 1)
PY
  then
    die "8000 portu başka bir süreç tarafından kullanılıyor. Güvenlik nedeniyle süreç durdurulmadı ve eski kurulum silinmedi."
  fi
}

echo "=========================================="
echo "$APP_NAME - Linux Kurulum / Güncelleme v$RELEASE_VERSION"
echo "=========================================="
echo "Kaynak:    $SOURCE_DIR"
echo "Kurulum:   $INSTALL_DIR"
echo "Kullanıcı: $RUN_USER"

command -v systemctl >/dev/null 2>&1 || die "Bu kurulum systemd kullanan bir Linux dağıtımı gerektirir."
case "$(uname -m)" in
  x86_64|amd64|aarch64|arm64) ;;
  *) die "Desteklenmeyen işlemci mimarisi: $(uname -m)" ;;
esac

install_system_packages
prepare_usb_camera_support
PYTHON_BIN="$(find_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  die "Python 3.11, 3.12 veya 3.13 bulunamadı. Dağıtımınızdan uyumlu bir Python ve venv paketini kurup tekrar deneyin."
fi
echo "Python: $($PYTHON_BIN --version 2>&1) ($PYTHON_BIN)"

info "Eski servis durduruluyor"
as_root systemctl stop "$SERVICE_NAME" 2>/dev/null || true
stop_existing_desktop_backend
ensure_port_8000_free
remove_old_desktop_entries

info "Kalici kullanici ayarlari guvenli gecici alana aliniyor"
TMP_BACKUP="$(mktemp -d)"
for persistent_file in \
  .env \
  config/camera_sources.json \
  config/runtime_configuration.json \
  data/anpr.db \
  data/anpr.db-wal \
  data/anpr.db-shm; do
  if [ -f "$INSTALL_DIR/$persistent_file" ]; then
    as_root cp -p "$INSTALL_DIR/$persistent_file" "$TMP_BACKUP/$(basename "$persistent_file")"
  fi
done
if [ -f "$TMP_BACKUP/camera_sources.json" ] && ! validate_camera_config "$TMP_BACKUP/camera_sources.json"; then
  die "Mevcut camera_sources.json gecersiz. Eski kurulum silinmedi; kamera ayarlarini duzeltip tekrar deneyin."
fi
info "Eski kurulum tamamen siliniyor"
RESOLVED_INSTALL_DIR="$(realpath -m -- "$INSTALL_DIR")"
if [ "$RESOLVED_INSTALL_DIR" != "/opt/anpr-system" ]; then
  die "Güvenlik nedeniyle beklenmeyen kurulum klasörü silinmedi: $RESOLVED_INSTALL_DIR"
fi
as_root rm -rf -- "$RESOLVED_INSTALL_DIR"
as_root mkdir -p "$INSTALL_DIR" "$INSTALL_DIR/data" "$INSTALL_DIR/config" "$INSTALL_DIR/logs"
as_root mkdir -p "$INSTALL_DIR/data/model-cache"

info "Proje dosyaları güncelleniyor"
as_root rsync -a --delete \
  --exclude ".venv" \
  --exclude ".git" \
  --exclude "data" \
  --exclude "logs" \
  --exclude "dist" \
  --exclude ".env" \
  --exclude "__pycache__" \
  --exclude "*.pyc" \
  --exclude "*.pyo" \
  "$SOURCE_DIR/" "$INSTALL_DIR/"
as_root find "$INSTALL_DIR" -type d -name "__pycache__" -prune -exec rm -rf {} + 2>/dev/null || true
as_root find "$INSTALL_DIR" -type f \( -name "*.pyc" -o -name "*.pyo" \) -delete 2>/dev/null || true

# Restore database state, camera configuration and all environment settings.
if [ -f "$TMP_BACKUP/anpr.db" ]; then
  as_root cp -p "$TMP_BACKUP/anpr.db" "$INSTALL_DIR/data/anpr.db"
fi
for sidecar_file in anpr.db-wal anpr.db-shm; do
  if [ -f "$TMP_BACKUP/$sidecar_file" ]; then
    as_root cp -p "$TMP_BACKUP/$sidecar_file" "$INSTALL_DIR/data/$sidecar_file"
  fi
done
if [ -f "$TMP_BACKUP/camera_sources.json" ]; then
  validate_camera_config "$TMP_BACKUP/camera_sources.json" || \
    die "Yedek camera_sources.json gecersiz; geri yuklenmedi. Yedek: $TMP_BACKUP"
  as_root cp -p "$TMP_BACKUP/camera_sources.json" "$INSTALL_DIR/config/camera_sources.json"
elif [ ! -f "$INSTALL_DIR/config/camera_sources.json" ]; then
  printf '{\n  "rtsp_sources": []\n}\n' | as_root tee "$INSTALL_DIR/config/camera_sources.json" >/dev/null
elif ! validate_camera_config "$INSTALL_DIR/config/camera_sources.json"; then
  die "Paket icindeki camera_sources.json gecersiz. Yedek korundu: $TMP_BACKUP"
fi
if [ -f "$TMP_BACKUP/runtime_configuration.json" ]; then
  as_root cp -p \
    "$TMP_BACKUP/runtime_configuration.json" \
    "$INSTALL_DIR/config/runtime_configuration.json"
fi

PEPPER=""
if [ -f "$TMP_BACKUP/.env" ]; then
  PEPPER="$(as_root awk '
    {
      line=$0
      sub(/\r$/, "", line)
      if (line ~ /^[[:space:]]*ANPR_PLATE_HMAC_PEPPER[[:space:]]*=/) {
        sub(/^[^=]*=/, "", line)
        gsub(/^[[:space:]]+|[[:space:]]+$/, "", line)
        if (length(line) >= 32) { print line; exit }
      }
    }
  ' "$TMP_BACKUP/.env" 2>/dev/null || true)"
fi
if [ -z "$PEPPER" ]; then
  PEPPER="$(make_pepper)"
fi

TMP_ENV="$(mktemp)"
chmod 600 "$TMP_ENV"
if [ -f "$TMP_BACKUP/.env" ]; then
  as_root awk '
    {
      line=$0
      sub(/\r$/, "", line)
      key=line
      sub(/^[[:space:]]*/, "", key)
      sub(/[[:space:]]*=.*$/, "", key)
      key=toupper(key)
      if (key == "ANPR_APP_ROOT" || key == "ANPR_DATABASE_URL" || key == "ANPR_PLATE_HMAC_PEPPER") next
      print line
    }
  ' "$TMP_BACKUP/.env" > "$TMP_ENV"
fi
if [ -s "$TMP_ENV" ]; then
  printf '\n' >> "$TMP_ENV"
fi

# Installation-owned locations are authoritative; every other existing value stays intact.
printf 'ANPR_APP_ROOT=%s\n' "$INSTALL_DIR" >> "$TMP_ENV"
printf 'ANPR_DATABASE_URL=%s\n' 'sqlite+aiosqlite:////opt/anpr-system/data/anpr.db' >> "$TMP_ENV"
ensure_env_default "ANPR_DETECTOR_MODEL" "yolo-v9-t-384-license-plate-end2end"
ensure_env_default "ANPR_OCR_MODEL" "cct-s-v2-global-model"
ensure_env_default "ANPR_RETENTION_ENABLED" "false"
ensure_env_default "ANPR_PLATE_COOLDOWN_SECONDS" "45"
ensure_env_default "ANPR_REMOTE_SYNC_URL" ""
ensure_env_default "ANPR_REMOTE_SYNC_TOKEN" ""
ensure_env_default "ANPR_REMOTE_SYNC_TIMEOUT_SECONDS" "5"
ensure_env_default "ANPR_REMOTE_SYNC_BATCH_SIZE" "50"
ensure_env_default "ANPR_REMOTE_SYNC_POLL_SECONDS" "2"
ensure_env_default "ANPR_REMOTE_SYNC_MAX_BACKOFF_SECONDS" "300"
ensure_env_default "ANPR_REMOTE_SYNC_LEASE_SECONDS" "60"
ensure_env_default "ANPR_REMOTE_SYNC_VERIFY_TLS" "true"
printf 'ANPR_PLATE_HMAC_PEPPER=%s\n' "$PEPPER" >> "$TMP_ENV"
as_root install -m 0600 "$TMP_ENV" "$INSTALL_DIR/.env"
rm -f -- "$TMP_ENV"
TMP_ENV=""

as_root chown -R "$RUN_USER:$RUN_GROUP" "$INSTALL_DIR"
as_root chmod 600 "$INSTALL_DIR/.env"

info "Python sanal ortamı hazırlanıyor"
VENV_PYTHON="$INSTALL_DIR/.venv/bin/python"
if [ -x "$VENV_PYTHON" ] && ! python_is_compatible "$VENV_PYTHON"; then
  as_root rm -rf -- "$INSTALL_DIR/.venv"
fi
if [ ! -x "$VENV_PYTHON" ]; then
  run_as_user "$PYTHON_BIN" -m venv "$INSTALL_DIR/.venv"
fi

info "Gerekli Python paketleri kuruluyor"
run_as_user "$VENV_PYTHON" -m pip install --upgrade pip
run_as_user "$VENV_PYTHON" -m pip install -r "$INSTALL_DIR/requirements.txt"
# Windows kurulumu gibi editable kurulum kullan. Böylece uygulama kökündeki
# arayüz, şablon ve marka varlıkları iki platformda da aynı kaynak ağacından gelir.
run_as_user "$VENV_PYTHON" -m pip install -e "$INSTALL_DIR" --no-deps --force-reinstall

as_root chmod +x "$INSTALL_DIR/installer/linux/start_anpr_linux.sh"
as_root chmod +x "$INSTALL_DIR/installer/linux/create_desktop_shortcut.sh"

info "Uygulama ön kontrolü yapılıyor"
run_as_user bash -c 'cd "$1"; shift; exec "$@"' anpr-preflight "$INSTALL_DIR" \
  env ANPR_APP_ROOT="$INSTALL_DIR" \
  ANPR_DATABASE_URL="sqlite+aiosqlite:////opt/anpr-system/data/anpr.db" \
  ANPR_CAMERA_SOURCES_FILE="$INSTALL_DIR/config/camera_sources.json" \
  "$VENV_PYTHON" -c "import json, sys; from pathlib import Path; import anpr; from anpr.api.app import create_app; from anpr.api.routes.detection_logs import ensure_table, get_database_path; p=Path(sys.argv[1]); json.loads(p.read_text(encoding='utf-8-sig')); q=p.parent/'.anpr_write_test'; q.write_text('ok'); q.unlink(); ensure_table(); create_app(); print('ANPR preflight OK:', anpr.__version__, get_database_path())" \
  "$INSTALL_DIR/config/camera_sources.json"

info "Plaka tespit ve OCR modelleri hazırlanıyor"
run_as_user bash -c 'cd "$1"; shift; exec "$@"' anpr-models "$INSTALL_DIR" \
  env XDG_CACHE_HOME="$INSTALL_DIR/data/model-cache" \
  "$VENV_PYTHON" - <<'PY'
from anpr.config import get_settings
from anpr.detector.fast_alpr import FastAlprDetector
from anpr.ocr.fast_plate import FastPlateOcr

settings = get_settings()
FastAlprDetector(
    model_name=settings.detector_model,
    conf_threshold=settings.detector_conf_threshold,
)
FastPlateOcr(model_name=settings.ocr_model, device=settings.device)
print("ANPR modelleri hazır.")
PY

info "systemd servisi kuruluyor"
SERVICE_TMP="$(mktemp)"
sed \
  -e "s|@INSTALL_DIR@|$INSTALL_DIR|g" \
  -e "s|@RUN_USER@|$RUN_USER|g" \
  -e "s|@RUN_GROUP@|$RUN_GROUP|g" \
  "$INSTALL_DIR/installer/linux/anpr.service" > "$SERVICE_TMP"
as_root install -m 0644 "$SERVICE_TMP" "/etc/systemd/system/$SERVICE_NAME"
rm -f -- "$SERVICE_TMP"
as_root systemctl daemon-reload

DESKTOP_MODE=0
if \
  [ "$CREATE_DESKTOP_SHORTCUT" = "1" ] &&
  [ -d "$RUN_HOME" ] &&
  [ -S "/run/user/$RUN_UID/bus" ]; then
  DESKTOP_MODE=1
  info "Masaüstü kısayolu oluşturuluyor"
  run_in_desktop_session bash "$INSTALL_DIR/installer/linux/create_desktop_shortcut.sh" || \
    echo "Kısayol oluşturulamadı; uygulama yine de tarayıcıdan açılabilir: $URL"
fi

EXPECT_RUNNING=0
SERVICE_MODE=0
if [ "$DESKTOP_MODE" = "1" ]; then
  # Masaüstü kurulumunda Windows ile aynı pencereye bağlı backend kullanılır.
  # Eski kalıcı servisin portu sahiplenmesini ve pencere kapanınca yeniden
  # başlamasını önlemek için birimi devre dışı bırak.
  as_root systemctl disable --now "$SERVICE_NAME" 2>/dev/null || true
  info "Pencereye bağlı backend ve uygulama penceresi başlatılıyor"
  run_in_desktop_session bash "$INSTALL_DIR/installer/linux/start_anpr_linux.sh"
  EXPECT_RUNNING=1
else
  # Grafik oturumu olmayan sunucu kurulumlarında pencere yaşam döngüsü yoktur;
  # backend systemd altında kalıcı ve otomatik yeniden başlayan servis olarak çalışır.
  SERVICE_MODE=1
  EXPECT_RUNNING=1
  as_root systemctl enable "$SERVICE_NAME"
  as_root systemctl restart "$SERVICE_NAME" || true
fi

if [ "$EXPECT_RUNNING" = "1" ]; then
  info "Sistem kontrol ediliyor"
  OK=0
  for attempt in $(seq 1 180); do
    if curl -fsS "$URL/version" 2>/dev/null | grep -q "$RELEASE_VERSION"; then
      OK=1
      break
    fi
    if [ "$SERVICE_MODE" = "1" ]; then
      SERVICE_STATE="$(as_root systemctl show "$SERVICE_NAME" -p ActiveState --value 2>/dev/null || true)"
      SERVICE_RESTARTS="$(as_root systemctl show "$SERVICE_NAME" -p NRestarts --value 2>/dev/null || echo 0)"
      case "$SERVICE_RESTARTS" in
        ''|*[!0-9]*) SERVICE_RESTARTS=0 ;;
      esac
      if [ "$SERVICE_STATE" = "failed" ] || [ "$SERVICE_RESTARTS" -ge 3 ]; then
        echo "Backend servisi başarısız oldu; beklemeden günlük gösteriliyor."
        break
      fi
      if [ "$attempt" -eq 15 ] || [ $((attempt % 30)) -eq 0 ]; then
        echo "Backend hazırlanıyor ($attempt sn)..."
        as_root journalctl -u "$SERVICE_NAME" -n 8 --no-pager 2>/dev/null || true
      fi
    fi
    sleep 1
  done

  if [ "$OK" != "1" ]; then
    if [ "$SERVICE_MODE" = "1" ]; then
      as_root systemctl status "$SERVICE_NAME" --no-pager --full || true
      as_root journalctl -u "$SERVICE_NAME" -n 100 --no-pager || true
    else
      run_as_user tail -n 100 "$INSTALL_DIR/logs/backend_error.log" 2>/dev/null || true
    fi
    die "Backend sağlık kontrolünü geçemedi. Yukarıdaki günlüğü kontrol edin."
  fi

  report_usb_camera_status
fi

printf '\nKurulum/güncelleme tamamlandı. Kurulu sürüm: v%s\n' "$RELEASE_VERSION"
echo "Sistem hazır: $URL"
if [ "$DESKTOP_MODE" = "1" ]; then
  echo "Masaüstü kısayolunu veya ANPR_BASLAT_LINUX.sh dosyasını kullanabilirsiniz."
else
  echo "Grafik oturum bulunmadığı için kalıcı anpr.service sunucu modu etkinleştirildi."
fi
