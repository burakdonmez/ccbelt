from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from conftest import FakeLive, FakeRoot, FakeTerminal, user

from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store
from ccbelt.service import OpenError, SessionService
from ccbelt.userdata import UserData
from ccbelt.web.server import TOKEN_HEADER, Broadcaster, PanelServer

SID = "cccccccc-0000-0000-0000-000000000001"


class Client:
    def __init__(self, server: PanelServer, terminal: FakeTerminal) -> None:
        self.server = server
        self.terminal = terminal
        self.base = f"http://127.0.0.1:{server.port}"
        self.http = aiohttp.ClientSession()

    async def request(
        self, method: str, path: str, *, token: bool = True, headers: dict[str, str] | None = None, **kw: Any
    ) -> tuple[int, Any]:
        all_headers = {TOKEN_HEADER: self.server.token} if token else {}
        all_headers.update(headers or {})
        async with self.http.request(method, self.base + path, headers=all_headers, **kw) as res:
            body = await res.json() if res.content_type == "application/json" else await res.text()
            return res.status, body


@pytest.fixture
async def client(make_root: Callable[..., FakeRoot], tmp_path: Path) -> AsyncIterator[Client]:
    root = make_root()
    folder = tmp_path / "proj"
    folder.mkdir()
    root.session([user("deploy the worker", cwd=str(folder))], SID)
    terminal = FakeTerminal()
    service = SessionService(
        Scanner(Store(tmp_path / "i.sqlite3"), (root.path,)),
        FakeLive(),
        terminal,
        UserData(tmp_path / "u.sqlite3"),
        root.path,
        {root.path: "Work"},
    )
    await service.refresh()
    server = PanelServer(service, Broadcaster(), on_action=lambda: None)
    await server.start()
    c = Client(server, terminal)
    yield c
    await c.http.close()
    await server.stop()


class TestSecurity:
    async def test_requests_without_the_token_are_rejected(self, client: Client) -> None:
        assert (await client.request("GET", "/api/sessions", token=False))[0] == 403
        assert (await client.request("GET", "/api/sessions", headers={TOKEN_HEADER: "wrong"}, token=False))[0] == 403
        assert (await client.request("GET", "/", token=False))[0] == 403

    async def test_the_token_works_as_header_or_query(self, client: Client) -> None:
        assert (await client.request("GET", "/api/sessions"))[0] == 200
        assert (await client.request("GET", f"/?t={client.server.token}", token=False))[0] == 200

    async def test_foreign_host_headers_are_rejected(self, client: Client) -> None:
        status, _ = await client.request("GET", "/api/sessions", headers={"Host": "evil.example"})
        assert status == 403

    async def test_actions_require_json_so_forms_cannot_trigger_them(self, client: Client) -> None:
        status, _ = await client.request("POST", "/api/open", data={"session_id": SID})
        assert status == 415
        assert client.terminal.opened == []

    async def test_static_files_need_no_token_but_cannot_escape(self, client: Client) -> None:
        assert (await client.request("GET", "/static/app.js", token=False))[0] == 200
        assert (await client.request("GET", "/static/..%2Fserver.py", token=False))[0] == 404
        assert (await client.request("GET", "/static/secret.py", token=False))[0] == 404

    async def test_responses_carry_a_strict_content_security_policy(self, client: Client) -> None:
        async with client.http.get(f"{client.base}/?t={client.server.token}") as res:
            assert "default-src 'self'" in res.headers["Content-Security-Policy"]


