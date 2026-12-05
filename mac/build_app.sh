#!/bin/bash
# Builds the download for other Macs: dist/ILTC WEEKLY SCHEDULE.app (Python
# and everything inside it) and dist/ILTC-WEEKLY-SCHEDULE-mac.zip to share.
# Apple Silicon Macs (M1 and later).
#     bash mac/build_app.sh
set -e
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt pyinstaller
# Ship this Mac's time zone, shift times and creator codes as the starting
# settings (not the account list - the app reads that from the site).
mkdir -p build
if [ -f schedule_config.json ]; then
    .venv/bin/python -c 'import json; d = json.load(open("schedule_config.json")); json.dump({k: d[k] for k in ("slots", "codes", "timezone") if k in d}, open("build/starter_config.json", "w"), indent=1)'
fi
rm -rf build/mac "dist/ILTC WEEKLY SCHEDULE" "dist/ILTC WEEKLY SCHEDULE.app" dist/ILTC-WEEKLY-SCHEDULE-mac.zip
.venv/bin/python -m PyInstaller "mac/ILTC WEEKLY SCHEDULE mac.spec" --noconfirm \
    --workpath build/mac --distpath dist
rm -rf "dist/ILTC WEEKLY SCHEDULE"          # the loose copy; the .app is the one
codesign --force --deep --sign - "dist/ILTC WEEKLY SCHEDULE.app"
ditto -c -k --keepParent "dist/ILTC WEEKLY SCHEDULE.app" dist/ILTC-WEEKLY-SCHEDULE-mac.zip
echo "Built dist/ILTC WEEKLY SCHEDULE.app and dist/ILTC-WEEKLY-SCHEDULE-mac.zip"
