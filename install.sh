#!/bin/zsh
# Installs the R2R stock monitor so macOS runs it every 10 minutes in the background.
# Files are copied outside Desktop because macOS blocks background jobs from reading Desktop.
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/Library/Application Support/R2RStockMonitor"
PLIST="$HOME/Library/LaunchAgents/com.shene.r2r-stock-monitor.plist"
PY="$(command -v python3)"

mkdir -p "$DEST" "$HOME/Library/LaunchAgents"
cp "$SRC/r2r_monitor.py" "$SRC/config.json" "$DEST/"
[ -f "$DEST/state.json" ] || { [ -f "$SRC/state.json" ] && cp "$SRC/state.json" "$DEST/"; }

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.shene.r2r-stock-monitor</string>
  <key>ProgramArguments</key><array><string>$PY</string><string>$DEST/r2r_monitor.py</string></array>
  <key>WorkingDirectory</key><string>$DEST</string>
  <key>StartInterval</key><integer>600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$DEST/launchd.out.log</string>
  <key>StandardErrorPath</key><string>$DEST/launchd.err.log</string>
</dict></plist>
EOF

launchctl bootout "gui/$(id -u)/com.shene.r2r-stock-monitor" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. Checks run every 10 minutes. Log: $DEST/monitor.log"
