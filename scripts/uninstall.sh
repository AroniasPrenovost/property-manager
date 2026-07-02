#!/bin/bash
# Stop and remove the always-on service. Leaves your data untouched.
LABEL=com.propertymanager.app
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl unload "$PLIST" 2>/dev/null || true
rm -f "$PLIST"
pkill -f "run_all.py" 2>/dev/null || true
echo "Service removed. Your receipts in data/ and images/ are untouched."
