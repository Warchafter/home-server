#!/usr/bin/env python3
"""
selftest.py — exercise the MCP server's pure helpers without a server.

    python3 mcp/selftest.py

Stubs the `mcp` and `httpx` packages if they are not installed locally, builds
a throwaway media tree with real hardlinks to check the orphan accounting,
and feeds canned Docker events / log text through the aggregation code.
"""

import asyncio
import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# --- stubs for packages the dev machine may not have ---------------------------
try:
    import mcp.server.fastmcp  # noqa: F401
except ImportError:
    fast = types.ModuleType("mcp.server.fastmcp")

    class FastMCP:  # minimal: decorators return the function unchanged
        def __init__(self, *a, **k): ...
        def tool(self, *a, **k): return lambda f: f
        def custom_route(self, *a, **k): return lambda f: f
        def run(self, *a, **k): ...

    fast.FastMCP = FastMCP
    pkg = types.ModuleType("mcp"); srv = types.ModuleType("mcp.server")
    pkg.server = srv; srv.fastmcp = fast
    sys.modules.update({"mcp": pkg, "mcp.server": srv, "mcp.server.fastmcp": fast})
try:
    import httpx  # noqa: F401
except ImportError:
    hx = types.ModuleType("httpx")

    class _E(Exception): ...
    class AsyncClient:  # never used in the self-test
        def __init__(self, *a, **k): ...
    hx.AsyncClient = AsyncClient; hx.HTTPStatusError = _E
    sys.modules["httpx"] = hx
try:
    import starlette.requests  # noqa: F401
except ImportError:
    st = types.ModuleType("starlette"); rq = types.ModuleType("starlette.requests"); rs = types.ModuleType("starlette.responses")
    rq.Request = object; rs.PlainTextResponse = object
    sys.modules.update({"starlette": st, "starlette.requests": rq, "starlette.responses": rs})

# --- media tree with hardlinks ------------------------------------------------
tmp = tempfile.mkdtemp(prefix="mcp-selftest-")
os.environ["MEDIA_ROOT"] = tmp
os.environ["HOST_RESOLVE_DIR"] = os.path.join(tmp, "resolve")
os.makedirs(os.path.join(tmp, "downloads/complete/Show.S01E01-GRP"))
os.makedirs(os.path.join(tmp, "downloads/complete/Orphan.Movie.2020"))
os.makedirs(os.path.join(tmp, "downloads/incomplete"))
os.makedirs(os.path.join(tmp, "tv/Show/Season 1"))
os.makedirs(os.path.join(tmp, "resolve"))
big = b"x" * (2 * 1024 * 1024)
with open(os.path.join(tmp, "downloads/complete/Show.S01E01-GRP/ep.mkv"), "wb") as f: f.write(big)
os.link(os.path.join(tmp, "downloads/complete/Show.S01E01-GRP/ep.mkv"), os.path.join(tmp, "tv/Show/Season 1/Show - S01E01.mkv"))
with open(os.path.join(tmp, "downloads/complete/Show.S01E01-GRP/info.nfo"), "wb") as f: f.write(b"n" * 100)
with open(os.path.join(tmp, "downloads/complete/Orphan.Movie.2020/movie.mkv"), "wb") as f: f.write(big * 3)
with open(os.path.join(tmp, "downloads/incomplete/part.mkv"), "wb") as f: f.write(big)
with open(os.path.join(tmp, "resolve/resolv.conf"), "w") as f: f.write("nameserver 100.100.100.100\nnameserver 192.168.0.1\nsearch example.ts.net\n")

import core  # noqa: E402
import docker_tools  # noqa: E402
import media_tools  # noqa: E402
import apps  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + (f"  {detail}" if detail and not cond else ""))
    if not cond:
        fails += 1


# parse_duration / up_minutes / demux
check("parse_duration", core.parse_duration("30m") == 1800 and core.parse_duration("2h") == 7200 and core.parse_duration("1d") == 86400 and core.parse_duration("", 5) == 5 and core.parse_duration(45) == 45)
try:
    core.parse_duration("soon"); check("parse_duration rejects junk", False)
except ValueError:
    check("parse_duration rejects junk", True)
