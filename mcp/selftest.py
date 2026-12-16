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

print(f"\n{'ALL OK' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
