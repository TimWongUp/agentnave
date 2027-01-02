"""Tests for the Stage 2 `score` MCP tool, file boundary, verdicts, progress, and lifecycle."""

from __future__ import annotations

import asyncio
import base64
import errno
import json
import os
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
from fake_gemini_files import KEY as FILES_KEY
from fake_gemini_files import FakeGeminiFiles
from mcp import Client
from mcp_startup import client_after_startup

from agentnave import decision_engine, mcp_runtime, retention, score_paths, score_tasks, t3
from agentnave.decision_engine import DecisionModelConfig
from agentnave.decision_gemini import GeminiDecisionClient, GeminiFiles
from agentnave.decision_gemini import build_request as build_gemini_request
from agentnave.decision_model import (
    Answers,
    Choice,
    ChoiceAnswer,
    DecisionError,
    DecisionRequest,
    ImageInput,
    Score,
    ScoreAnswer,
    YesNo,
    YesNoAnswer,
)
from agentnave.decision_openai import build_request as build_openai_request
from agentnave.decision_sources import CAPABILITIES
from agentnave.decision_systemone import (
    OPENROUTER_ENDPOINT,
    PERPLEXITY_ENDPOINT,
    TYPESAFE_ENDPOINT,
    SystemOneDecisionClient,
)
from agentnave.decision_systemone import build_request as build_systemone_request
from agentnave.host import Host
from agentnave.mcp_projection import compact_json, without_empty_fields
from agentnave.mcp_server import mcp
from agentnave.score_paths import (
    ScorePathError,
    check_local_file,
    check_windows_path_syntax,
    detect_image_mime,
    detect_media_mime,
    open_checked_file,
    read_checked_image,
    read_items_file,
)
from agentnave.score_rules import (
    MAX_SCORE_ITEMS,
    ScoreRuleInput,
    evaluate_check,
    evaluate_item,
    parse_items_jsonl,
)
from agentnave.score_tasks import ScoreManager, mark_orphaned_scores_interrupted
from agentnave.transport.wait_delivery import WAIT_BYTES

# Minimal valid PNG / JPEG / WebP headers for fake local image files.
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01"
    b"\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
)
JPEG_BYTES = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
WEBP_BYTES = b"RIFF\x18\x00\x00\x00WEBPVP8 \x0c\x00\x00\x00\x00\x00\x00\x00"
# Media headers: the format is read from these bytes, never from the file extension.
PDF_BYTES = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n"
MP4_BYTES = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2\x00\x00\x00\x08free"
WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
WEBM_BYTES = (
    b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\xf7\x81\x01\x42\xf2\x81\x04"
    b"\x42\xf3\x81\x08\x42\x82\x84webm\x42\x87\x81\x04"
)
MEDIA_SAMPLES = {"image": PNG_BYTES, "audio": WAV_BYTES, "video": MP4_BYTES, "pdf": PDF_BYTES}


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTNAVE_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    (tmp_path / "data/settings.json").write_text(
        '{"version":1,"extensions":{"score":true}}', encoding="utf-8"
    )
    monkeypatch.delenv("T3CODE_THREAD_ID", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.delenv("TERM_PROGRAM", raising=False)
    monkeypatch.setattr(mcp_runtime, "HOST", Host())
    t3.reset_t3_mode_cache()


def _payload(value: object) -> dict[str, Any]:
    assert isinstance(value, dict)
    return cast(dict[str, Any], value)


class _FakeHTTP:
    """Local loopback HTTP endpoint capturing decision requests (no outbound network)."""

    def __init__(self, handler: Callable[[dict[str, str], Any], tuple[int, Any]]) -> None:
        self.requests: list[tuple[dict[str, str], Any]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers["content-length"]))
                headers = {k.lower(): v for k, v in self.headers.items()}
                body = json.loads(raw)
                owner.requests.append((headers, body))
                status, response = handler(headers, body)
                encoded = json.dumps(response).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/v1/decisions"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake_http_factory(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., _FakeHTTP]]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    created: list[_FakeHTTP] = []

    def make(handler: Callable[[dict[str, str], Any], tuple[int, Any]]) -> _FakeHTTP:
        srv = _FakeHTTP(handler)
        created.append(srv)
        return srv

    yield make
    for srv in created:
        srv.close()


# --- 1. Provider image wire formats ---


def test_provider_image_wire_formats(fake_http_factory: Callable[..., _FakeHTTP]) -> None:
    image = ImageInput(data=PNG_BYTES, mime_type="image/png")
    req = DecisionRequest(image, {"is_ok": YesNo("Is this image ok?")})
    b64 = base64.b64encode(PNG_BYTES).decode("ascii")

    gem = build_gemini_request(req)
    assert gem["input"] == [{"type": "image", "data": b64, "mime_type": "image/png"}]

    oai = build_openai_request(req)
    assert oai["input"] == [
        {
            "role": "user",
            "content": [{"type": "input_image", "image_url": f"data:image/png;base64,{b64}"}],
        }
    ]

    ts = build_systemone_request("jev-latest", req, image_mode="typesafe_assets")
    assert ts["state"] == {"image": "img_0"}
    assert ts["assets"] == {"img_0": {"type": "image", "format": "png", "data_base64": b64}}

    pplx = build_systemone_request("pplx-decider-v1.3", req, image_mode="image_url")
    assert pplx["state"] == [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
    ]

    # TypeSafe client sends TypeSafe-Danger-Zone-Images header only for images.
    def reply_ok(_headers: dict[str, str], _body: Any) -> tuple[int, Any]:
        return 200, {"answers": {"is_ok": {"noul": 0.9}}}

    srv = fake_http_factory(reply_ok)
    client = SystemOneDecisionClient(
        srv.url, "jev-latest", api_key="ts-key", image_mode="typesafe_assets"
    )
    client.evaluate(DecisionRequest("plain text", {"is_ok": YesNo("ok?")}))
    client.evaluate(req)
    assert "typesafe-danger-zone-images" not in srv.requests[0][0]
    assert srv.requests[1][0].get("typesafe-danger-zone-images") == "true"

    # Default mode inference matches known endpoints.
    assert SystemOneDecisionClient(TYPESAFE_ENDPOINT, "jev-latest").image_mode == "typesafe_assets"
    assert SystemOneDecisionClient(OPENROUTER_ENDPOINT, "m").image_mode == "image_url"
    assert SystemOneDecisionClient(PERPLEXITY_ENDPOINT, "m").image_mode == "image_url"
    assert SystemOneDecisionClient("http://127.0.0.1:9999/v1/systemone", "m").image_mode == "none"


# --- 2. Verdict evaluation (keep / drop / review, bad answers never become keep/drop) ---


def test_verdict_evaluation_keep_drop_and_review() -> None:
    questions = {
        "safe": YesNo("Is it safe?"),
        "topic": Choice("Which topic?", {"tech": "Tech", "spam": "Spam"}),
        "quality": Score("Rate quality", ("bad", "ok", "good", "great")),
    }
    rules = {
        "safe": ScoreRuleInput(min_probability=0.8, min_confidence=0.7),
        "topic": ScoreRuleInput(allowed=["tech"], min_probability=0.6),
        "quality": ScoreRuleInput(min_score=2.0),
    }

    # All checks answered & passed -> keep.
    kept = evaluate_item(
        questions,
        {
            "safe": YesNoAnswer(0.92, confidence=0.9),
            "topic": ChoiceAnswer("tech", {"tech": 0.85, "spam": 0.15}, confidence=0.88),
            "quality": ScoreAnswer(2.7, {0: 0.0, 1: 0.1, 2: 0.2, 3: 0.7}, confidence=0.8),
        },
        rules,
        rank_by="quality",
    )
    assert kept.verdict == "keep"
    assert kept.reasons == ()
    assert kept.score == pytest.approx(2.7)
    assert kept.has_error is False

    # All checks answered validly, one fails threshold -> drop.
    dropped = evaluate_item(
        questions,
        {
            "safe": YesNoAnswer(0.95, confidence=0.9),
            "topic": ChoiceAnswer("spam", {"tech": 0.1, "spam": 0.9}),
            "quality": ScoreAnswer(1.2),
        },
        rules,
        rank_by="quality",
    )
    assert dropped.verdict == "drop"
    assert any("topic" in reason for reason in dropped.reasons)
    assert any("quality" in reason for reason in dropped.reasons)
    assert dropped.has_error is False

    # Refusal / bad answer alongside a failing check -> MUST be review, never drop or keep.
    refused = evaluate_item(
        questions,
        {
            "safe": DecisionError("bad_response", "The decision model refused to answer safe."),
            "topic": ChoiceAnswer("spam", {"tech": 0.1, "spam": 0.9}),
            "quality": ScoreAnswer(0.5),
        },
        rules,
        rank_by="quality",
    )
    assert refused.verdict == "review"
    assert refused.has_error is True

    # Missing answer -> review.
    missing = evaluate_item(
        questions,
        {
            "safe": YesNoAnswer(0.95, confidence=0.9),
            "topic": ChoiceAnswer("tech", {"tech": 0.9, "spam": 0.1}),
        },
        rules,
    )
    assert missing.verdict == "review"
    assert any("missing answer" in reason for reason in missing.reasons)

    # Low confidence -> review.
    low_conf = evaluate_item(
        questions,
        {
            "safe": YesNoAnswer(0.95, confidence=0.4),
            "topic": ChoiceAnswer("tech", {"tech": 0.9, "spam": 0.1}),
            "quality": ScoreAnswer(3.0),
        },
        rules,
    )
    assert low_conf.verdict == "review"
    assert any("confidence" in reason for reason in low_conf.reasons)

    # Structured reasons: none on keep, one controlled code per failed or unscored check.
    assert kept.why == ()
    assert dropped.why == (
        {"check": "topic", "code": "choice_not_allowed", "allowed": ["tech"]},
        {"check": "quality", "code": "below_min_score", "min": 2.0},
    )
    assert refused.why[0] == {
        "check": "safe",
        "code": "provider_error",
        "error_code": "bad_response",
    }
    assert missing.why == ({"check": "quality", "code": "missing_answer"},)
    assert low_conf.why == ({"check": "safe", "code": "low_confidence", "min": 0.7},)


@pytest.mark.parametrize(
    ("question", "answer", "rule", "why"),
    [
        (
            YesNo("q"),
            YesNoAnswer(0.9),
            ScoreRuleInput(min_probability=0.5, min_confidence=0.6),
            {"check": "k", "code": "missing_confidence", "min": 0.6},
        ),
        (
            YesNo("q"),
            YesNoAnswer(0.4),
            ScoreRuleInput(min_probability=0.5),
            {"check": "k", "code": "below_min_probability", "min": 0.5},
        ),
        (
            Choice("q", {"a": "A", "b": "B"}),
            ChoiceAnswer("a", {"a": 0.3, "b": 0.7}),
            ScoreRuleInput(allowed=["a"], min_probability=0.5),
            {"check": "k", "code": "below_min_probability", "min": 0.5},
        ),
        (
            Choice("q", {"a": "A", "b": "B"}),
            ChoiceAnswer("a", {}),
            ScoreRuleInput(allowed=["a"], min_probability=0.5),
            {"check": "k", "code": "missing_choice_probability"},
        ),
        (YesNo("q"), ScoreAnswer(1.0), None, {"check": "k", "code": "answer_type_mismatch"}),
        (YesNo("q"), YesNoAnswer(0.9), None, None),
    ],
)
def test_check_why_codes(question: Any, answer: Any, rule: ScoreRuleInput | None, why: Any) -> None:
    assert evaluate_check("k", question, answer, rule).why == why


