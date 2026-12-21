#!/usr/bin/env python3
"""
alert-check.py — host-side watchdog that does NOT depend on Prometheus.

Prometheus is the first casualty of a full disk (its WAL stops writing and its
head block empties), so the thing that watches the disk has to live outside it.
This runs from cron on the host and checks:

  * root filesystem usage — measured as the space available to NON-root
    processes, which is what the containers actually see (ext4 reserves ~5%
    for root, so `df` can read 97% while every container gets ENOSPC)
  * the media drive (docs/media-drive.md): when MEDIA_PATH is listed in
    /etc/fstab it must actually be mounted, and its usage is checked like /
  * containers that are not running, report unhealthy, or have sat in
    "health: starting" for longer than STUCK_MINUTES — the restart-loop
    signature autoheal produces when a container crashes at startup
  * the Vaultwarden backup: the newest zip in vaultwarden-backup's
    /bitwarden/archive must be under VW_BACKUP_MAX_HOURS old
  * the Backrest plans: each must have started in the last BACKREST_MAX_HOURS.
    Backrest itself reports a backup that fails, but not one that never runs

Sends one message per NEW problem, a reminder every REMIND_HOURS while it
persists, and a short "back to normal" line when it clears. Messages are kept
to what you'd act on: no hostname (there is one server), no raw `docker ps`
status text. Problems listed in
HOLD_HOURS are only announced once they have lasted that long; pending
security updates are normal for up to a day (unattended-upgrades installs
them on its daily run), so they alert only when they are still there after
PATCH_GRACE_DAYS, i.e. when automatic updates are actually stuck. Delivery is a Discord
webhook and/or a Telegram bot — both outbound-only, so they work from a
LAN-only server with no public domain.

Configure in .env (next to compose.yaml):
    ALERT_DISCORD_WEBHOOK=https://discord.com/api/webhooks/...
    ALERT_TELEGRAM_BOT_TOKEN=123456789:ABC...
    ALERT_TELEGRAM_CHAT_ID=123456789
    ALERT_DISK_THRESHOLD=85            # optional, percent

Install ON THE SERVER (as your normal user — it is in the docker group):
    crontab -e
    */10 * * * * /usr/bin/python3 /home/wachacha/home-server/scripts/alert-check.py >> /var/tmp/alert-check.log 2>&1

Manual use:
    python3 scripts/alert-check.py --print    # show findings, send nothing, touch no state
    python3 scripts/alert-check.py --test     # send a test message to every configured channel
    python3 scripts/alert-check.py --send "text"   # send one message (used by the smartd hook)
    python3 scripts/alert-check.py --mute 90       # planned maintenance: say nothing for 90 min
    python3 scripts/alert-check.py --mute 0        # unmute now

While muted, problems are still tracked. Anything that breaks and clears
during the mute is never mentioned; anything still broken afterwards is
announced on the first run after it ends.
"""

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STATE_FILE = Path("/var/tmp/home-server-alert-state.json")
STUCK_MINUTES = 5
REMIND_HOURS = 24
DEFAULT_DISK_THRESHOLD = 85
PATCH_GRACE_DAYS = 3
VW_BACKUP_CONTAINER = "vaultwarden-backup"
VW_BACKUP_MAX_HOURS = 50   # nightly at 02:00: one missed night plus slack
BACKREST_CONTAINER = "backrest"
BACKREST_PLANS = {"daily": "Backblaze backup", "daily-hdd": "local backup on the media drive"}
BACKREST_MAX_HOURS = 30    # both run nightly
REBOOT_REQUIRED = Path("/var/run/reboot-required")
APT_CHECK = "/usr/lib/update-notifier/apt-check"
# problem key -> hours it must persist before the first message (default 0)
HOLD_HOURS = {"host:security-updates": PATCH_GRACE_DAYS * 24}
# Never part of a real movie/episode release. Windows malware poses as media;
# none of it runs on this Linux host, but it could reach a Windows machine.
DANGEROUS_EXT = {
    ".exe", ".scr", ".com", ".pif", ".bat", ".cmd", ".lnk", ".url", ".vbs", ".vbe",
    ".js", ".jse", ".wsf", ".wsh", ".hta", ".ps1", ".msi", ".msp", ".cpl", ".jar", ".zipx",
}

