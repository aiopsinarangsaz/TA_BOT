#!/bin/bash
# Starts the bot in the background if it is not running. Run it by hand or from cron:
#   /bin/bash /home/sharptec/TA_Bot/watchdog.sh >> /home/sharptec/TA_Bot/cron.log 2>&1
# The bot's output goes to bot.log, its process id to bot.pid. If .env.demo exists, a second bot runs
# the demo academy with its own token: demo.log, demo.pid.
# Python comes from $VENV (default: the cPanel virtualenv below), or from .venv in this folder.

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR" || exit 1

VENV="${VENV:-$HOME/virtualenv/bot_app/3.11}"
PY="$VENV/bin/python"
[ -x "$PY" ] || PY="$DIR/.venv/bin/python"
if [ ! -x "$PY" ]; then
    echo "$(date '+%F %T') no python found ($VENV/bin/python or .venv/bin/python)"
    exit 1
fi

# keep cron.log small: one line per run adds up
if [ -f cron.log ] && [ "$(wc -c < cron.log)" -gt 1000000 ]; then
    tail -n 2000 cron.log > cron.log.tmp && cat cron.log.tmp > cron.log && rm -f cron.log.tmp
fi

# two cron runs at the same moment must not start two bots
if command -v flock > /dev/null; then
    exec 9> "$DIR/.watchdog.lock"
    flock -n 9 || exit 0
fi

# running_pid PIDFILE MODE: the pid in PIDFILE if that process is alive and is our bot of that MODE
running_pid() {
    local pid cmd
    pid="$(cat "$1" 2> /dev/null)"
    [ -n "$pid" ] && kill -0 "$pid" 2> /dev/null || return 0
    cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2> /dev/null)"
    case "$2:$cmd" in
        demo:*"main.py demo"*) echo "$pid" ;;
        main:*"main.py demo"*) ;;
        main:*main.py*) echo "$pid" ;;
    esac
}

# start_bot MODE PIDFILE LOGFILE
start_bot() {
    local mode="$1" pidfile="$2" log="$3" pid p cmd
    pid="$(running_pid "$pidfile" "$mode")"
    if [ -n "$pid" ]; then
        echo "$(date '+%F %T') $mode running (pid $pid)"
        return
    fi
    # started by hand or by an older script without a pid file? then don't start a second copy
    for p in $(pgrep -u "$(id -u)" -f "main.py" 2> /dev/null); do
        [ "$(readlink "/proc/$p/cwd" 2> /dev/null)" = "$DIR" ] || continue
        echo "$p" > "$pidfile.check"
        if [ -n "$(running_pid "$pidfile.check" "$mode")" ]; then
            mv -f "$pidfile.check" "$pidfile"
            echo "$(date '+%F %T') $mode running (pid $p, found without $pidfile)"
            return
        fi
    done
    rm -f "$pidfile.check"
    # start a new log when the old one gets big
    if [ -f "$log" ] && [ "$(wc -c < "$log")" -gt 20000000 ]; then
        mv -f "$log" "$log.1"
    fi
    if [ "$mode" = demo ]; then
        # demo: its own token and database from .env.demo, the rest from .env
        ( set -a; . "$DIR/.env.demo"; set +a
          nohup "$PY" main.py demo >> "$log" 2>&1 < /dev/null 9>&- & echo $! > "$pidfile" )
    else
        nohup "$PY" main.py >> "$log" 2>&1 < /dev/null 9>&- &
        echo $! > "$pidfile"
    fi
    echo "$(date '+%F %T') $mode started (pid $(cat "$pidfile"))"
}

export PYTHONUNBUFFERED=1 PYTHONUTF8=1 PYTHONIOENCODING=utf-8
start_bot main bot.pid bot.log
# the demo bot runs next to the real one only when .env.demo exists (setup_server.sh demo writes it)
if [ -f "$DIR/.env.demo" ]; then
    start_bot demo demo.pid demo.log
fi