# --- 3. File reading security boundary ---


def _png_check(
    path: str,
    cwd: str | None,
    *,
    data_dir: Path,
    home_dir: Path,
    max_bytes: int = 1024 * 1024,
    mimes: frozenset[str] = frozenset({"image/png"}),
    source: str = "gemini",
    **kwargs: Any,
) -> score_paths.CheckedFile:
    return check_local_file(
        path,
        cwd,
        kind="image",
        data_dir=data_dir,
        max_bytes=max_bytes,
        allowed_mimes=mimes,
        source_name=source,
        home_dir=home_dir,
        **kwargs,
    )


def test_path_boundary_symlinks_denylist_and_size(tmp_path: Path) -> None:
    workspace = tmp_path / "foo"
    data_dir = tmp_path / "data"
    home_dir = tmp_path / "home"
    workspace.mkdir()
    (home_dir / ".ssh").mkdir(parents=True)

    def check(
        path: str, cwd: str | None = str(workspace), **kwargs: Any
    ) -> score_paths.CheckedFile:
        return _png_check(path, cwd, data_dir=data_dir, home_dir=home_dir, **kwargs)

    # No workspace whitelist: an absolute path anywhere (Downloads, another worktree, a dot dir
    # such as .t3 or .gemini) is read when its header is a real image; cwd is not needed for it.
    for rel in ("Downloads", ".t3/attachments", ".gemini/tmp", ".agentnave-worktrees/x"):
        shot = home_dir / rel / "shot.png"
        shot.parent.mkdir(parents=True)
        shot.write_bytes(PNG_BYTES)
        assert check(str(shot), None).mime_type == "image/png"
    # Former name rules are gone: the header alone keeps text and keys out.
    (workspace / ".env.local").write_bytes(PNG_BYTES)
    (workspace / "cert.pem").write_bytes(PNG_BYTES)
    assert check(".env.local").mime_type == "image/png"
    assert check("cert.pem").mime_type == "image/png"
    (workspace / "id_ed25519").write_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----\n")
    with pytest.raises(ScorePathError, match="Unsupported or unreadable file format"):
        check("id_ed25519")

    # A relative path needs cwd; the error names only the caller's path.
    with pytest.raises(ScorePathError, match="is relative; pass cwd") as relative:
        check("ok.png", None)
    assert str(workspace) not in str(relative.value)
    with pytest.raises(ScorePathError, match="cwd must be an absolute directory"):
        check("ok.png", "relative/dir")

    # Workspace itself being a symlink still works for real files inside it.
    ws_link = tmp_path / "ws_alias"
    ws_link.symlink_to(workspace)
    (workspace / "ok.png").write_bytes(PNG_BYTES)
    checked = check("ok.png", str(ws_link))
    assert checked.caller_path == "ok.png"
    loaded = read_checked_image(
        checked, max_bytes=1024 * 1024, allowed_mimes=frozenset({"image/png"}), source_name="gemini"
    )
    assert loaded.data == PNG_BYTES

    # Denylist by identity: data_dir and ~/.ssh, both raw and through a symlink; the error never
    # echoes the symlink target.
    ssh_file = home_dir / ".ssh" / "pic.png"
    ssh_file.write_bytes(PNG_BYTES)
    (workspace / "ssh_alias.png").symlink_to(ssh_file)
    (data_dir / "pic.png").write_bytes(PNG_BYTES)
    for bad_path in ("ssh_alias.png", str(data_dir / "pic.png"), str(ssh_file)):
        with pytest.raises(ScorePathError, match="Access denied") as denied:
            check(bad_path)
        assert ".ssh" not in str(denied.value) or bad_path == str(ssh_file)

    # Oversized image rejected before reading the entire file into memory.
    (workspace / "big.png").write_bytes(PNG_BYTES + b"\x00" * 500)
    with pytest.raises(ScorePathError, match="exceeds"):
        check("big.png", max_bytes=100)

    # Unsupported MIME for source (e.g. WebP on TypeSafe which allows PNG/JPEG only).
    (workspace / "pic.webp").write_bytes(WEBP_BYTES)
    assert detect_image_mime(WEBP_BYTES) == "image/webp"
    with pytest.raises(ScorePathError, match="not supported by source 'typesafe'"):
        check("pic.webp", mimes=frozenset({"image/png", "image/jpeg"}), source="typesafe")

    # Re-verification before read catches a parent-dir swap into a denied directory.
    nested = workspace / "sub"
    nested.mkdir()
    (nested / "swap.png").write_bytes(PNG_BYTES)
    checked_swap = check("sub/swap.png")
    (nested / "swap.png").unlink()
    nested.rmdir()
    nested.symlink_to(home_dir / ".ssh")
    (home_dir / ".ssh" / "swap.png").write_bytes(PNG_BYTES)
    with pytest.raises(ScorePathError, match="Access denied") as swap_err:
        read_checked_image(
            checked_swap,
            max_bytes=1024 * 1024,
            allowed_mimes=frozenset({"image/png"}),
            source_name="gemini",
        )
    assert "sub/swap.png" in str(swap_err.value)
    assert ".ssh" not in str(swap_err.value)


def test_denylist_identity_case_folding_and_fifo(tmp_path: Path) -> None:
    home_dir = tmp_path / "Users" / "alice"
    home_dir.mkdir(parents=True)
    data_dir = tmp_path / "custom-data"
    data_dir.mkdir()

    def check(path: str, cwd: str | None = None, **kwargs: Any) -> score_paths.CheckedFile:
        return _png_check(path, cwd, data_dir=data_dir, home_dir=home_dir, **kwargs)

    # 1. Identity-based checks defeat macOS firmlinks and alias paths into a denied directory.
    ssh_dir = home_dir / ".ssh"
    ssh_dir.mkdir()
    firmlink_ssh = tmp_path / "firmlink_data" / "Users" / "alice" / ".ssh"
    firmlink_ssh.mkdir(parents=True)
    (firmlink_ssh / "pic.png").write_bytes(PNG_BYTES)
    ssh_stat = os.stat(ssh_dir)

    def firmlink_stat(path: str) -> os.stat_result:
        if os.path.normpath(path) == os.path.normpath(str(firmlink_ssh)):
            return ssh_stat
        return os.stat(path)

    with pytest.raises(ScorePathError, match="Access denied"):
        check(str(firmlink_ssh / "pic.png"), stat_fn=firmlink_stat)

    # 2. NFC/NFD and /var vs /private/var name the same file; case variants of a denied dir too.
    ws_proj = home_dir / "proj_real"
    nfc_dir = ws_proj / unicodedata.normalize("NFC", "caf\u00e9")
    nfc_dir.mkdir(parents=True)
    nfc_img = nfc_dir / "shot.png"
    nfc_img.write_bytes(PNG_BYTES)
    (ssh_dir / "pic.png").write_bytes(PNG_BYTES)
    if sys.platform == "darwin":
        nfd_rel = unicodedata.normalize("NFD", "caf\u00e9") + "/shot.png"
        assert check(nfd_rel, str(ws_proj)).mime_type == "image/png"
        with pytest.raises(ScorePathError, match="Access denied"):
            check(str(home_dir / ".SSH" / "pic.png"))
        if str(nfc_img).startswith("/private/var/"):
            assert check(str(nfc_img).removeprefix("/private")).mime_type == "image/png"

    # 3. Denied: the active data_dir, default ~/.agentnave, ~/.ssh, ~/.gnupg, ~/Library/Keychains.
    # Other dot dirs (AI CLI homes, cloud CLI configs) hold no media worth refusing.
    for rel in (".agentnave", ".gnupg", "Library/Keychains"):
        (home_dir / rel).mkdir(parents=True, exist_ok=True)
        (home_dir / rel / "pic.png").write_bytes(PNG_BYTES)
        with pytest.raises(ScorePathError, match="Access denied"):
            check(str(home_dir / rel / "pic.png"))
    for rel in (".claude", ".codex", ".aws", ".docker", ".agentnave-memory"):
        (home_dir / rel).mkdir()
        (home_dir / rel / "pic.png").write_bytes(PNG_BYTES)
        assert check(str(home_dir / rel / "pic.png")).mime_type == "image/png"

    # 4. Full image signatures: PNG/JPEG/GIF/WebP accepted; BMP/TIFF/weak headers rejected.
    assert detect_image_mime(PNG_BYTES) == "image/png"
    assert detect_image_mime(JPEG_BYTES) == "image/jpeg"
    assert detect_image_mime(b"GIF89a\x01\x00\x01\x00\x00\x00\x00\x00") == "image/gif"
    assert detect_image_mime(WEBP_BYTES) == "image/webp"
    assert detect_image_mime(b"BM" + b"\x00" * 30) is None
    assert detect_image_mime(b"II*\x00" + b"\x00" * 30) is None
    assert detect_image_mime(b"\xff\xd8\xff\x00" + b"\x00" * 20) is None
    assert detect_image_mime(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20) is None

    # 5. POSIX FIFO rejected immediately with O_NONBLOCK without hanging.
    if sys.platform != "win32":
        fifo = ws_proj / "pipe.png"
        os.mkfifo(fifo)
        with pytest.raises(ScorePathError, match="not a regular file"):
            check(str(fifo))


def test_unreadable_data_dir_fails_closed(tmp_path: Path) -> None:
    home_dir = tmp_path / "home"
    ws = home_dir / "proj"
    ws.mkdir(parents=True)
    (ws / "ok.png").write_bytes(PNG_BYTES)
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("needs POSIX permissions")
    locked_parent = tmp_path / "secret_locked_parent"
    locked_data = locked_parent / "data"
    locked_data.mkdir(parents=True)
    locked_parent.chmod(0o000)
    try:
        with pytest.raises(ScorePathError) as perm_err:
            _png_check("ok.png", str(ws), data_dir=locked_data, home_dir=home_dir)
        assert "secret_locked" not in str(perm_err.value)
    finally:
        locked_parent.chmod(0o700)
    # A data_dir not created yet is simply not denied.
    assert (
        _png_check("ok.png", str(ws), data_dir=tmp_path / "missing", home_dir=home_dir).mime_type
        == "image/png"
    )