_UP_RE = re.compile(r"^Up (?:(About a|About an|Less than a|\d+) )?(second|minute|hour|day|week|month|year)s?", re.I)
_UNIT_MIN = {"second": 1 / 60, "minute": 1, "hour": 60, "day": 1440, "week": 10080, "month": 43200, "year": 525600}


def load_env() -> dict:
    env = {}
    p = REPO / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("ALERT_")})
    return env


# ---------------------------------------------------------------------------
# Checks — each returns {key: human message}
# ---------------------------------------------------------------------------

def check_disk(threshold: float, mounts: list) -> dict:
    problems = {}
    for mp in mounts:
        try:
            u = shutil.disk_usage(mp)
        except OSError:
            continue
        # u.free is f_bavail: what non-root processes can still write
        effective_pct = (u.total - u.free) / u.total * 100
        if effective_pct >= threshold:
            problems[f"disk:{mp}"] = f"disk {mp} is {effective_pct:.0f}% full ({u.free / 1e9:.0f} GB left)"
    return problems


def up_minutes(status: str):
    m = _UP_RE.match(status or "")
    if not m:
        return None
    qty, unit = m.group(1), m.group(2).lower()
    if qty in (None, "About a", "About an"):
        n = 1.0
    elif qty == "Less than a":
        n = 0.0
    else:
        n = float(qty)
    return n * _UNIT_MIN[unit]


def check_containers() -> dict:
    docker = shutil.which("docker") or "/usr/bin/docker"
    try:
        out = subprocess.run(
            [docker, "ps", "-a", "--format", "{{json .}}"],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
    except (subprocess.SubprocessError, OSError) as e:
        return {"docker": f"cannot talk to docker: {e}"}
    problems = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        c = json.loads(line)
        name, state, status = c.get("Names", "?"), c.get("State", "?"), c.get("Status", "")
        if state == "restarting":
            problems[f"container:{name}"] = f"{name} keeps crashing and restarting — docker logs {name}"
        elif state != "running":
            code = re.search(r"Exited \((\d+)\)", status)
            how = f"stopped (exit code {code.group(1)})" if code else state
            problems[f"container:{name}"] = f"{name} is {how}"
        elif "unhealthy" in status:
            problems[f"container:{name}"] = f"{name} is running but failing its health check — docker logs {name}"
        elif "health: starting" in status:
            mins = up_minutes(status)
            if mins is not None and mins >= STUCK_MINUTES:
                problems[f"container:{name}"] = (
                    f"{name} has been starting for {mins:.0f} min, probably a crash loop — docker logs {name}"
                )
    return problems


def check_patches() -> dict:
    problems = {}
    try:
        age_days = (time.time() - REBOOT_REQUIRED.stat().st_mtime) / 86400
    except OSError:
        age_days = None
    if age_days is not None and age_days >= PATCH_GRACE_DAYS:
        problems["host:reboot"] = f"needs a reboot to finish updates ({age_days:.0f} days now) — sudo reboot"
    if os.path.exists(APT_CHECK):
        try:
            # apt-check prints "<upgradable>;<security>" on stderr
            err = subprocess.run([APT_CHECK], capture_output=True, text=True, timeout=120).stderr.strip()
            security = int(err.split(";")[1])
        except (subprocess.SubprocessError, OSError, ValueError, IndexError):
            security = 0
        if security:
            problems["host:security-updates"] = (
                f"{security} security update(s) still not installed after {PATCH_GRACE_DAYS} days — "
                "sudo apt update && sudo apt upgrade"
            )
    return problems


def check_vaultwarden_backup() -> dict:
    # The nightly zip is the copy to restore from (docs/backups.md). It was once
    # silently deleted right after every run for weeks, so check it is really kept.
    docker = shutil.which("docker") or "/usr/bin/docker"
    script = 'for f in /bitwarden/archive/backup.*.zip; do [ -e "$f" ] && stat -c %Y "$f"; done; true'
    try:
        r = subprocess.run([docker, "exec", VW_BACKUP_CONTAINER, "sh", "-c", script],
                           capture_output=True, text=True, timeout=30)
    except (subprocess.SubprocessError, OSError):
        return {}
    if r.returncode != 0:
        return {}  # container not running: check_containers already reports that
    stamps = [int(x) for x in r.stdout.split() if x.isdigit()]
    if not stamps:
        return {"vaultwarden-backup": "no Vaultwarden backups are being kept — docker logs vaultwarden-backup"}
    age_h = (time.time() - max(stamps)) / 3600
    if age_h > VW_BACKUP_MAX_HOURS:
        return {"vaultwarden-backup": (
            f"last Vaultwarden backup is {age_h / 24:.1f} days old — docker logs vaultwarden-backup"
        )}
    return {}


def backrest_plans_run(log: str) -> set:
    # INFO running task {"task": "backup for plan \"daily\"", ...
    return set(re.findall(r'running task.*?backup for plan \\*"([^"\\]+)', log))


def check_backrest() -> dict:
    docker = shutil.which("docker") or "/usr/bin/docker"
    try:
        info = subprocess.run([docker, "inspect", "-f", "{{.State.Running}} {{.State.StartedAt}}", BACKREST_CONTAINER],
                              capture_output=True, text=True, timeout=30)
        running, started = info.stdout.split()
        up_h = (time.time() - datetime.fromisoformat(started[:19] + "+00:00").timestamp()) / 3600
        # A recreated container starts with an empty log, so give it a full cycle first.
        if running != "true" or up_h < BACKREST_MAX_HOURS:
            return {}
        r = subprocess.run([docker, "logs", "--since", f"{BACKREST_MAX_HOURS}h", BACKREST_CONTAINER],
                           capture_output=True, text=True, timeout=30)
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}
    if r.returncode != 0:
        return {}
    ran = backrest_plans_run(r.stdout + r.stderr)
    return {f"backrest:{plan}": f"{name} hasn't run for over {BACKREST_MAX_HOURS} hours — docker logs backrest"
            for plan, name in BACKREST_PLANS.items() if plan not in ran}


