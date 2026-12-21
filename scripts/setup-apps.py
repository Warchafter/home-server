#!/usr/bin/env python3
"""
setup-apps.py — set up Seerr and Cleanuparr through their own APIs.

Run ON THE SERVER, after the versions in docs/upgrade-2026-12.md are running:

    python3 scripts/setup-apps.py             # both apps; asks for two logins
    python3 scripts/setup-apps.py --report    # what Cleanuparr did, or would do
    python3 scripts/setup-apps.py --live      # let Cleanuparr really remove things

Seerr: claims the setup page with your Jellyfin admin login (until then anyone
on the network can), then connects Jellyfin, Sonarr and Radarr.

Cleanuparr starts in DRY RUN: it only records what it would remove. Its rules:
  * no progress for 3 days, or a magnet without metadata for a day
      → removed, blocked and searched again
  * finished, but no better than the copy you already have → removed after a day
  * finished, and the show or movie is gone from the library
      → tagged, a Telegram message, deleted after 3 days without traffic
  * .exe and similar files inside a download → never downloaded
A torrent tagged "keep" in qBittorrent is always left alone. Library files are
out of its reach: it sees /media read-only.

Safe to run again: it only adds what's missing. Passwords are typed, sent to
the app on this machine and never stored. The two API keys go into .env.
"""

import argparse
import getpass
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / ".env"
SEERR = "http://localhost:8108/api/v1"
CLEANUPARR = "http://localhost:8107/api"
SONARR = "http://localhost:8094/api/v3"
RADARR = "http://localhost:8095/api/v3"
UNLINKED_TAG = "cleanuparr-unlinked"
RULE = "Unlinked leftovers"
HOURLY = "0 0 0/1 ? * * *"
EVERY_MINUTE = "0 0/1 * ? * * *"


class Failed(Exception):
    pass