um = core.up_minutes
check("up_minutes", um("Up 23 seconds (health: starting)") < 1 and um("Up About a minute") == 1 and um("Up 5 minutes (health: starting)") == 5 and um("Up 2 months") == 86400 and um("Exited (1) 2 minutes ago") is None)
frame = b"\x01\x00\x00\x00\x00\x00\x00\x05hello" + b"\x02\x00\x00\x00\x00\x00\x00\x06 world"
check("demux_logs", core.demux_logs(frame) == "hello world" and core.demux_logs(b"plain text\n") == "plain text\n")

# media: hardlink-aware usage + orphans
u = media_tools._usage("downloads/complete", 10)
by = {e["name"]: e for e in u["entries"]}
check("usage shared vs unique", by["Show.S01E01-GRP"]["shared"] == "2.0MB" and by["Orphan.Movie.2020"]["unique"] == "6.0MB", str(by))
o = media_tools._orphans(1, 10)
check("orphans: only the single-link movie", o["orphans"]["files"] == 1 and o["orphans"]["reclaimable"] == "6.0MB" and o["by_torrent"][0]["name"] == "Orphan.Movie.2020", json.dumps(o["orphans"]))
check("orphans: nfo below size floor ignored", o["small_orphans_ignored"] == "100.0B", o["small_orphans_ignored"])
check("orphans: hardlinked bytes counted", o["hardlinked_into_library"]["size"] == "2.0MB" and o["incomplete_downloads"]["size"] == "2.0MB")
try:
    media_tools._safe_path("../etc"); check("path traversal blocked", False)
except ValueError:
    check("path traversal blocked", True)

# docker: restart_events aggregation and log grep with patched backends
events = "\n".join(json.dumps(e) for e in [
    {"Type": "container", "Action": "start", "Actor": {"Attributes": {"name": "radarr"}}, "time": 1700000000},
    {"Type": "container", "Action": "die", "Actor": {"Attributes": {"name": "radarr", "exitCode": "1"}}, "time": 1700000030},
    {"Type": "container", "Action": "start", "Actor": {"Attributes": {"name": "radarr"}}, "time": 1700000060},
    {"Type": "container", "Action": "die", "Actor": {"Attributes": {"name": "radarr", "exitCode": "1"}}, "time": 1700000090},
    {"Type": "container", "Action": "start", "Actor": {"Attributes": {"name": "radarr"}}, "time": 1700000120},
    {"Type": "container", "Action": "health_status: unhealthy", "Actor": {"Attributes": {"name": "radarr"}}, "time": 1700000150},
    {"Type": "container", "Action": "start", "Actor": {"Attributes": {"name": "caddy"}}, "time": 1700000200},
]).encode()


async def fake_docker_get(path, params=None, raw=False, timeout=15):
    if path == "/events":
        return events
    if path.endswith("/logs"):
        return b"2026-10-05T22:31:48Z level=error msg=\"write to WAL: no space left on device\"\n2026-10-05T22:32:01Z info ok\n2026-10-05T22:33:02Z level=error no space left on device again\n"
    raise AssertionError(path)

docker_tools.docker_get = fake_docker_get
ev = asyncio.run(docker_tools.restart_events("1h"))
r = ev["containers"][0]
check("restart_events aggregation", r["container"] == "radarr" and r["starts"] == 3 and r["dies"] == 2 and r["exit_codes"] == {"1": 2} and r["unhealthy"] == 1 and r["flag"] == "restart loop?", json.dumps(r))
g = asyncio.run(docker_tools.service_logs_grep("prometheus", "no space left", since="1h", max_matches=5))
check("service_logs_grep", g["matches"] == 2 and g["lines_scanned"] == 3 and g["first_match"].startswith("2026-10-05T22:31") and len(g["sample"]) == 2, json.dumps(g))

# apps: nameserver parsing + queue record shaping
ns = apps._nameservers(os.path.join(tmp, "resolve/resolv.conf"))
check("nameservers parsed", ns == ["100.100.100.100", "192.168.0.1"], str(ns))
qr = apps._queue_record("radarr", {"title": "Movie.2020", "movie": {"title": "Movie"}, "status": "completed", "trackedDownloadStatus": "warning", "trackedDownloadState": "importBlocked", "size": 5e9, "sizeleft": 0, "statusMessages": [{"title": "x", "messages": ["No files found are eligible for import"]}]})
check("queue record", qr["for"] == "Movie" and qr["tracked"] == "warning/importBlocked" and qr["messages"] == ["No files found are eligible for import"], json.dumps(qr))
t = apps._torrent({"name": "n", "state": "missingFiles", "progress": 1, "size": 1e9, "ratio": 1.234, "eta": 8640000, "added_on": 1700000000})
check("torrent shaping", t["progress"] == 100 and t["ratio"] == 1.23 and t["eta_min"] is None and t["added"] == "2023-11-14T22:13:20Z", json.dumps(t))
t = apps._torrent({"name": "n", "tracker": "https://tracker.example.org:443/a1b2c3passkey/announce"})
check("torrent tracker hides passkey", t["tracker"] == "tracker.example.org", json.dumps(t))

