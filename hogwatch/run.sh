#!/bin/sh
python main.py &
PID=$!
trap 'kill -TERM $PID' TERM
wait $PID
exit 0