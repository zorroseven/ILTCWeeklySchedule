#!/bin/bash
# bash mac/run_probe.sh [worker args...] - runs mac/probe.py through the app
# (so it has the app's permissions) and waits for it to finish.
cd "$(dirname "$0")"
rm -rf probe-out
if [ $# -gt 0 ]; then
    python3 -c 'import json,sys; json.dump(sys.argv[1:], open("probe-cmd.json","w"))' "$@"
fi
open -W ~/Applications/"ILTC WEEKLY SCHEDULE.app" --args --probe
cat probe-out/worker.txt probe-out/error.txt 2>/dev/null