def fstab_mountpoints() -> set:
    points = set()
    try:
        for line in Path("/etc/fstab").read_text().splitlines():
            fields = line.split()
            if len(fields) >= 2 and not fields[0].startswith("#"):
                points.add(fields[1].rstrip("/") or "/")
    except OSError:
        pass
    return points


def check_media_mount(media_path: str) -> dict:
    # The empty mountpoint underneath is chattr +i, so a missing drive makes the
    # apps fail loudly instead of filling the NVMe — but someone still has to know.
    if media_path in fstab_mountpoints() and not os.path.ismount(media_path):
        return {f"media-mount:{media_path}": (
            f"media drive is not mounted at {media_path} — check its USB cable and power, "
            f"then sudo mount {media_path} and restart the media containers"
        )}
    return {}


def check_downloads(media_path: str) -> dict:
    root = Path(media_path) / "downloads"
    problems = {}
    if not root.is_dir():
        return problems
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if Path(f).suffix.lower() in DANGEROUS_EXT:
                rel = (Path(dirpath) / f).relative_to(root)
                problems[f"download-exe:{rel}"] = (
                    f"fake release in downloads: {rel} — remove it in Sonarr/Radarr "
                    "(Activity → Queue → Remove from client + Blocklist)"
                )
    return problems


def label(key: str) -> str:
    """What a resolved line names: the container, the disk, the file."""
    kind, _, rest = key.partition(":")
    return {
        "container": rest,
        "disk": f"disk {rest}",
        "media-mount": "media drive",
        "download-exe": f"{rest} (removed)",
        "host": {"reboot": "reboot", "security-updates": "security updates"}.get(rest, rest),
        "vaultwarden-backup": "Vaultwarden backup",
        "backrest": BACKREST_PLANS.get(rest, rest),
        "docker": "docker",
    }.get(kind, key)


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------

