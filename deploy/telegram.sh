# Sends messages to the admin on Telegram. Sourced (not run) by alert.sh and auto-deploy.sh,
# which systemd starts with BOT_TOKEN and ALERT_CHAT_ID from /etc/checklist-bot/env.

# telegram_send <file>: sends the file's text to ALERT_CHAT_ID. Returns 1, and says why, if it
# could not. An empty ALERT_CHAT_ID turns messages off: it sends nothing.
telegram_send() {
    case "${ALERT_CHAT_ID:-}" in
        "")
            echo "ALERT_CHAT_ID is not set: Telegram messages are off."
            return 0
            ;;
        *[!0-9]*)
            # Not a group either: alerts show log lines, which can hold other people's lists.
            echo "ALERT_CHAT_ID must be a person's Telegram ID: digits only." >&2
            return 1
            ;;
    esac
    if [ -z "${BOT_TOKEN:-}" ]; then
        echo "BOT_TOKEN is not set: cannot send to Telegram." >&2
        return 1
    fi
    # The URL holds the token, so curl reads it from its config on stdin (printf is a shell
    # builtin), and the message from the file: a command line is readable by every user.
    # --disable, first, makes curl ignore ~/.curlrc, where `verbose` would log the URL. Only
    # errors that may pass are retried: timeouts, Telegram's 429 and 5xx.
    if ! telegram_response=$(printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$BOT_TOKEN" |
        curl --disable --silent --show-error --fail-with-body --max-time 20 \
            --retry 3 --retry-delay 5 --retry-connrefused --config - \
            --data-urlencode "chat_id=$ALERT_CHAT_ID" --data-urlencode "text@$1"); then
        printf 'Could not send to Telegram. Telegram said: %s\n' "$telegram_response" >&2
        return 1
    fi
    printf 'Sent to %s on Telegram.\n' "$ALERT_CHAT_ID"
}
