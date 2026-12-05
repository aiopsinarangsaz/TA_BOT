#!/bin/bash
# Starts the bot in the background if it is not running. Run it by hand or from cron:
#   /bin/bash /home/sharptec/TA_Bot/watchdog.sh >> /home/sharptec/TA_Bot/cron.log 2>&1
# The bot's output goes to bot.log, its process id to bot.pid.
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

running_pid() {
    local pid
    pid="$(cat bot.pid 2> /dev/null)"
    [ -n "$pid" ] && kill -0 "$pid" 2> /dev/null && tr '\0' ' ' < "/proc/$pid/cmdline" 2> /dev/null | grep -q "main.py" && echo "$pid"
}

pid="$(running_pid)"
if [ -n "$pid" ]; then
    echo "$(date '+%F %T') running (pid $pid)"
    exit 0
fi

# started by hand or by an older script without bot.pid? then don't start a second copy
for p in $(pgrep -u "$(id -u)" -f "main.py" 2> /dev/null); do
    if [ "$(readlink "/proc/$p/cwd" 2> /dev/null)" = "$DIR" ]; then
        echo "$p" > bot.pid
        echo "$(date '+%F %T') running (pid $p, found without bot.pid)"
        exit 0
    fi
done

# start a new bot.log when the old one gets big
if [ -f bot.log ] && [ "$(wc -c < bot.log)" -gt 20000000 ]; then
    mv -f bot.log bot.log.1
fi

export PYTHONUNBUFFERED=1 PYTHONUTF8=1 PYTHONIOENCODING=utf-8
nohup "$PY" main.py >> bot.log 2>&1 < /dev/null 9>&- &
echo $! > bot.pid
echo "$(date '+%F %T') started (pid $!)"