def call(method: str, url: str, body=None, headers=None):
    """(parsed answer, response headers); raises Failed with the app's own words."""
    req = urllib.request.Request(url, method=method, headers={"Content-Type": "application/json", **(headers or {})},
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read()
            return (json.loads(raw) if raw.strip() else None), r.headers
    except urllib.error.HTTPError as e:
        raise Failed(f"{method} {url} → {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    except (OSError, ValueError) as e:
        raise Failed(f"{method} {url}: {e}") from None


def read_env() -> dict:
    out = {}
    for line in ENV.read_text().splitlines():
        k, eq, v = line.partition("=")
        if eq and not line.lstrip().startswith("#"):
            v = v.strip()
            out[k.strip()] = v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "\"'" else v.split(" #")[0].strip()
    return out


def save_env(key: str, value: str) -> None:
    """Set key in .env, keeping its owner and mode. Never leaves half a file."""
    st = ENV.stat()
    kept = [l for l in ENV.read_text().splitlines() if l.partition("=")[0].strip() != key]
    tmp = ENV.with_name(".env.new")
    tmp.touch(mode=0o600)
    os.chown(tmp, st.st_uid, st.st_gid)
    tmp.write_text("\n".join(kept + [f"{key}={value}"]) + "\n")
    tmp.chmod(st.st_mode & 0o777)
    os.replace(tmp, ENV)


def need(env: dict, *keys) -> list:
    missing = [k for k in keys if not env.get(k)]
    if missing:
        raise Failed(f"missing in .env: {', '.join(missing)}")
    return [env[k] for k in keys]


# --- Seerr -------------------------------------------------------------------

def most_used_profile(url: str, kind: str, key: str) -> int | None:
    items, _ = call("GET", f"{url}/{kind}", headers={"X-Api-Key": key})
    if kind == "series":
        items = [i for i in items if i.get("seriesType") != "anime"]
    ids = Counter(i["qualityProfileId"] for i in items)
    return ids.most_common(1)[0][0] if ids else None


def pick(options: list, match, what: str) -> dict:
    found = next((o for o in options if match(o)), None)
    if not found:
        raise Failed(f"{what} not found among {[o.get('name') or o.get('path') for o in options]}")
    return found


def setup_seerr(env: dict) -> None:
    sonarr_key, radarr_key = need(env, "SONARR_API_KEY", "RADARR_API_KEY")
    public, _ = call("GET", f"{SEERR}/settings/public")
    if public.get("initialized"):
        print("Seerr: already set up")
        return
    print("Seerr: sign in with your Jellyfin administrator account")
    login = {"username": input("  Jellyfin username: ").strip(), "password": getpass.getpass("  Jellyfin password: ")}
    # mediaServerType 4 = not configured. The address may be sent only once.
    if public.get("mediaServerType") == 4:
        login |= {"hostname": "jellyfin", "port": 8096, "useSsl": False, "urlBase": "", "serverType": 2}
    _, headers = call("POST", f"{SEERR}/auth/jellyfin", login)
    h = {"Cookie": "; ".join(c.split(";")[0] for c in headers.get_all("Set-Cookie") or [])}

    libs, _ = call("POST", f"{SEERR}/settings/jellyfin/library/sync", headers=h)
    for lib in libs:
        call("PUT", f"{SEERR}/settings/jellyfin/library/{lib['id']}", {"enabled": True}, h)
    print(f"  libraries: {', '.join(l['name'] for l in libs)}")

    base = {"useSsl": False, "baseUrl": ""}
    common = {"is4k": False, "tags": [], "isDefault": True, "externalUrl": "", "syncEnabled": True,
              "preventSearch": False, "tagRequests": False}
    if not call("GET", f"{SEERR}/settings/radarr", headers=h)[0]:
        server = {"hostname": "radarr", "port": 7878, "apiKey": radarr_key, **base}
        test, _ = call("POST", f"{SEERR}/settings/radarr/test", server, h)
        used = most_used_profile(RADARR, "movie", radarr_key)
        profile = pick(test["profiles"], lambda p: used in (None, p["id"]), "Radarr's quality profile")
        folder = pick(test["rootFolders"], lambda f: f["path"].rstrip("/") == "/media/movies", "/media/movies")
        call("POST", f"{SEERR}/settings/radarr", {
            "name": "Radarr", **server, **common, "minimumAvailability": "released",
            "activeProfileId": profile["id"], "activeProfileName": profile["name"], "activeDirectory": folder["path"]}, h)
        print(f"  Radarr: profile {profile['name']}")
    if not call("GET", f"{SEERR}/settings/sonarr", headers=h)[0]:
        server = {"hostname": "sonarr", "port": 8989, "apiKey": sonarr_key, **base}
        test, _ = call("POST", f"{SEERR}/settings/sonarr/test", server, h)
        used = most_used_profile(SONARR, "series", sonarr_key)
        profile = pick(test["profiles"], lambda p: used in (None, p["id"]), "Sonarr's quality profile")
        anime = pick(test["profiles"], lambda p: p["name"].lower() == "anime", "the Anime profile")
        folder = pick(test["rootFolders"], lambda f: f["path"].rstrip("/") == "/media/tv", "/media/tv")
        anime_folder = pick(test["rootFolders"], lambda f: f["path"].rstrip("/") == "/media/anime", "/media/anime")
        call("POST", f"{SEERR}/settings/sonarr", {
            "name": "Sonarr", **server, **common, "seriesType": "standard", "animeSeriesType": "anime",
            "activeProfileId": profile["id"], "activeProfileName": profile["name"], "activeDirectory": folder["path"],
            "activeAnimeProfileId": anime["id"], "activeAnimeProfileName": anime["name"],
            "activeAnimeDirectory": anime_folder["path"], "animeTags": [], "enableSeasonFolders": True,
            "monitorNewItems": "all"}, h)
        print(f"  Sonarr: profile {profile['name']}, anime {anime['name']}")

    call("POST", f"{SEERR}/settings/network", {"trustProxy": True}, h)
    call("POST", f"{SEERR}/settings/initialize", headers=h)
    save_env("SEERR_API_KEY", call("GET", f"{SEERR}/settings/main", headers=h)[0]["apiKey"])
    try:      # Seerr tests TheTVDB before it accepts this; not worth failing for
        call("PUT", f"{SEERR}/settings/metadatas", {"tv": "tmdb", "anime": "tvdb"}, h)
    except Failed as e:
        print(f"  anime stays on TMDB numbering for now: {e}")
    call("POST", f"{SEERR}/settings/jellyfin/sync", {"start": True}, h)
    for job in ("radarr-scan", "sonarr-scan"):
        call("POST", f"{SEERR}/settings/jobs/{job}/run", headers=h)
    print("Seerr: ready at :8108. Apply the last settings with:\n"
          "  docker compose restart seerr && docker compose up -d --no-deps command-center")


# --- Cleanuparr --------------------------------------------------------------

def cleanuparr_headers(env: dict) -> dict:
    if key := env.get("CLEANUPARR_API_KEY"):
        return {"X-Api-Key": key}
    print("Cleanuparr: sign in with its admin account")
    ans, _ = call("POST", f"{CLEANUPARR}/auth/login", {"username": input("  Cleanuparr username: ").strip(),
                                                       "password": getpass.getpass("  Cleanuparr password: ")})
    if ans.get("requiresTwoFactor"):
        ans, _ = call("POST", f"{CLEANUPARR}/auth/login/2fa", {
            "loginToken": ans["loginToken"], "code": input("  2FA code: ").strip(), "isRecoveryCode": False})
    token = (ans.get("tokens") or ans)["accessToken"]
    key = call("GET", f"{CLEANUPARR}/account/api-key", headers={"Authorization": f"Bearer {token}"})[0]["apiKey"]
    save_env("CLEANUPARR_API_KEY", key)
    return {"X-Api-Key": key}


def set_dry_run(h: dict, on: bool, **extra) -> None:
    general, _ = call("GET", f"{CLEANUPARR}/configuration/general", headers=h)
    call("PUT", f"{CLEANUPARR}/configuration/general", {**general, **extra, "dryRun": on}, h)
    if call("GET", f"{CLEANUPARR}/configuration/general", headers=h)[0]["dryRun"] is not on:
        raise Failed("Cleanuparr didn't keep the dry-run setting")


def categories(sonarr_key: str, radarr_key: str) -> list:
    """The qBittorrent categories Sonarr and Radarr really use."""
    found = []
    for url, key, field in ((SONARR, sonarr_key, "tvCategory"), (RADARR, radarr_key, "movieCategory")):
        clients, _ = call("GET", f"{url}/downloadclient", headers={"X-Api-Key": key})
        found += [f.get("value") for c in clients if c.get("implementation") == "QBittorrent" and c.get("enable")
                  for f in c.get("fields", []) if f.get("name") == field]
    if len(found) < 2 or not all(found):
        raise Failed(f"Sonarr and Radarr each need a category in their download client; found {found}")
    return sorted(set(found))


def setup_cleanuparr(env: dict) -> None:
    sonarr_key, radarr_key, qb_pass = need(env, "SONARR_API_KEY", "RADARR_API_KEY", "QBITTORRENT_PASS")
    image = subprocess.run(["docker", "inspect", "-f", "{{.Config.Image}}", "cleanuparr"],
                           capture_output=True, text=True).stdout.strip()
    if ":2.10." in image:
        raise Failed("upgrade it first: in 2.10, searches from a dry run start for real once it ends")
    h = cleanuparr_headers(env)
    c = f"{CLEANUPARR}/configuration"
    clients = call("GET", f"{c}/download_client", headers=h)[0]["clients"]
    # The rule is added last, so its presence means "finished".
    if clients and any(r["name"] == RULE for r in call("GET", f"{CLEANUPARR}/seeding-rules/{clients[0]['id']}", headers=h)[0]):
        print("Cleanuparr: already set up. See --report and --live")
        return
    cats = categories(sonarr_key, radarr_key)
    set_dry_run(h, True, ignoredDownloads=["keep"], connectivityCheckEnabled=True,
                connectivityCheckUrls=["https://github.com"], strikeInactivityWindowHours=24)
    # Before anything can clean: these protect downloads still waiting for import.
    for app, port, key, version in (("sonarr", 8989, sonarr_key, 4), ("radarr", 7878, radarr_key, 6)):
        if not call("GET", f"{c}/{app}", headers=h)[0].get("instances"):
            inst = {"enabled": True, "name": app.title(), "url": f"http://{app}:{port}", "apiKey": key, "version": version}
            call("POST", f"{c}/{app}/instances/test", inst, h)
            call("POST", f"{c}/{app}/instances", inst, h)

    call("PUT", f"{c}/queue_cleaner", {
        "enabled": True, "cronExpression": HOURLY, "useAdvancedScheduling": False, "ignoredDownloads": [],
        "processNoContentId": False, "downloadingMetadataMaxStrikes": 24,
        "failedImport": {"maxStrikes": 24, "ignorePrivate": False, "deletePrivate": False,
                         "skipIfNotFoundInClient": True, "patterns": ["upgrade for existing"], "patternMode": "Include",
                         "changeCategory": False, "forceImport": False, "forceImportMaxTries": 3},
        "errored": {"maxStrikes": 0, "ignorePrivate": False, "deletePrivate": False, "changeCategory": False}}, h)
    if not call("GET", f"{CLEANUPARR}/queue-rules/stall", headers=h)[0]:
        call("POST", f"{CLEANUPARR}/queue-rules/stall", {
            "name": "Dead", "enabled": True, "maxStrikes": 72, "privacyType": "Public", "contentType": "All",
            "minCompletionPercentage": 0, "maxCompletionPercentage": 100, "resetStrikesOnProgress": True,
            "minimumProgress": "10MB", "deletePrivateTorrentsFromClient": False, "changeCategory": False}, h)
    blocklist = {"enabled": True, "blocklistType": "Blacklist",
                 "blocklistPath": "https://cleanuparr.pages.dev/static/blacklist_permissive"}
    call("PUT", f"{c}/malware_blocker", {
        "enabled": True, "cronExpression": EVERY_MINUTE, "useAdvancedScheduling": False, "ignoredDownloads": [],
        "ignorePrivate": False, "deletePrivate": False, "processNoContentId": False, "deleteIfAnyFileBlocked": False,
        "sonarr": blocklist, "radarr": blocklist}, h)
    if env.get("ALERT_TELEGRAM_BOT_TOKEN") and env.get("ALERT_TELEGRAM_CHAT_ID"):
        if not call("GET", f"{c}/notification_providers", headers=h)[0]["providers"]:
            call("POST", f"{c}/notification_providers/telegram", {
                "name": "Telegram", "isEnabled": True, "botToken": env["ALERT_TELEGRAM_BOT_TOKEN"],
                "chatId": env["ALERT_TELEGRAM_CHAT_ID"], "sendSilently": False,
                "onQueueItemDeleted": True, "onDownloadCleaned": True, "onCategoryChanged": True}, h)
    else:
        print("  no ALERT_TELEGRAM_* in .env: Cleanuparr won't tell you what it removes")
    # qBittorrent last: until it's there, nothing above can touch a torrent.
    client = {"enabled": True, "name": "qBittorrent", "typeName": "qBittorrent", "host": "http://gluetun:8080",
              "username": env.get("QBITTORRENT_USER") or "admin", "password": qb_pass}
    if not clients:
        call("POST", f"{c}/download_client/test", client, h)
        call("POST", f"{c}/download_client", client, h)
    cid = call("GET", f"{c}/download_client", headers=h)[0]["clients"][0]["id"]
    call("PUT", f"{CLEANUPARR}/unlinked-config/{cid}", {
        "enabled": True, "targetCategory": UNLINKED_TAG, "useTag": True, "ignoredRootDirs": [],
        "categories": cats}, h)
    call("PUT", f"{c}/download_cleaner", {"enabled": True, "cronExpression": HOURLY,
                                          "useAdvancedScheduling": False, "ignoredDownloads": []}, h)
    call("POST", f"{CLEANUPARR}/seeding-rules/{cid}", {
        "name": RULE, "categories": cats, "trackerPatterns": [], "tagsAny": [UNLINKED_TAG],
        "tagsAll": [], "privacyType": "Public", "maxRatio": -1, "minSeedTime": 0, "maxSeedTime": 0, "minSeeders": 0,
        "maxInactiveDays": 3, "deleteSourceFiles": True, "action": "Delete"}, h)
    print("Cleanuparr: ready, in DRY RUN. Look at --report tomorrow, then decide about --live.")


def report(env: dict) -> None:
    h = cleanuparr_headers(env)
    dry = call("GET", f"{CLEANUPARR}/configuration/general", headers=h)[0]["dryRun"]
    print(f"Cleanuparr is {'in DRY RUN: nothing below really happened' if dry else 'LIVE'}\n\nStrikes so far:")
    for s in call("GET", f"{CLEANUPARR}/strikes?page=1&pageSize=100", headers=h)[0].get("items", []):
        print(f"  {s.get('title')}  {s.get('strikesByType')}")
    print("\nRemoved or tagged:")
    seen = set()
    for e in call("GET", f"{CLEANUPARR}/events?page=1&pageSize=200", headers=h)[0].get("items", []):
        line = f"  {e.get('eventType')}: {e.get('message')}"
        if e.get("eventType") in ("QueueItemDeleted", "DownloadCleaned", "CategoryChanged") and line not in seen:
            seen.add(line)
            print(line)


def go_live(env: dict) -> None:
    h = cleanuparr_headers(env)
    c = f"{CLEANUPARR}/configuration"
    # Without these, finished downloads waiting for import would be fair game.
    for app in ("sonarr", "radarr"):
        if not any(i.get("enabled") for i in call("GET", f"{c}/{app}", headers=h)[0].get("instances", [])):
            raise Failed(f"{app} isn't connected in Cleanuparr; run this script without options first")
    print("Cleanuparr will really remove torrents and their downloaded files, by the rules\n"
          "at the top of this script. Library files can't be touched.")
    if input("Type yes to go live: ").strip().lower() != "yes":
        print("Nothing changed.")
        return
    set_dry_run(h, False)
    print("Cleanuparr is live. Each removal is announced on Telegram.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Set up Seerr and Cleanuparr through their APIs.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--report", action="store_true", help="what Cleanuparr did, or would do")
    g.add_argument("--live", action="store_true", help="end Cleanuparr's dry run")
    args = ap.parse_args()
    steps = [report] if args.report else [go_live] if args.live else [setup_seerr, setup_cleanuparr]
    failed = False
    for step in steps:
        try:
            step(read_env())
        except Failed as e:      # one app's trouble shouldn't stop the other
            print(f"  ✗ {step.__name__.replace('_', ' ')}: {e}\n    Fix that and run it again.")
            failed = True
    return failed


if __name__ == "__main__":
    sys.exit(main())
