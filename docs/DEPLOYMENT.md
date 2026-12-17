# Deployment

How to run the bot on a Linux server: a systemd service on an Azure virtual machine, deployed
from a git checkout with uv, at the press of a button on GitHub. Written for **Ubuntu Server
24.04 LTS**. uv downloads the bot's Python 3.12 itself; the system's `python3`, which Ubuntu
Server always has, only reads GitHub's answers for deploys from GitHub.

## 1. What runs where

| What | Where | Owner |
|------|-------|-------|
| Code, a git checkout of the deployed version, its `.venv`, and `DEPLOYED` (the version, for the admin dashboard) | `/opt/checklist-bot` | your admin user |
| Python 3.12, downloaded by uv | `/opt/checklist-bot-python` | your admin user |
| Configuration, with the bot token | `/etc/checklist-bot/env` (mode `600`) | root |
| The SQLite database | `/var/lib/checklist-bot/checklist_bot.db` | `checklist-bot` |
| Backups, daily and before every deploy | `/var/lib/checklist-bot/backups/` | `checklist-bot` |
| The service, the backup, deploy and deals jobs and their timers, the failure alert | `deploy/*.service`, `deploy/*.timer`, installed into `/etc/systemd/system` | root |
| When the bot last crashed, and when that was reported | `/var/lib/checklist-bot-alert/` | `checklist-bot` |
| The GitHub repository to deploy from (its ID), and the last deploy request handled | `/var/lib/checklist-bot-deploy/` | your admin user |
| Caddy, the admin dashboard's HTTPS front (optional, §3 step 9) | `/etc/caddy/Caddyfile`, the `caddy` service | root |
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

The bot needs no open port: long polling only makes outgoing HTTPS requests to
`api.telegram.org` (and, with deal search on, `generativelanguage.googleapis.com`), and
deploys are fetched from GitHub, never pushed to the server (§4). The bot's health page
listens on `127.0.0.1:8080`, inside the VM only, for Azure's health check (§3, step 8).
Only the optional admin dashboard (§3, step 9) needs ports 80 and 443, for Caddy, which
passes its requests to the bot on `127.0.0.1:8081`.

**Deal search.** Every day at about 09:30 and again at 12:00 Polish time
`checklist-bot-deals.timer` runs `checklist-bot deals` once, as the bot's user and in the
same sandbox. It reads the new leaflets of Lidl, Biedronka, Auchan, Rossmann and Hebe from
`www.gazetkowo.pl` (page images from `cdn1.promotons.com`), has Gemini read their grocery
offers (`generativelanguage.googleapis.com`), stores them in the same database, matches the
shopping lists that changed with them, messages their members about new deals through the
bot's token (`api.telegram.org`), and exits. Members hear of new deals from noon: the
morning run logs "New-deal messages wait for the run at noon" and leaves them to the noon
run, which also goes on with whatever Gemini was too busy for in the morning. A morning run
still going at noon (a long first import) takes the noon run's place and sends them itself.
It needs `GEMINI_API_KEY`; without one it logs "Deal search is off" and does nothing. A
missed run (the VM was off) runs at the next boot. If a store, a leaflet or a list cannot be
done, the job still does the rest, then fails, which sends an alert (§7). Two Gemini
troubles are not failures, as they pass on their own: running out of the free tier's daily
quota (on every key, when `GEMINI_API_KEY` lists several: the next is used when one runs
out), and Gemini answering that it is overloaded ("high demand") through every retry. What
they leave undone waits for the next run, and the log says so. The time follows the quota:
Google starts each day's quota at midnight Pacific time, 09:00 in Poland, so a run at 09:30
has a whole day's. The bot uses the same key to match a list when someone opens its Deals
screen, and logs "deal search on" when it starts.

## 2. Before you start

