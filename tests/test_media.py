from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from everypixel_mcp import client as client_module
from everypixel_mcp import media as media_module
from everypixel_mcp import transport
from everypixel_mcp.client import EverypixelClient
from everypixel_mcp.errors import EverypixelMcpError
from everypixel_mcp.limits import MAX_REQUEST_BYTES
from everypixel_mcp.media import (
    load_local_media,
    media_roots,
    resolve_url_or_data_uri,
    to_data_uri,
)


def test_local_media_requires_opt_in_flag(tmp_path: Path):
    img = tmp_path / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    with pytest.raises(EverypixelMcpError) as exc:
        load_local_media(
            str(img),
            kind="image",
            allow_local_files=False,
            roots=[tmp_path],
        )
    assert exc.value.code == "local_files_disabled"


def test_local_media_requires_configured_roots(tmp_path: Path):
    img = tmp_path / "sample.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    with pytest.raises(EverypixelMcpError) as exc:
        load_local_media(
            str(img),
            kind="image",
            allow_local_files=True,
            roots=[],
        )
    assert exc.value.code == "local_files_disabled"


def test_local_media_rejects_paths_outside_roots(tmp_path: Path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    secret_img = outside / "secret.png"
    secret_img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    with pytest.raises(EverypixelMcpError) as exc:
        load_local_media(
            str(secret_img),
            kind="image",
            allow_local_files=True,
            roots=[allowed.resolve()],
        )
    assert exc.value.code == "invalid_input"


def test_local_media_loads_and_encodes_data_uri(tmp_path: Path):
    img = tmp_path / "sample.png"
    img.write_bytes(b"hello-png")
    loaded = load_local_media(
        str(img),
        kind="image",
        allow_local_files=True,
        roots=[tmp_path.resolve()],
    )
    assert loaded.mime_type == "image/png"
    uri = to_data_uri(loaded)
    assert uri.startswith("data:image/png;base64,")

    resolved = resolve_url_or_data_uri(
        file_path=str(img),
        kind="image",
        allow_local_files=True,
        require_data_uri=True,
        roots=[tmp_path.resolve()],
    )
    assert resolved == uri


def test_media_roots_parses_env(tmp_path: Path):
    root1 = tmp_path / "r1"
    root2 = tmp_path / "r2"
    root1.mkdir()
    root2.mkdir()
    raw = f"{root1}{os.pathsep}{root2}"
    parsed = media_roots({"EVERYPIXEL_MEDIA_ROOTS": raw})
    assert parsed == [root1.resolve(), root2.resolve()]


def _refusal(path: object, roots: list[Path]) -> dict:
    with pytest.raises(EverypixelMcpError) as exc:
        load_local_media(str(path), kind="image", allow_local_files=True, roots=roots)
    return exc.value.as_dict()


def test_a_missing_and_a_forbidden_file_give_the_same_answer(tmp_path: Path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (tmp_path / "forbidden.png").write_bytes(b"x")
    forbidden = _refusal(tmp_path / "forbidden.png", [allowed])
    assert forbidden == _refusal(tmp_path / "missing.png", [allowed])
    assert forbidden == _refusal(allowed / "missing.png", [allowed])
    assert forbidden == _refusal(allowed / ".." / "forbidden.png", [allowed])


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows opens such paths")
@pytest.mark.parametrize(
    "path",
    [
        r"\\server.invalid\share\a.png",
        "//server.invalid/share/a.png",
        r"\\?\UNC\server.invalid\share\a.png",
        r"\\.\UNC\server.invalid\share\a.png",
        r"\\files.invalid\media\..\..\..\server.invalid\share\a.png",
        r"\\files.invalid\media\open\..\secret\a.png",
    ],
)
def test_a_network_path_is_refused_before_anything_opens_it(monkeypatch, tmp_path, path: str):
    root = Path(r"\\files.invalid\media\open")
    expected = _refusal(tmp_path / "missing.png", [tmp_path / "allowed"])
    opened = []

    def resolve(self, strict=False):
        opened.append(str(self))
        raise OSError("not reachable")

    monkeypatch.setattr(media_module.Path, "resolve", resolve)
    assert _refusal(path, [tmp_path, root]) == expected
    assert opened == []
    # A share that the owner allowed is still read.
    _refusal(root / "a.png", [tmp_path, root])
    assert opened == [str(root / "a.png")]


def test_a_file_that_cannot_fit_in_a_request_is_refused_before_it_is_encoded(
    monkeypatch, tmp_path: Path
):
    video = tmp_path / "a.mp4"
    with video.open("wb") as file:
        file.truncate(MAX_REQUEST_BYTES * 3 // 4 + 1)
    monkeypatch.setattr(media_module, "to_data_uri", lambda media: pytest.fail("encoded"))
    with pytest.raises(EverypixelMcpError) as exc:
        resolve_url_or_data_uri(
            file_path=str(video), kind="video", allow_local_files=True, roots=[tmp_path]
        )
    assert exc.value.code == "request_too_large"
    assert "24 MiB" in exc.value.message


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("analyze", {"operation": "keywords", "file_path": "image"}),
        ("image", {"operation": "generate", "prompt": "a", "image_path": "image"}),
        ("image", {"operation": "edit", "prompt": "a", "image_paths": ["image"]}),
        ("image", {"operation": "edit", "prompt": "a", "image_urls": ["data"]}),
        ("image", {"operation": "remove_background", "image_path": "image"}),
        ("image", {"operation": "vectorize", "image_path": "image"}),
        ("image", {"operation": "upscale", "image_path": "image"}),
        ("image", {"operation": "face_swap", "source_path": "image", "target_path": "image"}),
        ("video", {"operation": "generate", "model": "grok", "prompt": "a", "image_path": "image"}),
        ("video", {"operation": "edit", "model": "flux3", "prompt": "a", "video_path": "video"}),
        ("video", {"operation": "upscale", "model": "seedvr2", "video_path": "video"}),
        ("video", {"operation": "matting", "video_path": "video"}),
        ("video", {"operation": "soundtrack", "video_path": "video"}),
        ("video", {"operation": "face_swap", "source_path": "image", "target_path": "video"}),
        ("lipsync", {"operation": "image_lipsync", "audio_path": "audio", "image_path": "image"}),
        ("lipsync", {"operation": "video_lipsync", "audio_path": "audio", "video_path": "video"}),
        ("tts", {"operation": "clone", "text": "a", "audio_path": "audio"}),
        ("tts", {"operation": "save_voice", "name": "a", "audio_paths": ["audio"]}),
        ("tts", {"operation": "save_voice", "name": "a", "audio_urls": ["audio-data"]}),
        ("transcribe", {"audio_path": "audio"}),
    ],
)
async def test_no_file_or_large_text_is_handled_on_the_event_loop(
    monkeypatch, tmp_path: Path, method: str, arguments: dict
):
    here = threading.get_ident()
    used: list[str] = []

    def elsewhere(name: str, function):
        def call(*args, **kwargs):
            assert threading.get_ident() != here, f"{name} runs on the event loop"
            used.append(name)
            return function(*args, **kwargs)

        return call

    names = ("load_local_media", "resolve_url_or_data_uri", "media_roots", "validate_json_payload")
    for name in names:
        monkeypatch.setattr(client_module, name, elsewhere(name, getattr(client_module, name)))
    dumps = SimpleNamespace(dumps=elsewhere("dumps", json.dumps))
    monkeypatch.setattr(transport, "json_library", dumps)

    async def send(self, request, **kwargs):
        body = await request.aread()
        return transport.httpx2.Response(200, json={"size": len(body)}, request=request)

    monkeypatch.setattr(transport.BoundedAsyncClient, "send", send)
    monkeypatch.setenv("EVERYPIXEL_MEDIA_ROOTS", str(tmp_path))
    values = {"data": "data:image/png;base64,AAAA", "audio-data": "data:audio/wav;base64,AAAA"}
    for kind, name in {"image": "a.png", "video": "a.mp4", "audio": "a.wav"}.items():
        (tmp_path / name).write_bytes(b"x" * 100)
        values[kind] = str(tmp_path / name)

    def filled(value):
        if isinstance(value, list):
            return [filled(item) for item in value]
        return values.get(value, value)

    client = EverypixelClient(client_id="id", client_secret="secret")
    arguments = {key: filled(value) for key, value in arguments.items()}
    answer = await getattr(client, method)(allow_local_files=True, **arguments)
    assert answer["size"] > 0
    assert {"load_local_media", "resolve_url_or_data_uri"} & set(used)


async def test_a_json_body_is_the_same_as_the_library_would_send(monkeypatch):
    body = {"text": "ü \"quoted\"", "number": 1.5, "nested": [None, True, {}]}
    sent = []

    async def send(self, request, **kwargs):
        sent.append(request)
        return transport.httpx2.Response(200, request=request)

    monkeypatch.setattr(transport.httpx2.AsyncClient, "send", send)
    headers = {"Authorization": "Bearer x"}
    async with transport.BoundedAsyncClient(headers=headers) as ours:
        monkeypatch.setattr(transport.BoundedAsyncClient, "send", send)
        await ours.request("POST", "https://a.example/b", json=body, headers=headers)
    async with transport.httpx2.AsyncClient(headers=headers) as library:
        await library.request("POST", "https://a.example/b", json=body, headers=headers)
    assert sent[0].content == sent[1].content
    assert dict(sent[0].headers) == dict(sent[1].headers)
