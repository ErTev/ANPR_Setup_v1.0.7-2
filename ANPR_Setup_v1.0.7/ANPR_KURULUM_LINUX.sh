#!/usr/bin/env bash
set -Eeuo pipefail

# Windows'taki ANPR_KURULUM_WINDOWS.bat gibi tek kullanıcı giriş noktasıdır.
# Asıl kurulum mantığı installer/linux/install_linux.sh içinde tutulur.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALLER="$SCRIPT_DIR/installer/linux/install_linux.sh"

if [ ! -f "$INSTALLER" ]; then
  echo "Linux kurulum dosyası bulunamadı: $INSTALLER" >&2
  exit 1
fi

exec bash "$INSTALLER" "$@"
