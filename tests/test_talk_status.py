"""Comprehensive chaos and hardening test suite for jatin-talk and jatin-status.

100% isolated: never touches /home/ubuntu/jatin-runs/walkie-talkie.jsonl,
/home/ubuntu/jatin_daily_status.md, or the real Teammate bridge (127.0.0.1:8787).
"""
from __future__ import annotations

import concurrent.futures
import fcntl
import http.server
import importlib.machinery
import importlib.util
import json
import os
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

TALK_BIN = Path(str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-talk")
STATUS_BIN = Path(str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-status")
TEST_FILE = Path(__file__).resolve()
CRON_MINIMAL_PATH = "/home/ubuntu/.sg-toolchain-venv/bin:/usr/local/bin:/usr/bin:/bin"


def _load_script_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _isolated_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    # Scrub any inherited real bus overrides so tests are strictly deterministic.
    for key in list(env):
        if key.startswith(("JATIN_", "FLEET_AGENT_BUS_")):
            env.pop(key, None)
    env["JATIN_TALK_BOARD"] = str(tmp_path / "walkie-talkie.jsonl")
    env["JATIN_BUS_ENV"] = str(tmp_path / "agent-bus.env")
    env["JATIN_BUS_LOG"] = str(tmp_path / "bus-events.jsonl")
    env["JATIN_BUS_LISTENER"] = "none"
    env["JATIN_STATUS_OUT"] = str(tmp_path / "jatin_daily_status.md")
    env["JATIN_STATUS_RUNS_DIR"] = str(tmp_path / "runs")
    env["JATIN_STATUS_REPO"] = str(tmp_path / "no-repo")
    env["JATIN_STATUS_SKIP_FETCH"] = "1"
    env.update(extra)
    return env


def _run_talk(args: list[str], env: dict[str, str], timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(TALK_BIN), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _run_status(args: list[str], env: dict[str, str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(STATUS_BIN), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class _MockBridgeServer:
    """Thread-safe local mock HTTP server for testing bridge send and health checks."""

    def __init__(self, handler_fn):
        self.received: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        server_ref = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _handle(self, method: str) -> None:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b""
                rec = {
                    "method": method,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "raw_body": raw_body,
                }
                try:
                    rec["json"] = json.loads(raw_body.decode("utf-8")) if raw_body else None
                except Exception:
                    rec["json"] = None
                with server_ref._lock:
                    server_ref.received.append(rec)

                status, resp_headers, resp_bytes = handler_fn(rec)
                self.send_response(status)
                for hk, hv in resp_headers.items():
                    self.send_header(hk, hv)
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                if resp_bytes:
                    try:
                        self.wfile.write(resp_bytes)
                    except BrokenPipeError:
                        pass

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> _MockBridgeServer:
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=3.0)


def _write_executable(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def _unused_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ============================================================================
# Static Hygiene & Zero-Shell-Injection Structural Guarantees
# ============================================================================


def test_zero_em_dashes_and_executable_permissions() -> None:
    for path in (TALK_BIN, STATUS_BIN, TEST_FILE):
        text = path.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Forbidden em dash found in {path}"
    for script in (TALK_BIN, STATUS_BIN):
        mode = script.stat().st_mode
        assert bool(mode & stat.S_IXUSR), f"{script} must be executable"


def test_no_bash_or_curl_shell_interpolation_in_scripts() -> None:
    talk_src = TALK_BIN.read_text(encoding="utf-8")
    status_src = STATUS_BIN.read_text(encoding="utf-8")
    for label, src in (("jatin-talk", talk_src), ("jatin-status", status_src)):
        assert '"bash"' not in src and "'bash'" not in src, f"{label} must not shell out to bash"
        assert "curl " not in src, f"{label} must not shell out to curl"
        assert "urllib.request" in src, f"{label} must use Python urllib.request"


# ============================================================================
# jatin-talk: Concurrency, Locking & Monotonicity
# ============================================================================


def test_talk_50_concurrent_subprocess_writers(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board = Path(env["JATIN_TALK_BOARD"])
    n_writers = 50

    def _worker(i: int) -> subprocess.CompletedProcess[str]:
        return _run_talk(
            ["send", f"concurrent-msg-{i:03d}", "--from", f"worker-{i}", "--to", "all", "--kind", "chaos"],
            env=env,
            timeout=20.0,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=25) as pool:
        results = list(pool.map(_worker, range(n_writers)))

    for i, r in enumerate(results):
        assert r.returncode == 0, f"worker {i} failed: {r.stderr}"

    raw_lines = board.read_bytes().splitlines()
    assert len(raw_lines) == n_writers

    entries = [json.loads(ln.decode("utf-8")) for ln in raw_lines]
    ids = [ev["id"] for ev in entries]
    bodies = {ev["body"] for ev in entries}

    assert ids == list(range(1, n_writers + 1)), f"IDs not strictly monotonic 1..{n_writers}: {ids[:10]}"
    assert len(set(ids)) == n_writers
    assert bodies == {f"concurrent-msg-{i:03d}" for i in range(n_writers)}


def test_talk_50_concurrent_threads_and_readers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_script_module("jatin_talk_conc", TALK_BIN)
    board = tmp_path / "walkie-talkie.jsonl"
    monkeypatch.setenv("JATIN_TALK_BOARD", str(board))
    monkeypatch.setenv("JATIN_BUS_LISTENER", "none")

    n_writers = 50
    stop_readers = threading.Event()
    reader_errors: list[Exception] = []

    def _reader() -> None:
        while not stop_readers.is_set():
            try:
                rows = mod.read_entries(limit=15)
                for row in rows:
                    assert isinstance(row, dict)
                    assert isinstance(row.get("id"), int)
            except Exception as exc:
                reader_errors.append(exc)
                break

    readers = [threading.Thread(target=_reader, daemon=True) for _ in range(4)]
    for t in readers:
        t.start()

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
            rcs = list(pool.map(lambda i: mod.cmd_send(f"t-{i}", "all", f"thread-msg-{i}"), range(n_writers)))
        assert all(rc == 0 for rc in rcs)
    finally:
        stop_readers.set()
        for t in readers:
            t.join(timeout=3.0)

    assert not reader_errors, f"Concurrent reader errors: {reader_errors}"
    lines = board.read_bytes().splitlines()
    assert len(lines) == n_writers
    entries = [json.loads(ln.decode("utf-8")) for ln in lines]
    assert [e["id"] for e in entries] == list(range(1, n_writers + 1))


def test_talk_concurrent_writes_after_truncated_tail_and_high_id(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board = Path(env["JATIN_TALK_BOARD"])
    # Pre-seed with out-of-order high ID and truncated trailing JSON without trailing newline.
    board.write_bytes(
        b'{"id": 100, "ts": "2026-12-10T00:00:00Z", "from": "seed", "to": "all", "kind": "msg", "body": "high"}\n'
        b'{"id": 5, "ts": "2026-12-10T00:00:01Z", "from": "seed", "to": "all", "kind": "msg", "body": "low"}\n'
        b'{"id": 101, "body": "truncated-without-newline'
    )

    n_writers = 20
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda i: _run_talk(["send", f"after-trunc-{i}"], env=env), range(n_writers)))

    assert all(r.returncode == 0 for r in results)

    mod = _load_script_module("jatin_talk_trunc", TALK_BIN)
    env_old = os.environ.get("JATIN_TALK_BOARD")
    os.environ["JATIN_TALK_BOARD"] = str(board)
    try:
        entries = mod.read_entries(limit=100)
    finally:
        if env_old is None:
            os.environ.pop("JATIN_TALK_BOARD", None)
        else:
            os.environ["JATIN_TALK_BOARD"] = env_old

    # 2 valid seed entries + 20 new entries; truncated partial line skipped cleanly.
    assert len(entries) == 22
    new_entries = entries[2:]
    assert [e["id"] for e in new_entries] == list(range(101, 101 + n_writers))
    assert {e["body"] for e in new_entries} == {f"after-trunc-{i}" for i in range(n_writers)}


# ============================================================================
# jatin-talk: Corrupt, Truncated, Non-UTF8, Empty & 10MB Files
# ============================================================================


def test_talk_corrupt_non_utf8_non_dict_and_empty_boards(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board = Path(env["JATIN_TALK_BOARD"])

    # 1. Missing file
    r = _run_talk(["read"], env=env)
    assert r.returncode == 0
    assert "(walkie-talkie empty)" in r.stdout

    # 2. Empty file
    board.write_bytes(b"")
    r = _run_talk(["read"], env=env)
    assert r.returncode == 0
    assert "(walkie-talkie empty)" in r.stdout

    # 3. Corrupt, non-UTF8, non-dict JSON, weird ID types, truncated tail
    board.write_bytes(
        b"\n   \n"
        b"\xff\xfe\x80\x81not-utf8-garbage\n"
        b"null\n"
        b"123\n"
        b'"just-a-string"\n'
        b'["array", "entry"]\n'
        b"true\n"
        b'{"id": true, "from": "a", "to": "all", "kind": "msg", "body": "bool-id"}\n'
        b'{"id": "not-int", "from": "a", "to": "all", "kind": "msg", "body": "str-id"}\n'
        b'{"id": -5, "from": "a", "to": "all", "kind": "msg", "body": "neg-id"}\n'
        b'{"id": 7, "ts": "2026-12-10T00:00:00Z", "from": "alice", "to": "bob", "kind": "msg", "body": "survivor"}\n'
        b'{"broken": "truncated-no-nl'
    )

    r_read = _run_talk(["read", "--last", "10"], env=env)
    assert r_read.returncode == 0
    assert "survivor" in r_read.stdout
    assert "bool-id" in r_read.stdout

    # Send onto this corrupt file must get ID 8 (max valid positive int is 7) and not merge into truncated line.
    r_send = _run_talk(["send", "fresh-after-chaos", "--from", "bob", "--to", "alice"], env=env)
    assert r_send.returncode == 0
    assert "[walkie-talkie #8]" in r_send.stdout

    r_read2 = _run_talk(["read", "--last", "2"], env=env)
    assert r_read2.returncode == 0
    assert "#7 " in r_read2.stdout and "survivor" in r_read2.stdout
    assert "#8 " in r_read2.stdout and "fresh-after-chaos" in r_read2.stdout


def test_talk_10mb_board_and_10mb_bus_log(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board = Path(env["JATIN_TALK_BOARD"])
    bus_log = Path(env["JATIN_BUS_LOG"])

    # Generate >10MB walkie-talkie.jsonl
    pad = "p" * 200
    chunk_lines = []
    n_lines = 45000
    for i in range(1, n_lines + 1):
        chunk_lines.append(
            f'{{"id":{i},"ts":"2026-12-10T00:00:00Z","from":"w","to":"all","kind":"msg","body":"m{i}-{pad}"}}\n'
        )
    board.write_bytes("".join(chunk_lines).encode("utf-8"))
    assert board.stat().st_size > 10 * 1024 * 1024

    # Generate >10MB bus-events.jsonl with trailing corrupt lines
    bus_lines = []
    for i in range(1, n_lines + 1):
        bus_lines.append(
            f'{{"id":{i},"sender":"coord","recipient":"jatin","body":"ev{i}-{pad}"}}\n'
        )
    bus_raw = "".join(bus_lines).encode("utf-8") + b"\xff\xfeCORRUPT\nnull\n[1,2]\n{broken"
    bus_log.write_bytes(bus_raw)
    assert bus_log.stat().st_size > 10 * 1024 * 1024

    t0 = time.monotonic()
    r_read = _run_talk(["read", "--last", "3"], env=env)
    dt_read = time.monotonic() - t0
    assert r_read.returncode == 0
    assert dt_read < 2.0, f"10MB read took too long: {dt_read:.2f}s"
    assert f"#{n_lines} " in r_read.stdout
    assert f"#{n_lines - 2} " in r_read.stdout

    t1 = time.monotonic()
    r_send = _run_talk(["send", "post-10mb-entry"], env=env)
    dt_send = time.monotonic() - t1
    assert r_send.returncode == 0
    assert dt_send < 2.0, f"10MB send took too long: {dt_send:.2f}s"
    assert f"[walkie-talkie #{n_lines + 1}]" in r_send.stdout

    t2 = time.monotonic()
    r_status = _run_talk(["status"], env=env)
    dt_status = time.monotonic() - t2
    assert r_status.returncode == 0
    assert dt_status < 2.0, f"10MB status took too long: {dt_status:.2f}s"
    assert f"#{n_lines} coord -> jatin: ev{n_lines}-" in r_status.stdout
    assert "post-10mb-entry" in r_status.stdout


def test_talk_unicode_line_separators_do_not_split_jsonl(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board = Path(env["JATIN_TALK_BOARD"])
    payload = "alpha\u2028beta\u2029gamma"
    r = _run_talk(["send", payload], env=env)
    assert r.returncode == 0
    raw_lines = board.read_bytes().splitlines()
    assert len(raw_lines) == 1
    ev = json.loads(raw_lines[0].decode("utf-8"))
    assert ev["body"] == payload


def test_talk_board_is_directory_fails_cleanly(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board_dir = tmp_path / "board_as_dir"
    board_dir.mkdir()
    env["JATIN_TALK_BOARD"] = str(board_dir)
    r = _run_talk(["send", "hello"], env=env)
    assert r.returncode != 0
    assert "Traceback" not in r.stderr
    assert "directory" in r.stderr.lower()


# ============================================================================
# jatin-talk: Shell Injection & Weird Characters in BOTH send AND bridge
# ============================================================================


def test_talk_send_and_bridge_shell_injection_and_weird_chars(tmp_path: Path) -> None:
    canary_dir = tmp_path / "canaries"
    canary_dir.mkdir()
    secret_token = "SUPER_SECRET_TEST_TOKEN_987654"

    def _ok_handler(rec: dict[str, Any]):
        if rec["headers"].get("authorization") != f"Bearer {secret_token}":
            return 401, {"Content-Type": "application/json"}, b'{"error":"unauthorized"}'
        return 200, {"Content-Type": "application/json"}, b'{"ok":true,"seq":42}'

    with _MockBridgeServer(_ok_handler) as srv:
        env = _isolated_env(tmp_path)
        env_file = Path(env["JATIN_BUS_ENV"])
        env_file.write_text(
            f'export FLEET_AGENT_BUS_URL="{srv.url}/" # trailing slash + comment\n'
            f"FLEET_AGENT_BUS_TOKEN='{secret_token}'\n"
            f"FLEET_AGENT_ROLE=jatin\n",
            encoding="utf-8",
        )

        payloads = [
            f"$(touch {canary_dir / 'pwn1'})",
            f"`touch {canary_dir / 'pwn2'}`",
            "$(id) && `whoami` ; rm -rf / ; echo 'owned'",
            "$FLEET_AGENT_BUS_TOKEN $HOME ${PATH} $((1+1))",
            """single 'quotes' and "double" quotes and \\backslashes\\ and %s {0}""",
            "line1\nline2\r\nline3\twith\ttabs",
            "emojis 🚀🔥✅👨‍👩‍👧‍👦 unicode 日本語 café",
            "X" * 10240 + " $(id) 'q' \"dq\" 🚀",
            "-leading-dash-message",
        ]

        board = Path(env["JATIN_TALK_BOARD"])
        for idx, msg in enumerate(payloads):
            # Test send CLI
            r_send = _run_talk(["send", "--", msg], env=env)
            assert r_send.returncode == 0, f"send failed on payload {idx}: {r_send.stderr}"

            # Test bridge CLI
            r_br = _run_talk(["bridge", "--to", "coordinator", "--", msg], env=env)
            assert r_br.returncode == 0, f"bridge failed on payload {idx}: {r_br.stderr}"
            assert "Bridge ACK:" in r_br.stdout
            assert secret_token not in r_br.stdout
            assert secret_token not in r_br.stderr

        # Zero shell execution occurred.
        assert list(canary_dir.iterdir()) == [], "Shell injection executed canary command!"

        # Verify every payload arrived verbatim at mock HTTP server.
        assert len(srv.received) == len(payloads)
        for expected_msg, rec in zip(payloads, srv.received):
            assert rec["method"] == "POST"
            assert rec["path"] == "/msg"
            assert rec["json"] is not None
            assert rec["json"]["sender"] == "jatin"
            assert rec["json"]["recipient"] == "coordinator"
            assert rec["json"]["kind"] == "msg"
            assert rec["json"]["body"] == expected_msg
            assert secret_token not in rec["json"]["body"]

        # Verify all 2 * len(payloads) entries in walkie-talkie.jsonl are valid JSONL.
        raw_lines = board.read_bytes().splitlines()
        assert len(raw_lines) == 2 * len(payloads)
        entries = [json.loads(ln.decode("utf-8")) for ln in raw_lines]
        assert [e["id"] for e in entries] == list(range(1, 2 * len(payloads) + 1))

        # Verify read CLI handles all weird entries without crashing.
        r_read = _run_talk(["read", "--last", str(2 * len(payloads))], env=env)
        assert r_read.returncode == 0
        assert "emojis 🚀🔥✅" in r_read.stdout


def test_talk_null_bytes_in_send_and_bridge_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OS execve rejects raw NUL bytes in CLI argv, so test raw NUL via Python API directly."""
    mod = _load_script_module("jatin_talk_nul", TALK_BIN)
    secret_token = "TOKEN_FOR_NUL_TEST"

    def _ok_handler(rec: dict[str, Any]):
        return 200, {"Content-Type": "application/json"}, b'{"ok":true}'

    with _MockBridgeServer(_ok_handler) as srv:
        board = tmp_path / "walkie-talkie.jsonl"
        env_file = tmp_path / "agent-bus.env"
        env_file.write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN={secret_token}\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("JATIN_TALK_BOARD", str(board))
        monkeypatch.setenv("JATIN_BUS_ENV", str(env_file))
        monkeypatch.setenv("JATIN_BUS_LISTENER", "none")

        nul_msg = "before\x00middle\x00after"
        assert mod.cmd_send("tester", "all", nul_msg) == 0
        assert mod.cmd_bridge("coordinator", nul_msg) == 0

        entries = mod.read_entries(limit=10)
        assert len(entries) == 2
        assert entries[0]["body"] == nul_msg
        assert entries[1]["body"] == nul_msg
        assert srv.received[0]["json"]["body"] == nul_msg


# ============================================================================
# jatin-talk: Mock Bridge Failures & Malformed Env Files
# ============================================================================


@pytest.mark.parametrize("status_code", [500, 401, 403, 404])
def test_talk_bridge_http_errors_and_token_redaction(tmp_path: Path, status_code: int) -> None:
    secret_token = "SECRET_BRIDGE_TOK_XYZ123"

    def _err_handler(rec: dict[str, Any]):
        # Hostile server echoes the Authorization header back in error body.
        body = f"failed auth={rec['headers'].get('authorization', '')}".encode("utf-8")
        return status_code, {"Content-Type": "text/plain"}, body

    with _MockBridgeServer(_err_handler) as srv:
        env = _isolated_env(tmp_path)
        Path(env["JATIN_BUS_ENV"]).write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN={secret_token}\n",
            encoding="utf-8",
        )
        r = _run_talk(["bridge", "hello"], env=env)
        assert r.returncode != 0
        assert f"HTTP {status_code}" in r.stderr
        assert secret_token not in r.stderr
        assert secret_token not in r.stdout
        # Must NOT mirror failed bridge messages to local walkie-talkie.
        assert not Path(env["JATIN_TALK_BOARD"]).exists()


def test_talk_bridge_redirect_blocked(tmp_path: Path) -> None:
    def _redir_handler(rec: dict[str, Any]):
        return 302, {"Location": "http://127.0.0.1:1/evil"}, b"redirecting"

    with _MockBridgeServer(_redir_handler) as srv:
        env = _isolated_env(tmp_path)
        Path(env["JATIN_BUS_ENV"]).write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN=tok123\n",
            encoding="utf-8",
        )
        r = _run_talk(["bridge", "no-redirect"], env=env)
        assert r.returncode != 0
        assert not Path(env["JATIN_TALK_BOARD"]).exists()


def test_talk_bridge_connection_refused(tmp_path: Path) -> None:
    dead_port = _unused_local_port()
    env = _isolated_env(tmp_path, JATIN_BUS_TIMEOUT="2.0")
    Path(env["JATIN_BUS_ENV"]).write_text(
        f"FLEET_AGENT_BUS_URL=http://127.0.0.1:{dead_port}\nFLEET_AGENT_BUS_TOKEN=tok123\n",
        encoding="utf-8",
    )
    r = _run_talk(["bridge", "hello-dead"], env=env)
    assert r.returncode != 0
    assert "Bridge send failed:" in r.stderr
    assert not Path(env["JATIN_TALK_BOARD"]).exists()


def test_talk_bridge_slow_timeout(tmp_path: Path) -> None:
    unblock = threading.Event()

    def _slow_handler(rec: dict[str, Any]):
        unblock.wait(timeout=3.0)
        return 200, {"Content-Type": "application/json"}, b'{"ok":true}'

    with _MockBridgeServer(_slow_handler) as srv:
        try:
            env = _isolated_env(tmp_path, JATIN_BUS_TIMEOUT="0.3")
            Path(env["JATIN_BUS_ENV"]).write_text(
                f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN=tok123\n",
                encoding="utf-8",
            )
            t0 = time.monotonic()
            r = _run_talk(["bridge", "slow-check"], env=env, timeout=5.0)
            elapsed = time.monotonic() - t0
            assert r.returncode != 0
            assert elapsed < 2.0, f"Timeout was not bounded: {elapsed:.2f}s"
            assert "Bridge send failed:" in r.stderr
            assert not Path(env["JATIN_TALK_BOARD"]).exists()
        finally:
            unblock.set()


@pytest.mark.parametrize(
    "env_content",
    [
        None,  # Missing file
        b"",  # Empty file
        b"FLEET_AGENT_BUS_URL=http://127.0.0.1:8787\n",  # Missing token
        b"FLEET_AGENT_BUS_TOKEN=abc\n",  # Missing URL
        b"FLEET_AGENT_BUS_URL=file:///etc/passwd\nFLEET_AGENT_BUS_TOKEN=abc\n",  # SSRF scheme
        b"FLEET_AGENT_BUS_URL=ftp://127.0.0.1:21\nFLEET_AGENT_BUS_TOKEN=abc\n",  # Bad scheme
        b"FLEET_AGENT_BUS_URL=not-a-url\nFLEET_AGENT_BUS_TOKEN=abc\n",  # No scheme
        b"FLEET_AGENT_BUS_URL=http://127.0.0.1:99999\nFLEET_AGENT_BUS_TOKEN=abc\n",  # Bad port
        b'FLEET_AGENT_BUS_URL="http://127.0.0.1:8787\nFLEET_AGENT_BUS_TOKEN=abc\n',  # Unclosed quote
        b"FLEET_AGENT_BUS_URL=http://127.0.0.1:8787\x00\nFLEET_AGENT_BUS_TOKEN=abc\n",  # Null byte
        b"FLEET_AGENT_BUS_URL=http://127.0.0.1:8787\nFLEET_AGENT_BUS_TOKEN=bad\x01tok\n",  # Control char
        b"\xff\xfe\xfdgarbage\n",  # Non-UTF8 garbage
    ],
)
def test_talk_bridge_missing_or_malformed_env(tmp_path: Path, env_content: bytes | None) -> None:
    env = _isolated_env(tmp_path)
    env_file = Path(env["JATIN_BUS_ENV"])
    if env_content is not None:
        env_file.write_bytes(env_content)
    r = _run_talk(["bridge", "hello"], env=env)
    assert r.returncode != 0
    assert "Traceback" not in r.stderr
    assert "Error:" in r.stderr
    assert not Path(env["JATIN_TALK_BOARD"]).exists()


def test_talk_bridge_env_file_shell_injection_never_executes(tmp_path: Path) -> None:
    canary = tmp_path / "env_pwned"
    env = _isolated_env(tmp_path)
    Path(env["JATIN_BUS_ENV"]).write_text(
        f"$(touch {canary})\n"
        f"FLEET_AGENT_BUS_URL=http://127.0.0.1:{_unused_local_port()}\n"
        f"FLEET_AGENT_BUS_TOKEN=$(touch {canary})\n",
        encoding="utf-8",
    )
    r = _run_talk(["bridge", "test"], env=env)
    assert r.returncode != 0
    assert not canary.exists(), "Shell code inside agent-bus.env was executed!"


# ============================================================================
# jatin-talk: CLI Edge Cases (--last 0, negative --last, unknown args, empty msg)
# ============================================================================


def test_talk_cli_edge_cases(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)

    # Seed 3 messages for read tests
    assert _run_talk(["send", "m1", "--from", "alice", "--to", "bob"], env=env).returncode == 0
    assert _run_talk(["send", "m2", "--from", "bob", "--to", "carol"], env=env).returncode == 0
    assert _run_talk(["send", "m3", "--from", "dave", "--to", "all"], env=env).returncode == 0

    # --last 0 must return empty (NOT the entire board!)
    r0 = _run_talk(["read", "--last", "0"], env=env)
    assert r0.returncode == 0
    assert r0.stdout.strip() == ""

    # Negative --last rejected cleanly
    for bad in ("-1", "-5", "-999", "notanint"):
        rn = _run_talk(["read", "--last", bad], env=env)
        assert rn.returncode == 2
        assert "Traceback" not in rn.stderr

    # Target filtering --for alice sees m1 (from=alice) and m3 (to=all), not m2
    rf = _run_talk(["read", "--for", "alice", "--last", "10"], env=env)
    assert rf.returncode == 0
    assert "m1" in rf.stdout and "m3" in rf.stdout and "m2" not in rf.stdout

    # Unknown subcommand, unknown flag, no args
    for bad_args in ([], ["bogus"], ["read", "--bogus"], ["send", "--bogus", "hi"]):
        rb = _run_talk(bad_args, env=env)
        assert rb.returncode == 2

    # Empty / whitespace messages rejected in send and bridge
    for empty_msg in ("", "   ", "\t\n  "):
        rs = _run_talk(["send", empty_msg], env=env)
        assert rs.returncode != 0
        assert "empty" in rs.stderr.lower()
        rbr = _run_talk(["bridge", empty_msg], env=env)
        assert rbr.returncode != 0
        assert "empty" in rbr.stderr.lower()

    # Empty --to / --from / --kind rejected
    assert _run_talk(["send", "ok", "--to", "   "], env=env).returncode != 0
    assert _run_talk(["send", "ok", "--from", ""], env=env).returncode != 0
    assert _run_talk(["send", "ok", "--kind", ""], env=env).returncode != 0
    assert _run_talk(["bridge", "ok", "--to", ""], env=env).returncode != 0

    # Empty JATIN_AGENT_ID falls back to "antigravity"
    env_empty_id = dict(env, JATIN_AGENT_ID="")
    r_fb = _run_talk(["send", "fallback-sender"], env=env_empty_id)
    assert r_fb.returncode == 0
    assert "antigravity -> all" in r_fb.stdout


# ============================================================================
# jatin-status: Cron PATH, Missing Services, Atomic Write, Flock, Timeouts
# ============================================================================


def _make_status_stubs(tmp_path: Path, *, aws_rc: int = 1, sleep_dispatch: float = 0.0) -> dict[str, str]:
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir(exist_ok=True)

    dispatch_bin = _write_executable(
        stub_dir / "jatin-dispatch",
        f"#!/usr/bin/env python3\n"
        f"import time\n"
        f"{f'time.sleep({sleep_dispatch})' if sleep_dispatch > 0 else ''}\n"
        f"print('- default | LIVE | active=0 | max_20x')\n",
    )
    agy_bin = _write_executable(
        stub_dir / "jatin-agy-dispatch",
        "#!/usr/bin/env python3\nprint('- personal | LIVE | active=0 | weekly=7% 5h=99%')\n",
    )
    pr_radar = _write_executable(
        stub_dir / "pr_radar.py",
        "#!/usr/bin/env python3\nprint('Open PRs: 0\\n```fence-test```')\n",
    )
    aws_bin = _write_executable(
        stub_dir / "aws",
        f"#!/usr/bin/env python3\nimport sys\nprint('ok' if {aws_rc} == 0 else 'expired')\nsys.exit({aws_rc})\n",
    )
    _ = aws_bin
    return {
        "JATIN_DISPATCH_BIN": str(dispatch_bin),
        "JATIN_AGY_DISPATCH_BIN": str(agy_bin),
        "JATIN_PR_RADAR_SCRIPT": str(pr_radar),
        "JATIN_TALK_BIN": str(TALK_BIN),
        "_STUB_DIR": str(stub_dir),
    }


def test_status_minimal_cron_path_missing_tmux_expired_aws_unreachable_bridge(tmp_path: Path) -> None:
    stubs = _make_status_stubs(tmp_path, aws_rc=255)
    stub_dir = stubs.pop("_STUB_DIR")
    empty_tmux_dir = tmp_path / "empty_tmux_tmp"
    empty_tmux_dir.mkdir()

    env = _isolated_env(
        tmp_path,
        **stubs,
        # Exact minimal cron PATH with our fake aws prepended only to simulate expired AWS safely.
        PATH=f"{stub_dir}:{CRON_MINIMAL_PATH}",
        TMUX_TMPDIR=str(empty_tmux_dir),
        JATIN_TMUX_SESSION="jatin-fleet",
        JATIN_STATUS_HTTP_TIMEOUT="1.0",
    )
    env.pop("TMUX", None)

    # Point bridge to dead local port so it's unreachable.
    Path(env["JATIN_BUS_ENV"]).write_text(
        f"FLEET_AGENT_BUS_URL=http://127.0.0.1:{_unused_local_port()}\nFLEET_AGENT_BUS_TOKEN=tok\n",
        encoding="utf-8",
    )

    # Seed walkie-talkie with backticks and weird chars to verify markdown escaping.
    assert _run_talk(["send", "check `whoami` $(id) 🚀"], env=env).returncode == 0

    r = _run_status(["--quiet"], env=env)
    assert r.returncode == 0, f"jatin-status failed: {r.stderr}"
    assert r.stdout == ""

    out_file = Path(env["JATIN_STATUS_OUT"])
    assert out_file.is_file()
    report = out_file.read_text(encoding="utf-8")

    assert "# Jatin Live Cockpit (" in report
    assert "- **Private Agent Bridge:** UNREACHABLE" in report
    assert "- **AWS SSO (`JatinVideoQA`):** EXPIRED (tell Antigravity: refresh AWS)" in report
    assert "- **Active Worktrees:** unavailable" in report
    # Must report cleanly as "not running", NEVER leak tmux socket error text.
    assert "- **tmux (`jatin-fleet`):** not running" in report
    assert "no server running" not in report
    assert "whoami" in report
    # Zero leftover temp files.
    assert not list(out_file.parent.glob(".*.tmp"))


def test_status_stripped_path_missing_all_external_binaries(tmp_path: Path) -> None:
    """Even with an empty PATH (missing tmux, aws, git, curl), jatin-status exits 0 and writes a valid report."""
    env = _isolated_env(
        tmp_path,
        PATH="",
        JATIN_DISPATCH_BIN=str(tmp_path / "missing-dispatch"),
        JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing-agy"),
        JATIN_TALK_BIN=str(tmp_path / "missing-talk"),
        JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing-radar.py"),
    )
    r = _run_status(["--quiet"], env=env)
    assert r.returncode == 0, f"jatin-status failed on empty PATH: {r.stderr}"
    report = Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
    assert "- **Private Agent Bridge:** UNREACHABLE" in report
    assert "- **AWS SSO (`JatinVideoQA`):** EXPIRED" in report
    assert "- **tmux (`jatin-fleet`):** not running" in report
    assert "- (unavailable)" in report


def test_status_live_mock_bridge_and_corrupt_runs_and_10mb_bus_log(tmp_path: Path) -> None:
    secret_token = "STATUS_SECRET_TOKEN_555"

    def _health_handler(rec: dict[str, Any]):
        if rec["path"] == "/health" and rec["headers"].get("authorization") == f"Bearer {secret_token}":
            return 200, {"Content-Type": "application/json"}, b'{"ok":true,"service":"mock-bus","seq":9}'
        return 401, {"Content-Type": "text/plain"}, b"denied"

    with _MockBridgeServer(_health_handler) as srv:
        stubs = _make_status_stubs(tmp_path, aws_rc=0)
        stub_dir = stubs.pop("_STUB_DIR")
        env = _isolated_env(
            tmp_path,
            **stubs,
            PATH=f"{stub_dir}:{CRON_MINIMAL_PATH}",
            JATIN_STATUS_REPO=str(tmp_path / "fake-repo"),
        )
        # Create a real tiny git repo so `git worktree list` succeeds too.
        fake_repo = tmp_path / "fake-repo"
        fake_repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=fake_repo, check=True)

        Path(env["JATIN_BUS_ENV"]).write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN={secret_token}\n",
            encoding="utf-8",
        )

        # Create 6 real run logs + newer wt-gc.log + broken symlink + corrupt non-UTF8 .done file.
        runs_dir = Path(env["JATIN_STATUS_RUNS_DIR"])
        runs_dir.mkdir(parents=True)
        for i in range(6):
            log_p = runs_dir / f"job-{i}.log"
            log_p.write_text(f"log {i}\n", encoding="utf-8")
            os.utime(log_p, (1000 + i, 1000 + i))
        # Newest wt-gc.log must be excluded BEFORE top-5 slice.
        wt_gc = runs_dir / "wt-gc.log"
        wt_gc.write_text("gc\n", encoding="utf-8")
        os.utime(wt_gc, (9999, 9999))
        # Broken symlink log must not crash stat().
        (runs_dir / "broken-link.log").symlink_to(runs_dir / "does-not-exist.log")
        # Non-UTF8 + multiline .done file must not crash summarize_runs().
        (runs_dir / "job-5.done").write_bytes(b"exit_code=0 \xff\xfe\nsecond-line\n")

        # 10MB bus-events.jsonl with trailing corrupt garbage.
        bus_log = Path(env["JATIN_BUS_LOG"])
        pad = "z" * 200
        bus_lines = [
            f'{{"id":{i},"sender":"platform","recipient":"jatin","body":"msg{i}-{pad}"}}\n'
            for i in range(1, 45001)
        ]
        bus_log.write_bytes("".join(bus_lines).encode("utf-8") + b"\xff\xfeGARBAGE\nnull\n[1]\n{cut")
        assert bus_log.stat().st_size > 10 * 1024 * 1024

        t0 = time.monotonic()
        r = _run_status([], env=env)
        elapsed = time.monotonic() - t0
        assert r.returncode == 0, f"jatin-status failed: {r.stderr}"
        assert elapsed < 5.0, f"jatin-status too slow on 10MB bus log: {elapsed:.2f}s"

        report = Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
        assert report == r.stdout + "\n" or report.strip() == r.stdout.strip()
        assert '- **Private Agent Bridge:** LIVE ({"ok":true,"service":"mock-bus","seq":9})' in report
        assert "- **AWS SSO (`JatinVideoQA`):** LIVE" in report
        assert "- **Active Worktrees:** 1" in report
        assert secret_token not in report
        # wt-gc.log excluded, 5 real jobs included (job-5..job-1), job-0 dropped
        assert "`job-5`" in report and "`job-1`" in report and "`job-0`" not in report
        assert "wt-gc" not in report
        assert "DONE (exit_code=0" in report
        assert "`#45000`" in report and "`#44998`" in report
        # Backtick fence upgraded to 4 backticks because pr_radar emitted ```fence-test```
        assert "````text" in report


def test_status_atomic_write_never_exposes_partial_file(tmp_path: Path) -> None:
    mod = _load_script_module("jatin_status_atomic", STATUS_BIN)
    out_file = tmp_path / "jatin_daily_status.md"
    marker_start = "# Jatin Live Cockpit (atomic-test)\n"
    marker_end = "\n## END-SENTINEL\n"
    payload_a = marker_start + ("A" * 32768) + marker_end
    payload_b = marker_start + ("B" * 32768) + marker_end
    mod.atomic_write_text(out_file, payload_a)

    stop = threading.Event()
    errors: list[str] = []
    reads = 0

    def _reader() -> None:
        nonlocal reads
        while not stop.is_set():
            try:
                content = out_file.read_text(encoding="utf-8")
                reads += 1
                if content not in (payload_a, payload_b):
                    errors.append(f"Observed torn/partial read of length {len(content)}")
                    break
            except FileNotFoundError:
                errors.append("File vanished during atomic replace!")
                break
            except Exception as exc:
                errors.append(f"Unexpected read error: {exc}")
                break

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        for i in range(120):
            mod.atomic_write_text(out_file, payload_b if i % 2 else payload_a)
    finally:
        stop.set()
        t.join(timeout=3.0)

    assert not errors, f"Atomic write invariant violated: {errors}"
    assert reads > 0
    assert not list(tmp_path.glob(".*.tmp"))
    assert (out_file.stat().st_mode & 0o777) == 0o644


def test_status_flock_prevents_overlapping_cron_runs(tmp_path: Path) -> None:
    stubs = _make_status_stubs(tmp_path, aws_rc=0, sleep_dispatch=1.5)
    stub_dir = stubs.pop("_STUB_DIR")
    env = _isolated_env(
        tmp_path,
        **stubs,
        PATH=f"{stub_dir}:{CRON_MINIMAL_PATH}",
    )
    out_file = Path(env["JATIN_STATUS_OUT"])
    lock_file = out_file.parent / f".{out_file.name}.lock"

    # Case 1: External holder holds lock -> jatin-status exits immediately and does not write output.
    with lock_file.open("a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            t0 = time.monotonic()
            r_skip = _run_status(["--quiet"], env=env, timeout=5.0)
            dt_skip = time.monotonic() - t0
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    assert r_skip.returncode == 0
    assert dt_skip < 1.0, f"Skipped run should return immediately, took {dt_skip:.2f}s"
    assert "already running" in r_skip.stderr.lower()
    assert not out_file.exists()

    # Case 2: Two real overlapping jatin-status processes -> second skips immediately, first completes cleanly.
    p1 = subprocess.Popen(
        [sys.executable, str(STATUS_BIN), "--quiet"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        # Wait briefly until p1 acquires the lock.
        deadline = time.monotonic() + 2.0
        locked = False
        while time.monotonic() < deadline:
            if lock_file.exists():
                with lock_file.open("a+") as probe:
                    try:
                        fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fcntl.flock(probe.fileno(), fcntl.LOCK_UN)
                    except BlockingIOError:
                        locked = True
                        break
            time.sleep(0.05)
        assert locked, "First jatin-status instance did not acquire flock in time"

        t0 = time.monotonic()
        r2 = _run_status(["--quiet"], env=env, timeout=5.0)
        dt2 = time.monotonic() - t0
        assert r2.returncode == 0
        assert dt2 < 1.0
        assert "already running" in r2.stderr.lower()

        _, p1_err = p1.communicate(timeout=10.0)
        assert p1.returncode == 0, f"First jatin-status failed: {p1_err}"
        assert out_file.is_file()
        assert "# Jatin Live Cockpit (" in out_file.read_text(encoding="utf-8")
    finally:
        if p1.poll() is None:
            p1.kill()
            p1.communicate()


def test_status_bounded_timeout_kills_hanging_process_group(tmp_path: Path) -> None:
    stub_dir = tmp_path / "hang_stubs"
    stub_dir.mkdir()
    child_pid_file = tmp_path / "grandchild.pid"

    # Hanging dispatcher that spawns a grandchild `sleep 60` and blocks forever.
    hanging_dispatch = _write_executable(
        stub_dir / "jatin-dispatch",
        "#!/usr/bin/env python3\n"
        "import subprocess, time\n"
        f"p = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(child_pid_file)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n",
    )
    fast_agy = _write_executable(stub_dir / "jatin-agy-dispatch", "#!/usr/bin/env python3\nprint('- ok')\n")
    fast_aws = _write_executable(stub_dir / "aws", "#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n")
    _ = fast_aws

    env = _isolated_env(
        tmp_path,
        PATH=f"{stub_dir}:{CRON_MINIMAL_PATH}",
        JATIN_DISPATCH_BIN=str(hanging_dispatch),
        JATIN_AGY_DISPATCH_BIN=str(fast_agy),
        JATIN_TALK_BIN=str(TALK_BIN),
        JATIN_PR_RADAR_SCRIPT=str(tmp_path / "none.py"),
        JATIN_STATUS_CMD_TIMEOUT="0.5",
        JATIN_STATUS_HTTP_TIMEOUT="0.5",
    )

    t0 = time.monotonic()
    r = _run_status(["--quiet"], env=env, timeout=10.0)
    elapsed = time.monotonic() - t0
    assert r.returncode == 0, f"jatin-status failed on hanging child: {r.stderr}"
    assert elapsed < 5.0, f"jatin-status hung for {elapsed:.2f}s"

    report = Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
    assert "## Claude Code Profiles (`jatin-dispatch --list-profiles`)\n- (unavailable)" in report

    # Confirm the grandchild `sleep 60` in the child's process group was killed too.
    if child_pid_file.exists():
        gc_pid = int(child_pid_file.read_text(encoding="utf-8").strip())
        time.sleep(0.1)
        alive = True
        try:
            os.kill(gc_pid, 0)
        except ProcessLookupError:
            alive = False
        assert not alive, f"Orphan grandchild PID {gc_pid} survived process-group kill!"


def test_status_unknown_args_exit_nonzero_without_writing(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    r = _run_status(["--unknown-flag"], env=env)
    assert r.returncode == 2
    assert not Path(env["JATIN_STATUS_OUT"]).exists()


# ============================================================================
# Round 2 Red-Team Regression Tests (All 7 Adversarial Vectors)
# ============================================================================


class _RawTcpServer:
    """Minimal raw TCP server returning arbitrary malformed bytes for HTTP chaos tests."""

    def __init__(self, response_bytes: bytes) -> None:
        self.response_bytes = response_bytes
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.5)
                try:
                    conn.recv(4096)
                except OSError:
                    pass
                if self.response_bytes:
                    conn.sendall(self.response_bytes)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def __enter__(self) -> _RawTcpServer:
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


@pytest.mark.parametrize(
    "raw_response",
    [
        b"NOT_HTTP_GARBAGE\r\n\r\n",  # BadStatusLine
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nab",  # IncompleteRead
        b"HTTP/1.1 200 OK\r\nX-Big: " + (b"A" * 100000) + b"\r\n\r\n",  # LineTooLong
        b"",  # RemoteDisconnected
    ],
    ids=["bad_status_line", "incomplete_read", "line_too_long", "remote_disconnected"],
)
def test_malformed_raw_http_responses_handled_cleanly_in_both_scripts(
    tmp_path: Path, raw_response: bytes
) -> None:
    with _RawTcpServer(raw_response) as srv:
        env = _isolated_env(
            tmp_path,
            PATH="",
            JATIN_BUS_TIMEOUT="2.0",
            JATIN_STATUS_HTTP_TIMEOUT="2.0",
            JATIN_DISPATCH_BIN=str(tmp_path / "missing"),
            JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing"),
            JATIN_TALK_BIN=str(tmp_path / "missing"),
            JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing.py"),
        )
        Path(env["JATIN_BUS_ENV"]).write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN=tok123\n",
            encoding="utf-8",
        )

        # jatin-talk bridge must exit non-zero cleanly without traceback.
        r_br = _run_talk(["bridge", "hello"], env=env, timeout=5.0)
        assert r_br.returncode != 0
        assert "Traceback" not in r_br.stderr
        assert "Bridge send failed:" in r_br.stderr

        # jatin-status must report UNREACHABLE and exit 0 without traceback.
        r_st = _run_status(["--quiet"], env=env, timeout=5.0)
        assert r_st.returncode == 0
        assert "Traceback" not in r_st.stderr
        report = Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
        assert "- **Private Agent Bridge:** UNREACHABLE" in report


@pytest.mark.parametrize("bad_timeout", ["inf", "-inf", "nan", "1e20", "0", "-5", "abc"])
def test_non_finite_and_extreme_timeouts_never_overflow(tmp_path: Path, bad_timeout: str) -> None:
    talk_mod = _load_script_module("jatin_talk_to", TALK_BIN)
    status_mod = _load_script_module("jatin_status_to", STATUS_BIN)

    def _ok_handler(rec: dict[str, Any]):
        return 200, {"Content-Type": "application/json"}, b'{"ok":true}'

    with _MockBridgeServer(_ok_handler) as srv:
        env = _isolated_env(
            tmp_path,
            PATH="",
            JATIN_BUS_TIMEOUT=bad_timeout,
            JATIN_STATUS_HTTP_TIMEOUT=bad_timeout,
            JATIN_STATUS_CMD_TIMEOUT=bad_timeout,
            JATIN_DISPATCH_BIN=str(tmp_path / "missing"),
            JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing"),
            JATIN_TALK_BIN=str(TALK_BIN),
            JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing.py"),
        )
        Path(env["JATIN_BUS_ENV"]).write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN=tok123\n",
            encoding="utf-8",
        )

        # Verify unit-level clamping bounds too.
        old_bt = os.environ.get("JATIN_BUS_TIMEOUT")
        old_ht = os.environ.get("JATIN_STATUS_HTTP_TIMEOUT")
        old_ct = os.environ.get("JATIN_STATUS_CMD_TIMEOUT")
        os.environ["JATIN_BUS_TIMEOUT"] = bad_timeout
        os.environ["JATIN_STATUS_HTTP_TIMEOUT"] = bad_timeout
        os.environ["JATIN_STATUS_CMD_TIMEOUT"] = bad_timeout
        try:
            assert 0 < talk_mod.get_bus_timeout() <= 300.0
            assert 0 < status_mod._http_timeout() <= 300.0
            assert 0 < status_mod._effective_timeout(15.0) <= 300.0
        finally:
            for k, old in (
                ("JATIN_BUS_TIMEOUT", old_bt),
                ("JATIN_STATUS_HTTP_TIMEOUT", old_ht),
                ("JATIN_STATUS_CMD_TIMEOUT", old_ct),
            ):
                if old is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = old

        # End-to-end subprocess checks with bad timeout values never crash with OverflowError.
        r_br = _run_talk(["bridge", f"timeout-test-{bad_timeout}"], env=env, timeout=5.0)
        assert r_br.returncode == 0, f"jatin-talk bridge crashed for timeout={bad_timeout}: {r_br.stderr}"
        assert "OverflowError" not in r_br.stderr

        r_st = _run_status(["--quiet"], env=env, timeout=5.0)
        assert r_st.returncode == 0, f"jatin-status crashed for timeout={bad_timeout}: {r_st.stderr}"
        assert "OverflowError" not in r_st.stderr
        assert "LIVE" in Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")


def test_raw_non_utf8_surrogateescape_argv_env_and_filenames(tmp_path: Path) -> None:
    def _ok_handler(rec: dict[str, Any]):
        return 200, {"Content-Type": "application/json"}, b'{"ok":true}'

    with _MockBridgeServer(_ok_handler) as srv:
        base_env = _isolated_env(
            tmp_path,
            PATH="",
            JATIN_DISPATCH_BIN=str(tmp_path / "missing"),
            JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing"),
            JATIN_TALK_BIN=str(TALK_BIN),
            JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing.py"),
        )
        Path(base_env["JATIN_BUS_ENV"]).write_text(
            f"FLEET_AGENT_BUS_URL={srv.url}\nFLEET_AGENT_BUS_TOKEN=tok123\n",
            encoding="utf-8",
        )

        # Raw non-UTF8 bytes in argv for jatin-talk send & bridge.
        r_send = subprocess.run(
            [os.fsencode(sys.executable), os.fsencode(str(TALK_BIN)), b"send", b"bad-\xff-bytes"],
            env=base_env,
            capture_output=True,
            timeout=10.0,
        )
        assert r_send.returncode == 0, f"send crashed on non-UTF8 argv: {r_send.stderr!r}"
        assert b"UnicodeEncodeError" not in r_send.stderr

        r_br = subprocess.run(
            [os.fsencode(sys.executable), os.fsencode(str(TALK_BIN)), b"bridge", b"bridge-\xfe-bytes"],
            env=base_env,
            capture_output=True,
            timeout=10.0,
        )
        assert r_br.returncode == 0, f"bridge crashed on non-UTF8 argv: {r_br.stderr!r}"
        assert b"UnicodeEncodeError" not in r_br.stderr

        # Raw non-UTF8 bytes in env vars AND .log filename for jatin-status.
        runs_dir = Path(base_env["JATIN_STATUS_RUNS_DIR"])
        runs_dir.mkdir(parents=True)
        bad_log_path = os.path.join(os.fsencode(str(runs_dir)), b"job-\xff-raw.log")
        with open(bad_log_path, "wb") as f:
            f.write(b"raw log\n")

        raw_env = {os.fsencode(k): os.fsencode(v) for k, v in base_env.items()}
        raw_env[b"JATIN_AWS_PROFILE"] = b"prof-\xff-bad"
        raw_env[b"JATIN_TMUX_SESSION"] = b"sess-\xfe-bad"
        r_st = subprocess.run(
            [os.fsencode(sys.executable), os.fsencode(str(STATUS_BIN)), b"--quiet"],
            env=raw_env,
            capture_output=True,
            timeout=10.0,
        )
        assert r_st.returncode == 0, f"jatin-status crashed on non-UTF8 env: {r_st.stderr!r}"
        assert b"UnicodeEncodeError" not in r_st.stderr
        report = Path(base_env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
        assert "prof-\ufffd-bad" in report
        assert "sess-\ufffd-bad" in report


def test_symlink_and_fifo_traps_rejected_cleanly(tmp_path: Path) -> None:
    # 1. jatin-talk board as dangling symlink -> rejected, victim NOT created!
    victim = tmp_path / "outside_victim.jsonl"
    dangling_board = tmp_path / "dangling_board.jsonl"
    dangling_board.symlink_to(victim)
    env_dangling = _isolated_env(tmp_path, JATIN_TALK_BOARD=str(dangling_board))
    r1 = _run_talk(["send", "should-fail"], env=env_dangling, timeout=5.0)
    assert r1.returncode != 0
    assert "Traceback" not in r1.stderr
    assert not victim.exists(), "Dangling symlink allowed creating victim file!"
    assert _run_talk(["read"], env=env_dangling, timeout=5.0).returncode != 0

    # 2. jatin-talk board as live symlink -> rejected, target untouched!
    live_target = tmp_path / "real_target.jsonl"
    live_target.write_text("", encoding="utf-8")
    live_link = tmp_path / "live_link.jsonl"
    live_link.symlink_to(live_target)
    env_live = _isolated_env(tmp_path, JATIN_TALK_BOARD=str(live_link))
    assert _run_talk(["send", "should-fail"], env=env_live, timeout=5.0).returncode != 0
    assert live_target.read_text(encoding="utf-8") == ""

    # 3. jatin-talk board as FIFO -> rejected immediately without hanging!
    fifo_board = tmp_path / "board.fifo"
    os.mkfifo(fifo_board)
    env_fifo = _isolated_env(tmp_path, JATIN_TALK_BOARD=str(fifo_board))
    t0 = time.monotonic()
    r_fifo_send = _run_talk(["send", "no-hang"], env=env_fifo, timeout=3.0)
    r_fifo_read = _run_talk(["read"], env=env_fifo, timeout=3.0)
    assert r_fifo_send.returncode != 0
    assert r_fifo_read.returncode != 0
    assert (time.monotonic() - t0) < 2.5

    # 4. jatin-talk lock as dangling symlink or FIFO -> rejected without creating victim or hanging!
    lock_victim = tmp_path / "lock_victim"
    dangling_lock = tmp_path / "dangling.lock"
    dangling_lock.symlink_to(lock_victim)
    env_dlock = _isolated_env(tmp_path, JATIN_TALK_LOCK=str(dangling_lock))
    assert _run_talk(["send", "no-lock-follow"], env=env_dlock, timeout=3.0).returncode != 0
    assert not lock_victim.exists()

    fifo_lock = tmp_path / "lock.fifo"
    os.mkfifo(fifo_lock)
    env_flock = _isolated_env(tmp_path, JATIN_TALK_LOCK=str(fifo_lock))
    assert _run_talk(["send", "no-lock-hang"], env=env_flock, timeout=3.0).returncode != 0

    # 5. jatin-talk bridge with agent-bus.env as FIFO -> rejected without hanging!
    fifo_env = tmp_path / "bus.env.fifo"
    os.mkfifo(fifo_env)
    env_fbus = _isolated_env(tmp_path, JATIN_BUS_ENV=str(fifo_env))
    assert _run_talk(["bridge", "no-env-hang"], env=env_fbus, timeout=3.0).returncode != 0

    # 6. jatin-status out_file & lock_file as dangling symlink / live symlink / FIFO -> rejected!
    st_victim = tmp_path / "status_victim.md"
    st_dangling = tmp_path / "status_dangling.md"
    st_dangling.symlink_to(st_victim)
    env_st_d = _isolated_env(tmp_path, PATH="", JATIN_STATUS_OUT=str(st_dangling))
    assert _run_status(["--quiet"], env=env_st_d, timeout=3.0).returncode != 0
    assert not st_victim.exists()

    st_fifo_out = tmp_path / "status_out.fifo"
    os.mkfifo(st_fifo_out)
    env_st_fo = _isolated_env(tmp_path, PATH="", JATIN_STATUS_OUT=str(st_fifo_out))
    assert _run_status(["--quiet"], env=env_st_fo, timeout=3.0).returncode != 0

    st_fifo_lock = tmp_path / "status_lock.fifo"
    os.mkfifo(st_fifo_lock)
    env_st_fl = _isolated_env(tmp_path, PATH="", JATIN_STATUS_LOCK=str(st_fifo_lock))
    assert _run_status(["--quiet"], env=env_st_fl, timeout=3.0).returncode != 0

    # 7. jatin-status bus_log as FIFO -> does NOT hang, renders cleanly!
    fifo_bus_log = tmp_path / "bus.log.fifo"
    os.mkfifo(fifo_bus_log)
    env_st_fbl = _isolated_env(
        tmp_path,
        PATH="",
        JATIN_BUS_LOG=str(fifo_bus_log),
        JATIN_DISPATCH_BIN=str(tmp_path / "missing"),
        JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing"),
        JATIN_TALK_BIN=str(tmp_path / "missing"),
        JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing.py"),
    )
    r_fbl = _run_status(["--quiet"], env=env_st_fbl, timeout=5.0)
    assert r_fbl.returncode == 0
    assert "- (no messages yet)" in Path(env_st_fbl["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")


def test_talk_over_2mb_out_of_order_high_id_never_undercounts(tmp_path: Path) -> None:
    env = _isolated_env(tmp_path)
    board = Path(env["JATIN_TALK_BOARD"])

    # Line 1 has id=99999 followed by 130 large padded lines (~20KB each -> >2.6MB) with id=1..130.
    pad = "Q" * 20000
    lines = [
        '{"id": 99999, "ts": "2026-12-10T00:00:00Z", "from": "seed", "to": "all", "kind": "msg", "body": "peak"}\n'
    ]
    for i in range(1, 131):
        lines.append(
            f'{{"id": {i}, "ts": "2026-12-10T00:00:01Z", "from": "w", "to": "all", "kind": "msg", "body": "{pad}"}}\n'
        )
    board.write_bytes("".join(lines).encode("utf-8"))
    assert board.stat().st_size > 2 * 1024 * 1024

    r = _run_talk(["send", "must-be-100000"], env=env, timeout=5.0)
    assert r.returncode == 0, f"send failed: {r.stderr}"
    assert "[walkie-talkie #100000]" in r.stdout


def test_status_summarize_runs_rejects_dir_fifo_symlink_and_bounds_done_read(tmp_path: Path) -> None:
    status_mod = _load_script_module("jatin_status_runs", STATUS_BIN)
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()

    # Evil directory ending in .log must be skipped.
    (runs_dir / "evil_dir.log").mkdir()
    # FIFO ending in .log must be skipped without hanging.
    os.mkfifo(runs_dir / "pipe_job.log")
    # Symlink ending in .log must be skipped.
    real_outside = tmp_path / "outside.log"
    real_outside.write_text("outside\n", encoding="utf-8")
    (runs_dir / "sym_job.log").symlink_to(real_outside)

    # Real regular .log with a 5MB .done file (read must be bounded to 4096 bytes).
    (runs_dir / "big_done_job.log").write_text("log\n", encoding="utf-8")
    (runs_dir / "big_done_job.done").write_bytes(b"exit_code=0 " + (b"X" * (5 * 1024 * 1024)))

    # Real regular .log whose .done is a FIFO (must NOT hang).
    (runs_dir / "fifo_done_job.log").write_text("log\n", encoding="utf-8")
    os.mkfifo(runs_dir / "fifo_done_job.done")

    t0 = time.monotonic()
    lines = status_mod.summarize_runs(runs_dir)
    elapsed = time.monotonic() - t0
    assert elapsed < 2.0
    joined = "\n".join(lines)
    assert "evil_dir" not in joined
    assert "pipe_job" not in joined
    assert "sym_job" not in joined
    assert "`big_done_job`: DONE (exit_code=0 " in joined
    assert "`fifo_done_job`: DONE (invalid .done file)" in joined


@pytest.mark.parametrize(
    "bad_url_env",
    [
        "FLEET_AGENT_BUS_URL=http://:8787\nFLEET_AGENT_BUS_TOKEN=tok\n",
        "FLEET_AGENT_BUS_URL=http://127.0.0.1:8787?foo=bar\nFLEET_AGENT_BUS_TOKEN=tok\n",
        "FLEET_AGENT_BUS_URL=http://127.0.0.1:8787#frag\nFLEET_AGENT_BUS_TOKEN=tok\n",
        "FLEET_AGENT_BUS_URL=http://user:pass@127.0.0.1:8787\nFLEET_AGENT_BUS_TOKEN=tok\n",
        "FLEET_AGENT_BUS_URL=http://127.0.0.1:8787\nFLEET_AGENT_BUS_TOKEN=tok-🚀\n",
    ],
)
def test_load_bus_env_rejects_missing_host_query_fragment_userinfo_nonascii(
    tmp_path: Path, bad_url_env: str
) -> None:
    env = _isolated_env(
        tmp_path,
        PATH="",
        JATIN_DISPATCH_BIN=str(tmp_path / "missing"),
        JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing"),
        JATIN_TALK_BIN=str(tmp_path / "missing"),
        JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing.py"),
    )
    Path(env["JATIN_BUS_ENV"]).write_text(bad_url_env, encoding="utf-8")

    r_br = _run_talk(["bridge", "hello"], env=env, timeout=5.0)
    assert r_br.returncode != 0
    assert "Traceback" not in r_br.stderr
    assert "Error:" in r_br.stderr

    r_st = _run_status(["--quiet"], env=env, timeout=5.0)
    assert r_st.returncode == 0
    assert "Traceback" not in r_st.stderr
    assert "- **Private Agent Bridge:** UNREACHABLE" in Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")


# ============================================================================
# Round 3 Red-Team Regression Tests (Exact =session tmux & Cold-Cache Timeout)
# ============================================================================


def test_status_tmux_exact_session_match_prevents_prefix_hijack(tmp_path: Path) -> None:
    """Session `jatin-fleet-other` must NOT match `JATIN_TMUX_SESSION=jatin-fleet`."""
    tmux_tmp = tmp_path / "iso_tmux"
    tmux_tmp.mkdir()

    env = _isolated_env(
        tmp_path,
        PATH=CRON_MINIMAL_PATH,
        TMUX_TMPDIR=str(tmux_tmp),
        JATIN_TMUX_SESSION="jatin-fleet",
        JATIN_DISPATCH_BIN=str(tmp_path / "missing"),
        JATIN_AGY_DISPATCH_BIN=str(tmp_path / "missing"),
        JATIN_TALK_BIN=str(tmp_path / "missing"),
        JATIN_PR_RADAR_SCRIPT=str(tmp_path / "missing.py"),
    )
    env.pop("TMUX", None)

    try:
        # Start isolated tmux server with ONLY prefix-colliding session `jatin-fleet-other`.
        subprocess.run(
            ["tmux", "new-session", "-d", "-s", "jatin-fleet-other", "-n", "decoy", "sleep 30"],
            env=env,
            check=True,
            capture_output=True,
            timeout=5.0,
        )

        r1 = _run_status(["--quiet"], env=env, timeout=10.0)
        assert r1.returncode == 0, f"jatin-status failed: {r1.stderr}"
        report1 = Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
        assert "- **tmux (`jatin-fleet`):** not running" in report1
        assert "decoy" not in report1

        # Now add exact session `jatin-fleet` and verify it matches ONLY `realwin`.
        subprocess.run(
            ["tmux", "new-session", "-d", "-s", "jatin-fleet", "-n", "realwin", "sleep 30"],
            env=env,
            check=True,
            capture_output=True,
            timeout=5.0,
        )
        r2 = _run_status(["--quiet"], env=env, timeout=10.0)
        assert r2.returncode == 0, f"jatin-status failed: {r2.stderr}"
        report2 = Path(env["JATIN_STATUS_OUT"]).read_text(encoding="utf-8")
        assert "- **tmux (`jatin-fleet`):** 0:realwin" in report2
        assert "decoy" not in report2
    finally:
        subprocess.run(["tmux", "kill-server"], env=env, capture_output=True, timeout=5.0)


def test_status_agy_list_profiles_timeout_allows_cold_cache(tmp_path: Path) -> None:
    """Verify jatin-status gives jatin-agy-dispatch >= 25s default timeout for cold cache."""
    status_mod = _load_script_module("jatin_status_agy_to", STATUS_BIN)
    recorded_timeouts: list[tuple[list[str], float]] = []
    orig_run = status_mod.run

    def _spy_run(cmd: list[str], cwd: Path | None = None, timeout: float = 15.0):
        recorded_timeouts.append((cmd, timeout))
        if cmd and cmd[0].endswith("jatin-agy-dispatch"):
            return 0, "- personal | LIVE | active=0 | weekly=7% 5h=99%"
        if cmd and cmd[0].endswith("jatin-dispatch"):
            return 0, "- default | LIVE | active=0 | max_20x"
        if cmd and cmd[0] == "tmux":
            return 1, "no server"
        return 1, "stubbed"

    old_env = os.environ.copy()
    try:
        os.environ.update(_isolated_env(tmp_path))
        status_mod.run = _spy_run
        report = status_mod.build_report()
        assert "personal | LIVE" in report
    finally:
        status_mod.run = orig_run
        os.environ.clear()
        os.environ.update(old_env)

    agy_calls = [(cmd, to) for cmd, to in recorded_timeouts if cmd and cmd[0].endswith("jatin-agy-dispatch")]
    assert len(agy_calls) == 1
    assert agy_calls[0][1] >= 25.0, f"agy --list-profiles timeout too short for cold cache: {agy_calls[0][1]}"

    tmux_calls = [cmd for cmd, _ in recorded_timeouts if cmd and cmd[0] == "tmux"]
    assert len(tmux_calls) == 1
    assert "=jatin-fleet" in tmux_calls[0], f"tmux must use exact =session target: {tmux_calls[0]}"
