#!/bin/bash
# Sets up ILTC WEEKLY SCHEDULE on a Mac and puts "ILTC WEEKLY SCHEDULE.app"
# in ~/Applications. The app runs the code in this folder, so after a
# `git pull` there is nothing to rebuild. Run it again only if this folder moves.
#     bash mac/make_app.sh
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HOME/Applications/ILTC WEEKLY SCHEDULE.app"

if [ ! -x "$REPO/.venv/bin/python" ]; then
    python3 -m venv "$REPO/.venv"
fi
"$REPO/.venv/bin/pip" install -q --upgrade pip
"$REPO/.venv/bin/pip" install -q -r "$REPO/requirements.txt"

mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>ILTC WEEKLY SCHEDULE</string>
  <key>CFBundleDisplayName</key><string>ILTC WEEKLY SCHEDULE</string>
  <key>CFBundleIdentifier</key><string>com.iltc.weeklyschedule</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
cat > "$APP/Contents/MacOS/launch" <<LAUNCH
#!/bin/bash
exec >> "\$HOME/Library/Logs/ILTC WEEKLY SCHEDULE.log" 2>&1
cd "$REPO"
if [ "\$1" = "--probe" ]; then
    "$REPO/.venv/bin/python" "$REPO/mac/probe.py"; exit
fi
"$REPO/.venv/bin/python" "$REPO/ILTC_WEEKLY_SCHEDULE.py"
LAUNCH
chmod +x "$APP/Contents/MacOS/launch"
codesign --force --sign - "$APP" >/dev/null 2>&1 || true
echo "Made $APP"
