#!/bin/sh
# Tell the admin on Telegram that a unit failed. Run by checklist-bot-alert@.service, which
# systemd starts through OnFailure= whenever the bot or its backup fails, including each
# crash after which systemd restarts the bot. See docs/DEPLOYMENT.md §7.
#
# Plain sh and curl, not the bot's Python: it must work when a broken deploy has broken the
# bot's virtual environment.
#
#   alert.sh <unit>     # with BOT_TOKEN and ALERT_CHAT_ID in the environment
set -eu
umask 077

unit=${1:?usage: alert.sh <unit>}
# A bot that keeps crashing is reported again after this many minutes, not on every restart.
REPEAT_MINUTES=30
# A crash this long after the previous one is a new problem, reported at once.
QUIET_MINUTES=10
STATE_DIR=${STATE_DIR:-/var/lib/checklist-bot-alert}
LOG_LINES=12

case "${ALERT_CHAT_ID:-}" in
    "")
        echo "ALERT_CHAT_ID is not set: alerts are off."
        exit 0
        ;;
    *[!0-9]*)
        # Not a group either: the log lines can hold other people's lists.
        echo "ALERT_CHAT_ID must be a person's Telegram ID: digits only." >&2
        exit 1
        ;;
esac
if [ -z "${BOT_TOKEN:-}" ]; then
    echo "BOT_TOKEN is not set: cannot send the alert." >&2
    exit 1
fi

host=$(uname -n)
message=$(mktemp)
trap 'rm -f "$message"' EXIT

show() {
    systemctl show "$unit" --property="$1" --value
}

# What happened to the unit's main process. ExecMainCode is 1 if it exited, 2 or 3 if a signal
# killed it, and 0 if it never ran: a failed ExecStartPre (the migration) or a start timeout.
what_happened() {
    status=$(show ExecMainStatus)
    case "$(show ExecMainCode)" in
        1) echo "exited with status $status" ;;
        2 | 3) echo "was killed by signal $(kill -l "$status" 2>/dev/null || echo "$status")" ;;
        *) echo "failed before it started ($(show Result))" ;;
    esac
}

# Sends $1, followed by the unit's last log lines and where to read more.
send() {
    # Each line is cut short so the message stays under Telegram's 4096 characters; iconv
    # drops a character that the cut split in half.
    logs=$(journalctl --unit="$unit" --lines="$LOG_LINES" --output=cat --no-pager 2>&1 |
        cut -c1-250 | iconv -f UTF-8 -t UTF-8 -c) || true
    printf '%s\n\nLast log lines:\n%s\n\nMore with: journalctl -u %s' "$1" "$logs" "$unit" >"$message"
    # The URL holds the token, so curl reads it from its config on stdin (printf is a shell
    # builtin), and the message from a file: a command line is readable by every user. Only
    # errors that may pass are retried: timeouts, Telegram's 429 and 5xx.
    if ! response=$(printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$BOT_TOKEN" |
        curl --silent --show-error --fail-with-body --max-time 20 \
            --retry 3 --retry-delay 5 --retry-connrefused --config - \
            --data-urlencode "chat_id=$ALERT_CHAT_ID" --data-urlencode "text@$message"); then
        printf 'Could not send the alert. Telegram said: %s\n' "$response" >&2
        return 1
    fi
    printf 'Alert about %s sent to %s.\n' "$unit" "$ALERT_CHAT_ID"
}

stopped_for_good() {
    send "🚨 $unit on $host $(what_happened) and was not restarted. It needs you."
}

if [ "$(show ActiveState)" = failed ]; then
    stopped_for_good
    exit
fi

# systemd is restarting the unit. A crash loop is reported once, then every REPEAT_MINUTES;
# a crash after QUIET_MINUTES without one is reported at once.
recent() {
    [ -n "$(find "$1" -mmin "-$2" 2>/dev/null)" ]
}
mkdir -p "$STATE_DIR"
sent="$STATE_DIR/$unit.sent"
crashed="$STATE_DIR/$unit.crashed"
if recent "$sent" "$REPEAT_MINUTES" && recent "$crashed" "$QUIET_MINUTES"; then
    touch "$crashed"
    printf '%s keeps failing and was reported less than %s minutes ago: not sending.\n' \
        "$unit" "$REPEAT_MINUTES"
    exit 0
fi
touch "$crashed"
send "⚠️ $unit on $host $(what_happened) and is being restarted. If it keeps failing, you hear again in $REPEAT_MINUTES minutes."
touch "$sent"

# A failure while this ran started no alert of its own: systemd folds the start into this run.
# So a unit that has meanwhile stopped for good is reported here.
if [ "$(show ActiveState)" = failed ]; then
    stopped_for_good
fi
