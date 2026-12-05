#!/bin/bash
# Puts this bot in place of the old one on the Linux host (cPanel account).
#
#   bash setup_server.sh prepare   install packages into the venv, write .env from the old bot's .env,
#                                  create the database, bring over the old bot's groups and staff,
#                                  check Telegram. The old bot keeps running.
#   bash setup_server.sh switch    stop the old bot, keep its folder as TA_Bot_old_<date>, move this
#                                  folder to TA_Bot and start it with watchdog.sh. The cron line stays.
#
# Paths can be changed with OLD=... and VENV=... in front of the command.

set -u
NEW="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OLD="${OLD:-$HOME/TA_Bot}"
VENV="${VENV:-$HOME/virtualenv/bot_app/3.11}"
PY="$VENV/bin/python"

say() { echo; echo "==> $*"; }
die() { echo; echo "XX  $*"; exit 1; }

# settings taken from the old bot's .env when they are there
COPY_KEYS="BOT_TOKEN ADMIN_IDS BOT_USERNAME TIMEZONE TELEGRAM_PROXY TELEGRAM_API_BASE LLM_PROVIDERS
GROQ_API_KEYS GROQ_API_KEY TEXT_MODELS VISION_MODELS AUDIO_MODELS LLM_PROXY EXTRA_PROVIDERS_JSON"

env_value() {  # env_value FILE KEY -> raw value after the first '=' (empty if missing)
    [ -f "$1" ] || return 0
    sed -e 's/\r$//' -e '1s/^\xEF\xBB\xBF//' "$1" | grep -E "^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=" \
        | tail -n 1 | sed -E "s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=[[:space:]]*//"
}

write_env() {
    local old_env="$OLD/.env" out="$NEW/.env.server" key val copied=""
    [ -f "$old_env" ] || echo "    no .env in $OLD; BOT_TOKEN and ADMIN_IDS must be filled in by hand"
    {
        echo "# written by setup_server.sh on $(date '+%F %T'), values from $old_env"
        while IFS= read -r line; do
            key="${line%%=*}"
            if [[ "$line" =~ ^[A-Z_]+= ]] && [[ " $(echo $COPY_KEYS) " == *" $key "* ]]; then
                val="$(env_value "$old_env" "$key")"
                if [ "$key" = "ADMIN_IDS" ] && [ -z "$val" ]; then
                    val="$(env_value "$old_env" ADMIN_ID)"
                fi
                if [ -n "$val" ]; then
                    echo "$key=$val"
                    copied="$copied $key"
                    continue
                fi
            fi
            if [[ "$line" == DATA_DIR=* ]]; then
                echo "DATA_DIR=data"
                continue
            fi
            echo "$line"
        done < "$NEW/.env.example"
        for key in GROQ_API_KEY EXTRA_PROVIDERS_JSON; do
            val="$(env_value "$old_env" "$key")"
            if [ -n "$val" ] && ! grep -q "^$key=" "$NEW/.env.example"; then
                echo "$key=$val"
                copied="$copied $key"
            fi
        done
    } > "$out"
    chmod 600 "$out"
    mv -f "$out" "$NEW/.env"
    echo "    .env written; copied from the old bot:${copied:- nothing}"
    # .env is tracked in git; keep the server's copy out of git pull
    if [ -d "$NEW/.git" ] && command -v git > /dev/null; then
        git -C "$NEW" update-index --skip-worktree .env 2> /dev/null || true
    fi
}

