#!/bin/bash
# One-time setup: venv + deps + .env + always-on LaunchAgent.
# Safe to re-run.
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"
echo "Project: $DIR"

echo "==> Python venv + dependencies"
[ -d venv ] || python3 -m venv venv
./venv/bin/pip install --quiet --upgrade pip
./venv/bin/pip install --quiet -r requirements.txt

echo "==> .env"
if [ ! -f .env ]; then
  if [ -f ../tv-script/.env ] && grep -q '^OPENAI_API_KEY=' ../tv-script/.env; then
    KEY=$(grep '^OPENAI_API_KEY=' ../tv-script/.env | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")
    cp .env.sample .env
    grep -v '^OPENAI_API_KEY=' .env > .env.tmp
    { printf 'OPENAI_API_KEY=%s\n' "$KEY"; cat .env.tmp; } > .env
    rm -f .env.tmp
    echo "    created .env (OpenAI key copied from ../tv-script/.env)"
  else
    cp .env.sample .env
    echo "    !! created .env from sample — EDIT IT and set OPENAI_API_KEY"
  fi
else
  echo "    .env already exists — leaving it as-is"
fi

echo "==> folders + property registry"
./venv/bin/python -c "from propmgr import config; config.ensure_dirs(); print('    watch folder:', config.WATCH_DIR)"

echo "==> always-on background service (LaunchAgent)"
LABEL=com.propertymanager.app
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$HOME/Library/LaunchAgents" logs
sed -e "s|__PYTHON__|$DIR/venv/bin/python|g" -e "s|__WORKDIR__|$DIR|g" \
    scripts/com.propertymanager.app.plist.template > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load -w "$PLIST"
echo "    loaded $PLIST"

chmod +x "Property Manager.command" run_all.py run_web.py run_watcher.py tools/process.py 2>/dev/null || true

echo ""
echo "✅ Done — the app is running now and will auto-start at login."
echo "   • Point the scanner's save location to the watch folder above."
echo "   • Open the UI: double-click 'Property Manager.command'"
echo "     (or visit http://127.0.0.1:5000 )"
echo "   • Logs: $DIR/logs/app.log"
echo "   • To remove the service later: scripts/uninstall.sh"