def test_windows_path_syntax_pure_checks() -> None:
    assert check_windows_path_syntax(r"C:\work\photos\cat.png") is None
    assert check_windows_path_syntax("photos/cat.png") is None
    assert check_windows_path_syntax(r"photos\cat.png:hidden_stream") is not None
    assert check_windows_path_syntax("cat.png:$DATA") is not None
    assert check_windows_path_syntax("a:stream") is not None
    assert check_windows_path_syntax("C:relative.png") is not None
    for unc_or_dev in (
        r"\\?\C:\work\cat.png",
        r"\\.\NUL",
        r"\??\C:\work\cat.png",
        "/??/C:/work/cat.png",
        r"\\server\share\cat.png",
        "//server/share/cat.png",
        r"/\srv\share\a.png",
        r"\/srv/share/a.png",
    ):
        assert check_windows_path_syntax(unc_or_dev) is not None, unc_or_dev
    for reserved in (
        "CON",
        "con.png",
        "NUL",
        "AUX.jpg",
        "PRN",
        "COM1",
        "com9.png",
        "LPT1.webp",
        "COM\u00b9",
        "COM\u00b2.png",
        "COM\u00b3",
        "LPT\u00b9.jpg",
        "LPT\u00b2",
        "LPT\u00b3.webp",
    ):
        assert check_windows_path_syntax(f"dir/{reserved}") is not None, reserved
    assert check_windows_path_syntax("dir/photo.png ") is not None
    assert check_windows_path_syntax("dir/photo.") is not None
    # cwd UNC / mixed-slash / device paths rejected syntactically before any stat/realpath.
    for bad_cwd in (r"\\attacker\share", r"/\srv\share", r"\/srv/share", r"\??\C:\work"):
        with pytest.raises(ScorePathError, match="UNC"):
            check_local_file(
                "cat.png",
                bad_cwd,
                kind="image",
                data_dir=Path("/nonexistent-agentnave-data"),
                max_bytes=1024,
                allowed_mimes=frozenset({"image/png"}),
                source_name="gemini",
                is_windows=True,
            )


# --- 3b. Audio, video and PDF: header formats, kind match, size ceilings, same path boundary ---


@pytest.mark.parametrize(
    ("header", "mime"),
    [
        (PDF_BYTES, "application/pdf"),
        (MP4_BYTES, "video/mp4"),
        (b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00qt  ", "video/mov"),
        (WEBM_BYTES, "video/webm"),
        (WAV_BYTES, "audio/wav"),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00", "audio/mp3"),
        (b"\xff\xfb\x90\x64\x00\x00", "audio/mp3"),
        (b"fLaC\x00\x00\x00\x22", "audio/flac"),
        (b"OggS\x00\x02\x00\x00", "audio/ogg"),
        (b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00M4A mp42isom", "audio/m4a"),
        (b"\xff\xf1\x50\x80\x02\x1f\xfc", "audio/aac"),
        # Not recognized: other Matroska, unknown ftyp brands, AVI, weak or broken frame syncs.
        (WEBM_BYTES.replace(b"\x84webm", b"\x88matroska"), None),
        (b"\x00\x00\x00\x18ftypXXXX\x00\x00\x00\x00", None),
        (b"RIFF\x24\x00\x00\x00AVI LIST", None),
        (b"\xff\xfb\xf0\x00\x00\x00", None),
        (b"%PDF1.7", None),
        (b"plain text, not media", None),
        # Text that only looks like an ID3 tag or a frame sync.
        (b"\xff\xfe" + "hello world".encode("utf-16-le"), None),
        (b"ID3001,Alice,secret\n", None),
        (b"\xff\xfd\x90\x64\x00\x00", None),  # MPEG Layer II, not MP3
        (b"\xff\xfb\x00\x64\x00\x00", None),  # free-format bitrate index 0
        (b"\xff\xf1\x50\x80\x00\x1f\xfc", None),  # ADTS frame length 0
        (b"\xff\xf1\x50\x80\x02", None),  # ADTS header cut short
        (PNG_BYTES, None),
    ],
)
def test_media_formats_are_read_from_the_header(header: bytes, mime: str | None) -> None:
    assert detect_media_mime(header) == mime


def _gemini_check(path: str, workspace: Path, home: Path, kind: Any) -> score_paths.CheckedFile:
    caps = CAPABILITIES["gemini"]
    if kind == "image":
        assert caps.max_image_bytes is not None
        max_bytes, mimes = caps.max_image_bytes, caps.image_mime_types
    else:
        max_bytes, mimes = caps.media[kind].max_bytes, caps.media[kind].mime_types
    return check_local_file(
        path,
        str(workspace),
        kind=kind,
        data_dir=home / ".agentnave",
        max_bytes=max_bytes,
        allowed_mimes=mimes,
        source_name="gemini",
        home_dir=home,
    )


def test_media_kind_must_match_the_header_and_stay_under_the_size_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    workspace = home / "proj"
    workspace.mkdir(parents=True)
    (workspace / "clip.pdf").write_bytes(MP4_BYTES)  # an MP4 named .pdf
    (workspace / "notes.mp4").write_bytes(b"just text")
    (workspace / "real.mp4").write_bytes(MP4_BYTES)

    checked = _gemini_check("clip.pdf", workspace, home, "video")
    assert (checked.kind, checked.mime_type) == ("video", "video/mp4")
    with pytest.raises(ScorePathError, match="is video/mp4, not pdf") as mismatch:
        _gemini_check("clip.pdf", workspace, home, "pdf")
    assert str(workspace) not in str(mismatch.value)
    with pytest.raises(ScorePathError, match="Unsupported or unreadable file format"):
        _gemini_check("notes.mp4", workspace, home, "video")
    with pytest.raises(ScorePathError, match="is image/png, not audio"):
        (workspace / "pic.wav").write_bytes(PNG_BYTES)
        _gemini_check("pic.wav", workspace, home, "audio")

    # PDF ceiling 50 MiB: a sparse file one byte over is refused before anything is read.
    big_pdf = workspace / "big.pdf"
    with big_pdf.open("wb") as handle:
        handle.write(PDF_BYTES)
        handle.truncate(50 * 1024 * 1024 + 1)
    with pytest.raises(ScorePathError, match="exceeds the 50 MiB limit for source 'gemini'"):
        _gemini_check("big.pdf", workspace, home, "pdf")

    # Video ceiling 2 GiB: fstat reports one byte over (no 2 GB file is written).
    real_fstat = os.fstat

    def huge_fstat(fd: int) -> os.stat_result:
        found = real_fstat(fd)
        fields = list(found[:10])
        fields[6] = 2 * 1024**3 + 1
        return os.stat_result(fields)

    with monkeypatch.context() as patched:
        patched.setattr(score_paths.os, "fstat", huge_fstat)
        with pytest.raises(ScorePathError, match="exceeds the 2 GiB limit"):
            _gemini_check("real.mp4", workspace, home, "video")


@pytest.mark.parametrize("kind", ["image", "audio", "video", "pdf"])
def test_every_local_file_kind_follows_the_same_path_boundary(tmp_path: Path, kind: str) -> None:
    home = tmp_path / "home"
    workspace = home / "proj"
    workspace.mkdir(parents=True)
    data = MEDIA_SAMPLES[kind]
    outside = tmp_path / "elsewhere" / "clip.bin"
    outside.parent.mkdir()
    outside.write_bytes(data)
    (workspace / "innocent.bin").symlink_to(outside)
    assert _gemini_check("innocent.bin", workspace, home, kind).kind == kind
    assert _gemini_check(str(outside), workspace, home, kind).kind == kind
    secret = home / ".ssh" / "hidden.bin"
    secret.parent.mkdir()
    secret.write_bytes(data)
    (workspace / "alias.bin").symlink_to(secret)
    with pytest.raises(ScorePathError, match="Access denied") as denied:
        _gemini_check("alias.bin", workspace, home, kind)
    assert "hidden.bin" not in str(denied.value)


# --- 4. MCP tool end-to-end: inline small batch, async wait, image scoring, modality & URL refusal ---


@pytest.mark.asyncio
async def test_score_inline_small_text_batch_and_jsonl_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            assert isinstance(request.input, str)
            if "bad" in request.input:
                return {
                    "ok": YesNoAnswer(0.2, confidence=0.9),
                    "quality": ScoreAnswer(0.5, {0: 0.5, 1: 0.5}, confidence=0.9),
                }
            if "refuse" in request.input:
                return {
                    "ok": DecisionError("bad_response", "The decision model refused to answer ok."),
                    "quality": ScoreAnswer(2.5, confidence=0.8),
                }
            if "boom" in request.input:
                raise DecisionError("network", "The decision model is unreachable: reset")
            score_val = 2.9 if "best" in request.input else 2.2
            return {
                "ok": YesNoAnswer(0.95, confidence=0.95),
                "quality": ScoreAnswer(score_val, {0: 0.0, 1: 0.1, 2: 0.3, 3: 0.6}, confidence=0.9),
            }

    def make_client(_cfg: DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)

    async with client_after_startup() as client:
        res = await client.call_tool(
            "score",
            {
                "items": [
                    {"id": "a", "kind": "text", "text": "good item"},
                    {"id": "b", "kind": "text", "text": "best item"},
                    {"id": "c", "kind": "text", "text": "bad item"},
                    {"id": "d", "kind": "text", "text": "refuse item"},
                    {"id": "e", "kind": "text", "text": "boom item"},
                ],
                "title": "筛选评论质量",
                "checks": {
                    "ok": {"type": "yes_no", "instructions": "Is it ok?", "label": "可用"},
                    "quality": {
                        "type": "score",
                        "instructions": "Quality?",
                        "levels": ["poor", "fair", "good", "great"],
                    },
                },
                "rules": {
                    "ok": {"min_probability": 0.7},
                    "quality": {"min_score": 1.5},
                },
                "top_n": 1,
            },
        )
        assert not res.is_error, res.content
        payload = _payload(res.structured_content)
        # <= 5 text-only items complete inline!
        assert payload["status"] == "finished"
        assert payload["total"] == 5
        assert payload["completed"] == 5
        assert payload["counts"] == {"keep": 2, "drop": 1, "review": 2}
        assert payload["errors"] == 2
        assert len(payload["top"]) == 1
        assert payload["top"][0]["id"] == "b"
        assert payload["top"][0]["score"] == pytest.approx(2.9)

        # Verify JSONL lines.
        results_path = Path(payload["results_path"])
        lines = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 5
        by_id = {row["id"]: row for row in lines}
        assert by_id["b"]["verdict"] == "keep"
        assert by_id["b"]["status"] == "scored"
        assert by_id["b"]["score"] == pytest.approx(2.9)
        assert by_id["c"]["verdict"] == "drop"
        assert by_id["d"]["verdict"] == "review"
        assert by_id["d"]["answers"]["ok"]["error"]["code"] == "bad_response"
        assert by_id["e"]["verdict"] == "review"
        assert by_id["e"]["status"] == "error"
        assert by_id["b"]["why"] == []
        assert by_id["c"]["why"] == [
            {"check": "ok", "code": "below_min_probability", "min": 0.7},
            {"check": "quality", "code": "below_min_score", "min": 1.5},
        ]
        assert by_id["d"]["why"] == [
            {"check": "ok", "code": "provider_error", "error_code": "bad_response"}
        ]
        assert by_id["e"]["why"] == [{"check": None, "code": "network"}]
        assert by_id["e"]["reasons"] == ["network: The decision model is unreachable: reset"]

        # The status file carries the title (wait replies do not); check metadata is written once.
        assert "title" not in payload
        status_doc = json.loads(Path(payload["status_path"]).read_text(encoding="utf-8"))
        assert status_doc["title"] == "筛选评论质量"
        checks_path = results_path.with_name(f"{payload['score_id']}.checks.json")
        assert json.loads(checks_path.read_text(encoding="utf-8")) == {
            "version": 1,
            "checks": {
                "ok": {
                    "type": "yes_no",
                    "instructions": "Is it ok?",
                    "label": "可用",
                    "rule": {"min_probability": 0.7},
                },
                "quality": {
                    "type": "score",
                    "instructions": "Quality?",
                    "levels": ["poor", "fair", "good", "great"],
                    "rule": {"min_score": 1.5},
                },
            },
        }

        # Inline delivery already settled: restart_safe is True.
        inv = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv["restart_safe"] is True


@pytest.mark.asyncio
async def test_score_rejects_url_and_unsupported_modality_without_switching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    img = workspace / "sample.png"
    img.write_bytes(PNG_BYTES)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "decision-model.json").write_text(
        json.dumps(
            {
                "version": 1,
                "decision_provider": "custom",
                "decision_model": "local-s1",
                "decision_base_url": "http://127.0.0.1:9999",
            }
        ),
        encoding="utf-8",
    )

    async with Client(mcp) as client:
        url_res = await client.call_tool(
            "score",
            {
                "items": [{"kind": "url", "url": "https://example.com/a.png"}],
                "title": "T",
                "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
            },
        )
        assert url_res.is_error
        assert "URL items are not supported" in str(url_res.content)

        # Custom source supports text only -> image batch rejected before starting, listing supporting sources.
        mod_res = await client.call_tool(
            "score",
            {
                "items": [{"kind": "image", "path": "sample.png"}],
                "title": "T",
                "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
                "cwd": str(workspace),
            },
        )
        assert mod_res.is_error
        msg = str(mod_res.content)
        assert "custom" in msg and "image" in msg and "gemini" in msg

        # Audio, video and PDF are Gemini-only: refused before starting, naming gemini.
        (workspace / "doc.pdf").write_bytes(PDF_BYTES)
        for source in (None, "openai", "perplexity"):
            args: dict[str, Any] = {
                "items": [{"kind": "pdf", "path": "doc.pdf"}],
                "title": "T",
                "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
                "cwd": str(workspace),
            }
            if source is not None:
                args["source"] = source
            pdf_res = await client.call_tool("score", args)
            assert pdf_res.is_error
            assert "'pdf'" in str(pdf_res.content) and "gemini" in str(pdf_res.content)


@pytest.mark.asyncio
async def test_score_image_async_wait_restart_safe_and_no_realpath_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    img = workspace / "photo.png"
    img.write_bytes(PNG_BYTES)

    gate = threading.Event()

    class _SlowImageClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            assert isinstance(request.input, ImageInput)
            assert request.input.mime_type == "image/png"
            gate.wait(timeout=5)
            return {"sharp": YesNoAnswer(0.88, confidence=0.9)}

    def make_slow(_cfg: DecisionModelConfig) -> _SlowImageClient:
        return _SlowImageClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_slow)

    async with Client(mcp) as client:
        started_res = await client.call_tool(
            "score",
            {
                "items": [{"id": "img-1", "kind": "image", "path": "photo.png"}],
                "title": "T",
                "checks": {"sharp": {"type": "yes_no", "instructions": "Is photo sharp?"}},
                "rules": {"sharp": {"min_probability": 0.7}},
                "cwd": str(workspace),
            },
        )
        assert not started_res.is_error, started_res.content
        started = _payload(started_res.structured_content)
        score_id = str(started["score_id"])
        assert started["status"] == "running"
        assert "wait(" in str(started["next"])

        (tmp_path / "data/settings.json").write_text(
            '{"version":1,"extensions":{"score":false}}', encoding="utf-8"
        )
        # While running -> restart_safe must be False even after disabling score.
        inv_running = _payload((await client.call_tool("list_invocations", {})).structured_content)
        assert inv_running["restart_safe"] is False

        # wait_seconds=0 peeks without blocking.
        peek = _payload(
            (
                await client.call_tool("wait", {"ids": [score_id], "wait_seconds": 0})
            ).structured_content
        )
        assert peek["reason"] == "wait_elapsed"
        assert peek["all_finished"] is False
        assert peek["scores"][0]["score_id"] == score_id

        gate.set()
        # Even before wait() collects the result, finished job releases memory and restores restart_safe.
        inv_after_finish: dict[str, Any] = {}
        for _ in range(100):
            inv_after_finish = _payload(
                (await client.call_tool("list_invocations", {})).structured_content
            )
            if inv_after_finish["restart_safe"] is True:
                break
            await asyncio.sleep(0.02)
        assert inv_after_finish["restart_safe"] is True

        waited = _payload((await client.call_tool("wait", {"ids": [score_id]})).structured_content)
        assert waited["reason"] == "ready"
        assert waited["all_finished"] is True
        finished = waited["scores"][0]
        assert finished["status"] == "finished"
        assert finished["counts"] == {"keep": 1, "drop": 0, "review": 0}

        # JSONL records only caller path ("photo.png"), never resolved absolute workspace path.
        row = json.loads(Path(finished["results_path"]).read_text(encoding="utf-8").strip())
        assert row["object"] == {"kind": "image", "path": "photo.png"}


