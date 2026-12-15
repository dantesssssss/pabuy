# Deployment

How to run the bot on a Linux server: a systemd service on an Azure virtual machine, deployed
from a git checkout with uv. Written for **Ubuntu Server 24.04 LTS**. uv downloads the
bot's Python 3.12 itself, so the system's Python does not matter.

## 1. What runs where

| What | Where | Owner |
|------|-------|-------|
| Code, a git checkout of `develop`, and its `.venv` | `/opt/checklist-bot` | your admin user |
| Python 3.12, downloaded by uv | `/opt/checklist-bot-python` | your admin user |
| Configuration, with the bot token | `/etc/checklist-bot/env` (mode `600`) | root |
| The SQLite database | `/var/lib/checklist-bot/checklist_bot.db` | `checklist-bot` |
| Backups, daily and before every deploy | `/var/lib/checklist-bot/backups/` | `checklist-bot` |
| The service, the backup job and its timer, the failure alert | `deploy/*.service`, `deploy/*.timer`, installed into `/etc/systemd/system` | root |
| When the bot last crashed, and when that was reported | `/var/lib/checklist-bot-alert/` | `checklist-bot` |
| Logs | the systemd journal: `journalctl -u checklist-bot` | |

The bot runs as `checklist-bot`, a system user that cannot log in. systemd starts it at boot,
restarts it after a crash, and keeps it in a sandbox: the file system is read-only to it
except `/var/lib/checklist-bot`, and it has no privileges. systemd reads the configuration
file before starting the bot, so the bot's user never needs to read it.

Before it starts the bot, the service runs `alembic upgrade head`, so a deploy that adds a
migration needs no extra step. A configuration error stops the bot with exit status 78,
which systemd does not retry, and the journal names the setting. That covers a missing or
malformed setting and a token Telegram rejects at startup. Any other failure is retried
every 10 seconds, including a wrong `DATABASE_URL`, which makes the migration step fail
(§9). Either way, the bot messages you on Telegram (§7).

No port needs to be open for the bot: long polling only makes outgoing HTTPS requests to
`api.telegram.org`.

## 2. Before you start

- **The VM.** Ubuntu Server 24.04 LTS. A B2-size VM is ample: the bot is one process with
  a small SQLite file. You need SSH access as the admin user you chose when creating it
  (`azureuser` below; use yours).
- **Inbound rules.** In the VM's network security group, allow SSH (port 22) only from your
  own IP address, and nothing else.
- **Auto-shutdown.** VMs created from some templates shut down every evening. Check the VM's
  *Auto-shutdown* page in the Azure portal and turn it off, or the bot stops with it.
- **One poller per token.** Only one process may poll a bot token. If you run the bot on your
  computer with the same token, Telegram answers the other one with `409 Conflict`. Stop
  the local bot, or give development its own bot from @BotFather (DEVELOPMENT.md §1).

## 3. First-time setup

Run these on the VM (`ssh azureuser@<vm-public-ip>`), as your admin user.

1. **System packages:** git for the code, sqlite3 for backups.

   ```bash
   sudo apt-get update && sudo apt-get install -y git sqlite3
   ```

2. **uv**, for your admin user, at the version development uses (`uv --version` on your
   computer; 0.13.6 when this was written). That version also builds the bot itself, so a
   deploy downloads no build tool from PyPI.

   ```bash
   curl -LsSf https://astral.sh/uv/0.13.6/install.sh | sh
   source "$HOME/.local/bin/env"
   ```

3. **The service user and the code:**

   ```bash
   sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin checklist-bot
   sudo install -d -o "$USER" -g "$USER" /opt/checklist-bot /opt/checklist-bot-python
   git clone <repository-url> /opt/checklist-bot
   ```

4. **The configuration.** Copy the template, then replace the placeholder token with the
   real one from @BotFather. Use an editor, not `echo`, so the token stays out of your shell
   history.

   ```bash
   sudo install -d -m 700 /etc/checklist-bot
   sudo install -m 600 /opt/checklist-bot/deploy/checklist-bot.env.example /etc/checklist-bot/env
   sudo nano /etc/checklist-bot/env
   ```

   The template already points `DATABASE_URL` into `/var/lib/checklist-bot`, the only place
   the service may write, and sets `ENVIRONMENT=production`. Set `ALERT_CHAT_ID` once the
   bot runs (§7).