import docker_tools
key = "0123456789abcdef0123456789abcdef"
for text in (f"http://prowlarr:9696/2/download?apikey={key}&link=abc&file=x", f'{{"apiKey": "{key}", "a": 1}}', f"X-Api-Key: {key}", f"X-Emby-Token={key}",
             f"Authorization: Bearer {key}", f'MediaBrowser Token="{key}", Client="x"', f"https://api.telegram.org/bot12345:{key}/sendMessage", f"smtp://me:{key}@mail:25"):
    out = docker_tools.redact(text)
    check(f"log redaction: {text.split(key)[0][-28:]}…", key not in out and out == text.replace(key, "<redacted>"), out)
for text, hidden in (('{"password":"hunter2"}', "hunter2"), ("password: hunter2", "hunter2"), ("url=http%3A%2F%2Fx%3Fapikey%3Dabc123def", "abc123def"),
                     ("Authorization: Basic YWRtaW46aHVudGVyMjIyMg==", "YWRtaW46"), ("WIREGUARD_PRIVATE_KEY=abc/def+x=", "abc/def"), ("https://discord.com/api/webhooks/123/AbC-d_e", "AbC-d_e"),
                     ("A temporary password is provided for this session: Xk3pQ9", "Xk3pQ9")):
    check(f"log redaction: {text[:28]}…", hidden not in docker_tools.redact(text), docker_tools.redact(text))
for text in ("Unexpected token: } in JSON", "Token expired, signing in again", "wrong password for user admin", "GET http://sonarr:8989/api/v3/queue?page=1", "hash=abcdef0123456789abcdef"):
    check(f"log redaction leaves alone: {text[:30]}", docker_tools.redact(text) == text, docker_tools.redact(text))

packs = apps._by_download([{"id": 1, "downloadId": "A", "title": "Pack"}, {"id": 2, "downloadId": "A", "title": "Pack"}, {"id": 3, "title": "Waiting"},
                           {"id": 4, "title": "Waiting pack"}, {"id": 5, "title": "Waiting pack"}])
check("queue: a season pack is one download", [(r["title"], r["episodes"]) for r in packs] == [("Pack", 2), ("Waiting", 1), ("Waiting pack", 2)], json.dumps(packs))
check("queue record shows a pack's size", apps._queue_record("sonarr", packs[0])["episodes"] == 2 and "episodes" not in apps._queue_record("sonarr", packs[1]))



async def _broken_queue(app, path, params=None, timeout=None):
    if path == "queue":
        raise RuntimeError("HTTP 500")
    return {"series": [], "wanted/missing": {"totalRecords": 3}}.get(path, [])

real_arr_get, apps.arr_get = apps.arr_get, _broken_queue
q = asyncio.run(apps.arr_overview("sonarr"))["queue"]
apps.arr_get = real_arr_get
check("queue: an app that doesn't answer isn't an empty queue", q["total"] is None, json.dumps(q))

# container name validation: no path/query injection into the Docker API
for bad in ["gluetun/json#", "backrest/archive?path=/config", "../x", "", "a b", ".hidden", "x" * 200]:
    try:
        core.container_ref(bad); check(f"container_ref rejects {bad[:20]!r}", False)
    except ValueError:
        check(f"container_ref rejects {bad[:20]!r}", True)
check("container_ref accepts names", all(core.container_ref(n) == n for n in ["gluetun", "vaultwarden-backup", "home_server.1", "3f2a9c"]))

# auth: bearer gate on /mcp, /health always open, non-http scopes pass through
import auth  # noqa: E402


async def _probe(path, headers=(), scope_type="http"):
    seen, sent = [], []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    async def send(msg):
        sent.append(msg)

    gate = auth.BearerAuth(inner, "s3cret")
    await gate({"type": scope_type, "path": path, "headers": list(headers)}, None, send)
    status = sent[0]["status"] if sent else None
    return bool(seen), status