@pytest.mark.asyncio
async def test_score_cancel_stops_new_requests_and_preserves_written_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started_count = 0
    first_done = threading.Event()
    release_rest = threading.Event()
    lock = threading.Lock()

    class _StepClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            nonlocal started_count
            assert isinstance(request.input, str)
            with lock:
                started_count += 1
            if request.input == "item-1":
                return {"ok": YesNoAnswer(0.95, confidence=0.95)}
            first_done.wait(timeout=5)
            release_rest.wait(timeout=5)
            return {"ok": YesNoAnswer(0.95, confidence=0.95)}

    def make_step(_cfg: DecisionModelConfig) -> _StepClient:
        return _StepClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_step)
    # Force concurrency=1 for deterministic cancellation after item-1 finishes.
    from agentnave import decision_sources

    orig_caps = decision_sources.CAPABILITIES["gemini"]
    monkeypatch.setitem(
        decision_sources.CAPABILITIES,
        "gemini",
        decision_sources.SourceCapabilities(
            orig_caps.modalities,
            max_questions=orig_caps.max_questions,
            max_concurrency=1,
            max_image_bytes=orig_caps.max_image_bytes,
            image_mime_types=orig_caps.image_mime_types,
        ),
    )

    items = [{"id": f"i{i}", "kind": "text", "text": f"item-{i}"} for i in range(1, 9)]
    async with Client(mcp) as client:
        res = await client.call_tool(
            "score",
            {
                "items": items,
                "title": "T",
                "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
            },
        )
        assert not res.is_error, res.content
        started = _payload(res.structured_content)
        score_id = str(started["score_id"])
        results_path = Path(started["results_path"])
        status_path = Path(started["status_path"])

        # Wait until item-1 is written to JSONL.
        for _ in range(100):
            if results_path.is_file() and results_path.read_text(encoding="utf-8").strip():
                break
            await asyncio.sleep(0.02)
        first_done.set()
        (status_path.parent.parent / "settings.json").write_text(
            '{"version":1,"extensions":{"score":false}}', encoding="utf-8"
        )
        refused = await client.call_tool("score", {})
        assert refused.is_error and "Settings" in str(refused.content)

        cancelled_res = await client.call_tool("cancel", {"id": score_id})
        assert not cancelled_res.is_error, cancelled_res.content
        cancelled = _payload(cancelled_res.structured_content)["score"]
        assert cancelled["status"] == "cancelled"
        assert cancelled["completed"] >= 1
        assert cancelled["completed"] < 8

        release_rest.set()
        await asyncio.sleep(0.05)
        # Written lines are preserved and no new lines are added after cancel.
        written_lines = [
            json.loads(line)
            for line in results_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(written_lines) == cancelled["completed"]
        assert written_lines[0]["id"] == "i1"
        assert json.loads(status_path.read_text(encoding="utf-8"))["status"] == "cancelled"
        assert started_count <= 2  # stopped issuing new requests for remaining items


@pytest.mark.asyncio
async def test_score_progress_file_not_rewritten_when_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes: list[Path] = []
    real_write = score_tasks.write_file

    def tracked_write(path: Path, data: bytes) -> None:
        writes.append(path)
        real_write(path, data)

    monkeypatch.setattr(score_tasks, "write_file", tracked_write)

    gate = threading.Event()

    class _WaitClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            gate.wait(timeout=5)
            return {"ok": YesNoAnswer(0.9)}

    manager = ScoreManager(tmp_path / "data", progress_interval=0.05)
    from agentnave.decision_engine import DecisionModelConfig
    from agentnave.score_tasks import PreparedScoreItem

    job = manager.start_job(
        config=DecisionModelConfig("gemini", "gemini-decision-1"),
        client=_WaitClient(),
        items=[PreparedScoreItem(index=0, id="1", kind="text", text="hello")],
        questions={"ok": YesNo("ok?")},
        rules={},
    )
    assert len(writes) == 1  # initial write only
    mtime_before = job.status_path.stat().st_mtime_ns
    updated_before = json.loads(job.status_path.read_text(encoding="utf-8"))["updated_at"]

    # Wait across several progress ticks with no state change -> zero rewrites!
    await asyncio.sleep(0.22)
    assert len(writes) == 1
    assert job.status_path.stat().st_mtime_ns == mtime_before
    assert json.loads(job.status_path.read_text(encoding="utf-8"))["updated_at"] == updated_before

    gate.set()
    await manager.wait(job.score_id, 5.0)
    # Written again for the terminal state; a progress tick may first catch the completed count.
    assert 2 <= len(writes) <= 3
    assert json.loads(job.status_path.read_text(encoding="utf-8"))["status"] == "finished"


@pytest.mark.asyncio
async def test_score_interrupted_on_shutdown_and_crash_recovery(tmp_path: Path) -> None:
    gate = threading.Event()
    first_written = threading.Event()

    class _PartialClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            if request.input == "one":
                return {"ok": YesNoAnswer(0.9)}
            first_written.set()
            gate.wait(timeout=5)
            return {"ok": YesNoAnswer(0.9)}

    from agentnave.decision_engine import DecisionModelConfig
    from agentnave.score_tasks import PreparedScoreItem

    root = tmp_path / "data"
    manager = ScoreManager(root, progress_interval=0.05)
    job = manager.start_job(
        config=DecisionModelConfig("gemini", "gemini-decision-1"),
        client=_PartialClient(),
        items=[
            PreparedScoreItem(index=0, id="1", kind="text", text="one"),
            PreparedScoreItem(index=1, id="2", kind="text", text="two"),
        ],
        questions={"ok": YesNo("ok?")},
        rules={},
    )
    # Wait until item 1 is flushed.
    for _ in range(100):
        if job.completed >= 1:
            break
        await asyncio.sleep(0.02)
    assert manager.restart_safe() is False

    # Graceful server shutdown marks running job as interrupted and preserves written JSONL.
    await manager.shutdown()
    gate.set()
    assert job.status == "interrupted"
    status_doc = json.loads(job.status_path.read_text(encoding="utf-8"))
    assert status_doc["status"] == "interrupted"
    lines = job.results_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["id"] == "1"

    # Crash recovery: dead-pid "running" file becomes "interrupted"; live-pid stays "running".
    dead_id, live_id = "score-dead00000000", "score-11fe00000000"
    dead_file = root / "scores" / f"{dead_id}.json"
    live_file = root / "scores" / f"{live_id}.json"
    dead_file.write_text(
        json.dumps({"version": 1, "score_id": dead_id, "pid": 999999, "status": "running"}),
        encoding="utf-8",
    )
    live_file.write_text(
        json.dumps({"version": 1, "score_id": live_id, "pid": os.getpid(), "status": "running"}),
        encoding="utf-8",
    )
    # Check metadata and stray names are never read as status files, even if they look running.
    stray = {"status": "running", "pid": 999999}
    checks_file = root / "scores" / f"{dead_id}.checks.json"
    other_file = root / "scores" / "score-notanid.json"
    for path in (checks_file, other_file):
        path.write_text(json.dumps(stray), encoding="utf-8")
    recovered = mark_orphaned_scores_interrupted(
        root / "scores", pid_alive=lambda pid: pid == os.getpid()
    )
    assert recovered == [dead_id]
    assert json.loads(dead_file.read_text(encoding="utf-8"))["status"] == "interrupted"
    assert json.loads(live_file.read_text(encoding="utf-8"))["status"] == "running"
    for path in (checks_file, other_file):
        assert json.loads(path.read_text(encoding="utf-8")) == stray


@pytest.mark.asyncio
async def test_score_t3_main_allowed_and_child_refused_with_identical_tool_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"ok": YesNoAnswer(0.95, confidence=0.95)}

    def make_client(_cfg: DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)
    monkeypatch.setattr(mcp_runtime, "HOST", Host("claude", "env"))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "t3-code")

    # T3 main thread: `score` is listed and callable.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:main-123")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        main_tools = [
            tool.model_dump() for tool in (await client.list_tools(cache_mode="refresh")).tools
        ]
        assert any(tool["name"] == "score" for tool in main_tools)
        ok_res = await client.call_tool(
            "score",
            {
                "items": [{"kind": "text", "text": "hello"}],
                "title": "T",
                "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
            },
        )
        assert not ok_res.is_error, ok_res.content

    # T3 delegated child thread: identical tool list, but `score` is hard-refused at entry.
    monkeypatch.setenv("T3CODE_THREAD_ID", "thread:delegated-task:abc")
    t3.reset_t3_mode_cache()
    async with Client(mcp) as client:
        child_tools = [
            tool.model_dump() for tool in (await client.list_tools(cache_mode="refresh")).tools
        ]
        assert child_tools == main_tools
        refused = await client.call_tool(
            "score",
            {
                "items": [{"kind": "text", "text": "hello"}],
                "title": "T",
                "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
            },
        )
        assert refused.is_error
        assert "T3 Code delegated child thread" in str(refused.content)
        assert "score" in str(refused.content)
        monkeypatch.setattr(mcp_runtime, "enabled_extensions", frozenset)
        disabled = await client.call_tool("score", {})
        assert disabled.is_error and "T3 Code delegated child thread" in str(disabled.content)


