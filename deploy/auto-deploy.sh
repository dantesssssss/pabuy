#!/bin/sh
# Deploy what GitHub's Deploy workflow asked for, then say so on Telegram. Run every 90 seconds
# by checklist-bot-deploy.timer, as the admin user who owns /opt/checklist-bot (update.sh sets
# that up). See docs/DEPLOYMENT.md §4.
#
# Once its checks pass, the Deploy workflow creates a GitHub deployment of the commit (task
# deploy:server, environment production). This deploys the newest one, if it is newer than the
# last one handled. Only a failed deploy fails this job, and so alerts. A problem before a
# deploy starts (GitHub out of reach, setup not finished) is logged, and the next check tries
# again: an alert every 90 seconds would help nobody.

# All the work happens in main(), so the shell has read the whole script before update.sh
# checks out another version of it.
main() {
    set -eu
    app_dir=${APP_DIR:-/opt/checklist-bot}
    state_dir=${STATE_DIR:-/var/lib/checklist-bot-deploy}
    . "$(dirname "$0")/telegram.sh"

    if [ "$(id -u)" -eq 0 ]; then
        echo "Running as root: deploys from GitHub start once update.sh has set the user."
        exit 0
    fi

    if [ ! -e "$state_dir/repository" ]; then
        start_following
        exit 0
    fi
    # By the repository's ID, which stays with it: its name could pass to someone else.
    repository=$(cat "$state_dir/repository")
    latest=$(newest_deployment) || unreachable
    id=${latest%% *}
    commit=${latest#* }
    # Only newer: deleting the newest deployment on GitHub must not bring an older one back.
    if [ -z "$latest" ] || [ "$id" -le "$(cat "$state_dir/deployment")" ]; then
        exit 0
    fi

    git -C "$app_dir" -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 \
        fetch --quiet --prune --tags origin || unreachable
    # Written before deploying, so a deploy that fails is reported once, not retried at every
    # check. Pressing Deploy again asks again.
    printf '%s\n' "$id" >"$state_dir/deployment"
    echo "Deployment $id asks for $commit: deploying it."
    env -u BOT_TOKEN -u GEMINI_API_KEY "$app_dir/deploy/update.sh" "$commit"

    message=$(mktemp)
    trap 'rm -f "$message"' EXIT
    printf '✅ Deployed on %s: %s' "$(uname -n)" \
        "$(git -C "$app_dir" log -1 --format='%h %s' "$commit")" >"$message"
    # The deploy worked even if Telegram cannot hear about it.
    telegram_send "$message" || true
}

# The first check on a server: remembers which repository to follow, by ID, and the newest
# deployment, without deploying it. A new server never replaces what was just deployed by hand
# with an older release.
start_following() {
    origin=$(git -C "$app_dir" remote get-url origin) || {
        echo "No git checkout with an origin in $app_dir: deploys from GitHub are off." >&2
        exit 0
    }
    case "$origin" in
        https://github.com/*/*) name=${origin#https://github.com/} ;;
        *)
            # The URL is not printed: it could hold a password.
            echo "origin is not an https://github.com/ URL: deploys from GitHub are off." >&2
            exit 0
            ;;
    esac
    repository=$(github "repos/${name%.git}" | python3 -I -c "$READ_GITHUB" repository) ||
        unreachable
    latest=$(newest_deployment) || unreachable
    mkdir -p "$state_dir"
    printf '%s\n' "$repository" >"$state_dir/repository"
    printf '%s\n' "${latest%% *}" | sed 's/^$/0/' >"$state_dir/deployment"
    echo "Following deploys from GitHub for ${name%.git} (repository $repository) from now on."
}

# Prints "<id> <commit>" for the newest deployment from the Deploy workflow, or nothing. Jobs
# that name an environment also make deployments, with task "deploy", a pull request's from a
# fork too. Only the Deploy workflow, or someone with write access through the API, makes them
# with task deploy:server.
newest_deployment() {
    github "repositories/$repository/deployments?task=deploy:server&environment=production&per_page=1" |
        python3 -I -c "$READ_GITHUB" deployment
}

# GitHub's REST API, without a login: 60 requests an hour, the timer makes 40. --disable comes
# first so that curl ignores the admin's ~/.curlrc.
github() {
    curl --disable --silent --show-error --fail --location --max-time 20 \
        --header "Accept: application/vnd.github+json" "https://api.github.com/$1"
}

unreachable() {
    echo "Could not reach GitHub; trying again at the next check." >&2
    exit 0
}

# Reads GitHub's answer on stdin, checks it, and prints what the script needs: a repository's
# ID, or "<id> <commit>" for the newest deployment in a list (nothing for an empty list).
READ_GITHUB='
import json, re, sys

answer = json.load(sys.stdin)
if sys.argv[1] == "repository":
    if not isinstance(answer.get("id"), int):
        sys.exit("GitHub sent a repository without an ID")
    print(answer["id"])
elif answer:
    newest = answer[0]
    if not isinstance(newest.get("id"), int) or not re.fullmatch("[0-9a-f]{40}", newest.get("sha", "")):
        sys.exit("GitHub sent a deployment without an ID or a commit")
    print(newest["id"], newest["sha"])
'

main "$@"
exit
