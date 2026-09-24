#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
ICON_PATH="$APP_DIR/assets/branding/CreaMobileLogo.png"

if [ ! -f "$ICON_PATH" ]; then
  echo "Paketlenmiş uygulama logosu bulunamadı: $ICON_PATH" >&2
  exit 1
fi

DESKTOP_DIR=""
if command -v xdg-user-dir >/dev/null 2>&1; then
  DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [ -z "$DESKTOP_DIR" ] || [ "$DESKTOP_DIR" = "$HOME" ]; then
  for candidate in "$HOME/Desktop" "$HOME/Masaüstü"; do
    if [ -d "$candidate" ]; then DESKTOP_DIR="$candidate"; break; fi
  done
fi
if [ -z "$DESKTOP_DIR" ] || [ "$DESKTOP_DIR" = "$HOME" ]; then
  DESKTOP_DIR="$HOME/Desktop"
fi
mkdir -p "$DESKTOP_DIR"

SHORTCUT="$DESKTOP_DIR/Plaka Tespit Sistemi.desktop"
APPLICATIONS_DIR="$HOME/.local/share/applications"
APPLICATION_ENTRY="$APPLICATIONS_DIR/plaka-tespit-sistemi.desktop"
mkdir -p "$APPLICATIONS_DIR"

write_desktop_entry() {
  local target="$1"
  cat > "$target" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Plaka Tespit Sistemi
Comment=Canlı kamera üzerinden plaka tespit sistemi
Exec=$APP_DIR/installer/linux/start_anpr_linux.sh
TryExec=$APP_DIR/installer/linux/start_anpr_linux.sh
Path=$APP_DIR
Icon=$ICON_PATH
Terminal=false
Categories=Utility;Security;
StartupNotify=true
EOF
  chmod +x "$target"
}

write_desktop_entry "$SHORTCUT"
write_desktop_entry "$APPLICATION_ENTRY"
if command -v gio >/dev/null 2>&1; then
  gio set "$SHORTCUT" metadata::trusted true >/dev/null 2>&1 || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APPLICATIONS_DIR" >/dev/null 2>&1 || true
fi

echo "Masaüstü kısayolu oluşturuldu: $SHORTCUT"

# Grafik oturum açıldığında backend hazır olunca web panelini otomatik aç.
AUTOSTART_DIR="$HOME/.config/autostart"
AUTOSTART_FILE="$AUTOSTART_DIR/plaka-tespit-sistemi.desktop"
mkdir -p "$AUTOSTART_DIR"
cat > "$AUTOSTART_FILE" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Plaka Tespit Sistemi
Comment=Plaka tespit panelini oturum açılışında başlatır
Exec=$APP_DIR/installer/linux/start_anpr_linux.sh
Path=$APP_DIR
Icon=$ICON_PATH
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=10
StartupNotify=false
EOF
chmod +x "$AUTOSTART_FILE"
echo "Otomatik başlatma oluşturuldu: $AUTOSTART_FILE"