check("auth: no token -> 401", asyncio.run(_probe("/mcp")) == (False, 401))
check("auth: wrong token -> 401", asyncio.run(_probe("/mcp", [(b"authorization", b"Bearer nope")])) == (False, 401))
check("auth: basic scheme rejected", asyncio.run(_probe("/mcp", [(b"authorization", b"Basic s3cret")])) == (False, 401))
check("auth: right token passes", asyncio.run(_probe("/mcp", [(b"Authorization", b"Bearer s3cret")])) == (True, None))
check("auth: /health open", asyncio.run(_probe("/health")) == (True, None))
check("auth: lifespan passes", asyncio.run(_probe("", scope_type="lifespan")) == (True, None))

# admin tools: allowlist, redaction, profile and custom-format helpers
import admin_tools as A  # noqa: E402

for m, p in [("PUT", "qualityprofile/7"), ("POST", "customformat"), ("POST", "command"), ("PUT", "series/21"), ("PUT", "importlist/3")]:
    try:
        A.check_arr_write("sonarr", m, p); check(f"admin allows {m} {p}", True)
    except PermissionError:
        check(f"admin allows {m} {p}", False)
for app, m, p in [("sonarr", "DELETE", "series/21"), ("sonarr", "PUT", "series/21/../../system/shutdown"), ("sonarr", "POST", "system/shutdown"),
                  ("sonarr", "PUT", "qualityprofile"), ("sonarr", "POST", "series"), ("sonarr", "PUT", "downloadclient/1"), ("prowlarr", "POST", "command")]:
    try:
        A.check_arr_write(app, m, p); check(f"admin refuses {app} {m} {p}", False)
    except PermissionError:
        check(f"admin refuses {app} {m} {p}", True)
check("admin jellyfin allowlist", bool(A.JELLYFIN_WRITE_ALLOW.fullmatch("Library/Refresh")) and not A.JELLYFIN_WRITE_ALLOW.fullmatch("Users/x/Delete"))

red = A.redact_fields([{"name": "accessToken", "value": "AT"}, {"name": "clientSecret", "value": "s", "privacy": "password"},
                       {"name": "listStatus", "value": 1}, {"name": "apiKey", "value": ""}])
check("admin redacts secrets", red == {"accessToken": "<redacted>", "clientSecret": "<redacted>", "listStatus": 1, "apiKey": ""}, json.dumps(red))


def _q(i, n, on=False):
    return {"quality": {"id": i, "name": n}, "items": [], "allowed": on}


prof = {"cutoff": 7, "items": [_q(4, "HDTV-1080p"), {"id": 1001, "name": "WEB 1080p", "allowed": True, "items": [_q(3, "WEBDL-1080p"), _q(15, "WEBRip-1080p")]},
                               _q(7, "Bluray-1080p", True), _q(19, "Bluray-2160p")]}
p1 = json.loads(json.dumps(prof))
notes = A.apply_qualities(p1, ["webrip-1080p", "Bluray-2160p"], "Bluray-2160p")
check("admin profile: inner name allows group, cutoff moves", [i["allowed"] for i in p1["items"]] == [False, True, False, True]
      and p1["cutoff"] == 19 and p1["items"][1]["items"][0]["allowed"], json.dumps(notes))
for bad_args in ((["Nope"], None), (["HDTV-1080p"], None), (["HDTV-1080p"], "Bluray-1080p")):
    try:
        A.apply_qualities(json.loads(json.dumps(prof)), *bad_args); check(f"admin profile rejects {bad_args}", False)
    except ValueError:
        check(f"admin profile rejects {bad_args}", True)

schema = [{"implementation": "ReleaseTitleSpecification", "presets": [], "fields": [{"name": "value", "value": None}]}]
specs = A.build_specs(schema, [{"name": "AV1", "implementation": "ReleaseTitleSpecification", "required": True, "fields": {"value": r"\bAV1\b"}}])
check("admin custom format from schema", specs[0]["fields"][0]["value"] == r"\bAV1\b" and specs[0]["required"] and "presets" not in specs[0]
      and schema[0]["fields"][0]["value"] is None)
try:
    A.build_specs(schema, [{"implementation": "ReleaseTitleSpecification", "fields": {"regex": "x"}}]); check("admin custom format rejects bad field", False)
except ValueError:
    check("admin custom format rejects bad field", True)
items = [{"id": 1, "name": "Anime"}, {"id": 2, "name": "Anime 4K"}, {"id": 3, "name": "HD-1080p"}]
check("admin pick exact beats substring", A.pick(items, "anime", "p")["id"] == 1 and A.pick(items, "4k", "p")["id"] == 2 and A.pick(items, "3", "p")["id"] == 3)
try:
    A.pick(items, "an", "p"); check("admin pick refuses ambiguous", False)
