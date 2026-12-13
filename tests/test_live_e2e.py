"""Live end-to-end throttle and reality QA suite for Jatin's VM factory.

Verifies real live execution on dev-vm without mutating repo main,
without posting to Teammate's live fleet-agent-bus, and without burning Jatin's
low weekly agy CLI quota. Every temporary worktree, branch, tmux window, and
run artifact created by this suite is cleaned up unconditionally.
"""
from __future__ import annotations

import concurrent.futures
import fcntl
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

HOME = Path("/home/ubuntu")
BIN_DIR = HOME / "bin"
REPO = HOME / "github-repos" / "your-repo"
WT_ROOT = REPO / ".claude" / "worktrees"
RUNS_DIR = HOME / "jatin-runs"
STATUS_FILE = HOME / "jatin_daily_status.md"
WALKIE_FILE = RUNS_DIR / "walkie-talkie.jsonl"
BUS_ENV_FILE = HOME / ".config" / "fleet-tokens" / "agent-bus.env"
WT_BIN = HOME / ".sg-harness" / "bin" / "wt.py"
VENV_PYTHON = HOME / ".sg-toolchain-venv" / "bin" / "python3"
AGY_BIN = HOME / ".local" / "bin" / "agy"
AGY_PERSONAL_HOME = HOME / ".agy-profiles" / "personal"
TMUX_SESSION = "jatin-fleet"

CRON_PATH = "/home/ubuntu/.sg-toolchain-venv/bin:/usr/local/bin:/usr/bin:/bin"


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _tmux_windows() -> list[str]:
    r = _run(["tmux", "list-windows", "-t", f"={TMUX_SESSION}", "-F", "#W"], timeout=10)
    if r.returncode != 0:
        return []
    return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]


def _parse_walkie_talkie() -> list[dict]:
    if not WALKIE_FILE.exists():
        return []
    lock_file = RUNS_DIR / ".walkie-talkie.lock"
    if lock_file.is_file():
        with lock_file.open("rb") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_SH)
            try:
                raw_lines = WALKIE_FILE.read_text(encoding="utf-8").splitlines()
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    else:
        raw_lines = WALKIE_FILE.read_text(encoding="utf-8").splitlines()
    entries: list[dict] = []
    prev_id = 0
    for idx, line in enumerate(raw_lines, start=1):
        assert line.strip(), f"Blank/corrupt line {idx} in {WALKIE_FILE}"
        ev = json.loads(line)
        assert isinstance(ev, dict), f"Non-dict JSON entry at line {idx}: {ev!r}"
        ev_id = ev.get("id")
        assert isinstance(ev_id, int) and not isinstance(ev_id, bool) and ev_id > 0, (
            f"Invalid id at line {idx}: {ev!r}"
        )
        assert ev_id > prev_id, f"Non-monotonic id at line {idx}: {ev_id} <= {prev_id}"
        prev_id = ev_id
        entries.append(ev)
    return entries


def _load_bus_env() -> tuple[str, str]:
    assert BUS_ENV_FILE.is_file(), f"Missing {BUS_ENV_FILE}"
    url = ""
    token = ""
    for raw in BUS_ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key == "FLEET_AGENT_BUS_URL":
            url = val.rstrip("/")
        elif key == "FLEET_AGENT_BUS_TOKEN":
            token = val
    assert url.startswith(("http://", "https://")), f"Invalid bus URL in {BUS_ENV_FILE}: {url!r}"
    assert token, f"Missing FLEET_AGENT_BUS_TOKEN in {BUS_ENV_FILE}"
    return url, token