5. **Moving data from your computer** (only if you have real lists there). Stop the bot on
   your computer first, then copy its database through your home directory on the VM,
   which other users cannot read (unlike `/tmp`):

   ```bash
   # on your computer, from the project directory
   scp checklist_bot.db azureuser@<vm-public-ip>:
   # on the VM
   sudo install -d -m 700 -o checklist-bot -g checklist-bot /var/lib/checklist-bot
   sudo install -m 600 -o checklist-bot -g checklist-bot ~/checklist_bot.db \
       /var/lib/checklist-bot/checklist_bot.db
   rm ~/checklist_bot.db
   ```

6. **The first deploy.** This installs the dependencies and the systemd units, enables them
   at boot, and starts the bot:

   ```bash
   /opt/checklist-bot/deploy/update.sh
   ```

   The status at the end should say `active (running)`. Send `/start` to the bot in Telegram.

7. **Check the units and their sandbox** (optional):

   ```bash
   systemd-analyze verify /etc/systemd/system/checklist-bot*.service
   systemd-analyze security checklist-bot.service
   ```

## 4. Deploying a new version

Merge the change into `develop`, then:

```bash
ssh azureuser@<vm-public-ip> /opt/checklist-bot/deploy/update.sh
```

`update.sh` backs up the database first; if that fails, it stops with nothing changed. It
then checks out the latest `develop`, installs exactly what `uv.lock` pins, reinstalls the
systemd units, and restarts the bot. The restart runs the migrations, waits for updates
being handled and pending change notices (about ten seconds at most), then starts the new
version. If a later step fails, the script says so and prints the command that goes back.

The shell reads `update.sh` before the checkout, so a deploy runs the steps of the version
already on the server. When a change edits `update.sh` itself, run it a second time to apply
the new steps. The units it installs are whatever `deploy/` holds, so a new unit needs no
second run.

**Rolling back.** `update.sh <commit-or-tag>` deploys that version instead. If the version
you are leaving ran a migration, the older code may not understand the database. Restore the
backup `update.sh` took just before that deploy (§6). Versions older than `deploy/` cannot be
deployed this way.

## 5. Everyday commands

```bash
systemctl status checklist-bot                    # running? since when?
journalctl -u checklist-bot -f                    # follow the log
journalctl -u checklist-bot --since today         # today's log
sudo systemctl restart checklist-bot              # restart, e.g. after changing the configuration
sudo nano /etc/checklist-bot/env                  # change a setting (restart afterwards)
systemctl list-timers checklist-bot-backup.timer  # when the next backup runs
```

## 6. Backups

`checklist-bot-backup.service` copies the database with SQLite's online backup, which is
consistent while the bot writes, waiting up to ten seconds for a write in progress. It
checks the copy with `PRAGMA integrity_check`, compresses it, and deletes backups older than
14 days. The timer runs it every day at about 03:30 UTC. `update.sh` also runs it before
every deploy. A failed backup leaves no file behind and shows as `failed` in
`systemctl status checklist-bot-backup`.

```bash
sudo systemctl start checklist-bot-backup         # take one now
sudo ls -lt /var/lib/checklist-bot/backups        # list them, newest first
journalctl -u checklist-bot-backup                # what each run did
```

**Keep a copy off the VM.** The backups live on the VM's own disk, so they do not survive
losing the VM. Download one now and then, on your computer (the `umask` keeps the copy
readable by you alone):

```bash
ssh azureuser@<vm-public-ip> sudo ls -t /var/lib/checklist-bot/backups | head -n 1
(umask 077 && ssh azureuser@<vm-public-ip> sudo cat /var/lib/checklist-bot/backups/<file> > <file>)
```

**Restoring** a backup replaces everything since it was taken:

```bash
sudo systemctl stop checklist-bot
sudo -u checklist-bot sh -c 'cd /var/lib/checklist-bot &&
    gunzip -c backups/<file> > checklist_bot.db &&
    rm -f checklist_bot.db-journal checklist_bot.db-wal checklist_bot.db-shm'
sudo systemctl start checklist-bot
```

The `rm` removes SQLite's leftover journal files, which would otherwise be applied to the
restored database.

## 7. Failure alerts

When the bot or a backup fails, the bot messages you on Telegram, with the failure and the
last lines of its log. `OnFailure=` in both units starts `checklist-bot-alert@.service`,
which runs `deploy/alert.sh`. That is plain `sh` and `curl`, not the bot's Python, so it
still works when a broken deploy has broken the bot's environment.

The first line says what happened: "exited with status 1", "was killed by signal KILL", or
"failed before it started" when the migration step (`ExecStartPre`) failed. Then:

- **"🚨 … was not restarted. It needs you."** The unit stopped for good: a configuration
  error (exit status 78) or a failed backup. Sent every time.
