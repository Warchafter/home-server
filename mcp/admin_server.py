#!/usr/bin/env python3
"""
Home Server MCP — ADMIN endpoint (scoped writes), stacks/mcp-admin.yaml.

Same image as the read-only server, different entry point, container, port
(:8106 via Caddy) and token (MCP_ADMIN_TOKEN). It serves only the tools in
admin_tools.py: Sonarr/Radarr profile, custom-format, import and series/movie
settings, searches, syncs and stuck queue entries; Jellyfin library
monitoring, scans, transcoding and playback permissions. It deletes no files
or torrents and has no Docker or shell access. Every change is logged and
sent to Telegram.

Only Claude Code on the laptop gets this token. Odysseus stays on the
read-only server.
"""

import logging
import os

from starlette.requests import Request
from starlette.responses import PlainTextResponse

from admin_tools import admin


@admin.custom_route("/health", methods=["GET"])
async def health(_request: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


if __name__ == "__main__":
    import uvicorn

    from auth import BearerAuth

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    token = os.environ.get("MCP_ADMIN_TOKEN", "")
    if len(token) < 32:
        logging.critical("MCP_ADMIN_TOKEN missing or shorter than 32 chars (openssl rand -hex 32); refusing to start")
        raise SystemExit(1)
    if token == os.environ.get("MCP_AUTH_TOKEN"):
        logging.critical("MCP_ADMIN_TOKEN must differ from MCP_AUTH_TOKEN (the read-only clients' token)")
        raise SystemExit(1)
    uvicorn.run(BearerAuth(admin.streamable_http_app(), token), host="0.0.0.0", port=8000)