def test_score_retention_cleanup(tmp_path: Path) -> None:
    root = tmp_path / "data"
    scores_dir = root / "scores"
    scores_dir.mkdir(parents=True)

    now = time.time()
    old_ts = now - 40 * 86400
    fresh_ts = now - 5 * 86400
    old, fresh, active = "score-0000000000a1", "score-0000000000b2", "score-0000000000c3"
    exts = (".json", ".jsonl", ".checks.json")

    def write_group(score_id: str, doc: dict[str, Any], ts: float) -> None:
        for ext in exts:
            p = scores_dir / f"{score_id}{ext}"
            p.write_text(json.dumps(doc), encoding="utf-8")
            os.utime(p, (ts, ts))

    # Expired finished job -> status, results and check metadata deleted together.
    write_group(old, {"status": "finished", "pid": 1}, old_ts)
    # Recent finished job whose check metadata is old -> the whole group is preserved.
    write_group(fresh, {"status": "finished", "pid": 1}, fresh_ts)
    os.utime(scores_dir / f"{fresh}.checks.json", (old_ts, old_ts))
    # Active running job with live PID -> never deleted even if mtime is old.
    write_group(active, {"status": "running", "pid": os.getpid()}, old_ts)
    # Names outside the score id pattern are not the service's and are left alone.
    stray = scores_dir / "notes.json"
    stray.write_text("{}", encoding="utf-8")
    os.utime(stray, (old_ts, old_ts))

    # Default retention = forever -> nothing deleted.
    assert retention.cleanup(root, now=now) == 0
    assert (scores_dir / f"{old}.jsonl").exists()

    # Configure 30-day history retention -> expired group deleted, fresh and active preserved.
    (root / "settings.json").write_text(
        json.dumps({"version": 1, "history_retention_days": 30}), encoding="utf-8"
    )
    assert retention.cleanup(root, now=now) == 1
    for ext in exts:
        assert not (scores_dir / f"{old}{ext}").exists()
        assert (scores_dir / f"{fresh}{ext}").exists()
        assert (scores_dir / f"{active}{ext}").exists()
    assert stray.exists()


@pytest.mark.asyncio
async def test_wait_budget_trims_score_top_and_preserves_pending_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pending_gate = threading.Event()

    class _MixedClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            assert isinstance(request.input, str)
            if request.input.startswith("PENDING:"):
                pending_gate.wait(timeout=10)
                return {"quality": ScoreAnswer(1.0)}
            return {"quality": ScoreAnswer(3.0, confidence=0.95)}

    def make_mixed(_cfg: DecisionModelConfig) -> _MixedClient:
        return _MixedClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_mixed)

    long_items = [
        {"id": f"doc-{i:02d}", "kind": "text", "text": f"Long document #{i:02d} " + ("x" * 240)}
        for i in range(60)
    ]
    pending_items = [
        {"id": f"p-{i}", "kind": "text", "text": f"PENDING: slow item {i}"} for i in range(6)
    ]
    checks = {
        "quality": {
            "type": "score",
            "instructions": "Quality?",
            "levels": ["poor", "fair", "good", "great"],
        }
    }

    try:
        async with Client(mcp) as client:
            big_res = await client.call_tool(
                "score",
                {"items": long_items, "title": "T", "checks": checks, "top_n": 60},
            )
            assert not big_res.is_error, big_res.content
            big_id = str(_payload(big_res.structured_content)["score_id"])

            pend_res = await client.call_tool(
                "score",
                {"items": pending_items, "title": "T", "checks": checks},
            )
            assert not pend_res.is_error, pend_res.content
            pend_id = str(_payload(pend_res.structured_content)["score_id"])

            # Wait for the 60-item job while pend_id stays running -> returns big_id with pend_id in pending_ids.
            waited_res = await client.call_tool("wait", {"ids": [big_id, pend_id]})
            assert not waited_res.is_error, waited_res.content
            waited = _payload(waited_res.structured_content)
            encoded = compact_json(without_empty_fields(waited)).encode("utf-8")
            assert len(encoded) <= WAIT_BYTES
            assert waited["pending_ids"] == [pend_id]
            assert waited["reason"] == "ready"
            score_entry = waited["scores"][0]
            assert score_entry["score_id"] == big_id
            assert "results_path" in score_entry
            assert "results_path" in str(score_entry.get("top_note", ""))
            assert len(score_entry.get("top", [])) < 60
    finally:
        pending_gate.set()


@pytest.mark.asyncio
async def test_score_worker_unexpected_exception_marks_error_and_restores_restart_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()
    release_peer = threading.Event()

    class _Client:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            if request.input == "first":
                return {"ok": YesNoAnswer(0.9)}
            started.set()
            release_peer.wait(timeout=5)
            return {"ok": YesNoAnswer(0.9)}

    from agentnave.score_tasks import PreparedScoreItem, ScoreJob

    root = tmp_path / "data"
    manager = ScoreManager(root, progress_interval=0.05)

    def fail_write(
        self: ScoreJob, line_doc: dict[str, Any], verdict: str, *, had_error: bool
    ) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(ScoreJob, "_record_line", fail_write)

    job = manager.start_job(
        config=DecisionModelConfig("gemini", "gemini-decision-1"),
        client=_Client(),
        items=[
            PreparedScoreItem(index=0, id="1", kind="text", text="first"),
            PreparedScoreItem(index=1, id="2", kind="text", text="second"),
        ],
        questions={"ok": YesNo("ok?")},
        rules={},
    )
    finished = await manager.wait(job.score_id, 5.0)
    release_peer.set()
    assert finished is True
    assert manager.restart_safe() is True
    payload = manager.payload(job.score_id)
    assert payload["status"] == "error"
    assert "No space left on device" in str(payload.get("error", ""))
    assert job.items == ()  # released memory on finish


@pytest.mark.asyncio
async def test_score_damaged_status_counts_read_as_fallback(tmp_path: Path) -> None:
    class _Client:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"ok": YesNoAnswer(0.9)}

    from agentnave.score_tasks import PreparedScoreItem

    manager = ScoreManager(tmp_path / "data", progress_interval=0.05)
    job = manager.start_job(
        config=DecisionModelConfig("gemini", "gemini-decision-1"),
        client=_Client(),
        items=[PreparedScoreItem(index=0, id="1", kind="text", text="only")],
        questions={"ok": YesNo("ok?")},
        rules={},
    )
    assert await manager.wait(job.score_id, 5.0) is True
    status_path = Path(manager.payload(job.score_id)["status_path"])
    status_path.write_text(json.dumps({"total": None, "counts": {"keep": "oops"}}), "utf-8")
    payload = manager.payload(job.score_id)
    assert payload["status"] == "finished"
    assert payload["total"] == 1


@pytest.mark.asyncio
async def test_score_progress_write_failure_retries_on_next_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = score_tasks.write_file
    attempts = 0

    def flaky_write(path: Path, data: bytes) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise OSError("transient disk error")
        real_write(path, data)

    monkeypatch.setattr(score_tasks, "write_file", flaky_write)

    gate = threading.Event()

    class _Client:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            if request.input == "second":
                gate.wait(timeout=5)
            return {"ok": YesNoAnswer(0.9)}

    from agentnave.score_tasks import PreparedScoreItem

    manager = ScoreManager(tmp_path / "data", progress_interval=0.05)
    job = manager.start_job(
        config=DecisionModelConfig("gemini", "gemini-decision-1"),
        client=_Client(),
        items=[
            PreparedScoreItem(index=0, id="1", kind="text", text="first"),
            PreparedScoreItem(index=1, id="2", kind="text", text="second"),
        ],
        questions={"ok": YesNo("ok?")},
        rules={},
    )
    # Wait until first item finishes and progress loop hits the transient error and retries.
    for _ in range(60):
        doc = json.loads(job.status_path.read_text(encoding="utf-8"))
        if doc["completed"] >= 1:
            break
        await asyncio.sleep(0.03)
    assert attempts >= 3
    assert json.loads(job.status_path.read_text(encoding="utf-8"))["completed"] == 1
    gate.set()
    await manager.wait(job.score_id, 5.0)


