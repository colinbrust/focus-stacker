#!/usr/bin/env bash
# Install (or remove) Focus Stacker as a systemd service on the Pi.
#
#   ./deploy/install-service.sh              install, start, and start on boot (drives the camera pins)
#   ./deploy/install-service.sh --dummy      same, but camera pins are only logged, never switched
#   ./deploy/install-service.sh --port 8001  use another web port
#   ./deploy/install-service.sh --uninstall  stop and remove the service
#
# Run it again after a git pull: it installs any new dependencies and restarts the service.
set -euo pipefail

NAME=focus-stacker
UNIT=/etc/systemd/system/$NAME.service
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_AS="${SUDO_USER:-$USER}"
HARDWARE=gpio
PORT=""
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dummy) HARDWARE=dummy ;;
    --port) PORT="${2:?--port needs a number}"; shift ;;
    --uninstall) UNINSTALL=1 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done

if [[ $UNINSTALL == 1 ]]; then
  sudo systemctl disable --now "$NAME" 2>/dev/null || true
  sudo rm -f "$UNIT"
  sudo systemctl daemon-reload
  echo "Removed the $NAME service. programs.json and devices.json were left in place."
  exit 0
fi

if [[ "$RUN_AS" == "root" ]]; then
  echo "Run this as your normal user (it uses sudo where needed), not as root." >&2
  exit 1
fi

# Keep the port it already uses; photo-synthesizer has 8000 if it is on this Pi too
OTHER=photo-synthesizer
OTHER_INSTALLED=0
[[ -f /etc/systemd/system/$OTHER.service ]] && OTHER_INSTALLED=1
if [[ -z "$PORT" && -f "$UNIT" ]]; then
  PORT="$(sed -n 's/.*--port \([0-9]*\).*/\1/p' "$UNIT" | head -1)"
fi
if [[ -z "$PORT" ]]; then
  PORT=8000
  [[ $OTHER_INSTALLED == 1 ]] && PORT=8001
fi

for group in dialout gpio; do
  if ! id -nG "$RUN_AS" | tr ' ' '\n' | grep -qx "$group"; then
    case "$group" in
      dialout) why="open the motors' USB serial adapters" ;;
      gpio) why="drive the camera pins" ;;
    esac
    echo "Warning: $RUN_AS is not in the '$group' group, so the service may not be able to $why."
    echo "         Fix with: sudo usermod -aG $group $RUN_AS   (then reboot)"
  fi
done

if [[ $OTHER_INSTALLED == 1 && $HARDWARE == gpio ]]; then
  echo "Note: $OTHER is also installed here. Its camera_1 uses GPIO 14 and 15, the same pins as the"
  echo "      Sony here. Only one of the two can drive them: stop one, or move the Sony pins with"
  echo "      FS_SONY_FOCUS_GPIO / FS_SONY_SHUTTER_GPIO in $ROOT/focus-stacker.env."
fi

UV="$(command -v uv || true)"
[[ -z "$UV" && -x "$HOME/.local/bin/uv" ]] && UV="$HOME/.local/bin/uv"
if [[ -z "$UV" ]]; then
  echo "uv isn't installed. Install it with: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

echo "Installing Python and dependencies…"
(cd "$ROOT" && "$UV" sync)

echo "Writing $UNIT…"
sed -e "s|{{USER}}|$RUN_AS|g" -e "s|{{ROOT}}|$ROOT|g" -e "s|{{HARDWARE}}|$HARDWARE|g" -e "s|{{PORT}}|$PORT|g" \
  "$ROOT/deploy/$NAME.service" | sudo tee "$UNIT" >/dev/null

sudo systemctl daemon-reload
sudo systemctl enable "$NAME"
sudo systemctl restart "$NAME"  # starts it, or picks up code changes if it was already running

sleep 2
if ! systemctl is-active --quiet "$NAME"; then
  echo
  echo "The service didn't stay up. Last log lines:" >&2
  sudo journalctl -u "$NAME" -n 20 --no-pager >&2 || true
  exit 1
fi

cat <<EOF

$NAME is running (camera pins: $HARDWARE) and will start on boot.
  Open:     http://$(hostname).local:$PORT
  Status:   systemctl status $NAME
  Logs:     journalctl -u $NAME -f
  Restart:  sudo systemctl restart $NAME
  Stop:     sudo systemctl stop $NAME
  Remove:   ./deploy/install-service.sh --uninstall
EOF
