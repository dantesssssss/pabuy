#!/bin/sh
# Deploy a version of the bot on the server. See docs/DEPLOYMENT.md.
#
#   /opt/checklist-bot/deploy/update.sh            # the latest develop
#   /opt/checklist-bot/deploy/update.sh <commit>   # a given commit or tag, e.g. to roll back
#
# Deploys from GitHub run this too: checklist-bot-deploy.timer runs it for the commit the
# Deploy workflow asked for (deploy/auto-deploy.sh).
#
# Backs up the database, installs exactly what uv.lock pins and the systemd units, then
# restarts the bot, which runs the migrations before it starts. Run it as the admin user
# who owns /opt/checklist-bot; it uses sudo for systemd.

# All the work happens in main(), so the shell has read the whole script before
# `git checkout` replaces this file with another version of it.
main() {
    set -eu
    # The bot's user must read what git and uv write here, whatever umask the caller had.
    umask 022
    app_dir=/opt/checklist-bot
    # The full name, so that a tag called "origin/develop" cannot stand in for the branch.
    ref=${1:-refs/remotes/origin/develop}
    uv=$(command -v uv || echo "$HOME/.local/bin/uv")

    if [ "$(id -u)" -eq 0 ]; then
        echo "Run this as the admin user who owns $app_dir, not as root." >&2
        exit 1
    fi

    # One deploy at a time: one by hand and one from GitHub would check out and install over
    # each other.
    exec 9>/run/lock/checklist-bot-deploy.lock
    # Well within the deploy job's 30-minute limit, so systemd never stops a deploy halfway.
    if ! flock --wait 600 9; then
        echo "Another deploy has been running for 10 minutes; try again later." >&2
        exit 1
    fi

    cd "$app_dir"
    previous=$(git rev-parse --short HEAD)
    git fetch --quiet --prune --tags origin
    if ! target=$(git rev-parse --verify --quiet "$ref^{commit}"); then
        echo "No such version: $ref" >&2
        exit 1
    fi
    if ! git cat-file -e "$target:deploy/checklist-bot.service" 2>/dev/null; then
        echo "$ref is older than deploy/: this script cannot deploy it." >&2
        exit 1
    fi

    # Back up before anything changes: if the backup fails, the deploy stops with the server
    # untouched. (Not on the first deploy, before the backup unit is installed.)
    if systemctl cat checklist-bot-backup.service >/dev/null 2>&1; then
        sudo systemctl start checklist-bot-backup.service
    fi

    trap 'status=$?; [ "$status" -eq 0 ] || echo "The deploy failed; the server may be between versions. Fix the cause and run this again, or go back with: $0 $previous" >&2' EXIT
    git checkout --quiet --detach "$target"
    echo "Deploying $(git log -1 --format='%h %s'), replacing $previous"

    # Only a Python that uv downloads into /opt: a Python under a home directory, which uv
    # might otherwise pick, is hidden from the service (ProtectHome). uv keys its cached build
    # of the bot on pyproject.toml alone, so without --reinstall-package a deploy that changes
    # only code would keep the old code installed.
    UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_INSTALL_DIR=/opt/checklist-bot-python \
        "$uv" sync --frozen --no-dev --no-editable --compile-bytecode \
        --reinstall-package checklist-bot

    # What is running, for the admin dashboard: commit, deploy time (UTC) and subject,
    # separated by tabs (presentation/web/dashboard.py, read_deployed). Git-ignored.
    printf '%s\t%s\t%s\n' "$(git rev-parse --short HEAD)" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        "$(git log -1 --format=%s)" >DEPLOYED

    # Every unit in deploy/, so a unit added later is installed without editing this line.
    sudo install -m 644 deploy/*.service deploy/*.timer /etc/systemd/system/
    # The deploy job runs as this user, whose name only the server knows.
    sudo mkdir -p /etc/systemd/system/checklist-bot-deploy.service.d
    printf '[Service]\nUser=%s\n' "$(id -un)" |
        sudo tee /etc/systemd/system/checklist-bot-deploy.service.d/admin.conf >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl enable --quiet checklist-bot.service checklist-bot-backup.timer \
        checklist-bot-deploy.timer
    sudo systemctl start checklist-bot-backup.timer checklist-bot-deploy.timer
    # Deal search's daily job, if this version has it. Going back to an older version must not
    # leave its timer behind: the older code would take `checklist-bot deals` for the bot and
    # start a second one.
    if [ -e deploy/checklist-bot-deals.timer ]; then
        sudo systemctl enable --quiet --now checklist-bot-deals.timer
    elif [ -e /etc/systemd/system/checklist-bot-deals.timer ]; then
        sudo systemctl disable --quiet --now checklist-bot-deals.timer
        sudo rm -f /etc/systemd/system/checklist-bot-deals.service \
            /etc/systemd/system/checklist-bot-deals.timer
        sudo systemctl daemon-reload
    fi
    sudo systemctl restart checklist-bot.service

    sleep 5
    systemctl --no-pager --lines=20 status checklist-bot.service
}

main "$@"
exit