@pytest.mark.asyncio
async def test_wait_reads_finished_score_from_disk_after_hot_swap_and_blocks_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            assert isinstance(request.input, str)
            return {"quality": ScoreAnswer(2.8 if "best" in request.input else 1.5, confidence=0.9)}

    def make_client(_cfg: DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)

    # Session 1 runs an async batch (>5 items) and finishes; we close the server without calling wait.
    items = [
        {"id": f"i{i}", "kind": "text", "text": "best text" if i == 3 else f"plain {i}"}
        for i in range(6)
    ]
    async with Client(mcp) as client1:
        started = _payload(
            (
                await client1.call_tool(
                    "score",
                    {
                        "items": items,
                        "title": "T",
                        "checks": {
                            "quality": {
                                "type": "score",
                                "instructions": "Quality?",
                                "levels": ["poor", "fair", "good", "great"],
                            }
                        },
                        "top_n": 1,
                    },
                )
            ).structured_content
        )
        score_id = str(started["score_id"])
        inv: dict[str, Any] = {}
        for _ in range(100):
            inv = _payload((await client1.call_tool("list_invocations", {})).structured_content)
            if inv["restart_safe"] is True:
                break
            await asyncio.sleep(0.02)
        assert inv["restart_safe"] is True

    # Session 2 simulates a fresh server after relay hot-swap (empty in-memory ScoreManager).
    async with Client(mcp) as client2:
        waited_res = await client2.call_tool("wait", {"ids": [score_id]})
        assert not waited_res.is_error, waited_res.content
        waited = _payload(waited_res.structured_content)
        assert waited["reason"] == "ready"
        assert waited["all_finished"] is True
        assert waited["pending_ids"] == []
        entry = waited["scores"][0]
        assert entry["score_id"] == score_id
        assert entry["status"] == "finished"
        assert entry["counts"] == {"keep": 6, "drop": 0, "review": 0}
        assert entry["top"][0]["id"] == "i3"

        # Unknown id and path-injection attempts are rejected.
        for bad_id in ("score-000000000000", "../decision-keys", "score-../etc/passwd"):
            rejected = await client2.call_tool("wait", {"ids": [bad_id]})
            assert rejected.is_error
            assert "Unknown or expired id" in str(rejected.content)


# --- 5. Audio, video and PDF through the Gemini Files API (loopback fake) ---


@pytest.fixture
def gemini_files(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGeminiFiles]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    api = FakeGeminiFiles()

    def make_client(_cfg: DecisionModelConfig) -> GeminiDecisionClient:
        return GeminiDecisionClient(FILES_KEY, f"{api.base}/v1beta/decisions", 5)

    def make_files(_cfg: DecisionModelConfig) -> GeminiFiles:
        return GeminiFiles(FILES_KEY, api.base, timeout=5, poll_interval=0.01)

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)
    monkeypatch.setattr(decision_engine, "files_for_config", make_files)
    yield api
    api.close()


async def _score_files(
    client: Client, workspace: Path, items: list[dict[str, str]]
) -> dict[str, Any]:
    res = await client.call_tool(
        "score",
        {
            "items": items,
            "title": "T",
            "checks": {"ok": {"type": "yes_no", "instructions": "Is it ok?"}},
            "rules": {"ok": {"min_probability": 0.5}},
            "cwd": str(workspace),
        },
    )
    assert not res.is_error, res.content
    return _payload(res.structured_content)


async def _wait_rows(client: Client, score_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    waited = _payload((await client.call_tool("wait", {"ids": [score_id]})).structured_content)
    finished = waited["scores"][0]
    rows = [
        json.loads(line)
        for line in Path(finished["results_path"]).read_text(encoding="utf-8").splitlines()
    ]
    return finished, {row["id"]: row for row in rows}


@pytest.mark.asyncio
async def test_media_items_upload_poll_score_by_uri_and_always_delete(
    tmp_path: Path, gemini_files: FakeGeminiFiles
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "clip.mp4").write_bytes(MP4_BYTES)
    (workspace / "talk.wav").write_bytes(WAV_BYTES)
    async with Client(mcp) as client:
        # Success: a media batch never waits inline, even when small.
        started = await _score_files(
            client,
            workspace,
            [
                {"id": "v", "kind": "video", "path": "clip.mp4"},
                {"id": "a", "kind": "audio", "path": "talk.wav"},
            ],
        )
        assert started["status"] == "running"
        finished, rows = await _wait_rows(client, started["score_id"])
        assert finished["counts"] == {"keep": 2, "drop": 0, "review": 0}
        assert {k: v for k, v in rows["v"]["object"].items() if k != "file"} == {
            "kind": "video",
            "path": "clip.mp4",
        }
        assert rows["a"]["object"] == {"kind": "audio", "path": "talk.wav"}
        parts = sorted(
            (body["input"][0] for body in gemini_files.decision_bodies()),
            key=lambda part: part["type"],
        )
        assert [(part["type"], part["mime_type"]) for part in parts] == [
            ("audio", "audio/wav"),
            ("video", "video/mp4"),
        ]
        assert all(part["uri"].startswith(f"{gemini_files.base}/v1beta/files/") for part in parts)
        assert "data" not in parts[0] and "data" not in parts[1]
        assert sorted(gemini_files.deleted()) == ["files/f1", "files/f2"]

        # Failure: processing FAILED, and a refused decision request; both files still deleted.
        gemini_files.states = ["PROCESSING", "FAILED"]
        gemini_files.error_message = "cannot decode"
        started = await _score_files(
            client, workspace, [{"id": "bad", "kind": "video", "path": "clip.mp4"}]
        )
        finished, rows = await _wait_rows(client, started["score_id"])
        assert rows["bad"]["status"] == "error" and rows["bad"]["verdict"] == "review"
        assert "cannot decode" in rows["bad"]["reasons"][0]
        code = rows["bad"]["reasons"][0].split(":", 1)[0]
        assert rows["bad"]["why"] == [{"check": None, "code": code}]
        assert "files/f3" in gemini_files.deleted()

        gemini_files.states = ["ACTIVE"]
        gemini_files.decision = lambda _doc: (400, {"error": {"message": "safety"}})
        started = await _score_files(
            client, workspace, [{"id": "refused", "kind": "audio", "path": "talk.wav"}]
        )
        finished, rows = await _wait_rows(client, started["score_id"])
        assert rows["refused"]["status"] == "error"
        assert "files/f4" in gemini_files.deleted()

        # Cancel while Gemini is still processing: the worker stops polling and deletes the file.
        gemini_files.states = ["PROCESSING"]
        started = await _score_files(
            client, workspace, [{"id": "slow", "kind": "video", "path": "clip.mp4"}]
        )
        for _ in range(200):
            if gemini_files.calls("GET", "/v1beta/files/f5"):
                break
            await asyncio.sleep(0.01)
        cancelled = await client.call_tool("cancel", {"id": started["score_id"]})
        assert _payload(cancelled.structured_content)["score"]["status"] == "cancelled"
        for _ in range(200):
            if "files/f5" in gemini_files.deleted():
                break
            await asyncio.sleep(0.01)
        assert "files/f5" in gemini_files.deleted()
        polls = len(gemini_files.calls("GET", "/v1beta/files/f5"))
        await asyncio.sleep(0.1)
        assert len(gemini_files.calls("GET", "/v1beta/files/f5")) == polls
        # No request ever carried the key in a URL, and the key went only in its header.
        assert all(FILES_KEY not in path for _m, path, _h, _b in gemini_files.requests)


@pytest.mark.asyncio
async def test_only_video_rows_record_the_uploaded_file_and_replies_never_echo_it(
    tmp_path: Path, gemini_files: FakeGeminiFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    for name, data in [
        ("clip.mp4", MP4_BYTES),
        ("talk.wav", WAV_BYTES),
        ("doc.pdf", PDF_BYTES),
        ("pic.png", PNG_BYTES),
    ]:
        (workspace / name).write_bytes(data)

    class _ScoreEverything:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"quality": ScoreAnswer(3.0, confidence=0.9)}

    def make_client(_cfg: DecisionModelConfig) -> _ScoreEverything:
        return _ScoreEverything()

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)
    async with Client(mcp) as client:
        res = await client.call_tool(
            "score",
            {
                "items": [
                    {"id": "v", "kind": "video", "path": "clip.mp4"},
                    {"id": "a", "kind": "audio", "path": "talk.wav"},
                    {"id": "p", "kind": "pdf", "path": "doc.pdf"},
                    {"id": "i", "kind": "image", "path": "pic.png"},
                ],
                "title": "T",
                "checks": {
                    "quality": {"type": "score", "instructions": "Q?", "levels": ["poor", "great"]}
                },
                "top_n": 4,
                "cwd": str(workspace),
            },
        )
        assert not res.is_error, res.content
        started = _payload(res.structured_content)
        waited = _payload(
            (await client.call_tool("wait", {"ids": [started["score_id"]]})).structured_content
        )
    finished = waited["scores"][0]
    assert len(finished["top"]) == 4
    # Neither the wait reply nor its top preview carries the recorded file identity.
    assert '"file"' not in json.dumps(waited) and "mtime_ns" not in json.dumps(waited)
    assert {item["object"]["kind"] for item in finished["top"]} == {
        "video",
        "audio",
        "pdf",
        "image",
    }
    rows = {
        row["id"]: row
        for row in map(json.loads, Path(finished["results_path"]).read_text("utf-8").splitlines())
    }
    for key in ("a", "p", "i"):
        assert set(rows[key]["object"]) == {"kind", "path"}, key
    video = rows["v"]["object"]
    assert video["path"] == "clip.mp4"
    st = os.stat(workspace / "clip.mp4")
    assert video["file"] == {
        "path": os.path.realpath(workspace / "clip.mp4"),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "dev": st.st_dev,
        "ino": st.st_ino,
        "mime": "video/mp4",
    }
    assert os.path.isabs(video["file"]["path"])


@pytest.mark.asyncio
async def test_restart_safe_waits_for_a_cancelled_upload_to_be_deleted(
    tmp_path: Path, gemini_files: FakeGeminiFiles
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "clip.mp4").write_bytes(MP4_BYTES)
    gemini_files.states = ["PROCESSING"]
    gemini_files.delete_gate = threading.Event()
    async with Client(mcp) as client:

        async def restart_safe() -> bool:
            listed = await client.call_tool("list_invocations", {})
            return bool(_payload(listed.structured_content)["restart_safe"])

        started = await _score_files(
            client, workspace, [{"id": "slow", "kind": "video", "path": "clip.mp4"}]
        )
        for _ in range(200):
            if gemini_files.calls("GET", "/v1beta/files/f1"):
                break
            await asyncio.sleep(0.01)
        (tmp_path / "data/settings.json").write_text(
            '{"version":1,"extensions":{}}', encoding="utf-8"
        )
        await client.call_tool("cancel", {"id": started["score_id"]})
        for _ in range(200):
            if gemini_files.calls("DELETE"):
                break
            await asyncio.sleep(0.01)
        # The job has ended, but the remote file's delete is still in flight.
        assert gemini_files.calls("DELETE")
        assert await restart_safe() is False
        gemini_files.delete_gate.set()
        safe = False
        for _ in range(200):
            safe = await restart_safe()
            if safe:
                break
            await asyncio.sleep(0.01)
        assert safe is True


@pytest.mark.asyncio
async def test_media_items_do_not_hold_the_default_executor(
    tmp_path: Path, gemini_files: FakeGeminiFiles
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "clip.mp4").write_bytes(MP4_BYTES)
    gemini_files.states = ["PROCESSING"]
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
    async with Client(mcp) as client:
        started = await _score_files(
            client, workspace, [{"id": "slow", "kind": "video", "path": "clip.mp4"}]
        )
        for _ in range(200):
            if gemini_files.calls("GET", "/v1beta/files/f1"):
                break
            await asyncio.sleep(0.01)
        assert gemini_files.calls("GET", "/v1beta/files/f1")
        # The one default worker is free while the media item waits for processing.
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 1)
        await client.call_tool("cancel", {"id": started["score_id"]})