- **The VM.** Ubuntu Server 24.04 LTS. A B2-size VM is enough, but its 1 GB of memory is
  tight: the bot and the morning's leaflet import use about 190 MB each, most of it
  aiogram. Give it a swap file and turn off fwupd (§3, step 1); without them it ran out of
  memory and froze. You need SSH access as the admin user you chose when creating it
  (`azureuser` below; use yours). Deploys from GitHub need that user to have `sudo` without
  a password, which Azure sets up for a VM created with an SSH key.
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

   Then a 2 GB swap file, so that running short of memory slows things down instead of
   killing processes or freezing the VM, and no fwupd: it updates firmware, which Azure
   does for its VMs itself, and takes about 180 MB while it runs.

   ```bash
   sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
   sudo mkswap /swapfile && sudo swapon /swapfile
   echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
   sudo systemctl disable --now fwupd-refresh.timer
   sudo systemctl mask --now fwupd.service fwupd-refresh.service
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
   git clone https://github.com/<owner>/<repository>.git /opt/checklist-bot
   ```

   Use the `https://github.com/` URL: deploys from GitHub need it.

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
   bot runs (§7). For deal search, set `GEMINI_API_KEY` to a key from
   <https://aistudio.google.com/apikey> (the free tier is enough), or leave it empty. More
   quota: several keys of different Google projects, separated by commas, free ones first,
   as they are used in order.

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
   at boot, and starts the bot and the timers for backups and deploys from GitHub:

   ```bash
   /opt/checklist-bot/deploy/update.sh
   ```

   The status at the end should say `active (running)`. Send `/start` to the bot in Telegram.

7. **Check the units and their sandbox** (optional):

   ```bash
   systemd-analyze verify /etc/systemd/system/checklist-bot*.service
   systemd-analyze security checklist-bot.service
   ```

8. **Azure's health state** (optional). The VM's *Health state* in the portal comes from the
   Application Health extension, which asks a web page on the VM every few seconds. The
   bot serves one at `http://127.0.0.1:8080/health` (`HEALTH_PORT`, set by the unit): 200
   while Telegram answers its polls, 503 when it has not for two minutes (Telegram out of
   reach, a revoked token), and nothing at all when the bot is down. From your computer,
   with the Azure CLI, point the extension at it (otherwise it asks a port where nothing
   listens, such as 80, and the VM shows *Unhealthy*). Keep version 1.0, binary health
   states: 2.0 wants a JSON answer and would show *Unknown*.

   ```bash
   az vm extension set -g <group> --vm-name <vm> \
     --publisher Microsoft.ManagedServices --name ApplicationHealthLinux --version 1.0 \
     --extension-instance-name HealthExtension \
     --settings '{"protocol": "http", "port": 8080, "requestPath": "/health", "intervalInSeconds": 5, "numberOfProbes": 1}'
   ```