def _cleanup_test_slug(slug: str, win_name: str) -> None:
    """Unconditionally remove test tmux window, worktree, branch, and run files."""
    _run(["tmux", "kill-window", "-t", f"={TMUX_SESSION}:={win_name}"], timeout=10)

    wt_path = WT_ROOT / slug
    if wt_path.exists():
        rm = _run(
            [str(VENV_PYTHON), str(WT_BIN), "remove", "--repo", str(REPO), "--force", slug],
            timeout=30,
        )
        if rm.returncode != 0 or wt_path.exists():
            _run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt_path)], timeout=30)
            if wt_path.exists():
                shutil.rmtree(wt_path, ignore_errors=True)
    _run(["git", "-C", str(REPO), "worktree", "prune"], timeout=15)

    branch = f"feat/{slug}"
    check_br = _run(["git", "-C", str(REPO), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"])
    if check_br.returncode == 0:
        _run(["git", "-C", str(REPO), "branch", "-D", branch], timeout=15)

    for pattern in (f"{slug}.*", f".{slug}.*"):
        for p in RUNS_DIR.glob(pattern):
            try:
                if p.is_file() or p.is_symlink():
                    p.unlink(missing_ok=True)
            except OSError:
                pass


def _extract_leading_json(text: str) -> dict:
    decoder = json.JSONDecoder()
    obj, _ = decoder.raw_decode(text.lstrip())
    assert isinstance(obj, dict), f"Expected JSON object, got {type(obj).__name__}"
    return obj


def _parse_done_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for tok in text.strip().split():
        if "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# 1. Cron-Environment Live Test
# ---------------------------------------------------------------------------


def test_cron_env_jatin_status_live() -> None:
    """Run jatin-status with exact minimal cron PATH and verify live cockpit output."""
    cron_env = {
        "PATH": CRON_PATH,
        "HOME": str(HOME),
        "USER": "ubuntu",
        "LOGNAME": "ubuntu",
        "SHELL": "/bin/sh",
    }

    t0 = time.time()
    result: subprocess.CompletedProcess[str] | None = None
    # Retry briefly if the 5-minute system cron holds the overlap lock at this exact instant.
    for _ in range(4):
        result = _run([str(BIN_DIR / "jatin-status")], env=cron_env, timeout=60)
        assert result.returncode == 0, f"jatin-status failed: rc={result.returncode}\n{result.stderr}"
        if result.stdout.strip() and STATUS_FILE.exists() and STATUS_FILE.stat().st_mtime >= t0 - 1.0:
            break
        time.sleep(2.0)

    assert result is not None
    assert STATUS_FILE.is_file(), f"Missing {STATUS_FILE}"
    assert STATUS_FILE.stat().st_mtime >= t0 - 1.0, "jatin_daily_status.md was not freshly updated"

    content = STATUS_FILE.read_text(encoding="utf-8")
    assert "\u2014" not in content, "Em dash found in jatin_daily_status.md"
    assert "Traceback (most recent call last)" not in content
    assert "# Jatin Live Cockpit (" in content
    assert "**Private Agent Bridge:** LIVE" in content, f"Bridge not LIVE:\n{content}"
    assert "**AWS:** LIVE" in content or "**AWS SSO (`JatinVideoQA`):** LIVE" in content, (
        f"AWS not LIVE:\n{content}"
    )
    assert re.search(r"-\s+default\s+\|\s+LIVE\s+\|.*max_20x", content), (
        f"Claude max_20x default profile not LIVE:\n{content}"
    )
    assert re.search(r"-\s+personal\s+\|\s+LIVE\s+\|", content), (
        f"Antigravity personal profile not LIVE:\n{content}"
    )


# ---------------------------------------------------------------------------
# 2. Real Parallel Claude Code Throttle Test (2 Simultaneous Live Workers)
# ---------------------------------------------------------------------------


def test_parallel_claude_workers_live() -> None:
    """Dispatch 2 simultaneous live Claude Code workers via jatin-auto scout --run.

    Verifies parallel worktree execution, intact tricky prompt characters
    ($HOME, single/double quotes, backticks, newlines), exit_code=0 in .done,
    walkie-talkie [start] + worker check-in + [done], tmux auto-close, clean
    repo main, and 100% cleanup with zero leftovers.
    """
    run_id = uuid.uuid4().hex[:5]
    slug_a = f"e2e-thra-{run_id}"
    slug_b = f"e2e-thrb-{run_id}"
    win_a = f"cc-{slug_a}"
    win_b = f"cc-{slug_b}"

    token_a = f"E2E_LIVE_A_{run_id}"
    token_b = f"E2E_LIVE_B_{run_id}"

    repo_head_before = _run(["git", "-C", str(REPO), "rev-parse", "HEAD"]).stdout.strip()
    tracked_before = _run(["git", "-C", str(REPO), "status", "--short", "--untracked-files=no"]).stdout.strip()
    assert tracked_before == "", f"Repo main has dirty tracked files before test:\n{tracked_before}"

    baseline_entries = _parse_walkie_talkie()
    baseline_max_id = baseline_entries[-1]["id"] if baseline_entries else 0

    def _build_prompt(slug: str, token: str) -> str:
        return (
            f"Read-only live E2E check ({token}). Do NOT edit, create, or delete any files.\n"
            f"Prompt escaping check line: $HOME 'single-quoted' \"double-quoted\" `echo_backtick` $(echo NO_SUBSHELL)\n"
            f"Do these 3 steps and nothing else:\n"
            f"1. Run `git rev-parse --short HEAD` to obtain the short commit hash (SHA).\n"
            f"2. Run `jatin-talk send --from worker-{slug} --to all --kind e2e-check \"{token} sha=<SHA>\"` with the real SHA.\n"
            f"3. Reply with `OK <SHA>` on line 1, and on line 2 echo this exact literal check string unchanged: "
            f"$HOME 'single-quoted' \"double-quoted\" `echo_backtick`"
        )

    prompt_a = _build_prompt(slug_a, token_a)
    prompt_b = _build_prompt(slug_b, token_b)

    def _dispatch(slug: str, prompt: str) -> tuple[float, subprocess.CompletedProcess[str]]:
        t_start = time.time()
        res = _run(
            [str(BIN_DIR / "jatin-auto"), "scout", "--run", slug, prompt],
            timeout=90,
        )
        return time.time() - t_start, res

    try:
        t_dispatch_start = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(_dispatch, slug_a, prompt_a)
            fut_b = pool.submit(_dispatch, slug_b, prompt_b)
            dt_a, res_a = fut_a.result()
            dt_b, res_b = fut_b.result()

        assert res_a.returncode == 0, f"Dispatch A failed ({dt_a:.2f}s):\nSTDOUT:\n{res_a.stdout}\nSTDERR:\n{res_a.stderr}"
        assert res_b.returncode == 0, f"Dispatch B failed ({dt_b:.2f}s):\nSTDOUT:\n{res_b.stdout}\nSTDERR:\n{res_b.stderr}"

        route_a = _extract_leading_json(res_a.stdout)
        route_b = _extract_leading_json(res_b.stdout)
        assert route_a.get("engine") == "claude", f"Expected claude route for A, got: {route_a}"
        assert route_b.get("engine") == "claude", f"Expected claude route for B, got: {route_b}"

        wt_a = WT_ROOT / slug_a
        wt_b = WT_ROOT / slug_b
        assert wt_a.is_dir() and wt_b.is_dir(), f"Missing worktrees: A={wt_a.exists()} B={wt_b.exists()}"
        assert wt_a.resolve() != wt_b.resolve()

        expected_sha_a = _run(["git", "-C", str(wt_a), "rev-parse", "--short", "HEAD"]).stdout.strip()
        expected_sha_b = _run(["git", "-C", str(wt_b), "rev-parse", "--short", "HEAD"]).stdout.strip()
        assert expected_sha_a and expected_sha_b

        # Verify prompt files preserve tricky characters verbatim with 0600 permissions.
        for slug, expected_prompt in ((slug_a, prompt_a), (slug_b, prompt_b)):
            pfile = RUNS_DIR / f"{slug}.prompt"
            assert pfile.is_file(), f"Missing prompt file {pfile}"
            assert stat.S_IMODE(pfile.stat().st_mode) == 0o600, f"Expected 0600 on {pfile}"
            ptext = pfile.read_text(encoding="utf-8")
            assert expected_prompt in ptext, f"Prompt corrupted in {pfile}:\n{ptext}"
            assert "$HOME 'single-quoted' \"double-quoted\" `echo_backtick` $(echo NO_SUBSHELL)" in ptext
            assert "\nPrompt escaping check line:" in ptext

        done_a = RUNS_DIR / f"{slug_a}.done"
        done_b = RUNS_DIR / f"{slug_b}.done"
        log_a = RUNS_DIR / f"{slug_a}.log"
        log_b = RUNS_DIR / f"{slug_b}.log"

        saw_both_windows_concurrent = False
        done_time_a: float | None = None
        done_time_b: float | None = None
        deadline = time.time() + 240.0

        while time.time() < deadline:
            wins = set(_tmux_windows())
            if win_a in wins and win_b in wins:
                saw_both_windows_concurrent = True
            if done_a.exists() and done_time_a is None:
                done_time_a = time.time()
            if done_b.exists() and done_time_b is None:
                done_time_b = time.time()
            if done_time_a is not None and done_time_b is not None:
                break
            time.sleep(0.5)

        assert done_a.exists(), (
            f"Worker A timed out waiting for {done_a}. "
            f"Log tail:\n{log_a.read_text(encoding='utf-8', errors='replace')[-1000:] if log_a.exists() else '(no log)'}"
        )
        assert done_b.exists(), (
            f"Worker B timed out waiting for {done_b}. "
            f"Log tail:\n{log_b.read_text(encoding='utf-8', errors='replace')[-1000:] if log_b.exists() else '(no log)'}"
        )

        # Wait briefly for tmux windows to auto-close after runner exits.
        close_deadline = time.time() + 15.0
        while time.time() < close_deadline:
            wins = set(_tmux_windows())
            if win_a not in wins and win_b not in wins:
                break
            time.sleep(0.3)

        remaining_wins = set(_tmux_windows())
        assert win_a not in remaining_wins, f"tmux window {win_a} did not auto-close"
        assert win_b not in remaining_wins, f"tmux window {win_b} did not auto-close"

        # Verify both ran simultaneously (concurrent tmux windows OR overlapping intervals).
        meta_a = json.loads((RUNS_DIR / f"{slug_a}.meta.json").read_text(encoding="utf-8"))
        meta_b = json.loads((RUNS_DIR / f"{slug_b}.meta.json").read_text(encoding="utf-8"))
        assert meta_a["port"] != meta_b["port"] or slug_a != slug_b
        assert saw_both_windows_concurrent or (
            done_time_a is not None
            and done_time_b is not None
            and min(done_time_a, done_time_b) >= t_dispatch_start + min(dt_a, dt_b)
        ), "Expected both workers to execute concurrently"

        # Verify exit_code=0 in both .done files.
        kv_a = _parse_done_kv(done_a.read_text(encoding="utf-8"))
        kv_b = _parse_done_kv(done_b.read_text(encoding="utf-8"))
        log_text_a = log_a.read_text(encoding="utf-8", errors="replace")
        log_text_b = log_b.read_text(encoding="utf-8", errors="replace")

        assert kv_a.get("exit_code") == "0", f"Worker A failed: {kv_a}\nLOG:\n{log_text_a}"
        assert kv_b.get("exit_code") == "0", f"Worker B failed: {kv_b}\nLOG:\n{log_text_b}"

        # Verify both worker logs show OK, HEAD SHA, and unexpanded tricky characters.
        for label, log_text, sha in (("A", log_text_a, expected_sha_a), ("B", log_text_b, expected_sha_b)):
            assert "OK" in log_text, f"Worker {label} log missing OK:\n{log_text}"
            assert sha in log_text, f"Worker {label} log missing HEAD sha {sha}:\n{log_text}"
            assert "$HOME" in log_text, f"Worker {label} did not preserve literal $HOME:\n{log_text}"
            assert "'single-quoted'" in log_text, f"Worker {label} lost single quotes:\n{log_text}"
            assert '"double-quoted"' in log_text, f"Worker {label} lost double quotes:\n{log_text}"
            assert "`echo_backtick`" in log_text, f"Worker {label} lost backticks:\n{log_text}"

        # Verify walkie-talkie.jsonl integrity and [start] + worker check-in + [done] messages.
        all_entries = _parse_walkie_talkie()
        new_entries = [e for e in all_entries if e["id"] > baseline_max_id]

        for label, slug, route, token, sha in (
            ("A", slug_a, route_a, token_a, expected_sha_a),
            ("B", slug_b, route_b, token_b, expected_sha_b),
        ):
            agent_id = f"claude:{route['profile']}:{slug}"
            starts = [e for e in new_entries if e.get("from") == agent_id and e.get("kind") == "start"]
            dones = [
                e
                for e in new_entries
                if e.get("from") == agent_id and e.get("kind") == "done" and "rc=0" in str(e.get("body", ""))
            ]
            worker_msgs = [
                e
                for e in new_entries
                if token in str(e.get("body", "")) and sha in str(e.get("body", ""))
            ]
            assert starts, f"Missing [start] on walkie-talkie for worker {label} ({agent_id})"
            assert dones, f"Missing [done] rc=0 on walkie-talkie for worker {label} ({agent_id})"
            assert worker_msgs, (
                f"Worker {label} did not post check-in message with {token} and {sha} to jatin-talk!\n"
                f"New walkie-talkie entries: {new_entries}\n"
                f"Worker {label} log:\n{log_text_a if label == 'A' else log_text_b}"
            )

        # Verify neither worktree nor repo main was dirtied.
        assert _run(["git", "-C", str(wt_a), "status", "--short"]).stdout.strip() == ""
        assert _run(["git", "-C", str(wt_b), "status", "--short"]).stdout.strip() == ""
        assert _run(["git", "-C", str(REPO), "rev-parse", "HEAD"]).stdout.strip() == repo_head_before
        assert _run(["git", "-C", str(REPO), "status", "--short", "--untracked-files=no"]).stdout.strip() == ""
    finally:
        _cleanup_test_slug(slug_a, win_a)
        _cleanup_test_slug(slug_b, win_b)

    # Verify spotless cleanup after finally block.
    wt_list = _run(["git", "-C", str(REPO), "worktree", "list"]).stdout
    assert slug_a not in wt_list and slug_b not in wt_list, f"Leaked worktree in git worktree list:\n{wt_list}"
    branches = _run(["git", "-C", str(REPO), "branch", "--list", f"feat/{slug_a}", f"feat/{slug_b}"]).stdout.strip()
    assert branches == "", f"Leaked test branches:\n{branches}"
    wins_after = set(_tmux_windows())
    assert win_a not in wins_after and win_b not in wins_after, f"Leaked tmux windows: {wins_after}"
    for slug in (slug_a, slug_b):
        leftovers = list(RUNS_DIR.glob(f"{slug}.*")) + list(RUNS_DIR.glob(f".{slug}.*"))
        assert not leftovers, f"Leaked files in {RUNS_DIR}: {leftovers}"


# ---------------------------------------------------------------------------
# 3. Real Live Subsystem Health Checks
# ---------------------------------------------------------------------------


def test_gh_auth_and_rate_limit_live() -> None:
    """Verify gh CLI authentication and live GitHub API rate limit."""
    auth = _run(["gh", "auth", "status"], timeout=15)
    assert auth.returncode == 0, f"gh auth status failed:\n{auth.stdout}\n{auth.stderr}"
    assert "jeeevan11" in (auth.stdout + auth.stderr)

    rl = _run(["gh", "api", "rate_limit"], timeout=15)
    assert rl.returncode == 0, f"gh api rate_limit failed:\n{rl.stderr}"
    data = json.loads(rl.stdout)
    core = data["resources"]["core"]
    assert core["limit"] > 0 and core["remaining"] > 0, f"Exhausted GitHub core rate limit: {core}"


def test_aws_sso_and_s3_sandbox_live() -> None:
    """Verify live EC2 IAM / AWS credentials and S3 bucket access."""
    sts = _run(["aws", "sts", "get-caller-identity"], timeout=20)
    assert sts.returncode == 0, f"AWS STS failed:\n{sts.stderr}"
    ident = json.loads(sts.stdout)
    assert ident.get("Account") and ident.get("Arn"), f"Unexpected STS response: {ident}"

    s3 = _run(
        [
            "aws",
            "s3",
            "ls",
            "s3://sg-private-edit-gpu-956966432891-us-east-2/",
        ],
        timeout=20,
    )
    assert s3.returncode == 0, f"AWS S3 bucket listing failed:\n{s3.stderr}"


def test_agent_bus_readonly_health_and_leases_live() -> None:
    """Strictly read-only GET /health and GET /leases checks against fleet-agent-bus."""
    url, token = _load_bus_env()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    for path in ("/health", "/leases"):
        req = urllib.request.Request(
            f"{url}{path}",
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        with opener.open(req, timeout=8) as resp:
            assert resp.status == 200, f"Bus {path} returned HTTP {resp.status}"
            body = json.loads(resp.read(65536).decode("utf-8"))
        assert body.get("ok") is True, f"Bus {path} not ok: {body}"
        if path == "/health":
            assert body.get("service") == "fleet-agent-bus"
        else:
            assert isinstance(body.get("leases"), list)


def test_agy_profile_auth_and_zero_quota_burn_dry_runs() -> None:
    """Verify agy personal login, profile listing, and router dry-runs without burning quota."""
    env = os.environ.copy()
    env["HOME"] = str(AGY_PERSONAL_HOME)
    st = _run([str(AGY_BIN), "login", "--status"], env=env, timeout=15)
    assert st.returncode == 0, f"agy personal login --status failed:\n{st.stdout}\n{st.stderr}"
    assert "Signed in" in (st.stdout + st.stderr)

    lst = _run([str(BIN_DIR / "jatin-agy-dispatch"), "--list-profiles"], timeout=25)
    assert lst.returncode == 0, f"jatin-agy-dispatch --list-profiles failed:\n{lst.stderr}"
    assert re.search(r"-\s+personal\s+\|\s+LIVE\s+\|", lst.stdout), f"personal not LIVE:\n{lst.stdout}"

    dry_agy = _run(
        [str(BIN_DIR / "jatin-agy-dispatch"), "--dry-run", "e2e-agy-dry", "Verify dry run only"],
        timeout=25,
    )
    assert dry_agy.returncode == 0, f"jatin-agy-dispatch --dry-run failed:\n{dry_agy.stderr}"
    assert re.search(r"\[DRY-RUN\] profile\s+:\s+(?:personal|seo|spam365)\b", dry_agy.stdout), dry_agy.stdout
    assert not (WT_ROOT / "agy-e2e-agy-dry").exists()

    for args in (
        ["scout", "--dry-run"],
        ["standard", "--dry-run"],
        ["hard", "--dry-run"],
        ["verify", "--built-by", "claude", "--dry-run"],
        ["verify", "--built-by", "agy", "--dry-run"],
        ["visual", "--dry-run"],
        ["fanout", "--dry-run"],
    ):
        r = _run([str(BIN_DIR / "jatin-auto"), *args], timeout=25)
        assert r.returncode == 0, f"jatin-auto {args} failed:\n{r.stderr}"
        dec = json.loads(r.stdout)
        assert dec.get("engine") in ("claude", "agy", "antigravity-desktop"), f"Bad decision: {dec}"
        assert dec.get("reason"), f"Missing reason in {dec}"


def test_crontab_syntax_and_executables() -> None:
    """Verify user crontab has valid 5-field schedules and executable script targets."""
    cr = _run(["crontab", "-l"], timeout=10)
    assert cr.returncode == 0, f"crontab -l failed:\n{cr.stderr}"
    active_lines = [
        ln.strip()
        for ln in cr.stdout.splitlines()
        if ln.strip() and not ln.strip().startswith("#") and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", ln.strip())
    ]
    assert len(active_lines) >= 2, f"Expected at least 2 cron entries, got:\n{cr.stdout}"

    cron_field_re = re.compile(
        r"^(\*(/[1-9][0-9]*)?|[0-9]+(-[0-9]+)?(/[1-9][0-9]*)?(,[0-9]+(-[0-9]+)?(/[1-9][0-9]*)?)*)$"
    )
    cron_special_re = re.compile(r"^@(?:reboot|yearly|annually|monthly|weekly|daily|midnight|hourly)$")
    found_status = False
    found_wt_gc = False

    for line in active_lines:
        if line.startswith("@"):
            parts = line.split(None, 1)
            assert len(parts) == 2, f"Malformed @special cron entry: {line!r}"
            assert cron_special_re.match(parts[0]), f"Invalid cron special schedule {parts[0]!r} in {line!r}"
            cmd_str = parts[1]
        else:
            parts = line.split(None, 5)
            assert len(parts) == 6, f"Malformed cron entry (expected 5 schedule fields + cmd): {line!r}"
            for field in parts[:5]:
                assert cron_field_re.match(field), f"Invalid cron schedule field {field!r} in {line!r}"
            cmd_str = parts[5]
        if str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-status" in cmd_str:
            found_status = True
        if "/home/ubuntu/.sg-harness/bin/wt.py" in cmd_str:
            found_wt_gc = True

        # Verify every referenced absolute binary/script path inside /home/ubuntu exists.
        for tok in shlex.split(cmd_str):
            if "=" in tok and not tok.startswith("/"):
                continue
            if tok.startswith((str(Path(__file__).resolve().parent.parent / "bin") + "/", "/home/ubuntu/.sg-toolchain-venv/bin/", "/home/ubuntu/.sg-harness/bin/")):
                target = Path(tok)
                assert target.exists(), f"Cron target missing: {target}"
                assert os.access(target, os.X_OK), f"Cron target not executable: {target}"

    assert found_status, f"Missing jatin-status cron job in:\n{cr.stdout}"
    assert found_wt_gc, f"Missing wt.py gc cron job in:\n{cr.stdout}"


def test_repo_clean_and_no_em_dashes() -> None:
    """Verify repo main has zero tracked edits, no leaked e2e artifacts, and zero em dashes."""
    st = _run(["git", "-C", str(REPO), "status", "--short", "--untracked-files=no"], timeout=15)
    assert st.returncode == 0
    assert st.stdout.strip() == "", f"your-repo main has dirty tracked files:\n{st.stdout}"

    wt_list = _run(["git", "-C", str(REPO), "worktree", "list"], timeout=15).stdout
    assert "e2e-thr" not in wt_list, f"Leaked e2e worktrees found:\n{wt_list}"

    leaked_branches = _run(["git", "-C", str(REPO), "branch", "--list", "feat/e2e-thr*"]).stdout.strip()
    assert leaked_branches == "", f"Leaked e2e branches found:\n{leaked_branches}"

    leaked_wins = [w for w in _tmux_windows() if "e2e-thr" in w]
    assert not leaked_wins, f"Leaked e2e tmux windows: {leaked_wins}"

    files_to_check = [
        BIN_DIR / "jatin-talk",
        BIN_DIR / "jatin-status",
        BIN_DIR / "jatin-dispatch",
        BIN_DIR / "jatin-agy-dispatch",
        BIN_DIR / "jatin-auto",
        HOME / "jatin_ai_router_guide.md",
        Path(__file__),
    ]
    for path in files_to_check:
        assert path.is_file(), f"Missing expected file: {path}"
        assert "\u2014" not in path.read_text(encoding="utf-8"), f"Em dash found in {path}"
