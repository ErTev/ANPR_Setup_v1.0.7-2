#!/usr/bin/env bash
set -e
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALLED_LAUNCHER="/opt/anpr-system/installer/linux/start_anpr_linux.sh"

if [ -f "$INSTALLED_LAUNCHER" ] && [ "$SCRIPT_DIR" != "/opt/anpr-system" ]; then
  exec bash "$INSTALLED_LAUNCHER" "$@"
fi
exec bash "$SCRIPT_DIR/installer/linux/start_anpr_linux.sh" "$@"