class TestApi:
    async def test_open_search_detail_and_rename(self, client: Client) -> None:
        status, body = await client.request("POST", "/api/open", json={"session_id": SID})
        assert (status, body["action"]) == (200, "opened")
        assert body["window"] == {"tab": "iterm-1"}  # the terminal's hint, for the GNOME extension
        assert client.terminal.opened[0][0].endswith(f"claude --resume {SID}")

        assert (await client.request("GET", "/api/search?q=worker"))[1]["ids"] == [SID]
        status, detail = await client.request("GET", f"/api/session/{SID}")
        assert (status, detail["name"]) == (200, "deploy the worker")

        status, body = await client.request("POST", "/api/rename", json={"session_id": SID, "name": "Worker"})
        assert body["name"] == "Worker"

    async def test_copy_returns_the_command_when_the_server_has_no_clipboard(self, client: Client) -> None:
        status, body = await client.request("POST", "/api/copy", json={"session_id": SID})
        assert status == 200
        assert body["copied"] is False
        assert body["command"].endswith(f"claude --resume {SID}")

    async def test_errors_are_json_with_a_message(self, client: Client) -> None:
        status, body = await client.request("POST", "/api/open", json={"session_id": "nope"})
        assert status == 400
        assert body["error"] == "invalid_id"
        status, body = await client.request("GET", "/api/session/dddddddd-0000-0000-0000-000000000001")
        assert status == 404

    async def test_new_session_validates_the_folder(self, client: Client, tmp_path: Path) -> None:
        profile = str(next(iter(client.server._service._profiles)))
        status, body = await client.request("POST", "/api/new", json={"cwd": "relative", "profile": profile})
        assert (status, body["error"]) == (409, "bad_folder")
        status, body = await client.request(
            "POST", "/api/new", json={"cwd": str(tmp_path / "proj"), "profile": profile}
        )
        assert status == 200
        assert client.terminal.opened[-1][0].endswith(" claude")


class FakeChoice:
    def __init__(self) -> None:
        self.terminal = "iterm2"

    def settings(self) -> dict[str, Any]:
        return {"terminal": self.terminal}

    def choose(self, terminal: object) -> dict[str, Any]:
        if terminal not in ("iterm2", "terminal"):
            raise OpenError("bad_terminal", "That terminal isn't installed.")
        self.terminal = str(terminal)
        return self.settings()


class TestSettings:
    async def test_settings_exist_only_where_there_is_a_choice(self, client: Client) -> None:
        assert (await client.request("GET", "/api/settings"))[0] == 404

    async def test_read_and_choose_the_terminal(self, client: Client, tmp_path: Path) -> None:
        server = PanelServer(client.server._service, Broadcaster(), lambda: None, terminal_choice=FakeChoice())
        await server.start()
        other = Client(server, client.terminal)
        try:
            assert await other.request("GET", "/api/settings") == (200, {"terminal": "iterm2"})
            status, body = await other.request("POST", "/api/settings", json={"terminal": "terminal"})
            assert (status, body) == (200, {"ok": True, "terminal": "terminal"})
            status, body = await other.request("POST", "/api/settings", json={"terminal": "xterm"})
            assert (status, body["error"]) == (409, "bad_terminal")
            assert (await other.request("POST", "/api/settings", data={"terminal": "terminal"}))[0] == 415
            assert (await other.request("GET", "/api/settings", token=False))[0] == 403
        finally:
            await other.http.close()
            await server.stop()


class TestAddress:
    async def test_a_restart_keeps_the_port_and_token_when_free(self, client: Client) -> None:
        service = client.server._service
        first = PanelServer(service, Broadcaster(), lambda: None)
        await first.start()
        port, token = first.port, first.token
        await first.stop()
        second = PanelServer(service, Broadcaster(), lambda: None, token=token)
        await second.start(port)
        assert (second.port, second.url) == (port, first.url)
        await second.stop()

    async def test_a_taken_port_falls_back_to_a_random_one(self, client: Client) -> None:
        server = PanelServer(client.server._service, Broadcaster(), lambda: None)
        await server.start(client.server.port)
        assert server.port not in (0, client.server.port)
        await server.stop()


class TestShutdown:
    async def test_stopping_ends_open_event_streams_at_once(self, client: Client) -> None:
        async with client.http.get(client.base + "/api/events", headers={TOKEN_HEADER: client.server.token}) as res:
            assert (await res.content.readline()).startswith(b"event: snapshot")
            started = asyncio.get_running_loop().time()
            await client.server.stop()
            await asyncio.wait_for(res.content.read(), 5)
            assert asyncio.get_running_loop().time() - started < 3
