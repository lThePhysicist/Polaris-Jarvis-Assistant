#!/usr/bin/env bash
# Jarvis background mode (Linux counterpart of autostart.ps1)
#   ./autostart.sh install    -> start Jarvis at every login (GNOME autostart entry), and start it now
#   ./autostart.sh uninstall  -> remove it from startup
#   ./autostart.sh start      -> start it now in the background (supervisor: restarts on crash / code change)
#   ./autostart.sh stop       -> stop the background Jarvis
#   ./autostart.sh status     -> is it running? last log lines
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="$ROOT/.venv/bin/python"
DESKTOP="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/jarvis.desktop"
LOG="$HOME/.jarvis_cache/polaris.log"

[ -x "$PY" ] || { echo "Not found: $PY (create the .venv first)"; exit 1; }

start_jarvis() {
  mkdir -p "$HOME/.jarvis_cache"
  (cd "$ROOT" && setsid "$PY" -m polaris.supervisor >/dev/null 2>&1 < /dev/null &)
}
stop_jarvis() {
  pkill -f -- "^$PY -m polaris\.supervisor" || true      # supervisor first, so it does not restart Jarvis
  sleep 1
  pkill -f -- "^$PY -m polaris$" || true
}

case "${1:-install}" in
  install)
    mkdir -p "$(dirname "$DESKTOP")"
    cat > "$DESKTOP" <<EOF
[Desktop Entry]
Type=Application
Name=Jarvis voice assistant
Comment=Polaris / Jarvis (supervisor)
Exec=$PY -m polaris.supervisor
Path=$ROOT
Icon=audio-input-microphone
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=10
EOF
    echo "Installed: Jarvis will start at every login. Entry: $DESKTOP"
    start_jarvis
    echo "Started now in the background. Log: $LOG"
    ;;
  uninstall) rm -f "$DESKTOP"; echo "Removed from startup." ;;
  start)     start_jarvis; echo "Started in the background. Log: $LOG" ;;
  stop)      stop_jarvis; echo "Stopped." ;;
  status)
    if pgrep -f -- "^$PY -m polaris" >/dev/null; then echo "Running:"; pgrep -af -- "^$PY -m polaris"; else echo "Not running."; fi
    [ -f "$DESKTOP" ] && echo "Autostart: on" || echo "Autostart: off"
    [ -f "$LOG" ] && tail -n 8 "$LOG"
    ;;
  *) echo "usage: $0 install|uninstall|start|stop|status"; exit 2 ;;
esac
