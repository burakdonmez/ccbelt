"""Local HTTP server for the panels (menu bar app, iTerm2 Toolbelt, GNOME extension).

It can make the user's terminal run commands, so every request must carry the per-launch
token and a 127.0.0.1 Host header (blocks other websites and DNS rebinding).
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
from collections.abc import Awaitable, Callable
from importlib import resources
from typing import Any

from aiohttp import web

from ccbelt.service import OpenError, SessionService
from ccbelt.terminal import TerminalChoice

logger = logging.getLogger(__name__)

TOKEN_HEADER = "X-Ccbelt-Token"  # noqa: S105 (a header name, not a secret)
SSE_HEARTBEAT_SECONDS = 15.0
SHUTDOWN_TIMEOUT_SECONDS = 2.0
SEARCH_QUERY_MAX = 200
_STATIC_TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
_SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class Broadcaster:
    """Fans snapshot updates out to every connected panel. None tells a stream to end."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue[dict[str, Any] | None]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any] | None]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=8)
        self._queues.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        self._queues.discard(queue)

    def publish(self, snapshot: dict[str, Any] | None) -> None:
        for queue in self._queues:
            if queue.full():
                # A slow client only ever needs the latest snapshot.
                with contextlib.suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(snapshot)

    def close(self) -> None:
        """End every open event stream, so shutting down doesn't wait for clients to leave."""
        self.publish(None)


