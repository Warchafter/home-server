#!/usr/bin/env python3
"""
harden-host.py — host hardening from docs/security-hardening.md §1–3, as one
command instead of fifteen.

Run ON THE SERVER with sudo. With no option it only looks: nothing changes.

    sudo python3 scripts/harden-host.py             # check: what is and isn't done
    sudo python3 scripts/harden-host.py --apply     # OS updates, automatic security updates,
                                                    # Tailscale, USB power, SSD health alerts,
                                                    # file modes
    sudo python3 scripts/harden-host.py --ssh       # key-only SSH, undone after 10 minutes...
    sudo python3 scripts/harden-host.py --ssh-keep  # ...unless you confirm it with this
    sudo python3 scripts/harden-host.py --ssh-undo  # back to password logins now

What it leaves alone, on purpose:
  * Docker packages: upgrading them restarts every container. The check lists
    them; upgrade them by hand when nobody is using the server.
  * Reboots: it says when one is needed.
  * The Tailscale admin console (ACL, tags, device approval).

--ssh can't lock you out: it refuses unless a key login already worked in the
last 24 hours, and it reverts on its own unless --ssh-keep sees a new key
login made after the change.
"""

import argparse
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SSH_SRC = REPO / "host/ssh/00-hardening.conf"
SSH_DST = Path("/etc/ssh/sshd_config.d/00-hardening.conf")
APT_SRC = REPO / "host/apt/52unattended-upgrades-local"
APT_DST = Path("/etc/apt/apt.conf.d/52unattended-upgrades-local")
UDEV_DST = Path("/etc/udev/rules.d/50-media-drive-no-autosuspend.rules")
SMARTD_CONF = Path("/etc/smartd.conf")
SMARTD_HOOK = Path("/usr/local/sbin/smartd-alert")
SMARTD_SRC = REPO / "scripts/smartd-alert.sh"
MEDIA = "/srv/media"
REVERT_UNIT = "ssh-hardening-revert"
REVERT_MINUTES = 10
RELOAD_SSH = ("systemctl", "try-reload-or-restart", "ssh")  # no error if sshd hasn't been started yet
SECRET_FILES = (REPO / ".env", REPO / "vaultwarden/ssl/key.pem")
MAGIC_DNS = "100.100.100.100"
APC_VENDOR = "051d"
SIM = ("-s", "-o", "Debug::NoLocking=1")  # simulate; needs no root and takes no lock
# Upgrading any of these restarts the Docker daemon and with it every container.
DOCKER_PKG = re.compile(r"^(docker-ce.*|docker-compose-plugin|docker-buildx-plugin|docker-model-plugin|containerd\.io"
                        r"|docker\.io|containerd|runc)$")

OK, TODO, INFO, UNKNOWN = "ok", "todo", "info", "unknown"
MARK = {OK: "✓", TODO: "✗", INFO: "·", UNKNOWN: "?"}


def run(*cmd: str, timeout: int = 60) -> subprocess.CompletedProcess:
    """Run quietly in the C locale (the output gets parsed). Never raises on a non-zero exit."""
    env = {**os.environ, "LC_ALL": "C"}
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not installed")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"{cmd[0]}: timed out")


def show(*cmd: str, **env: str) -> int:
    """Run with its output on the terminal; print the command first."""
    print(f"\n$ {shlex.join(cmd)}", flush=True)
    return subprocess.run(cmd, env={**os.environ, **env}).returncode