except ValueError:
    check("admin pick refuses ambiguous", True)

enc = {"HardwareDecodingCodecs": ["h264", "hevc"], "EnableDecodingColorDepth10Hevc": False, "EnableThrottling": True, "VaapiDevice": "/dev/dri/renderD128"}
n = A.apply_transcoding(enc, {"hevc_10bit": True, "throttling": True}, ["vp9"], ["h264"])
check("admin transcoding switches", enc["EnableDecodingColorDepth10Hevc"] is True and enc["HardwareDecodingCodecs"] == ["hevc", "vp9"]
      and enc["VaapiDevice"] == "/dev/dri/renderD128" and len(n) == 3, json.dumps(n))
for bad in (({"VaapiDevice": True}, None), (None, ["x264"])):
    try:
        A.apply_transcoding(dict(enc), bad[0], bad[1], None); check(f"admin transcoding rejects {bad}", False)
    except ValueError:
        check(f"admin transcoding rejects {bad}", True)
check("admin jellyfin allows encoding config", bool(A.JELLYFIN_WRITE_ALLOW.fullmatch("System/Configuration/encoding"))
      and not A.JELLYFIN_WRITE_ALLOW.fullmatch("System/Configuration"))


# admin: queue, import settings and playback writes, against fake apps
class FakeHTTP:
    calls: list = []

    def __init__(self, *a, **k): ...
    async def __aenter__(self): return self
    async def __aexit__(self, *a): ...

    async def request(self, method, url, json=None, params=None):
        FakeHTTP.calls.append((method, url, json, params))
        return types.SimpleNamespace(status_code=200, content=b"", text="")

    async def post(self, url, json=None):
        return await self.request("POST", url, json)


def refused(name, fn, *exc):
    try:
        asyncio.run(fn) if asyncio.iscoroutine(fn) else fn()
        check(name, False, "went through")
    except (exc or (PermissionError,)):
        check(name, True)


MM = {"id": 1, "minimumFreeSpaceWhenImporting": 100, "importExtraFiles": False, "extraFileExtensions": "srt", "useScriptImport": False,
      "scriptImportPath": "", "recycleBin": ""}
DELAYS = [{"id": 2, "torrentDelay": 5, "tags": [7]}, {"id": 1, "enableTorrent": True, "torrentDelay": 0, "bypassIfHighestQuality": True, "tags": []}]
def _row(id, dl, title, show, status="downloading", size=9, left=9, added="2026-12-21T00:00:00Z", monitored=True):
    return {"id": id, "title": title, "status": status, "size": size, "sizeleft": left, **({"downloadId": dl} if dl else {}),
            **({"added": added} if added else {}), **({"series": {"title": show, "monitored": monitored}} if show else {})}


QUEUE = [_row(11, "FFS", "Fate.S01.VOSTFR-KAF", "Fate"), _row(12, "FFS", "Fate.S01.VOSTFR-KAF", "Fate"),
         _row(13, "BCS", "Better.Call.Saul.S03E08", "Better Call Saul", "warning"),
         _row(14, "META", "Kick-Ass", "Kick-Ass", "queued", 0, 0),
         _row(15, "PB1", "Peaky.Blinders.S02E01", "Peaky Blinders", "completed", 9, 0),
         _row(16, "PB2", "Peaky.Blinders.S02E02", "Peaky Blinders", "warning", 9, 0),
         _row(17, "MIB", "Men.in.Black.1997", None, "completed", 9, 0),
         _row(18, "HAND", "Added.by.hand.S01E01", "Heat", added=None),
         _row(19, None, "Waiting.S01.Pack", "Heat", "delay"), _row(20, None, "Waiting.S01.Pack", "Heat", "delay"),
         _row(21, "UNM", "Unmonitored.S01E01", "Heat", monitored=False)]
LISTED: list = []          # what the queue still shows after a removal
EPISODES = [{"id": 101, "seasonNumber": 1, "episodeNumber": 1, "hasFile": True, "airDateUtc": "2026-01-01T00:00:00Z"},
            {"id": 102, "seasonNumber": 1, "episodeNumber": 2, "hasFile": False, "airDateUtc": "2026-01-08T00:00:00Z"},
            {"id": 103, "seasonNumber": 1, "episodeNumber": 3, "hasFile": False, "airDateUtc": "2999-01-01T00:00:00Z"}]