# --- 6. Source precedence and the optional cwd ---


@pytest.mark.asyncio
async def test_score_source_precedence_ignores_legacy_scorer_and_never_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = Path(os.environ["AGENTNAVE_DATA_DIR"])
    data_dir.mkdir(parents=True, exist_ok=True)
    # Decision model in decision-model.json is typesafe; keys exist only for gemini and typesafe.
    (data_dir / "decision-model.json").write_text(
        json.dumps({"version": 1, "decision_provider": "typesafe", "decision_model": "jev-latest"}),
        encoding="utf-8",
    )
    (data_dir / "decision-keys.json").write_text(
        json.dumps({"version": 1, "keys": {"gemini": "g-key", "typesafe": "ts-key"}}),
        encoding="utf-8",
    )
    # An older App's scorer section (even an invalid one) no longer steers or breaks scoring.
    (data_dir / "settings.json").write_text(
        json.dumps(
            {
                "version": 1,
                "extensions": {"score": True},
                "scorer": {"default_source": "gemini", "allowed_dirs": ["rel", 3]},
            }
        ),
        encoding="utf-8",
    )
    seen: list[DecisionModelConfig] = []

    class _RecordingClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"ok": YesNoAnswer(0.95, confidence=0.95)}

    def fake_client_for_config(cfg: DecisionModelConfig) -> _RecordingClient:
        seen.append(cfg)
        return _RecordingClient()

    def call(item_id: str, **extra: Any) -> dict[str, Any]:
        return {
            "items": [{"id": item_id, "kind": "text", "text": "hello"}],
            "title": "T",
            "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
            **extra,
        }

    with monkeypatch.context() as mp:
        mp.setattr(decision_engine, "client_for_config", fake_client_for_config)
        async with Client(mcp) as client:
            # 1. No source arg -> the configured decision model (typesafe).
            res = await client.call_tool("score", call("t1"))
            assert not res.is_error, res.content
            assert seen[-1].provider == "typesafe"
            # 2. Explicit source arg wins.
            res = await client.call_tool("score", call("t2", source="gemini"))
            assert not res.is_error, res.content
            assert seen[-1].provider == "gemini"

    # 3. An explicit source without a key fails with no_key, never switching sources.
    async with Client(mcp) as client:
        err = await client.call_tool("score", call("t3", source="openai"))
        assert err.is_error is True
        text = str(err.content)
        assert "no_key" in text and "openai" in text


@pytest.mark.asyncio
async def test_score_cwd_is_only_needed_for_relative_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = Path(os.environ["AGENTNAVE_DATA_DIR"])
    data_dir.mkdir(parents=True, exist_ok=True)
    home_dir = tmp_path / "Users" / "alice"
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    downloads = home_dir / "Downloads"
    ssh_dir = home_dir / ".ssh"
    for d in (downloads, ssh_dir):
        d.mkdir(parents=True)
    shot = downloads / "shot.png"
    shot.write_bytes(PNG_BYTES)
    (ssh_dir / "pic.png").write_bytes(PNG_BYTES)

    class _OkClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"ok": YesNoAnswer(0.95, confidence=0.95)}

    def ok_client(_cfg: DecisionModelConfig) -> _OkClient:
        return _OkClient()

    monkeypatch.setattr(decision_engine, "client_for_config", ok_client)

    def call(path: str, **extra: Any) -> dict[str, Any]:
        return {
            "items": [{"id": "x", "kind": "image", "path": path}],
            "title": "T",
            "checks": {"ok": {"type": "yes_no", "instructions": "ok?"}},
            **extra,
        }

    async with Client(mcp) as client:
        # An absolute path outside any workspace needs no cwd.
        res = await client.call_tool("score", call(str(shot)))
        assert not res.is_error, res.content
        score_id = _payload(res.structured_content)["score_id"]
        waited = _payload((await client.call_tool("wait", {"ids": [score_id]})).structured_content)
        assert waited["scores"][0]["counts"]["keep"] == 1

        # A relative path needs cwd, and resolves against it when given.
        missing = await client.call_tool("score", call("shot.png"))
        assert missing.is_error is True
        assert "is relative; pass cwd" in str(missing.content)
        res = await client.call_tool("score", call("shot.png", cwd=str(downloads)))
        assert not res.is_error, res.content
        score_id = _payload(res.structured_content)["score_id"]
        await client.call_tool("wait", {"ids": [score_id]})

        # System credential dirs stay refused.
        denied = await client.call_tool("score", call(str(ssh_dir / "pic.png")))
        assert denied.is_error is True
        assert "Access denied" in str(denied.content)

    # The cwd itself is a directory, not a file.
    with pytest.raises(ScorePathError, match="not a regular file"):
        _png_check(".", str(downloads), data_dir=data_dir, home_dir=home_dir)


@pytest.mark.asyncio
async def test_score_rejects_bad_title_label_and_bare_number_levels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"ok": YesNoAnswer(0.9)}

    def make_client(_cfg: DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)
    items = [{"kind": "text", "text": "x"}]
    ok_check = {"type": "yes_no", "instructions": "ok?"}

    def levels(*values: str) -> dict[str, Any]:
        return {"q": {"type": "score", "instructions": "q?", "levels": list(values)}}

    async with Client(mcp) as client:

        async def error_text(args: dict[str, Any]) -> str:
            res = await client.call_tool("score", {"items": items, **args})
            assert res.is_error, args
            return "".join(getattr(part, "text", "") for part in res.content)

        assert "title" in await error_text({"checks": {"ok": ok_check}})
        assert "48" in await error_text({"title": "长" * 25, "checks": {"ok": ok_check}})
        for blank in ("", "   ", "\t\n"):
            assert "title" in await error_text({"title": blank, "checks": {"ok": ok_check}})
        for label in ("", "   ", "x" * 49):
            text = await error_text({"title": "T", "checks": {"ok": {**ok_check, "label": label}}})
            assert "label" in text
        for bare in (("0", "1", "2"), (" 1 ", "2.5", "-3")):
            text = await error_text({"title": "T", "checks": levels(*bare)})
            assert "bare numbers" in text
        # 24 CJK characters, a 48-column label, explicit null label and levels with words all pass.
        res = await client.call_tool(
            "score",
            {
                "items": items,
                "title": "长" * 24,
                "checks": {
                    "ok": {**ok_check, "label": "x" * 48},
                    "null_lbl": {**ok_check, "label": None},
                    **levels("0 - off topic", "1"),
                },
            },
        )
        assert not res.is_error, res.content


@pytest.mark.asyncio
async def test_oversized_check_metadata_is_skipped_and_job_still_runs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            return {"ok": YesNoAnswer(0.9)}

    from agentnave.score_tasks import MAX_CHECKS_FILE_BYTES, PreparedScoreItem

    manager = ScoreManager(tmp_path / "data", progress_interval=0.05)
    item = PreparedScoreItem(index=0, id="1", kind="text", text="hello")
    big = {"version": 1, "checks": {"ok": {"instructions": "x" * MAX_CHECKS_FILE_BYTES}}}
    with caplog.at_level("WARNING", logger="agentnave.score_tasks"):
        job = manager.start_job(
            config=DecisionModelConfig("gemini", "gemini-decision-1"),
            client=_FakeClient(),
            items=[item],
            questions={"ok": YesNo("ok?")},
            rules={},
            title="T",
            checks_doc=big,
        )
        assert await manager.wait(job.score_id, 5.0)
    assert not job.checks_path.exists()
    assert "Skipped check metadata" in caplog.text
    assert json.loads(job.status_path.read_text(encoding="utf-8"))["status"] == "finished"


@pytest.mark.asyncio
async def test_file_read_failure_row_has_object_level_why(tmp_path: Path) -> None:
    workspace, home = tmp_path / "ws", tmp_path / "home"
    workspace.mkdir()
    home.mkdir()
    (workspace / "a.png").write_bytes(PNG_BYTES)
    checked = _gemini_check("a.png", workspace, home, "image")
    (workspace / "a.png").unlink()

    class _NeverCalled:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            raise AssertionError("no request for an unreadable file")

    from agentnave.score_tasks import PreparedScoreItem

    manager = ScoreManager(tmp_path / "data", progress_interval=0.05)
    job = manager.start_job(
        config=DecisionModelConfig("gemini", "gemini-decision-1"),
        client=_NeverCalled(),
        items=[PreparedScoreItem(index=0, id="1", kind="image", file=checked)],
        questions={"ok": YesNo("ok?")},
        rules={},
    )
    assert await manager.wait(job.score_id, 5.0)
    (row,) = [json.loads(line) for line in job.results_path.read_text().splitlines()]
    assert row["status"] == "error" and row["verdict"] == "review"
    assert row["why"] == [{"check": None, "code": "file_error"}]
    # Started without a title (an older status file shape) the task still reads back from disk.
    status_doc = json.loads(job.status_path.read_text(encoding="utf-8"))
    assert "title" not in status_doc
    restarted = ScoreManager(tmp_path / "data")
    assert restarted.payload(job.score_id)["status"] == "finished"


