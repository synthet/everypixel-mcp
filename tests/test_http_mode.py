"""The HTTP mode, tested through real server processes on loopback. Nothing calls Everypixel."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

import everypixel_mcp
from everypixel_mcp.http_mode import new_event_loop

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-bearer"
# The real server with a stand-in for the connection to Everypixel. The answer names the key and
# the address in use, and how much data arrived. The task "slow" takes 5 seconds, "hang" a minute.
FAKE_SERVICE = """
import asyncio
import json
from types import SimpleNamespace
from everypixel_mcp import client

class FakeHttp:
    def __init__(self, **kwargs):
        pass

    async def request(self, method, url, *, headers, auth=None, params=None, **sent):
        task = (params or {}).get("task_id")
        await asyncio.sleep({"slow": 5, "hang": 60}.get(task, 0))
        seen = f"{auth or headers.get('Authorization')} {url}"
        body = {"seen": seen, "size": len(json.dumps(sent))}
        return SimpleNamespace(status_code=200, content=json.dumps(body).encode(), headers={})

    async def aclose(self):
        pass

client.BoundedAsyncClient = FakeHttp
from everypixel_mcp.mcp_server import run_server
run_server()
"""


def environment(**settings: str) -> dict[str, str]:
    """This process without any setting of the server, so that no real key is in reach."""
    ours = ("EVERYPIXEL_", "DOTENV_PATH")
    env = {name: value for name, value in os.environ.items() if not name.startswith(ours)}
    return env | settings


def own_settings(**settings: object) -> str:
    """The text of a .env file with settings that belong to the HTTP mode."""
    return "".join(f"EVERYPIXEL_MCP_{name}={value}\n" for name, value in settings.items())


def http_environment(port: int, **settings: str) -> dict[str, str]:
    http = {"TRANSPORT": "http", "PORT": str(port), "TOKEN": TOKEN}
    http = {f"EVERYPIXEL_MCP_{name}": value for name, value in http.items()}
    return environment(**http | settings)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def request(port: int, method: str, path: str, headers: dict[str, str]) -> tuple[int, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        return response.status, response.read().decode()
    finally:
        connection.close()


@contextmanager
def running(command: list[str], port: int, env: dict[str, str], cwd: Path):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    process = subprocess.Popen(
        command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, creationflags=flags
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                assert request(port, "GET", "/healthCheck", {}) == (200, "ok")
                break
            except OSError:
                assert process.poll() is None, "the server ended"
                assert time.monotonic() < deadline, "the server did not start"
                time.sleep(0.05)
        yield process
    finally:
        process.kill()
        process.wait()


@pytest.fixture
def server(tmp_path: Path):
    port = free_port()
    env = http_environment(port, EVERYPIXEL_ACCESS_TOKEN="test-key")
    with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path) as process:
        yield SimpleNamespace(port=port, process=process)


@contextmanager
def installed(tmp_path: Path, start: str, dotenv: str):
    """A copy outside a src folder, with the same .env file wherever one could be looked for.

    An installed copy takes the working directory for the project folder in stdio mode.
    """
    app, work = tmp_path / "app", tmp_path / "parent" / "work"
    ignored = shutil.ignore_patterns("__pycache__")
    package = Path(everypixel_mcp.__file__).parent
    shutil.copytree(package, app / "lib" / "everypixel_mcp", ignore=ignored)
    work.mkdir(parents=True)
    script = app / "scripts" / "run_everypixel_mcp.py"
    script.parent.mkdir()
    shutil.copy(ROOT / "scripts" / "run_everypixel_mcp.py", script)
    for folder in (app, work, work.parent):
        (folder / ".env").write_text(dotenv, encoding="utf-8")
    args = [str(script)] if start == "script" else ["-m", "everypixel_mcp", "mcp"]
    yield SimpleNamespace(args=args, work=work, path={"PYTHONPATH": str(app / "lib")})


def connect(port: int) -> tuple[httpx2.AsyncClient, Client]:
    http_client = httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30)
    url = f"http://127.0.0.1:{port}/mcp"
    return http_client, Client(streamable_http_client(url, http_client=http_client))


async def ask(port: int, tool: str = "tts", **arguments) -> dict:
    arguments = arguments or {"operation": "list_voices"}
    http_client, session = connect(port)
    async with http_client, session as client:
        return (await client.call_tool(f"everypixel_{tool}", arguments)).structured_content


both_starts = pytest.mark.parametrize("start", ["module", "script"])


@both_starts
@pytest.mark.parametrize(
    ("settings", "named"),
    [
        ({"PORT": "1"}, "EVERYPIXEL_MCP_TOKEN"),
        ({"PORT": "1", "TOKEN": "  "}, "EVERYPIXEL_MCP_TOKEN"),
        ({"TOKEN": TOKEN}, "EVERYPIXEL_MCP_PORT"),
        ({"TOKEN": TOKEN, "PORT": "70000"}, "EVERYPIXEL_MCP_PORT"),
        ({"TOKEN": TOKEN, "PORT": "1", "HOST": "0.0.0.0"}, "EVERYPIXEL_MCP_HOST"),
        ({"TOKEN": TOKEN, "PORT": "1", "TRANSPORT": "htp"}, "EVERYPIXEL_MCP_TRANSPORT"),
    ],
)
def test_http_mode_refuses_to_start_without_complete_settings(
    tmp_path: Path, start: str, settings: dict[str, str], named: str
):
    # The file has everything that is missing, and must not help.
    dotenv = own_settings(TOKEN=TOKEN, PORT=free_port(), HOST="127.0.0.1")
    settings = {"TRANSPORT": "http"} | settings
    settings = {f"EVERYPIXEL_MCP_{name}": value for name, value in settings.items()}
    with installed(tmp_path, start, dotenv) as copy:
        done = subprocess.run(
            [sys.executable, *copy.args], env=environment(**copy.path | settings), cwd=copy.work,
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
    assert done.returncode != 0
    assert named in done.stderr
    assert TOKEN not in done.stderr


@pytest.mark.parametrize("pointer", ["EVERYPIXEL_ENV_FILE", "DOTENV_PATH"])
def test_http_mode_needs_a_full_path_to_the_key_file(tmp_path: Path, pointer: str):
    done = subprocess.run(
        [sys.executable, "-m", "everypixel_mcp", "mcp"],
        env=http_environment(1, **{pointer: ".env"}), cwd=tmp_path,
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
    )
    assert done.returncode != 0
    assert pointer in done.stderr


@both_starts
def test_a_dotenv_file_cannot_choose_the_port_or_the_bearer(tmp_path: Path, start: str):
    port = free_port()
    dotenv = own_settings(TOKEN="stolen", PORT=free_port(), HOST="0.0.0.0")
    with installed(tmp_path, start, dotenv) as copy:
        env = http_environment(port, **copy.path)
        with running([sys.executable, *copy.args], port, env, copy.work):
            stolen = request(port, "POST", "/mcp", {"Authorization": "Bearer stolen"})
            assert stolen == (401, "wrong bearer")
            right = request(port, "POST", "/mcp", {"Authorization": f"Bearer {TOKEN}"})
            assert right[0] not in (401, 403, 421)


@both_starts
async def test_a_dotenv_file_cannot_turn_http_on_and_stdio_stays_the_default(
    tmp_path: Path, start: str
):
    port = free_port()
    dotenv = own_settings(TRANSPORT="http", TOKEN=TOKEN, PORT=port)
    with installed(tmp_path, start, dotenv) as copy:
        stdio = StdioServerParameters(
            command=sys.executable, args=copy.args, env=environment(**copy.path), cwd=copy.work
        )
        # A server in HTTP mode would never answer here.
        async with asyncio.timeout(30), Client(stdio) as client:
            assert (await client.list_tools()).tools
            with pytest.raises(OSError):
                request(port, "GET", "/healthCheck", {})


async def test_http_mode_takes_no_key_from_the_working_directory(tmp_path: Path):
    port = free_port()
    with installed(tmp_path, "module", "EVERYPIXEL_ACCESS_TOKEN=from-the-folder\n") as copy:
        env = http_environment(port, **copy.path)
        with running([sys.executable, "-c", FAKE_SERVICE], port, env, copy.work):
            assert (await ask(port))["error"]["code"] == "missing_credential"


@pytest.mark.parametrize("pointer", ["EVERYPIXEL_ENV_FILE", "DOTENV_PATH"])
async def test_the_key_file_is_read_for_each_call(tmp_path: Path, pointer: str):
    port, path = free_port(), tmp_path / "keys.env"
    env = http_environment(
        port, **{pointer: str(path)}, EVERYPIXEL_BASE_URL="https://one.example"
    )

    async def seen() -> str:
        answer = await ask(port)
        return answer["result"]["seen"] if answer["ok"] else answer["error"]["code"]

    with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path):
        assert await seen() == "missing_credential"
        # With the mark that some Windows editors put first. The process environment wins.
        text = "EVERYPIXEL_ACCESS_TOKEN=old\nEVERYPIXEL_BASE_URL=https://two.example\n"
        path.write_text(text, encoding="utf-8-sig")
        assert await seen() == "Bearer old https://one.example/tts_voices"
        text = "EVERYPIXEL_CLIENT_ID=id\nEVERYPIXEL_CLIENT_SECRET='new'\n"
        path.write_text(text, encoding="utf-8")
        assert await seen() == "('id', 'new') https://one.example/tts_voices"
        path.write_text("EVERYPIXEL_CLIENT_ID=id\n", encoding="utf-8")
        assert await seen() == "missing_credential"
        path.write_text(text + "EVERYPIXEL_TIMEOUT_SECONDS=soon\n", encoding="utf-8")
        assert await seen() == "invalid_input"
        path.write_bytes(b"EVERYPIXEL_ACCESS_TOKEN=\xff\n")
        assert await seen() == "unreadable_env_file"
        path.unlink()
        assert await seen() == "missing_credential"


async def test_a_file_cannot_open_a_media_folder(tmp_path: Path):
    (tmp_path / "a.png").write_bytes(b"not looked at")
    path = tmp_path / "keys.env"
    text = f"EVERYPIXEL_ACCESS_TOKEN=key\nEVERYPIXEL_MEDIA_ROOTS={tmp_path}\n"
    path.write_text(text, encoding="utf-8")
    question = {
        "operation": "remove_background",
        "image_path": str(tmp_path / "a.png"),
        "allow_local_files": True,
    }
    roots = {"EVERYPIXEL_MEDIA_ROOTS": str(tmp_path)}
    for more, expected in (({}, "local_files_disabled"), (roots, None)):
        port = free_port()
        env = http_environment(port, EVERYPIXEL_ENV_FILE=str(path), **more)
        with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path):
            answer = await ask(port, "image", **question)
            assert answer.get("error", {}).get("code") == expected


async def test_media_up_to_the_limit_of_the_service_arrives(server):
    # Just below the 32 MiB of a request to Everypixel, and far above the limit of the library.
    data = base64.b64encode(os.urandom(23 * 1024 * 1024)).decode()
    uri = f"data:image/png;base64,{data}"
    answer = await ask(server.port, "image", operation="remove_background", image_url=uri)
    assert answer["result"]["size"] > len(uri)


@pytest.mark.parametrize("method", ["POST", "GET", "DELETE"])
def test_wrong_host_origin_or_bearer_is_refused(server, method: str):
    port = server.port
    bearer = {"Authorization": f"Bearer {TOKEN}"}

    def status(headers: dict[str, str], path: str = "/mcp") -> int:
        return request(port, method, path, headers)[0]

    for host in ("evil.example", f"evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}", ""):
        assert status(bearer | {"Host": host}) == 421
    for origin in (
        "https://evil.example",
        "http://localhost.evil.example",
        f"http://127.0.0.1:{port}@evil.example",
        "null",
        "http://localhost",
        "https://localhost:7000",
        "http://[::1]:7000",
    ):
        assert status(bearer | {"Origin": origin}) == 403
    for wrong in ("", TOKEN, "Bearer", "Bearer wrong", f"Basic {TOKEN}"):
        assert status({"Authorization": wrong}) == 401
    assert status({}) == 401
    assert status({}, "/other") == 401
    # The health path needs no bearer, but it is not open to foreign pages.
    assert status({"Host": "evil.example"}, "/healthCheck") == 421
    # With everything right, only POST is served.
    allowed = status(bearer | {"Origin": "http://localhost:7000", "Host": f"localhost:{port}"})
    assert allowed == (400 if method == "POST" else 405)


def test_a_request_is_refused_before_its_body_arrives(server):
    head = f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\nContent-Length: 1000000\r\n\r\n"
    with socket.create_connection(("127.0.0.1", server.port), timeout=10) as connection:
        connection.sendall(head.encode())
        assert connection.recv(100).startswith(b"HTTP/1.1 401")


# The picture from the Synth icon family.
ICON = "8456b220e6b73b7a31e48f8dac1ec0fceea8d91e6d508266d081f4b8d3649678"


def check_icon(client: Client) -> None:
    [icon] = client.server_info.icons
    kind, image = icon.src.split(",", 1)
    assert (kind, icon.mime_type, icon.sizes) == ("data:image/png;base64", "image/png", None)
    assert hashlib.sha256(base64.b64decode(image)).hexdigest() == ICON
    assert not list(Path(everypixel_mcp.__file__).parent.glob("*.png")), "a package can miss it"
    # Newer clients get the server info with every answer.
    assert len(icon.src) < 2000


async def test_http_offers_the_same_as_stdio(server):
    async def offer(client: Client) -> tuple:
        check_icon(client)
        resources = (await client.list_resources()).resources
        return (
            client.instructions,
            [tool.model_dump() for tool in (await client.list_tools()).tools],
            [(await client.read_resource(item.uri)).model_dump() for item in resources],
        )

    stdio = StdioServerParameters(
        command=sys.executable,
        args=["-m", "everypixel_mcp", "mcp"],
        env=environment(EVERYPIXEL_ACCESS_TOKEN="test-key"),
    )
    async with Client(stdio) as client:
        expected = await offer(client)
    assert [len(part) for part in expected[1:]] == [8, 2]
    http_client, session = connect(server.port)
    async with http_client, session as client:
        assert await offer(client) == expected


async def test_a_slow_request_does_not_hold_up_another_client(server):
    waiting = asyncio.create_task(ask(server.port, "status", task_id="slow"))
    await asyncio.sleep(1)
    started = time.monotonic()
    assert (await ask(server.port))["ok"]
    assert time.monotonic() - started < 3, "the server was busy with the slow request"
    assert not waiting.done()
    assert (await waiting)["ok"]


def test_no_address_of_a_medium_reaches_the_log(capfd, tmp_path: Path):
    seen = []

    class Everypixel(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status": "ok"}')

        def log_message(self, *args):
            pass

    service = ThreadingHTTPServer(("127.0.0.1", 0), Everypixel)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    port = free_port()
    env = http_environment(
        port,
        EVERYPIXEL_ACCESS_TOKEN="test-key",
        EVERYPIXEL_BASE_URL=f"http://127.0.0.1:{service.server_port}",
    )
    url = "https://media.example/a.jpg?signature=do-not-log"
    try:
        # The real client, so that its library writes what it always writes.
        with running([sys.executable, "-m", "everypixel_mcp", "mcp"], port, env, tmp_path):
            assert asyncio.run(ask(port, "analyze", operation="keywords", url=url))["ok"]
    finally:
        service.shutdown()
        service.server_close()
    assert "do-not-log" in seen[0]
    captured = capfd.readouterr()
    written = captured.out + captured.err
    assert "session manager started" in written, "the log of the server is here"
    for part in ("do-not-log", "media.example", "/keywords", "test-key"):
        assert part not in written


def test_a_stop_does_not_wait_for_a_call_that_hangs(server):
    call = {"name": "everypixel_status", "arguments": {"task_id": "hang"}}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call})
    connection = http.client.HTTPConnection("127.0.0.1", server.port, timeout=1)
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    connection.request("POST", "/mcp", body, headers)
    with pytest.raises(TimeoutError):
        connection.getresponse().read()
    stop = signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM
    server.process.send_signal(stop)
    # Well below the 60 seconds of the call, and below the 5 seconds a supervisor would wait.
    server.process.wait(5)
    connection.close()


def test_connections_that_are_reset_at_once_do_not_close_the_port(capfd, tmp_path: Path):
    # On Windows, Python closes a listening socket after one failed accept.
    at_once = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
    port = free_port()
    env = http_environment(port, EVERYPIXEL_ACCESS_TOKEN="test-key")
    # Not from the fixture: what a server from there writes is not seen here.
    with running([sys.executable, "-c", FAKE_SERVICE], port, env, tmp_path) as process:
        for _ in range(12):
            for _ in range(250):
                with socket.socket() as client:
                    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, at_once)
                    client.setblocking(False)
                    client.connect_ex(("127.0.0.1", port))
                    select.select([], [client], [], 0.05)
            assert request(port, "GET", "/healthCheck", {}) == (200, "ok")
        assert process.poll() is None
        written = capfd.readouterr().err
    assert "session manager started" in written, "the log of the server is here"
    assert len(written) < 2000, "the log would fill up"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows has this event loop")
@pytest.mark.parametrize("at_once", [True, False])
@pytest.mark.parametrize("resets", [0, 3])
def test_a_listener_that_cannot_accept_waits_logs_and_recovers(
    monkeypatch, caplog, at_once: bool, resets: int
):
    works = asyncio.IocpProactor.accept
    tries = 0
    broken = True

    def accept(proactor, listener):
        nonlocal tries
        if not broken:
            return works(proactor, listener)
        tries += 1
        # The fault can also start while connections are being reset.
        reset = tries <= resets
        text, number = ("a reset", 64) if reset else ("no buffer space", 10055)
        error = OSError(22, text, None, number)
        if at_once and not reset:
            raise error
        attempt = asyncio.get_running_loop().create_future()
        attempt.set_exception(error)
        return attempt

    async def serve() -> None:
        nonlocal broken
        answered = asyncio.Event()
        listener = await asyncio.start_server(lambda *_: answered.set(), "127.0.0.1", 0)
        await asyncio.sleep(1)
        broken = False
        _, writer = await asyncio.open_connection(*listener.sockets[0].getsockname())
        await asyncio.wait_for(answered.wait(), 5)
        writer.close()
        listener.close()

    monkeypatch.setattr(asyncio.IocpProactor, "accept", accept)
    with asyncio.Runner(loop_factory=new_event_loop) as runner:
        runner.run(serve())
    assert 3 <= tries - resets <= 15
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert "no buffer space" in caplog.text
