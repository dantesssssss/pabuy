#!/bin/sh
# Deploy a version of the bot on the server. See docs/DEPLOYMENT.md.
#
#   /opt/checklist-bot/deploy/update.sh            # the latest develop
#   /opt/checklist-bot/deploy/update.sh <commit>   # a given commit or tag, e.g. to roll back
#
# Backs up the database, installs exactly what uv.lock pins and the systemd units, then
# restarts the bot, which runs the migrations before it starts. Run it as the admin user
# who owns /opt/checklist-bot; it uses sudo for systemd.

# All the work happens in main(), so the shell has read the whole script before
# `git checkout` replaces this file with another version of it.
main() {
    set -eu
    app_dir=/opt/checklist-bot
    # The full name, so that a tag called "origin/develop" cannot stand in for the branch.
    ref=${1:-refs/remotes/origin/develop}
    uv=$(command -v uv || echo "$HOME/.local/bin/uv")

    if [ "$(id -u)" -eq 0 ]; then
        echo "Run this as the admin user who owns $app_dir, not as root." >&2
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

    # Every unit in deploy/, so a unit added later is installed without editing this line.
    sudo install -m 644 deploy/*.service deploy/*.timer /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --quiet checklist-bot.service checklist-bot-backup.timer
    sudo systemctl start checklist-bot-backup.timer
    sudo systemctl restart checklist-bot.service

    sleep 5
    systemctl --no-pager --lines=20 status checklist-bot.service
}

main "$@"
exit