prepare() {
    [ "$NEW" != "$OLD" ] || die "run prepare from the new folder (e.g. ~/TA_Bot_new), not from $OLD"
    [ -x "$PY" ] || die "no python at $PY (set VENV=...)"
    "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "python 3.10 or newer is needed"
    cd "$NEW" || exit 1
    chmod +x watchdog.sh setup_server.sh 2> /dev/null
    export PYTHONUTF8=1 PYTHONIOENCODING=utf-8

    say "packages ($("$PY" --version 2>&1), $VENV)"
    "$PY" -m pip install -q --disable-pip-version-check -r requirements.txt || die "pip install failed"
    echo "    ok"

    say "settings"
    if [ -f .env ] && grep -q "^# written by setup_server.sh" .env; then
        echo "    .env already written earlier, kept (delete it to write it again)"
    else
        write_env
    fi

    say "database"
    "$PY" manage.py init || die "database init failed"
    if [ -f "$OLD/data/state.json" ] || [ -f "$OLD/data/teachers.json" ]; then
        "$PY" manage.py import-old "$OLD/data"
    else
        echo "    no state.json / teachers.json in $OLD/data, nothing to bring over"
    fi

    say "telegram"
    "$PY" manage.py check-telegram
    "$PY" manage.py admin-invite

    say "language model"
    timeout 120 "$PY" manage.py check-llm

    echo
    echo "Ready. To stop the old bot and start this one in its place:"
    echo "    bash $NEW/setup_server.sh switch"
}

bot_pids() {  # python main.py processes running from folder $1
    local dir p
    dir="$(cd "$1" 2> /dev/null && pwd -P)" || return 0
    for p in $(pgrep -u "$(id -u)" -f "main.py" 2> /dev/null); do
        case "$(readlink "/proc/$p/cwd" 2> /dev/null)" in
            "$dir"|"$dir"/*) echo "$p" ;;
            *) tr '\0' ' ' < "/proc/$p/cmdline" 2> /dev/null | grep -q "$dir/main.py" && echo "$p" ;;
        esac
    done
    p="$(cat "$1/bot.pid" 2> /dev/null)"
    [ -n "$p" ] && kill -0 "$p" 2> /dev/null && tr '\0' ' ' < "/proc/$p/cmdline" 2> /dev/null | grep -q "main.py" && echo "$p"
}

switch() {
    [ "$NEW" != "$OLD" ] || die "run switch from the new folder, not from $OLD"
    [ -f "$NEW/.env" ] && [ -n "$(env_value "$NEW/.env" BOT_TOKEN)" ] || die "BOT_TOKEN is empty in $NEW/.env"
    [ -x "$PY" ] || die "no python at $PY"
    local backup pids p i left
    backup="${OLD}_old_$(date +%Y%m%d_%H%M)"

    say "stopping the old bot"
    pids=""
    if [ -d "$OLD" ]; then
        pids="$(bot_pids "$OLD" | sort -u | tr '\n' ' ')"
    fi
    if [ -n "${pids// /}" ]; then
        echo "    pids: $pids"
        kill $pids 2> /dev/null
    else
        echo "    no running bot found in $OLD"
    fi

    say "moving folders"
    if [ -d "$OLD" ]; then
        mv "$OLD" "$backup" || die "could not rename $OLD"
        echo "    $OLD -> $backup"
    fi
    mv "$NEW" "$OLD" || die "could not move $NEW to $OLD"
    echo "    $NEW -> $OLD"
    # the old cron log keeps its history in the new folder
    [ -f "$backup/cron.log" ] && cp "$backup/cron.log" "$OLD/cron.log"

    if [ -n "${pids// /}" ]; then
        for i in $(seq 1 20); do
            left=""
            for p in $pids; do kill -0 "$p" 2> /dev/null && left="$left $p"; done
            [ -z "$left" ] && break
            sleep 1
        done
        if [ -n "$left" ]; then
            echo "    still running after 20s, killing:$left"
            kill -9 $left 2> /dev/null
        fi
        echo "    old bot stopped"
    fi

    say "starting"
    bash "$OLD/watchdog.sh" | tee -a "$OLD/cron.log"
    sleep 15
    tail -n 15 "$OLD/bot.log"
    if [ -d "$backup" ]; then
        left="$(bot_pids "$backup" | sort -u | tr '\n' ' ')"
        if [ -n "${left// /}" ]; then
            echo
            echo "!!  the old bot started again from $backup (pid $left). Something else restarts it,"
            echo "    a screen session or another cron line. Check: screen -ls ; crontab -l"
        fi
    fi
    echo
    echo "Done. Old folder: $backup"
    echo "To go back:"
    echo "    kill \$(cat $OLD/bot.pid); mv $OLD ${OLD}_new; mv $backup $OLD; bash $OLD/watchdog.sh"
}

case "${1:-}" in
    prepare) prepare ;;
    switch) switch ;;
    *) sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