class PanelServer:
    def __init__(
        self,
        service: SessionService,
        broadcaster: Broadcaster,
        on_action: Callable[[], None],
        terminal_choice: TerminalChoice | None = None,
        token: str | None = None,
    ) -> None:
        self._service = service
        self._broadcaster = broadcaster
        self._on_action = on_action
        self._terminal_choice = terminal_choice
        self.token = token or secrets.token_urlsafe(32)
        self._allowed_hosts: set[str] = set()
        self._runner: web.AppRunner | None = None
        self.port = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    async def start(self, port: int = 0) -> None:
        """Listen on `port` if it is free, else on a random one."""
        app = web.Application(middlewares=[self._guard])
        app.router.add_get("/", self._index)
        app.router.add_get("/static/{name}", self._static)
        app.router.add_get("/api/sessions", self._sessions)
        app.router.add_get("/api/events", self._events)
        app.router.add_get("/api/search", self._search)
        app.router.add_get("/api/session/{session_id}", self._detail)
        app.router.add_post("/api/open", self._open)
        app.router.add_post("/api/new", self._new_chat)
        app.router.add_post("/api/copy", self._copy)
        app.router.add_post("/api/favorite", self._favorite)
        app.router.add_post("/api/rename", self._rename)
        if self._terminal_choice is not None:
            app.router.add_get("/api/settings", self._settings)
            app.router.add_post("/api/settings", self._choose)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=SHUTDOWN_TIMEOUT_SECONDS)
        await self._runner.setup()
        try:
            await web.TCPSite(self._runner, "127.0.0.1", port).start()
        except OSError:
            if not port:
                raise
            logger.info("port %d is taken; using a random one", port)
            await web.TCPSite(self._runner, "127.0.0.1", 0).start()
        self.port = int(self._runner.addresses[0][1])
        self._allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        logger.info("panel server listening on 127.0.0.1:%d", self.port)

    async def stop(self) -> None:
        self._broadcaster.close()
        if self._runner is not None:
            await self._runner.cleanup()

    @web.middleware
    async def _guard(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        if request.host not in self._allowed_hosts:
            return web.Response(status=403, text="forbidden host")
        if not request.path.startswith("/static/"):
            supplied = request.headers.get(TOKEN_HEADER) or request.query.get("t") or ""
            if not hmac.compare_digest(supplied.encode(), self.token.encode()):
                return web.Response(status=403, text="forbidden")
        response = await handler(request)
        if not response.prepared:
            response.headers.update(_SECURITY_HEADERS)
        return response

    async def _index(self, request: web.Request) -> web.Response:
        return web.Response(text=_read_static("index.html"), content_type="text/html")

    async def _static(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        suffix = name[name.rfind(".") :] if "." in name else ""
        if "/" in name or name.startswith(".") or suffix not in _STATIC_TYPES:
            raise web.HTTPNotFound()
        try:
            body = _read_static(name)
        except FileNotFoundError:
            raise web.HTTPNotFound() from None
        return web.Response(text=body, content_type=_STATIC_TYPES[suffix])

    async def _sessions(self, request: web.Request) -> web.Response:
        return web.json_response(self._service.snapshot)

    async def _search(self, request: web.Request) -> web.Response:
        query = request.query.get("q", "")[:SEARCH_QUERY_MAX]
        ids = await asyncio.to_thread(self._service.search, query)
        return web.json_response({"query": query, "ids": ids})

    async def _detail(self, request: web.Request) -> web.Response:
        session_id = request.match_info["session_id"]
        try:
            detail = await asyncio.to_thread(self._service.detail, session_id)
        except OpenError as exc:
            return _error(exc)
        return web.json_response(detail)

    async def _open(self, request: web.Request) -> web.Response:
        async def act(body: dict[str, Any]) -> dict[str, Any]:
            result = await self._service.open_or_focus(body.get("session_id"))
            self._on_action()
            return {"action": result.action, "window": result.window}

        return await _json_action(request, act, "Could not open the session; see the log.")

    async def _new_chat(self, request: web.Request) -> web.Response:
        async def act(body: dict[str, Any]) -> dict[str, Any]:
            folder, window = await self._service.new_session(body.get("cwd"), body.get("profile"))
            self._on_action()
            return {"cwd": folder, "window": window}

        return await _json_action(request, act, "Could not start a new chat; see the log.")

    async def _copy(self, request: web.Request) -> web.Response:
        async def act(body: dict[str, Any]) -> dict[str, Any]:
            command, copied = await self._service.copy_resume_command(body.get("session_id"))
            return {"command": command, "copied": copied}

        return await _json_action(request, act, "Could not copy the command; see the log.")

    async def _favorite(self, request: web.Request) -> web.Response:
        async def act(body: dict[str, Any]) -> dict[str, Any]:
            self._service.set_favorite(body.get("session_id"), body.get("value"))
            self._broadcaster.publish(self._service.snapshot)
            return {}

        return await _json_action(request, act, "Could not update the favorite; see the log.")

    async def _rename(self, request: web.Request) -> web.Response:
        async def act(body: dict[str, Any]) -> dict[str, Any]:
            name = self._service.rename(body.get("session_id"), body.get("name"))
            self._broadcaster.publish(self._service.snapshot)
            return {"name": name}

        return await _json_action(request, act, "Could not rename the session; see the log.")

    async def _settings(self, request: web.Request) -> web.Response:
        assert self._terminal_choice is not None
        return web.json_response(self._terminal_choice.settings())

    async def _choose(self, request: web.Request) -> web.Response:
        choice = self._terminal_choice
        assert choice is not None

        async def act(body: dict[str, Any]) -> dict[str, Any]:
            return choice.choose(body.get("terminal"))

        return await _json_action(request, act, "Could not save the setting; see the log.")

    async def _events(self, request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", **_SECURITY_HEADERS})
        await response.prepare(request)
        queue = self._broadcaster.subscribe()
        try:
            await _send_event(response, self._service.snapshot)
            while True:
                try:
                    snapshot = await asyncio.wait_for(queue.get(), timeout=SSE_HEARTBEAT_SECONDS)
                except TimeoutError:
                    await response.write(b": ping\n\n")
                    continue
                if snapshot is None:
                    break
                await _send_event(response, snapshot)
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self._broadcaster.unsubscribe(queue)
        return response


async def _json_action(
    request: web.Request,
    action: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    failure_message: str,
) -> web.Response:
    """POST plumbing shared by every action: JSON only (no form-encoded CSRF), uniform errors."""
    if request.content_type != "application/json":
        return web.json_response({"ok": False, "error": "unsupported_media_type"}, status=415)
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"ok": False, "error": "bad_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"ok": False, "error": "bad_json"}, status=400)
    try:
        result = await action(body)
    except OpenError as exc:
        return _error(exc)
    except Exception:
        logger.exception("%s failed", request.path)
        return web.json_response({"ok": False, "error": "internal", "message": failure_message}, status=500)
    return web.json_response({"ok": True, **result})


def _error(exc: OpenError) -> web.Response:
    status = 404 if exc.code == "not_found" else 400 if exc.code == "invalid_id" else 409
    return web.json_response({"ok": False, "error": exc.code, "message": exc.message}, status=status)


async def _send_event(response: web.StreamResponse, snapshot: dict[str, Any]) -> None:
    payload = json.dumps(snapshot, separators=(",", ":"))
    await response.write(f"event: snapshot\ndata: {payload}\n\n".encode())


def _read_static(name: str) -> str:
    return resources.files("ccbelt.web").joinpath("static", name).read_text(encoding="utf-8")
