#!/bin/sh
python3 main.py &
PID=$!
# Clean shutdown on SIGTERM (supervisor) -> exit 0 so HA doesn't report a crash.
trap 'kill -TERM $PID 2>/dev/null; exit 0' TERM
# Propagate the app's own exit code if it crashes on its own.
wait $PID 2>/dev/null
exit $?