RELEASES = [{"title": "Fate S01 VOSTFR", "rejections": ["Custom Formats French release, x265 have score -10000 below Series' profile minimum 0"], "seeders": 90,
             "downloadUrl": "http://prowlarr:9696/1/download?apikey=SECRET", "guid": "SECRET", "customFormatScore": -10000},
            {"title": "Fate S01 VOSTFR 2", "rejections": ["Custom Formats French release have score -10000 below Series' profile minimum 0"], "customFormatScore": -10000},
            {"title": "Fate S01 English", "rejections": [], "seeders": 3, "customFormatScore": 0}]
asked: list = []
AUTO_SEARCH = True


def dropped() -> dict:
    """The one queue removal among the calls so far, as its query parameters; the rest must be the refresh."""
    calls, FakeHTTP.calls = FakeHTTP.calls, []
    rest = [c for c in calls if c[0] != "DELETE"]
    check("admin drop: refreshes the queue afterwards", [c[2] for c in rest] == [{"name": "RefreshMonitoredDownloads"}], str(rest))
    (_, url, _, sent), = [c for c in calls if c[0] == "DELETE"]
    return {"id": url.rsplit("/", 1)[1], **sent}


async def fake_arr_get(app, path, params=None, timeout=None):
    asked.append((path, params))
    if path == "queue" and any(c[0] == "DELETE" for c in FakeHTTP.calls):
        return {"records": LISTED}
    return json.loads(json.dumps({"config/mediamanagement": MM, "config/mediamanagement/1": MM, "delayprofile": DELAYS, "delayprofile/1": DELAYS[1], "config/downloadclient": {"autoRedownloadFailed": AUTO_SEARCH},
                                  "queue": {"records": QUEUE}, "series": [{"id": 34, "title": "Fate", "seriesType": "anime"}, {"id": 28, "title": "Better Call Saul", "seriesType": "standard"}],
                                  "episode": EPISODES, "release": RELEASES}[path]))


USERS = [{"Name": "kid", "Id": "a" * 32, "Policy": {"IsAdministrator": False, "EnablePlaybackRemuxing": True}},
         {"Name": "owner", "Id": "b" * 32, "Policy": {"IsAdministrator": True, "EnablePlaybackRemuxing": False, "EnableVideoPlaybackTranscoding": True}}]
ENCODING = {"EncoderAppPath": "/usr/lib/ffmpeg", "EnableThrottling": False, "HardwareDecodingCodecs": ["h264"]}
FOLDERS = [{"Name": "Anime", "ItemId": "lib1", "LibraryOptions": {"EnableRealtimeMonitor": False, "PathInfos": [{"Path": "/media/anime"}]}}]


async def fake_jellyfin_get(path, params=None):
    return json.loads(json.dumps({"Users": USERS, "System/Configuration/encoding": ENCODING, "Library/VirtualFolders": FOLDERS,
                                  **{f"Users/{u['Id']}": u for u in USERS}}[path]))

A.httpx.AsyncClient, A.arr_get, A.jellyfin_get, A.JELLYFIN_API_KEY = FakeHTTP, fake_arr_get, fake_jellyfin_get, "k"
A.ARR["sonarr"]["key"], A.SETTLE_SECONDS = "k", 0

ok = {"removeFromClient": "false"}
A.check_arr_write("sonarr", "DELETE", "queue/5", ok)
for params in (None, {}, {"removeFromClient": "true"}, {"removeFromClient": False}):
    refused(f"admin queue removal needs removeFromClient=false, not {params}", lambda: A.check_arr_write("sonarr", "DELETE", "queue/5", params))
for path in ("queue/bulk", "queue", "series/5", "episodefile/5", "queue/5/../../series/5", "customformat/5"):
    refused(f"admin refuses DELETE {path}", lambda: A.check_arr_write("sonarr", "DELETE", path, ok))