def send(env: dict, text: str) -> bool:
    sent = False
    hook = env.get("ALERT_DISCORD_WEBHOOK")
    if hook:
        req = urllib.request.Request(
            hook,
            data=json.dumps({"content": text[:1900]}).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "home-server-alert-check/1"},
        )
        try:
            urllib.request.urlopen(req, timeout=15).read()
            sent = True
        except Exception as e:  # noqa: BLE001
            print(f"discord send failed: {e}", file=sys.stderr)
    token, chat = env.get("ALERT_TELEGRAM_BOT_TOKEN"), env.get("ALERT_TELEGRAM_CHAT_ID")
    if token and chat:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
        try:
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=15).read()
            sent = True
        except Exception as e:  # noqa: BLE001
            print(f"telegram send failed: {e}", file=sys.stderr)
    if not hook and not (token and chat):
        print("no alert channel configured (ALERT_DISCORD_WEBHOOK / ALERT_TELEGRAM_*); message was:\n" + text)
    return sent


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state))
    except OSError as e:
        print(f"cannot write state file {STATE_FILE}: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--print", action="store_true", help="print findings, send nothing, do not touch state")
    ap.add_argument("--test", action="store_true", help="send a test message and exit")
    ap.add_argument("--send", metavar="TEXT", help="send TEXT to every configured channel and exit")
    ap.add_argument("--mute", metavar="MINUTES", type=float,
                    help="send nothing for MINUTES (planned maintenance); 0 unmutes")
    args = ap.parse_args()

    env = load_env()
    if args.test:
        ok = send(env, f"✅ alert-check test from {socket.gethostname()} — delivery works")
        return 0 if ok else 1
    if args.send:
        return 0 if send(env, f"💽 {args.send}") else 1
    if args.mute is not None:
        state = load_state()
        until = time.time() + args.mute * 60
        state["_mute_until"] = until
        save_state(state)
        print(f"muted until {time.strftime('%H:%M', time.localtime(until))}" if args.mute > 0 else "unmuted")
        return 0

    threshold = float(env.get("ALERT_DISK_THRESHOLD", DEFAULT_DISK_THRESHOLD))
    media = env.get("MEDIA_PATH", "/srv/media").rstrip("/") or "/"
    mounts = ["/"] + ([media] if media != "/" and os.path.ismount(media) else [])
    problems = {}
    problems.update(check_disk(threshold, mounts))
    problems.update(check_media_mount(media))
    problems.update(check_containers())
    problems.update(check_patches())
    problems.update(check_downloads(media))
    problems.update(check_vaultwarden_backup())
    problems.update(check_backrest())

    if args.print:
        print("\n".join(problems.values()) if problems else "no problems")
        return 0

    now = time.time()
    state = load_state()
    mute_until = state.pop("_mute_until", 0)
    muted = now < mute_until
    for k in problems:
        if k not in state:
            # last_sent None = seen but not announced yet (still in its hold period)
            state[k] = {"first": now, "last_sent": None, "msg": problems[k]}
        state[k]["msg"] = problems[k]
    new = [k for k in problems if state[k]["last_sent"] is None
           and now - state[k]["first"] >= HOLD_HOURS.get(k, 0) * 3600]
    reminders = [k for k in problems if state[k]["last_sent"] is not None
                 and now - state[k]["last_sent"] >= REMIND_HOURS * 3600]
    gone = [k for k in state if k not in problems]
    resolved = [k for k in gone if state[k]["last_sent"] is not None]  # never announced -> clear silently
    if muted:
        # Problems that start during the mute are never announced, so if they
        # clear before it ends they vanish silently. Ones announced before
        # the mute still get their "back to normal" line.
        new, reminders = [], []

    lines = []
    lines += [f"🔴 {problems[k]}" for k in new]
    lines += [f"🟠 still: {problems[k]}" for k in reminders]
    lines += [f"✅ {label(k)} is back to normal" for k in resolved]

    for k in new + reminders:
        state[k]["last_sent"] = now
    for k in gone:
        del state[k]

    if lines:
        send(env, "\n".join(lines))
    if muted:
        state["_mute_until"] = mute_until
    save_state(state)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"{stamp} {len(problems)} active problem(s); sent {len(lines)} line(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