- **"⚠️ … is being restarted."** The bot crashed and systemd restarts it. systemd reports
  each crash, so a bot stuck crashing (say, a migration that fails on every start) would
  report every ten seconds. The alert is therefore sent once, then every 30 minutes while
  the bot keeps crashing. A crash after 10 minutes without one is new and reported at once.
- If the bot stops for good while a "being restarted" alert is still being sent, systemd
  starts no second alert, so the first one checks again and sends the 🚨 alert as well.

**Turning it on.** Put the Telegram ID of the person to tell in `/etc/checklist-bot/env`.
It must be a person, not a group: the log lines can show other people's lists. That person
must have pressed Start in the bot. The bot already stores the IDs of everyone who used it:

```bash
sudo -u checklist-bot sqlite3 -readonly /var/lib/checklist-bot/checklist_bot.db \
    "select telegram_id, username, first_name from users;"
sudo nano /etc/checklist-bot/env        # ALERT_CHAT_ID=<that number>
```

The alert reads the file each time it runs, so nothing needs restarting. An empty
`ALERT_CHAT_ID` turns alerts off.

**Trying it.** Kill the bot. systemd restarts it within ten seconds, and the "is being
restarted" alert should arrive:

```bash
sudo systemctl kill --signal=SIGKILL checklist-bot
journalctl -u 'checklist-bot-alert@*' -n 5     # what the alert did
```

**What it cannot report:**
- **The VM itself down.** Nothing on it runs, so nothing can tell you.
- **Telegram unreachable from the VM.** Timeouts and Telegram's server errors are retried
  3 times, then the alert is given up and logged. The next failure tries again.
- **A problem with the bot token.** The alert is sent with the same token, so a revoked
  token cannot be reported (you would have revoked it yourself). A token revoked while the
  bot runs does not even count as a failure (§9).

## 8. Security notes

- The bot token exists only in `/etc/checklist-bot/env`, readable by root alone, and in the
  environment of the bot and of the failure alert (the backup job runs without it). It is
  never in the repository, and neither the bot nor the alert logs it or puts it on a
  command line. On a configuration error the bot names the setting, never its value.
- The failure alert runs as the bot's user, with read access to the system journal added
  (the `systemd-journal` group). The bot cannot take over the alert's process to use that
  access: its system call filter blocks `ptrace`, and Ubuntu's default
  `kernel.yama.ptrace_scope=1` blocks writing into another process's memory.
- Whoever can push to `develop` decides what the server runs, as root for the systemd units
  `update.sh` installs. Protect `develop` and tags on GitHub (a ruleset that requires pull
  requests and blocks force pushes and deletion).
- The VM accepts SSH from your IP only, with the key Azure set up. The bot needs no
  inbound ports.
- Ubuntu installs security updates automatically (`unattended-upgrades`). Reboot when
  `/var/run/reboot-required` exists; the bot starts again on its own.

## 9. Troubleshooting

| Symptom | Cause and fix |
|---------|---------------|
| The log repeats `Conflict: terminated by other getUpdates request` | Another process polls with the same token, probably the bot on your computer. Stop it, or use a separate development bot. |
| `systemctl status` shows `failed`, `status=78` | A configuration error. The log names the setting. Fix `/etc/checklist-bot/env`, then `sudo systemctl restart checklist-bot`. |
| The start fails in `ExecStartPre` (`alembic`), retried every 10 seconds | A migration failed, or `DATABASE_URL` is wrong (it must be an absolute path in `/var/lib/checklist-bot`). Fix the setting, or roll back (§4) and restore the pre-deploy backup if needed (§6). |
| The log repeats `TelegramUnauthorizedError` while the service stays `active` | The token was revoked while the bot ran. Put the new token in `/etc/checklist-bot/env` and restart. |
| `update.sh` stops at the backup | Nothing was changed. `journalctl -u checklist-bot-backup` says why; fix it and run `update.sh` again. |
| `update.sh` says `uv: not found` | Open a new SSH session after installing uv, or run `source "$HOME/.local/bin/env"`. |
| `update.sh` says to run it as the admin user | Run it without `sudo`; it calls `sudo` itself where needed. |
| A failure sent no alert | `journalctl -u 'checklist-bot-alert@*'` says why: `ALERT_CHAT_ID` not set, Telegram unreachable, or "chat not found" (that person never pressed Start in the bot). |

## 10. Why systemd and not Docker

The bot is one process with one SQLite file. systemd already restarts it, starts it at boot,
collects its logs and sandboxes it, so a container adds an image build and a daemon without
adding safety. Docker becomes worth it with several services (for example PostgreSQL beside
the bot) or a host that only runs containers.