refused("admin refuses config/host", lambda: A.check_arr_write("sonarr", "PUT", "config/host/1"))
refused("admin refuses other Jellyfin user calls", A._jellyfin_post("Users/" + "a" * 32 + "/Password", {}))
refused("admin settings: a script path can't ride along", A._arr_write("sonarr", "PUT", "config/mediamanagement/1", {**MM, "importExtraFiles": True, "useScriptImport": True, "scriptImportPath": "/x"}))
refused("admin settings: dropping a key counts as a change", A._arr_write("sonarr", "PUT", "delayprofile/1", {"id": 1, "torrentDelay": 120}))
policy = "Users/" + "a" * 32 + "/Policy"
refused("admin refuses making a Jellyfin user admin", A._jellyfin_post(policy, {"IsAdministrator": True, "EnablePlaybackRemuxing": True}))
refused("admin refuses a policy with keys missing", A._jellyfin_post(policy, {"EnablePlaybackRemuxing": False}))
refused("admin refuses another ffmpeg path", A._jellyfin_post("System/Configuration/encoding", {**ENCODING, "EncoderAppPath": "/tmp/x"}))
refused("admin refuses other library options", A._jellyfin_post("Library/VirtualFolders/LibraryOptions", {"Id": "lib1", "LibraryOptions": {"EnableRealtimeMonitor": True, "PathInfos": []}}))
check("admin: nothing was sent by a refused write", FakeHTTP.calls == [], str(FakeHTTP.calls))

r = asyncio.run(A.arr_drop_download("sonarr", "fate", dry_run=True))
check("admin drop: dry run sends nothing", FakeHTTP.calls == [] and "would_change" in r, json.dumps(r))
r = asyncio.run(A.arr_drop_download("sonarr", "fate"))
check("admin drop: one call for a whole pack, torrent kept, blocked, searches again", "searching for another" in r["changed"] and "warning" not in r
      and dropped() == {"id": "11", "removeFromClient": "false", "changeCategory": "false", "blocklist": "true", "skipRedownload": "false"}, json.dumps(r))
asyncio.run(A.arr_drop_download("sonarr", "Better.Call.Saul.S03E08", block=False))
check("admin drop: a duplicate is only forgotten", dropped() == {"id": "13", "removeFromClient": "false", "changeCategory": "false", "blocklist": "false", "skipRedownload": "true"})
asyncio.run(A.arr_drop_download("sonarr", "Kick-Ass"))
check("admin drop: a torrent stuck on metadata isn't finished", dropped()["blocklist"] == "true")
r = asyncio.run(A.arr_drop_download("sonarr", "Waiting.S01.Pack"))
check("admin drop: a pack waiting out the delay is one download", dropped()["id"] == "19" and "searching" not in r["changed"], json.dumps(r))
r = asyncio.run(A.arr_drop_download("sonarr", "Unmonitored"))
check("admin drop: no search is claimed for an unmonitored show", dropped()["blocklist"] == "true" and "searching" not in r["changed"], json.dumps(r))
AUTO_SEARCH = False
r = asyncio.run(A.arr_drop_download("sonarr", "Better.Call.Saul"))
check("admin drop: no search is claimed when the app won't do one", dropped()["skipRedownload"] == "false" and "searching" not in r["changed"], json.dumps(r))
AUTO_SEARCH, LISTED = True, [QUEUE[2]]
r = asyncio.run(A.arr_drop_download("sonarr", "Better.Call.Saul"))
check("admin drop: says so when the app still lists it", dropped()["id"] == "13" and "still lists it" in r.get("warning", ""), json.dumps(r))
LISTED = []
refused("admin drop: can't blocklist what the app never grabbed", A.arr_drop_download("sonarr", "Added.by.hand"), ValueError)
for title in ("Peaky.Blinders.S02E01", "Peaky.Blinders.S02E02"):
    refused(f"admin drop: won't blocklist a finished download ({title})", A.arr_drop_download("sonarr", title), ValueError)
asyncio.run(A.arr_drop_download("sonarr", "Peaky.Blinders.S02E01", block=False))
check("admin drop: a finished duplicate goes with block=False", dropped()["blocklist"] == "false")
refused("admin drop: a title that left the library", A.arr_drop_download("sonarr", "Men.in.Black.1997", block=False), ValueError)
check("admin drop: refusals sent nothing", FakeHTTP.calls == [], str(FakeHTTP.calls))
refused("admin drop: no match", A.arr_drop_download("sonarr", "Matrix"), ValueError)
refused("admin drop: ambiguous", A.arr_drop_download("sonarr", "S0"), ValueError)