def login_user() -> str:
    return os.environ.get("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

def parse_upgrades(sim: str) -> dict:
    """`apt-get -s` output -> {"upgrade": {pkg: is_security}, "new": {…}, "remove": [pkg]}.

    "Inst name [old] (new origin…)" is an upgrade. Without [old] it's a new
    package that comes along, which is how a security fix for the kernel or
    its firmware arrives."""
    out = {"upgrade": {}, "new": {}, "remove": []}
    for line in sim.splitlines():
        m = re.match(r"Inst (\S+) (\[[^\]]+\] )?\((.*)\)", line)
        if m:
            out["upgrade" if m.group(2) else "new"][m.group(1)] = "-security" in m.group(3)
        elif line.startswith("Remv "):
            out["remove"].append(line.split()[1])
    return out


def split_upgrades(up: dict) -> tuple[list, list, list]:
    """(ordinary, docker, tailscale) package names."""
    names = sorted(up)
    docker = [n for n in names if DOCKER_PKG.match(n.split(":")[0])]
    ts = [n for n in names if n.split(":")[0] == "tailscale"]
    return [n for n in names if n not in docker and n not in ts], docker, ts


def parse_sshd(text: str) -> dict:
    """`sshd -T` output -> {option: value} (last word group after the name)."""
    out = {}
    for line in text.splitlines():
        k, _, v = line.partition(" ")
        out.setdefault(k.lower(), v.strip())
    return out


def allow_users(conf: str) -> list[str]:
    users = []
    for line in conf.splitlines():
        m = re.match(r"\s*AllowUsers\s+(.+)", line, re.I)
        if m:
            users += m.group(1).split()
    return users


def key_logins(journal: str, user: str, since: float) -> int:
    """How often `user` logged in with a key after `since` (epoch), from `-o short-unix` lines."""
    return sum(f"Accepted publickey for {user} from" in ln and float(ln.split()[0]) > since for ln in journal.splitlines())


# ---------------------------------------------------------------------------
# Checks: each returns (status, name, detail)
# ---------------------------------------------------------------------------

def check_updates():
    r = run("apt-get", *SIM, "full-upgrade", timeout=180)
    if r.returncode:
        return [(UNKNOWN, "OS updates", ((r.stderr or r.stdout).strip().splitlines() or ["apt-get failed"])[-1])]
    plan = parse_upgrades(r.stdout)
    plain, docker, ts = split_upgrades(plan["upgrade"])
    sec = [p for p in plain if plan["upgrade"][p]] + [p for p, is_sec in plan["new"].items() if is_sec]
    rows = [(TODO if plain else OK, "OS updates", f"{len(plain)} pending, {len(sec)} of them security" if plain else "none pending")]
    if docker:
        rows.append((INFO, "Docker updates", f"{' '.join(docker)}: by hand, it restarts every container"))
    if ts:
        rows.append((TODO, "Tailscale update", "available"))
    if Path("/var/run/reboot-required").exists():
        rows.append((TODO, "Reboot", "required to finish earlier updates: sudo reboot"))
    return rows


def check_auto_updates():
    st = run("dpkg-query", "-W", "-f", "${Status}", "unattended-upgrades").stdout
    on = 'APT::Periodic::Unattended-Upgrade "1";' in run("apt-config", "dump").stdout
    same = APT_DST.exists() and APT_DST.read_text() == APT_SRC.read_text()
    ok = "install ok installed" in st and on and same
    why = [w for w, bad in (("package missing", "install ok installed" not in st), ("not enabled", not on),
                            ("our settings not installed", not same)) if bad]
    return [(OK if ok else TODO, "Automatic security updates", "on, daily" if ok else ", ".join(why))]


def check_tailscale():
    if not shutil.which("tailscale"):
        return [(UNKNOWN, "Tailscale", "not installed")]
    rows = []
    try:
        prefs = json.loads(run("tailscale", "debug", "prefs").stdout)
    except json.JSONDecodeError:
        prefs = {}
    if prefs:
        rows.append((TODO, "Tailscale DNS", "accept-dns is on: this server is the DNS server, so it must be off")
                    if prefs.get("CorpDNS") else (OK, "Tailscale DNS", "accept-dns off"))
        rows.append((TODO, "Tailscale SSH", "on: turn it off with `tailscale set --ssh=false`")
                    if prefs.get("RunSSH") else (OK, "Tailscale SSH", "off"))
    else:
        rows.append((UNKNOWN, "Tailscale prefs", "couldn't read them"))
    try:
        funnel = json.loads(run("tailscale", "serve", "status", "--json").stdout or "{}").get("AllowFunnel") or {}
    except json.JSONDecodeError:
        funnel = {}
    rows.append((TODO, "Tailscale Funnel", f"publishes {', '.join(funnel)} to the internet") if any(funnel.values())
                else (OK, "Tailscale Funnel", "off"))
    try:
        me = json.loads(run("tailscale", "status", "--self", "--json").stdout).get("Self", {})
        tags = me.get("Tags") or []
        rows.append((OK, "Tailscale ACL tag", ", ".join(tags)) if tags else
                    (TODO, "Tailscale ACL tag", "none: set tag:server in the admin console (docs/security-hardening.md §3)"))
    except json.JSONDecodeError:
        pass
    resolv = "\n".join(p.read_text() for p in (Path("/run/systemd/resolve/resolv.conf"), Path("/etc/resolv.conf")) if p.exists())
    rows.append((TODO, "Host DNS", f"{MAGIC_DNS} (Tailscale) is in resolv.conf") if MAGIC_DNS in resolv
                else (OK, "Host DNS", "not using Tailscale's resolver"))
    return rows


def authorized_keys(user: str) -> int:
    f = Path(pwd.getpwnam(user).pw_dir) / ".ssh/authorized_keys"
    r = run("ssh-keygen", "-l", "-f", str(f)) if f.exists() else None
    return len(r.stdout.strip().splitlines()) if r and r.returncode == 0 else 0


def sshd_config() -> subprocess.CompletedProcess:
    """`sshd -T`: check the configuration and print what sshd makes of it.

    Ubuntu starts sshd on the first connection, and until then sshd -T stops
    on the missing /run/sshd. It gets an empty /run of its own, so this works
    either way and leaves nothing behind."""
    return run("unshare", "--mount", "sh", "-c", "mount -t tmpfs tmpfs /run && mkdir -m 755 /run/sshd && exec sshd -T")


def revert_pending() -> bool:
    return run("systemctl", "is-active", f"{REVERT_UNIT}.timer").stdout.strip() == "active"


def check_ssh():
    user = login_user()
    keys = authorized_keys(user)
    rows = [(OK if keys else TODO, "SSH key for " + user, f"{keys} installed" if keys else
             "none: run ssh-copy-id from the laptop first (docs/security-hardening.md §1)")]
    if os.geteuid():
        return rows + [(UNKNOWN, "SSH passwords", "needs sudo to read the live sshd settings")]
    r = sshd_config()
    if r.returncode:
        return rows + [(UNKNOWN, "SSH passwords", (r.stderr.strip().splitlines() or ["sshd -T failed"])[-1])]
    live = parse_sshd(r.stdout)
    bad = [k for k, want in (("passwordauthentication", "no"), ("kbdinteractiveauthentication", "no"), ("permitrootlogin", "no"))
           if live.get(k) != want]
    if bad:
        rows.append((TODO, "SSH passwords", f"still allowed ({', '.join(f'{k} {live.get(k)}' for k in bad)}): --ssh"))
    elif revert_pending():
        rows.append((TODO, "SSH passwords", f"off, but it reverts within {REVERT_MINUTES} minutes unless you run --ssh-keep"))
    else:
        rows.append((OK, "SSH passwords", "off, keys only"))
    return rows


def usb_parent(block: str) -> Path | None:
    """/sys path of the USB device a disk hangs off, e.g. sda -> …/usb4/4-1."""
    dev = Path(f"/sys/block/{block}")
    if not dev.exists():
        return None
    for p in [dev.resolve(), *dev.resolve().parents]:
        if (p / "idVendor").exists() and (p / "power/control").exists():
            return p
    return None


def media_usb() -> Path | None:
    src = run("findmnt", "-no", "SOURCE", MEDIA).stdout.strip()
    rows = run("lsblk", "-slno", "NAME,TYPE", src).stdout.splitlines() if src.startswith("/dev/") else []
    disks = [r.split()[0] for r in rows if r.split()[1:] == ["disk"]]   # partition, LUKS or whole disk alike
    return usb_parent(disks[0]) if disks else None


def check_usb():
    dev = media_usb()
    rows = []
    if dev:
        on = (dev / "power/control").read_text().strip() == "on"
        rows.append((OK if on else TODO, "Media drive USB power", "always on" if on else
                     "autosuspend is on: the drive can drop off"))
    elif run("findmnt", MEDIA).returncode == 0:
        rows.append((INFO, "Media drive USB power", f"{MEDIA} isn't on a USB disk"))
    vendors = [(p / "idVendor").read_text().strip() for p in Path("/sys/bus/usb/devices").glob("*") if (p / "idVendor").exists()]
    rows.append((OK, "UPS data cable", "APC found on USB") if APC_VENDOR in vendors else
                (INFO, "UPS data cable", "no APC UPS on USB: plug the UPS's data cable in, or it can't tell the server about a power cut"))
    return rows


def unwatched_ssds() -> list[str]:
    """NVMe drives smartd says nothing about. The setup in docs/media-drive.md
    §6 swaps its scan of every drive for one line about the media drive."""
    conf = SMARTD_CONF.read_text() if SMARTD_CONF.exists() else ""
    if re.search(r"^DEVICESCAN", conf, re.M):
        return []
    watched = [os.path.realpath(ln.split()[0]) for ln in conf.splitlines() if ln.startswith("/dev/")]
    return [f"/dev/{p.name}" for p in sorted(Path("/sys/class/nvme").glob("nvme*"))
            if not any(w.startswith(f"/dev/{p.name}") for w in watched)]


def check_drives():
    if not SMARTD_HOOK.exists():
        return [(TODO, "Drive health alerts", "not set up (docs/media-drive.md §6)")]
    ssds = unwatched_ssds()
    return [(TODO, "Drive health alerts", f"nothing watches {', '.join(ssds)}") if ssds else (OK, "Drive health alerts", "every drive is watched")]


def check_files():
    rows = []
    for f in SECRET_FILES:
        if f.exists():
            mode = f.stat().st_mode & 0o777
            rows.append((OK if not mode & 0o077 else TODO, f"{f.relative_to(REPO)} permissions", f"{mode:o}" if not mode & 0o077
                         else f"{mode:o}: other users can read it"))
    old = [p for p in sorted(Path("/srv").glob("pre-upgrade-*")) if p.is_dir()]
    for p in old:
        days = (time.time() - p.stat().st_mtime) / 86400
        rows.append((INFO, str(p), f"upgrade copies, last written {days:.0f} days ago"))
    cron = run("crontab", "-l", "-u", login_user()) if not os.geteuid() else run("crontab", "-l")
    rows.append((OK, "Alert cron", "installed") if "alert-check.py" in cron.stdout else
                (TODO, "Alert cron", "missing (docs/deployment.md → Alerting)"))
    return rows


def print_checks() -> int:
    todo = 0
    for fn in (check_updates, check_auto_updates, check_tailscale, check_ssh, check_usb, check_drives, check_files):
        for status, name, detail in fn():
            todo += status == TODO
            print(f"  {MARK[status]} {name:<30} {detail}")
    return todo


# ---------------------------------------------------------------------------
# Changes
# ---------------------------------------------------------------------------

APT_Y = ("-y", "-o", "Dpkg::Options::=--force-confdef", "-o", "Dpkg::Options::=--force-confold")
# needrestart only lists: restarting services here could take Docker down; the
# reboot that follows picks everything up.
APT_ENV = {"DEBIAN_FRONTEND": "noninteractive", "NEEDRESTART_MODE": "l"}


def pins(packages: list[str]) -> str:
    """Preferences that keep these packages as they are, for one apt run.

    `apt-mark hold` would do the same but outlive a crash; naming the other
    packages to `apt-get install` would mark them all as manually installed."""
    old = Path("/etc/apt/preferences")
    keep = f"Package: {' '.join(packages)}\nPin: version *\nPin-Priority: -1\n" if packages else ""
    return (old.read_text() + "\n" if old.is_file() else "") + keep


def upgrade_packages() -> str | None:
    """Upgrade everything except Docker and Tailscale. Returns an error or None."""
    if show("apt-get", "update"):
        return "apt-get update failed"
    r = run("apt-get", *SIM, "full-upgrade", timeout=180)
    if r.returncode:
        return "apt-get couldn't work out the upgrade; run `sudo apt full-upgrade` to see why"
    _plain, docker, ts = split_upgrades(parse_upgrades(r.stdout)["upgrade"])
    with tempfile.NamedTemporaryFile("w", prefix="harden-host-", suffix=".pref") as f:
        f.write(pins(docker + ts))
        f.flush()
        os.chmod(f.name, 0o644)  # apt drops to the _apt user
        pinned = ("-o", f"Dir::Etc::Preferences={f.name}")
        sim = run("apt-get", *SIM, *pinned, "full-upgrade", timeout=180)
        plan = parse_upgrades(sim.stdout)
        if sim.returncode or plan["remove"]:
            return f"it would remove {', '.join(plan['remove']) or 'packages'}; run `sudo apt full-upgrade` and read it first"
        if any(DOCKER_PKG.match(p.split(":")[0]) for p in {**plan["upgrade"], **plan["new"]}):
            return "it still pulls in Docker packages; run `sudo apt full-upgrade` when restarting every container is fine"
        if not plan["upgrade"]:
            print("OS packages: nothing to upgrade")
            return None
        if show("apt-get", *APT_Y, *pinned, "full-upgrade", **APT_ENV):
            return "apt-get full-upgrade failed; its output is above"
    return None


def watch_ssds() -> bool:
    """Have smartd watch the system SSD too, with the same Telegram hook."""
    ssds = unwatched_ssds()
    if not SMARTD_HOOK.exists() or not ssds:
        return True
    before = SMARTD_CONF.read_text()
    if show("install", "-o", "root", "-g", "root", "-m", "0755", str(SMARTD_SRC), str(SMARTD_HOOK)):
        return False
    # Normally 45 °C, 59 °C at its worst: warn from 75.
    lines = "".join(f"{d} -a -W 5,70,75 -m <nomailer> -M exec {SMARTD_HOOK}\n" for d in ssds)
    SMARTD_CONF.write_text(before.rstrip("\n") + "\n" + lines)
    print(f"Added to {SMARTD_CONF}: {lines}", end="")
    if show("systemctl", "restart", "smartmontools") or run("systemctl", "is-active", "smartmontools").returncode:
        SMARTD_CONF.write_text(before)
        run("systemctl", "restart", "smartmontools")
        print(f"Undone: smartd wouldn't start with it. Try: sudo smartctl -a {ssds[0]}")
        return False
    return True


def apply_all() -> int:
    err = upgrade_packages()
    if err:
        print(f"\nStopped: {err}")
        return 1

    if "install ok installed" not in run("dpkg-query", "-W", "-f", "${Status}", "unattended-upgrades").stdout:
        if show("apt-get", *APT_Y, "install", "unattended-upgrades", **APT_ENV):
            print("\nStopped: couldn't install unattended-upgrades")
            return 1
    if show("install", "-o", "root", "-g", "root", "-m", "0644", str(APT_SRC), str(APT_DST)):
        return 1

    if shutil.which("tailscale"):
        r = run("apt-get", *SIM, "install", "--only-upgrade", "tailscale", timeout=180)
        if "tailscale" in parse_upgrades(r.stdout)["upgrade"]:
            # Its own systemd unit: tailscaled restarts, and if that drops an
            # SSH session made over Tailscale, dpkg must still finish.
            print("\nUpgrading Tailscale. A session over Tailscale may freeze for a few seconds.")
            if show("systemd-run", "--unit=tailscale-upgrade", "--collect", "--wait", "--quiet",
                    "--setenv=DEBIAN_FRONTEND=noninteractive", "--setenv=NEEDRESTART_MODE=l",
                    "apt-get", *APT_Y, "install", "--only-upgrade", "tailscale"):
                print("Tailscale upgrade failed: journalctl -u tailscale-upgrade")
                return 1
        # `tailscale set` changes one flag; `tailscale up` would reset the rest.
        if show("tailscale", "set", "--accept-dns=false"):
            return 1

    dev = media_usb()
    if dev and (dev / "power/control").read_text().strip() != "on":
        vid, pid = ((dev / f).read_text().strip() for f in ("idVendor", "idProduct"))
        print(f"\nUSB autosuspend off for the media drive's enclosure ({vid}:{pid})")
        UDEV_DST.write_text(f'ACTION=="add", SUBSYSTEM=="usb", ATTR{{idVendor}}=="{vid}", ATTR{{idProduct}}=="{pid}", '
                            f'ATTR{{power/control}}="on"\n')
        (dev / "power/control").write_text("on")
        run("udevadm", "control", "--reload")

    ssds_ok = watch_ssds()

    for f in SECRET_FILES:
        if f.exists() and f.stat().st_mode & 0o077:
            f.chmod(0o600)
            print(f"\nchmod 600 {f}")

    print("\nDone. State now:")
    print_checks()
    if Path("/var/run/reboot-required").exists():
        print("\nReboot when nobody is using the server: sudo reboot")
    return 0 if ssds_ok else 1


# ---------------------------------------------------------------------------
# SSH, with an automatic undo
# ---------------------------------------------------------------------------

def ssh_journal(since: float) -> str:
    # "sshd" up to OpenSSH 9.7, "sshd-session" from 9.8
    return run("journalctl", "-t", "sshd", "-t", "sshd-session", f"--since=@{int(since)}", "-o", "short-unix", "--no-pager").stdout


def ssh_harden() -> int:
    user = login_user()
    if user == "root":
        print("Run this with sudo from your own account, so it can check your key works.")
        return 1
    allowed = allow_users(SSH_SRC.read_text())
    if allowed and user not in allowed:
        print(f"Refused: {SSH_SRC} only allows {', '.join(allowed)}, not {user}. You'd be locked out.")
        return 1
    if not authorized_keys(user):
        print(f"Refused: {user} has no SSH key here yet. From the laptop:\n"
              f"  ssh-copy-id -i ~/.ssh/id_ed25519_personal.pub -o GSSAPIAuthentication=no {user}@<server>")
        return 1
    day_ago = time.time() - 86400
    if not key_logins(ssh_journal(day_ago), user, day_ago):
        print("Refused: no login with a key in the last 24 hours, so there's no proof it works. From the laptop:\n"
              f"  ssh -i ~/.ssh/id_ed25519_personal -o PasswordAuthentication=no -o GSSAPIAuthentication=no {user}@<server> true && echo KEY OK\n"
              "Then run --ssh again.")
        return 1

    now = parse_sshd(sshd_config().stdout)
    if SSH_DST.exists() and now.get("passwordauthentication") == "no" and not revert_pending():
        print("Already done: SSH accepts keys only.")
        return 0

    if show("install", "-o", "root", "-g", "root", "-m", "0644", str(SSH_SRC), str(SSH_DST)):
        return 1
    t = sshd_config()
    live = parse_sshd(t.stdout)
    if t.returncode or live.get("passwordauthentication") != "no" or live.get("authenticationmethods") != "publickey":
        SSH_DST.unlink(missing_ok=True)
        print(f"Undone: sshd wouldn't use it as intended. {t.stderr.strip() or live}")
        return 1

    # The undo is scheduled before the reload, so there's never a moment when
    # passwords are off with nothing to turn them back on.
    run("systemctl", "stop", f"{REVERT_UNIT}.timer")
    run("systemctl", "reset-failed", f"{REVERT_UNIT}.service")
    undo = f"rm -f {SSH_DST} && {shlex.join(RELOAD_SSH)}"
    r = run("systemd-run", f"--unit={REVERT_UNIT}", f"--on-active={REVERT_MINUTES}min", "/bin/sh", "-c", undo)
    if r.returncode or not revert_pending():
        SSH_DST.unlink(missing_ok=True)
        print(f"Undone: couldn't schedule the automatic undo. {r.stderr.strip()}")
        return 1
    if show(*RELOAD_SSH):
        SSH_DST.unlink(missing_ok=True)
        run(*RELOAD_SSH)
        run("systemctl", "stop", f"{REVERT_UNIT}.timer")
        print("Undone: sshd wouldn't reload")
        return 1
    print(f"""
Password logins are off. They come back in {REVERT_MINUTES} minutes unless you confirm.
Keep this window open. In a NEW terminal on the laptop:
  ssh -i ~/.ssh/id_ed25519_personal -o GSSAPIAuthentication=no {user}@<server> true && echo KEY OK
If that prints KEY OK, run this here (before any reboot):
  sudo python3 {shlex.quote(str(Path(__file__).resolve()))} --ssh-keep""")
    return 0


def ssh_keep() -> int:
    if not revert_pending():
        print("Nothing to confirm: " + ("the change is already permanent." if SSH_DST.exists() else
                                        f"the {REVERT_MINUTES} minutes ran out and it was undone. Run --ssh again."))
        return 0 if SSH_DST.exists() else 1
    user = login_user()
    since = SSH_DST.stat().st_mtime
    if not key_logins(ssh_journal(since), user, since):
        print("Not kept yet: no key login since the change. Log in from a new laptop terminal first, then run this again.")
        return 1
    if show("systemctl", "stop", f"{REVERT_UNIT}.timer"):
        return 1
    print("Kept. SSH now accepts keys only.")
    return 0


def ssh_undo() -> int:
    run("systemctl", "stop", f"{REVERT_UNIT}.timer")
    SSH_DST.unlink(missing_ok=True)
    if show(*RELOAD_SSH):
        return 1
    print("Undone. Password logins work again.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Check or apply the host hardening in docs/security-hardening.md.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--apply", action="store_true", help="OS updates, automatic security updates, Tailscale, USB power, file modes")
    g.add_argument("--ssh", action="store_true", help=f"key-only SSH, undone after {REVERT_MINUTES} minutes unless --ssh-keep")
    g.add_argument("--ssh-keep", action="store_true", help="confirm --ssh after a key login worked")
    g.add_argument("--ssh-undo", action="store_true", help="allow password logins again")
    args = ap.parse_args()

    changing = args.apply or args.ssh or args.ssh_keep or args.ssh_undo
    if changing and os.geteuid():
        print("This changes the system: run it with sudo.")
        return 1
    if args.apply:
        return apply_all()
    if args.ssh:
        return ssh_harden()
    if args.ssh_keep:
        return ssh_keep()
    if args.ssh_undo:
        return ssh_undo()
    print("Checking only, nothing is changed.\n")
    todo = print_checks()
    print(f"\n{todo} to do." if todo else "\nAll done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