9. **The admin dashboard** (optional). A Telegram Mini App for the admin (`ALERT_CHAT_ID`)
   with usage totals and the bot's health. The bot serves it on `127.0.0.1:8081`
   (`DASHBOARD_PORT`, set by the unit); Telegram opens only https:// addresses, so Caddy
   gives it one, with a free Let's Encrypt certificate it renews itself.

   1. A free web address for the VM's static public IP, from your computer. Pick a label
      that is not easy to guess; the address is not a secret, but nothing shows without
      Telegram's sign-in either way:

      ```bash
      az network public-ip update -g <group> -n <public-ip> --dns-name <label>
      # → <label>.<region>.cloudapp.azure.com
      ```

   2. Let ports 80 (certificate checks) and 443 in, in the VM's network security group,
      and in `ufw` if it is on (`sudo ufw status`).
   3. Install Caddy from its own package repository
      ([caddyserver.com/docs/install](https://caddyserver.com/docs/install), "Debian, Ubuntu"),
      then replace `/etc/caddy/Caddyfile` with your address and the bot's port, and reload:

      ```text
      <label>.<region>.cloudapp.azure.com {
          reverse_proxy 127.0.0.1:8081
      }
      ```

      ```bash
      sudo systemctl reload caddy
      journalctl -u caddy -n 20     # "certificate obtained successfully"
      ```

   4. Add the address to `/etc/checklist-bot/env` and restart the bot:

      ```bash
      echo 'DASHBOARD_URL=https://<label>.<region>.cloudapp.azure.com/' | sudo tee -a /etc/checklist-bot/env
      sudo systemctl restart checklist-bot
      journalctl -u checklist-bot -n 5   # "... dashboard on port 8081"
      ```

   The admin's `/settings` now has **📊 Dashboard**, and their menu button opens it. Without
   Telegram's sign-in, `curl https://<address>/api/overview` answers 401.

## 4. Deploying a new version

**From GitHub, the usual way.** Open the repository's **Actions** tab, choose **Deploy**, and
press **Run workflow**. Under *Use workflow from* pick what to deploy, normally `develop`, or
a tag. Pushing a tag that starts with `v` deploys that tag too:

```bash
git tag v1.2.0 && git push origin v1.2.0
```

The Deploy workflow (`.github/workflows/deploy.yml`) runs the checks first: ruff, mypy and
pytest (`.github/workflows/ci.yml`, which for now runs only here, not on pull requests). If
they pass, it creates a GitHub
*deployment* of that commit, a request listed under **Deployments** on the repository's page.
On the server, `checklist-bot-deploy.timer` asks GitHub every 90 seconds for the newest one.
When there is a new one, `deploy/auto-deploy.sh` runs `update.sh` for its commit and the bot
messages you "✅ Deployed on <server>: <commit>". A failed deploy sends the usual alert (§7)
with `update.sh`'s output. GitHub never connects to the server and stores no key or address
for it.

- Each request is deployed once, and only if it is newer than the last one handled. A
  failed one is not retried at every check: fix the cause, then press **Deploy** again.
- A new server starts with the requests made after its first deploy, so it never replaces
  what you deployed by hand with an older release. At that first check it also notes the
  repository's ID, and from then on follows that repository even if its name changes.
- Only a deploy that starts and fails sends an alert. A problem before one starts, such as
  GitHub out of reach, is logged and the next check tries again (§9).
- A version you deploy by hand stays until you press **Deploy** next.
- One deploy runs at a time: `update.sh` waits for one already running.

**By hand, on the server:**

```bash
ssh azureuser@<vm-public-ip> /opt/checklist-bot/deploy/update.sh            # latest develop
ssh azureuser@<vm-public-ip> /opt/checklist-bot/deploy/update.sh <commit>   # that version
ssh azureuser@<vm-public-ip> /opt/checklist-bot/deploy/update.sh HEAD       # again
```

`update.sh` backs up the database first; if that fails, it stops with nothing changed. It
then checks out the version, installs exactly what `uv.lock` pins, reinstalls the
systemd units, and restarts the bot. The restart runs the migrations, waits for updates
being handled and pending change notices (about ten seconds at most), then starts the new
version. If a later step fails, the script says so and prints the command that goes back.

The shell reads `update.sh` before the checkout, so a deploy, from GitHub too, runs the
steps of the version already on the server. When a change edits `update.sh` itself, run
`update.sh HEAD` by hand afterwards: it deploys the same version again, with the new steps. The units it installs are whatever
`deploy/` holds, so a new unit needs no second run. Going back to a version without deal
search removes its daily job.

**Rolling back.** Run **Deploy** from an older tag: *Use workflow from* lists the tags. By
hand, `update.sh <commit-or-tag>` does the same. If the version
you are leaving ran a migration, the older code may not understand the database. Restore the
backup `update.sh` took just before that deploy (§6). GitHub can only deploy versions that
contain the Deploy workflow, and `update.sh` only versions that contain `deploy/`.

## 5. Everyday commands

```bash
systemctl status checklist-bot                    # running? since when?
journalctl -u checklist-bot -f                    # follow the log
journalctl -u checklist-bot --since today         # today's log
journalctl -u checklist-bot-deploy -n 30          # the last deploys from GitHub
journalctl -u checklist-bot-deals --since today   # what this morning's leaflet import did
sudo systemctl start checklist-bot-deals          # import new leaflets now (waits until done)
sudo systemctl restart checklist-bot              # restart, e.g. after changing the configuration
sudo nano /etc/checklist-bot/env                  # change a setting (restart afterwards)
systemctl list-timers checklist-bot-backup.timer  # when the next backup runs
systemctl list-timers checklist-bot-deals.timer   # when the next leaflet import runs
curl -s localhost:8080/health                     # "ok" while the bot hears from Telegram
```

To turn deal search on later, set `GEMINI_API_KEY` in `/etc/checklist-bot/env` and
restart the bot, which then shows the 🏷 buttons. The next morning's run reads every
current leaflet, a few hundred Gemini requests. On the free tier that can take two or three
mornings, as each stops at the daily quota. To start it at once, run
`sudo systemctl start checklist-bot-deals`.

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

When the bot, a backup, a deploy from GitHub or the leaflet import fails, the bot messages you on Telegram, with
the failure and the last lines of its log. `OnFailure=` in those units starts
`checklist-bot-alert@.service`, which runs `deploy/alert.sh`. That is plain `sh` and `curl`, not the bot's Python, so it
still works when a broken deploy has broken the bot's environment.

The first line says what happened: "exited with status 1", "was killed by signal KILL", or
"failed before it started" when the migration step (`ExecStartPre`) failed. Then:

- **"🚨 … was not restarted. It needs you."** The unit stopped for good: a configuration
  error (exit status 78), a failed backup or a failed deploy. Sent every time.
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

The bot reads `ALERT_CHAT_ID` too: that person approves the thank-you phrases users suggest
from `/settings`. The bot reads it when it starts, so restart it after changing it
(`sudo systemctl restart checklist-bot`). Empty: nobody can suggest phrases.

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
  environment of the bot, the failure alert and the deploy job, which says "✅ Deployed"
  with it (the backup job and `update.sh` run without it). It is never in the repository,
  and nothing logs it or puts it on a command line. On a configuration error the bot names the setting, never its value.
- The failure alert runs as the bot's user, with read access to the system journal added
  (the `systemd-journal` group). The bot cannot take over the alert's process to use that
  access: its system call filter blocks `ptrace`, and Ubuntu's default
  `kernel.yama.ptrace_scope=1` blocks writing into another process's memory.
- Whoever can write to the repository decides what the server runs, within two minutes and
  without you: by running Deploy, pushing a `v` tag, or creating a deployment through
  GitHub's API. The code runs as root for the systemd units `update.sh` installs. Keep write
  access to yourself, and protect `develop` and tags with a GitHub ruleset that requires
  pull requests and blocks force pushes and deletion.
- GitHub cannot reach the server: it stores no SSH key or server address, and the server
  fetches what to deploy. The workflows can only read the repository; the job that asks for
  a deploy may also create deployments. The server deploys only the Deploy workflow's own
  requests (task `deploy:server`), not deployments another job makes, such as one in a pull
  request from a fork, and only commits it can fetch from the repository. It follows the
  repository by its ID, not its name, which could pass to someone else if the account were
  renamed or deleted. The workflows use actions pinned to a commit, which a moved tag cannot
  change.
- The deploy job runs as your admin user, without a sandbox, because `update.sh` needs
  `sudo`, as when you deploy by hand.
- The Gemini API key, like the bot token, lives only in `/etc/checklist-bot/env`. It goes
  to Google in a request header, never in a URL, and nothing logs it: a refused request is
  reported by Google's status and message only, with any key in that message blanked. The
  bot uses it too, to match lists on demand. The deploy job has it in its environment,
  unused, because it reads the same file; the backup job and `update.sh` run without it.
- The leaflet import fetches only HTTPS URLs on `www.gazetkowo.pl` and
  `cdn1.promotons.com`, without following redirects, with a size limit on every response,
  although the leaflet pages name the image addresses. What goes to Gemini is leaflet
  pages, public already, and the open item names of lists that watch stores, with no user
  names or IDs; the stores screen tells users so. On the free tier Google may use what it
  receives to improve its products.
- The admin dashboard (§3 step 9) is the one part reachable from the internet, through
  Caddy. Its page holds no data; its API answers only requests that carry init data
  Telegram signed with the bot's token for `ALERT_CHAT_ID`, made in the last hour, checked
  on every request. There are no cookies or passwords. It shows counts and log lines cut
  short, never what people wrote, and the bot itself listens on 127.0.0.1 only. Its address
  stays in `/etc/checklist-bot/env` and the Caddyfile, never in the repository.
- The VM accepts SSH from your IP only, with the key Azure set up. The bot needs no
  inbound ports; the dashboard needs 80 and 443, for Caddy.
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
| You ran Deploy, but no "✅ Deployed" arrived | The Actions run shows whether the checks failed; then nothing was asked for. Otherwise `journalctl -u checklist-bot-deploy` on the server says why: GitHub out of reach (asked again at every check), or "Running as root" when `update.sh` has not set the deploy job's user yet (run `update.sh HEAD`). A failed deploy sends an alert instead. |
| `update.sh` says `uv: not found` | Open a new SSH session after installing uv, or run `source "$HOME/.local/bin/env"`. |
| `update.sh` says to run it as the admin user | Run it without `sudo`; it calls `sudo` itself where needed. |
| The leaflet import failed, or imported nothing | `journalctl -u checklist-bot-deals --since today` says why, one line per store or leaflet: gazetkowo.pl unreachable or changed ("no leaflet list", "no page list": the site's layout changed and `infrastructure/deals/gazetkowo.py` needs updating), or Gemini refusing ("HTTP 400 … API key not valid": check `GEMINI_API_KEY`). "Gemini is too busy for …; it waits for the next run" (HTTP 503, "high demand"): the free tier was overloaded for minutes on end, nothing to fix and no alert; what was read is kept and the next run (at noon, or the next morning) reads on. "Deal search is off": no key is set. "stopped at Gemini's daily quota" is expected while the first import catches up. No `checklist-bot-deals.timer` in `systemctl list-timers`: run `update.sh HEAD` once (§4). |
| A list says "Couldn't look for new deals just now" | Gemini did not answer the bot within two tries. `journalctl -u checklist-bot --since today` shows "Could not match list … with offers" and Google's reason. Usually a busy free tier ("HTTP 503") or its daily quota ("HTTP 429"), which pass; "Matching failed" lines from the morning job mean the same. No 🏷 buttons at all: the bot started without `GEMINI_API_KEY` ("deal search off" in its first log lines). |
| No message about new deals | Messages go out from noon: before then, the morning run's log says "New-deal messages wait for the run at noon". After that, expected unless the day's leaflets brought offers for open items of a list that watches stores; offers already there when a store was chosen are never announced. `journalctl -u checklist-bot-deals --since today` shows "Told members of N lists about new deals" after the noon run. A list that could not be matched again ("Matching failed", or Gemini busy) is told what its last match found; offers saved since come in a later message. A member who blocked the bot is skipped ("Could not notify user"). |
| The portal shows *Health state: Unhealthy* | `curl -s localhost:8080/health` on the VM. No answer: the bot is down (`systemctl status checklist-bot`), or its first log lines say "health page off" or "No health page on port …" (the port is taken, or below 1024). "no answer from Telegram": the bot runs but Telegram has not answered a poll for two minutes; its log says why (network, `TelegramUnauthorizedError`). "ok": the extension asks another port or path (§3, step 8). *Unknown* instead: the extension is version 2.0; set it up again with `--version 1.0`. |
| A failure sent no alert | `journalctl -u 'checklist-bot-alert@*'` says why: `ALERT_CHAT_ID` not set, Telegram unreachable, or "chat not found" (that person never pressed Start in the bot). |
| The bot does not answer and SSH times out ("Connection timed out during banner exchange") | Most likely out of memory. Check from your computer with the Azure CLI: `az vm get-instance-view -g <group> -n <vm>` shows the agent "Not Ready", and `az vm boot-diagnostics get-boot-log -g <group> -n <vm>` shows "Out of memory: Killed process" lines. A restart cannot finish on a frozen VM: stop it (deallocate) and start it again in the portal or with `az vm deallocate` and `az vm start`. A static public IP survives that. Then check `swapon --show` lists the swap file (§3, step 1). |
| The admin has no **📊 Dashboard** button | The bot's first log lines say "dashboard off" (no `DASHBOARD_URL`, or no `ALERT_CHAT_ID`) or "No dashboard on port …" (the port is taken). A malformed `DASHBOARD_URL` (not the https:// address of a site's root) stops the bot with a configuration error naming it. The menu button is set at startup, so restart the bot after changing these. |
| The dashboard says "Close the dashboard and open it again from the bot" | It was opened over an hour ago (Telegram's sign-in is good for an hour), or the server's clock is off (`timedatectl`). Opening it again from the bot signs in anew. |
| The dashboard does not load, or Telegram shows an error page | `journalctl -u caddy -n 20`: no certificate (ports 80 and 443 not open, or the DNS name not set yet), or "dial tcp 127.0.0.1:8081: connection refused" (the bot is down or has no dashboard). |
| The dashboard shows "Version: Unknown" | `/opt/checklist-bot/DEPLOYED` is missing: the version running was deployed before `update.sh` wrote it. The next deploy writes it. |

## 10. Why systemd and not Docker

The bot is one process with one SQLite file. systemd already restarts it, starts it at boot,
collects its logs and sandboxes it, so a container adds an image build and a daemon without
adding safety. Docker becomes worth it with several services (for example PostgreSQL beside
the bot) or a host that only runs containers.
