#!/usr/bin/env python3
"""
Command Center: a live, read-only dashboard for the home server.

  GET /                 the page (static/)
  GET /api/stream       Server-Sent Events: `hello` (full snapshot, recent
                        events, waterfall history), then `state` every few
                        seconds, `wf` (a waterfall row) every 5 s and
                        `event` as things happen
  GET /api/snapshot     the same snapshot as JSON (debugging)
  GET /api/poster/{app}/{id}   cached Sonarr/Radarr poster, so API keys stay
                        on the server and the browser never talks to the apps
  GET /health           container healthcheck

READ-ONLY: Docker through dockerproxy's GET allowlist, Prometheus queries,
and GETs against Sonarr/Radarr/Seerr/Gluetun/qBittorrent (plus qBittorrent's
login POST). No endpoint takes input that reaches a backend except the
poster route, whose app is allowlisted and id must be an integer.

DEMO=1 runs on synthetic data (demo.py) for working on the UI away from the
server; demo.py is not copied into the image.
"""

import asyncio
import json
import os
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from state import WF_STEP_S, State

STATIC = Path(__file__).parent / "static"
TICK_S = 3
DEMO = os.environ.get("DEMO") == "1"

STATE = State()
_posters: OrderedDict = OrderedDict()   # (app, id) -> bytes | None
POSTER_CACHE = 300


async def ticker() -> None:
    while True:
        await asyncio.sleep(TICK_S)
        try:
            STATE.broadcast("state", STATE.snapshot())
        except Exception as e:  # noqa: BLE001
            STATE.source("ticker", False, e)


async def waterfall() -> None:
    while True:
        await asyncio.sleep(WF_STEP_S)
        try:
            STATE.broadcast("wf", STATE.wf_sample())
        except Exception as e:  # noqa: BLE001
            STATE.source("ticker", False, e)


@asynccontextmanager
async def lifespan(_app):
    if DEMO:
        import demo
        tasks = demo.start(STATE)
    else:
        import sources
        tasks = sources.start(STATE)
    tasks.append(asyncio.create_task(ticker()))
    tasks.append(asyncio.create_task(waterfall()))
    yield
    for t in tasks:
        t.cancel()


def _sse(kind: str, payload: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


async def stream(request: Request) -> StreamingResponse:
    q = STATE.subscribe()

    async def gen():
        try:
            yield "retry: 3000\n\n"
            yield _sse("hello", STATE.snapshot(events=150))
            while True:
                try:
                    kind, payload = await asyncio.wait_for(q.get(), timeout=15)
                    yield _sse(kind, payload)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                if await request.is_disconnected():
                    break
        finally:
            STATE.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def snapshot(_request: Request) -> JSONResponse:
    return JSONResponse(STATE.snapshot(events=50))


async def poster(request: Request) -> Response:
    app = request.path_params["app"]
    if app not in ("sonarr", "radarr") or DEMO:
        return Response(status_code=404)
    key = (app, request.path_params["media_id"])
    if key not in _posters:
        import sources
        try:
            _posters[key] = await sources.poster(*key)
        except Exception:  # noqa: BLE001
            return Response(status_code=502)
        while len(_posters) > POSTER_CACHE:
            _posters.popitem(last=False)
    data = _posters[key]
    if not data:
        return Response(status_code=404, headers={"Cache-Control": "max-age=3600"})
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


async def index(_request: Request) -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def health(_request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


app = Starlette(
    routes=[
        Route("/", index),
        Route("/api/stream", stream),
        Route("/api/snapshot", snapshot),
        Route("/api/poster/{app}/{media_id:int}", poster),
        Route("/health", health),
        Mount("/static", StaticFiles(directory=STATIC), name="static"),
    ],
    lifespan=lifespan,
)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), log_level="warning", access_log=False,
                # SSE streams never end on their own; don't hold up `docker stop` (exit 137)
                timeout_graceful_shutdown=2)