def test_directory_rejected_before_open_even_when_os_open_raises_eacces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows CRT `_wopen` raises EACCES on directories; lstat must reject them before os.open."""
    data_dir = tmp_path / "data"
    home_dir = tmp_path / "home"
    target_dir = home_dir / "downloads"
    target_dir.mkdir(parents=True)

    real_open = os.open

    def win_like_open(path: str | bytes | os.PathLike[str], flags: int, *args: Any) -> int:
        if os.path.isdir(path):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_open(path, flags, *args)

    monkeypatch.setattr(score_paths.os, "open", win_like_open)
    for caller_path in (".", str(target_dir)):
        with pytest.raises(ScorePathError, match="not a regular file"):
            _png_check(caller_path, str(target_dir), data_dir=data_dir, home_dir=home_dir)


def test_symlinked_cwd_parent_relative_path_matches_os_resolution(tmp_path: Path) -> None:
    real_parent = tmp_path / "real"
    real_sub = real_parent / "sub"
    real_sub.mkdir(parents=True)
    decoy_parent = tmp_path / "decoy"
    decoy_parent.mkdir()
    real_pdf = real_parent / "a.pdf"
    decoy_pdf = decoy_parent / "a.pdf"
    real_pdf.write_bytes(b"%PDF-1.7\nreal\n")
    decoy_pdf.write_bytes(b"%PDF-1.7\ndecoy\n")
    link = decoy_parent / "link"
    try:
        link.symlink_to(real_sub, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require privileges on this platform")

    home = tmp_path / "home"
    home.mkdir()
    checked = _gemini_check("../a.pdf", link, home, "pdf")
    # POSIX follows the symlink before `..` (real/a.pdf); Win32 collapses `..` lexically first
    # (decoy/a.pdf). Both must match what the OS opens for `link/../a.pdf` and what we actually read.
    expected = decoy_pdf.resolve() if sys.platform == "win32" else real_pdf.resolve()
    assert Path(checked.checked_path) == expected
    os_bytes = (link / "../a.pdf").read_bytes()
    assert os_bytes == expected.read_bytes()
    with open_checked_file(
        checked,
        max_bytes=1024,
        allowed_mimes=frozenset({"application/pdf"}),
        source_name="gemini",
    ) as opened:
        assert Path(opened.path) == expected
        assert os.read(opened.fd, 1024) == os_bytes


def test_parse_items_jsonl_strict_validation_and_no_content_leak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bom_crlf = (
        b"\xef\xbb\xbf"
        + json.dumps({"id": "a", "kind": "text", "text": "line\u2028kept"}).encode("utf-8")
        + b"\r\n\r\n"
        + json.dumps({"kind": "image", "path": "shot.png"}).encode("utf-8")
        + b"\r\n"
    )
    items = parse_items_jsonl(bom_crlf, caller_path="cands.jsonl")
    assert len(items) == 2
    assert items[0].id == "a" and items[0].text == "line\u2028kept"
    assert items[1].kind == "image" and items[1].path == "shot.png"

    secret = "SUPER_SECRET_VALUE_999"
    bad_payloads = [
        (f"API_KEY={secret}\n".encode(), "line 1 is not valid JSON"),
        (f'["{secret}"]\n'.encode(), "line 1 must be a JSON object"),
        (
            json.dumps({"kind": "text", "text": "ok", "LEAK_KEY": secret}).encode(),
            "extra fields are not permitted",
        ),
        (
            json.dumps({"kind": "url", "url": f"https://example.com/{secret}"}).encode(),
            "URL items are not supported",
        ),
        (b"\xff\xfeinvalid", "valid UTF-8 JSONL"),
        (b"\xef\xbb\xbf\r\n   \n", "at least one object"),
    ]
    for raw, expected in bad_payloads:
        with pytest.raises(ValueError, match=expected) as exc_info:
            parse_items_jsonl(raw, caller_path="bad.jsonl")
        msg = str(exc_info.value)
        assert secret not in msg
        assert "LEAK_KEY" not in msg

    too_many = (
        "\n".join(json.dumps({"kind": "text", "text": "x"}) for _ in range(MAX_SCORE_ITEMS + 1))
    ).encode()
    with pytest.raises(ValueError, match=f"at most {MAX_SCORE_ITEMS}"):
        parse_items_jsonl(too_many, caller_path="many.jsonl")

    # Oversized integer literals (bare ValueError) and RecursionError from deeply nested JSON
    # must normalize to line-level JSON errors without leaking payload details.
    huge_int = b'{"kind":"text","text":"ok","n":' + (b"9" * 5000) + b"}\n"
    with pytest.raises(ValueError, match="line 1 is not valid JSON") as huge_exc:
        parse_items_jsonl(huge_int, caller_path="int.jsonl")
    assert "5000" not in str(huge_exc.value)

    from agentnave import score_rules

    def raise_recursion(_raw: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    with monkeypatch.context() as ctx:
        ctx.setattr(score_rules.json, "loads", raise_recursion)
        with pytest.raises(ValueError, match="line 1 is not valid JSON"):
            parse_items_jsonl(b'{"kind":"text","text":"ok"}\n', caller_path="deep.jsonl")

    # Massive unknown keys must deduplicate validation errors so error size stays bounded.
    many_keys: dict[str, str] = {f"secret_key_{i}": "v" for i in range(500)}
    many_keys["kind"] = "text"
    many_keys["text"] = "ok"
    with pytest.raises(ValueError, match="extra fields are not permitted") as keys_exc:
        parse_items_jsonl((json.dumps(many_keys) + "\n").encode(), caller_path="keys.jsonl")
    keys_msg = str(keys_exc.value)
    assert keys_msg.count("extra fields are not permitted") == 1
    assert "secret_key_" not in keys_msg

    # Duplicate ids fail with line number and without echoing the duplicate id value.
    dup_jsonl = (
        json.dumps({"id": secret, "kind": "text", "text": "a"})
        + "\n"
        + json.dumps({"id": secret, "kind": "text", "text": "b"})
        + "\n"
    ).encode()
    with pytest.raises(ValueError, match="line 2 duplicates an earlier item id") as dup_exc:
        parse_items_jsonl(dup_jsonl, caller_path="dup.jsonl")
    assert secret not in str(dup_exc.value)


def test_read_items_file_enforces_path_boundaries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    home_dir = tmp_path / "home"
    work_dir = tmp_path / "work"
    ssh_dir = home_dir / ".ssh"
    for d in (ssh_dir, work_dir):
        d.mkdir(parents=True)

    valid = work_dir / "items.jsonl"
    valid.write_bytes(b'{"kind":"text","text":"hi"}\n')
    assert (
        read_items_file(str(valid), None, data_dir=data_dir, home_dir=home_dir)
        == valid.read_bytes()
    )
    assert (
        read_items_file("items.jsonl", str(work_dir), data_dir=data_dir, home_dir=home_dir)
        == valid.read_bytes()
    )

    with pytest.raises(ScorePathError, match="is relative; pass cwd"):
        read_items_file("items.jsonl", None, data_dir=data_dir, home_dir=home_dir)
    with pytest.raises(ScorePathError, match="not a regular file"):
        read_items_file(str(work_dir), None, data_dir=data_dir, home_dir=home_dir)

    empty = work_dir / "empty.jsonl"
    empty.write_bytes(b"")
    with pytest.raises(ScorePathError, match="is empty"):
        read_items_file(str(empty), None, data_dir=data_dir, home_dir=home_dir)

    with pytest.raises(ScorePathError, match="exceeds the"):
        read_items_file(str(valid), None, data_dir=data_dir, max_bytes=4, home_dir=home_dir)

    for forbidden in (data_dir / "secret.jsonl", ssh_dir / "keys.jsonl"):
        forbidden.write_bytes(b'{"kind":"text","text":"no"}\n')
        with pytest.raises(ScorePathError, match="Access denied"):
            read_items_file(str(forbidden), None, data_dir=data_dir, home_dir=home_dir)

    with pytest.raises(ScorePathError, match="UNC and device"):
        read_items_file(
            r"\\srv\share\a.jsonl", None, data_dir=data_dir, home_dir=home_dir, is_windows=True
        )
    with pytest.raises(ScorePathError, match="reserved device"):
        read_items_file(
            "CON.jsonl", r"C:\work", data_dir=data_dir, home_dir=home_dir, is_windows=True
        )

    link = work_dir / "link.jsonl"
    try:
        link.symlink_to(valid)
    except OSError:
        return
    # Symlink whose target is allowed resolves to target; verify symlink into denied dir is refused.
    assert (
        read_items_file(str(link), None, data_dir=data_dir, home_dir=home_dir) == valid.read_bytes()
    )
    bad_link = work_dir / "bad_link.jsonl"
    bad_link.symlink_to(ssh_dir / "keys.jsonl")
    with pytest.raises(ScorePathError, match="Access denied"):
        read_items_file(str(bad_link), None, data_dir=data_dir, home_dir=home_dir)


@pytest.mark.asyncio
async def test_score_mcp_items_path_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_texts: list[str] = []

    class _FakeClient:
        def evaluate(self, request: DecisionRequest, *, timeout: float | None = None) -> Answers:
            if isinstance(request.input, str):
                seen_texts.append(request.input)
                val = 2.0 if "high" in request.input else 0.5
            else:
                val = 2.5
            return {"imp": ScoreAnswer(val, confidence=0.8)}

    def make_client(_cfg: DecisionModelConfig) -> _FakeClient:
        return _FakeClient()

    monkeypatch.setattr(decision_engine, "client_for_config", make_client)

    work_dir = tmp_path / "batch"
    work_dir.mkdir()
    small = work_dir / "small.jsonl"
    small.write_bytes(
        b'{"id":"hi","kind":"text","text":"high value"}\r\n'
        b'{"id":"lo","kind":"text","text":"low noise"}\r\n'
    )
    large = work_dir / "large.jsonl"
    large.write_bytes(
        "\n".join(
            json.dumps({"id": f"n{i}", "kind": "text", "text": f"high item {i}"}) for i in range(6)
        ).encode()
    )
    shot = work_dir / "shot.png"
    shot.write_bytes(PNG_BYTES)
    mixed = work_dir / "mixed.jsonl"
    mixed.write_bytes(
        b'{"id":"t1","kind":"text","text":"high text"}\n'
        b'{"id":"img1","kind":"image","path":"shot.png"}\n'
    )
    dotenv = work_dir / ".env"
    dotenv.write_bytes(b"SECRET_TOKEN=do-not-leak-me\n")

    checks = {
        "imp": {
            "type": "score",
            "instructions": "rate importance",
            "levels": ["low", "mid", "high"],
        }
    }
    rules = {"imp": {"min_score": 1.0}}

    async with Client(mcp) as client:
        # Mutual exclusivity checks.
        both = await client.call_tool(
            "score",
            {
                "title": "T",
                "checks": checks,
                "items": [{"kind": "text", "text": "a"}],
                "items_path": str(small),
            },
        )
        assert both.is_error and "not both" in str(both.content)
        neither = await client.call_tool("score", {"title": "T", "checks": checks})
        assert neither.is_error and "items or items_path" in str(neither.content)

        # Small text-only JSONL finishes inline and ranks kept items.
        res = await client.call_tool(
            "score",
            {
                "title": "Small JSONL",
                "checks": checks,
                "items_path": str(small),
                "rules": rules,
                "top_n": 2,
            },
        )
        assert not res.is_error, res.content
        payload = _payload(res.structured_content)
        assert payload["status"] == "finished"
        assert payload["counts"] == {"keep": 1, "drop": 1, "review": 0}
        assert [row["id"] for row in payload["top"]] == ["hi"]
        assert set(seen_texts) == {"high value", "low noise"}

        # Larger batch (>5 items) runs in background and completes via wait.
        bg = await client.call_tool(
            "score",
            {"title": "Large JSONL", "checks": checks, "items_path": str(large), "rules": rules},
        )
        assert not bg.is_error, bg.content
        bg_payload = _payload(bg.structured_content)
        assert bg_payload["status"] == "running"
        waited = _payload(
            (await client.call_tool("wait", {"ids": [bg_payload["score_id"]]})).structured_content
        )
        assert waited["scores"][0]["counts"]["keep"] == 6

        # Relative items_path + relative image path both resolve against cwd.
        mix_res = await client.call_tool(
            "score",
            {"title": "Mixed", "checks": checks, "items_path": "mixed.jsonl", "cwd": str(work_dir)},
        )
        assert not mix_res.is_error, mix_res.content
        mix_id = _payload(mix_res.structured_content)["score_id"]
        mix_waited = _payload(
            (await client.call_tool("wait", {"ids": [mix_id]})).structured_content
        )
        assert mix_waited["scores"][0]["counts"]["keep"] == 2

        # Non-JSONL file (such as .env) is rejected without leaking content.
        bad = await client.call_tool(
            "score", {"title": "Bad", "checks": checks, "items_path": str(dotenv)}
        )
        assert bad.is_error
        err_text = str(bad.content)
        assert "not valid JSON" in err_text
        assert "do-not-leak-me" not in err_text
        assert "SECRET_TOKEN" not in err_text
