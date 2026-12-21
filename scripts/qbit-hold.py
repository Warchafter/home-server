#!/usr/bin/env python3
"""Stop every torrent before a qBittorrent upgrade, start them again after it.

    python3 scripts/qbit-hold.py stop      stop all, remember which were running
    python3 scripts/qbit-hold.py resume    check nothing got lost, then start those

Why: one open report (qBittorrent #25522) describes files deleted right after an
upgrade. With everything stopped nothing gets written, and `resume` refuses to
start anything if a torrent is gone, in error or has lost progress.
`resume --anyway` starts the healthy ones and leaves the rest stopped.

Runs on the server; logs in with QBITTORRENT_USER/PASS from .env.
"""

import argparse
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / ".env"
URL = os.environ.get("QBIT_URL", "http://localhost:8097")
HELD = Path(os.environ.get("QBIT_HELD", Path.home() / ".local/state/qbit-hold.json"))
TICK = float(os.environ.get("WAIT", 5))
BROKEN = {"error", "missingFiles", "unknown"}


class Failed(Exception):
    pass


def read_env() -> dict:
    out = {}
    for line in ENV.read_text().splitlines():
        k, eq, v = line.partition("=")
        if eq and not line.lstrip().startswith("#"):
            v = v.strip()
            out[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else v.split(" #")[0].strip()
    return out


class QBit:
    def __init__(self):
        env = read_env()
        if not env.get("QBITTORRENT_PASS"):
            raise Failed("QBITTORRENT_PASS is missing in .env")
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        answer = self.call("auth/login", username=env.get("QBITTORRENT_USER") or "admin", password=env["QBITTORRENT_PASS"])
        if answer.strip() not in ("", "Ok."):   # 5.2+ answers 204 with nothing
            raise Failed("qBittorrent refused the login from .env")

    def call(self, path: str, **form) -> str:
        data = urllib.parse.urlencode(form).encode() if form else None
        try:
            with self.http.open(f"{URL}/api/v2/{path}", data, timeout=60) as r:
                return r.read().decode()
        except urllib.error.HTTPError as e:
            raise Failed(f"qBittorrent answered {e.code} to {path}") from None
        except OSError as e:
            raise Failed(f"can't reach qBittorrent at {URL}: {e}") from None

    def torrents(self) -> dict:
        return {t["hash"]: t for t in json.loads(self.call("torrents/info"))}


def stopped(t: dict) -> bool:
    return t["state"] in ("stoppedUP", "stoppedDL") or t["state"] in BROKEN


def load() -> dict:
    try:
        return json.loads(HELD.read_text())
    except FileNotFoundError:
        return {}


def stop() -> None:
    qb, held = QBit(), load()       # a second run keeps what the first one saw
    before = qb.torrents()
    running = set(held.get("running", [])) | {h for h, t in before.items() if not stopped(t)}

    def save(now: dict) -> None:
        seen = {h: {"name": t["name"], "progress": t["progress"], "broken": t["state"] in BROKEN} for h, t in now.items()}
        HELD.parent.mkdir(parents=True, exist_ok=True)
        tmp = HELD.with_suffix(".new")
        tmp.write_text(json.dumps({"running": sorted(running), "torrents": {**seen, **held.get("torrents", {})}}))
        os.replace(tmp, HELD)

    save(before)                    # first, so an interruption can't lose the list
    qb.call("torrents/stop", hashes="all")
    for _ in range(60):
        time.sleep(TICK)
        now = qb.torrents()
        busy = [t["name"] for t in now.values() if not stopped(t)]
        if not busy:
            break
    else:
        raise Failed(f"{len(busy)} torrents didn't stop, for example {busy[0]}")
    save(now)
    time.sleep(TICK * 6)            # let it write their state to disk
    print(f"✓ {len(now)} torrents stopped, {len(running)} of them were running")


def resume(anyway: bool) -> int:
    held = load()
    if not held:
        print("nothing to resume")
        return 0
    qb, was = QBit(), held["torrents"]
    for _ in range(60):             # it's still loading them just after a start
        now = qb.torrents()
        loading = was.keys() - now.keys() or [h for h, t in now.items() if t["state"].startswith("checking") or t["state"] == "moving"]
        if not loading:
            break
        time.sleep(TICK)

    wrong = {}
    for h, w in was.items():
        t = now.get(h)
        if t is None:
            wrong[h] = "gone"
        elif t["state"] in BROKEN and not w["broken"]:
            wrong[h] = t["state"]
        elif t["state"].startswith("checking"):
            wrong[h] = "still being checked"
        elif t["progress"] < w["progress"] - 0.001:
            wrong[h] = f"was {w['progress']:.1%}, now {t['progress']:.1%}"
    for h, why in list(wrong.items())[:20]:
        print(f"✗ {was[h]['name']}: {why}")
    if wrong and not anyway:
        print(f"✗ {len(wrong)} of {len(was)} torrents changed. Everything stays stopped, nothing more can be lost.\n"
              "  If that's expected: python3 scripts/qbit-hold.py resume --anyway")
        return 1
    start = [h for h in held["running"] if h in now and h not in wrong]
    if start:
        qb.call("torrents/start", hashes="|".join(start))
    HELD.unlink()
    print(f"✓ {len(now)} torrents, {len(start)} running again")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("action", choices=["stop", "resume"])
    p.add_argument("--anyway", action="store_true", help="resume: start the healthy ones even if others changed")
    a = p.parse_args()
    try:
        return resume(a.anyway) if a.action == "resume" else stop() or 0
    except Failed as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