r = asyncio.run(A.arr_run("sonarr", "search", "fate", season=1, dry_run=True))
check("admin run: dry run starts nothing", FakeHTTP.calls == [] and "S1" in r.get("would_change", ""), json.dumps(r))
r = asyncio.run(A.arr_import_settings("sonarr"))
check("admin import settings: reading changes nothing", r["settings"]["torrent_delay_min"] == 0 and FakeHTTP.calls == [], json.dumps(r))
asyncio.run(A.arr_import_settings("sonarr", min_free_space_mb=20000, extra_extensions="srt,ass", torrent_delay_min=120, delay_skips_best_quality=False))
puts = {url.split("/api/v3/")[1]: body for _, url, body, _ in FakeHTTP.calls}
check("admin import settings: two writes, only the asked keys", puts == {"config/mediamanagement/1": {**MM, "minimumFreeSpaceWhenImporting": 20000, "extraFileExtensions": "srt,ass"},
      "delayprofile/1": {**DELAYS[1], "torrentDelay": 120, "bypassIfHighestQuality": False}}, json.dumps(puts))
FakeHTTP.calls.clear()
for bad in ({"extra_extensions": "srt,exe"}, {"extra_extensions": ""}, {"min_free_space_mb": 1}, {"torrent_delay_min": 99999}):
    refused(f"admin import settings rejects {bad}", A.arr_import_settings("sonarr", **bad), ValueError)

r = asyncio.run(A.arr_releases("sonarr", "fate", season=1))
check("admin releases: anime looks up the first aired missing episode", asked[-1] == ("release", {"episodeId": 102}) and r["searched"] == "Fate S01E02", str(asked[-1]))
check("admin releases: acceptable first, reasons grouped, no links", r["would_accept"] == 1 and r["releases"][0]["title"] == "Fate S01 English"
      and list(r["why_refused"].values()) == [2] and "SECRET" not in json.dumps(r), json.dumps(r))
asyncio.run(A.arr_releases("sonarr", "28", season=3))
check("admin releases: other shows search the season", asked[-1] == ("release", {"seriesId": 28, "seasonNumber": 3}), str(asked[-1]))
refused("admin releases: Sonarr needs a season", A.arr_releases("sonarr", "fate"), ValueError)

f = {"seasonNumber": 1, "size": 5e8, "releaseGroup": "KAF", "quality": {"quality": {"name": "Bluray-1080p"}}, "customFormats": [{"name": "French release"}],
     "customFormatScore": -10000, "mediaInfo": {"videoCodec": "x265", "videoBitDepth": 10, "audioLanguages": "jpn/fre", "subtitles": "fre"}}
rows = A.file_rows([{**f, "relativePath": f"Season 1/Show - S01E{n:02} - Title.mkv"} for n in (2, 1, 3)] + [{**f, "relativePath": "Season 1/Show - S01E04.mkv", "mediaInfo": {"audioLanguages": "jpn", "subtitles": "eng"}}])
check("admin files: same tracks share a row", len(rows) == 2 and rows[0]["files"] == 3 and rows[0]["covers"] == "S01E01 … S01E03" and rows[0]["subtitles"] == "fre"
      and rows[1]["covers"] == "S01E04", json.dumps(rows))

r = asyncio.run(A.jellyfin_playback())
check("admin playback: reading lists users", [u["remux"] for u in r["users"]] == [True, False] and FakeHTTP.calls == [], json.dumps(r))
asyncio.run(A.jellyfin_playback("owner", remux=True))
_, url, body, _ = FakeHTTP.calls.pop()
check("admin playback: one key changes, admin rights stay", url.endswith("/Users/" + "b" * 32 + "/Policy")
      and body == {"IsAdministrator": True, "EnablePlaybackRemuxing": True, "EnableVideoPlaybackTranscoding": True}, json.dumps(body))
asyncio.run(A.jellyfin_transcoding(switches={"throttling": True}, hw_decode_on=["hevc"]))
_, _, body, _ = FakeHTTP.calls.pop()
check("admin transcoding still goes through the guard", body == {**ENCODING, "EnableThrottling": True, "HardwareDecodingCodecs": ["h264", "hevc"]}, json.dumps(body))
asyncio.run(A.jellyfin_libraries("Anime", realtime_monitor=True))
_, _, body, _ = FakeHTTP.calls.pop()
check("admin library switch still goes through the guard", body["LibraryOptions"] == {**FOLDERS[0]["LibraryOptions"], "EnableRealtimeMonitor": True}, json.dumps(body))
r = asyncio.run(A.jellyfin_playback("kid", remux=True))
check("admin playback: no change, no call", "unchanged" in r and FakeHTTP.calls == [], json.dumps(r))

print(f"\n{'ALL OK' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
