"""Comprehensive offline chaos & hardening test suite for jatin-dispatch and jatin-agy-dispatch.

Runs 100% offline with fake CLI binaries and isolated temp tmux sockets (`tmux -L`).
Never burns paid Claude/Antigravity quota, never touches real `jatin-fleet` tmux,
never touches `/home/ubuntu/github-repos/your-repo`, and never mutates `/home/ubuntu/.gemini`.
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import py_compile
import stat
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

CLAUDE_DISPATCH = Path(str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-dispatch")
AGY_DISPATCH = Path(str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-agy-dispatch")
THIS_TEST = Path(__file__).resolve()


def load_script_module(path: Path, mod_name: str):
    loader = importlib.machinery.SourceFileLoader(mod_name, str(path))
    spec = importlib.util.spec_from_loader(mod_name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cc_mod():
    return load_script_module(CLAUDE_DISPATCH, "jatin_dispatch_mod")


@pytest.fixture(scope="module")
def agy_mod():
    return load_script_module(AGY_DISPATCH, "jatin_agy_dispatch_mod")


def make_exe(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def wait_for_file(path: Path, timeout_s: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return path.exists()


def kill_tmux_socket(sock: str) -> None:
    subprocess.run(
        ["tmux", "-L", sock, "kill-server"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=5,
    )
    sock_file = Path(f"/tmp/tmux-{os.getuid()}") / sock
    sock_file.unlink(missing_ok=True)


@pytest.fixture
def isolated_env(tmp_path: Path):
    """Build a 100% isolated sandbox for both dispatchers with fake CLIs and an isolated tmux socket."""
    sock = f"jatin-test-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    real_home = tmp_path / "real_home"
    real_home.mkdir()
    # Populate realistic read-only items in fake REAL_HOME
    (real_home / ".ssh").mkdir()
    (real_home / ".gitconfig").write_text("[user]\n\tname = Test\n", encoding="utf-8")
    (real_home / ".aws").mkdir()
    (real_home / ".config" / "gh").mkdir(parents=True)
    (real_home / ".config" / "fleet-tokens").mkdir(parents=True)
    (real_home / ".gemini" / "config" / "skills").mkdir(parents=True)
    (real_home / ".gemini" / "config" / "hooks.json").write_text("{}", encoding="utf-8")
    (real_home / ".gemini" / "sentinel.txt").write_text("do-not-touch", encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir()
    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    log_dir = tmp_path / "runs"
    cc_default = tmp_path / "claude_default"
    cc_default.mkdir()
    (cc_default / "settings.json").write_text("{}", encoding="utf-8")
    cc_profiles = tmp_path / "claude_profiles"
    cc_profiles.mkdir()
    agy_profiles = tmp_path / "agy_profiles"
    agy_profiles.mkdir()
    (agy_profiles / "personal").mkdir()
    (agy_profiles / "personal" / "profile.json").write_text(
        json.dumps({"name": "personal", "email": "p@example.com"}),
        encoding="utf-8",
    )

    capture_dir = tmp_path / "capture"
    capture_dir.mkdir()
    talk_log = capture_dir / "talk.jsonl"

    fake_talk = make_exe(
        tmp_path / "bin" / "fake-talk",
        f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with Path({str(talk_log)!r}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"argv": sys.argv[1:], "home": os.environ.get("HOME", "")}}) + "\\n")
""",
    )

    fake_wt = make_exe(
        tmp_path / "bin" / "fake-wt.py",
        f"""#!/usr/bin/env python3
import os, sys
from pathlib import Path
if os.environ.get("FAKE_WT_FAIL") == "1":
    print("simulated wt.py git failure", file=sys.stderr)
    raise SystemExit(7)
if os.environ.get("FAKE_WT_NO_DIR") == "1":
    print("pretended ok without mkdir")
    raise SystemExit(0)
slug = sys.argv[2]
target = Path({str(wt_root)!r}) / slug
target.mkdir(parents=True, exist_ok=True)
print(f"Created worktree: {{target}}")
""",
    )

    fake_claude = make_exe(
        tmp_path / "bin" / "fake-claude",
        f"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["auth", "status"]:
    cfg = os.environ.get("CLAUDE_CONFIG_DIR", "")
    if os.environ.get("FAKE_CLAUDE_LOGGED_OUT") == "1":
        print(json.dumps({{"loggedIn": False}}))
        raise SystemExit(0)
    print(json.dumps({{"loggedIn": True, "email": "test@example.com", "planTier": "max_20x", "cfg": cfg}}))
    raise SystemExit(0)
sleep_s = float(os.environ.get("FAKE_WORKER_SLEEP", "0"))
if sleep_s > 0:
    time.sleep(sleep_s)
prompt_stdin = sys.stdin.read()
rec = {{
    "argv": args,
    "stdin": prompt_stdin,
    "env": {{
        "JATIN_AGENT_ID": os.environ.get("JATIN_AGENT_ID"),
        "JATIN_CLAUDE_PROFILE": os.environ.get("JATIN_CLAUDE_PROFILE"),
        "PORT": os.environ.get("PORT"),
        "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR"),
    }},
}}
out_file = Path({str(capture_dir)!r}) / f"claude-{{os.environ.get('JATIN_AGENT_ID', 'unknown').replace(':', '_')}}.json"
out_file.write_text(json.dumps(rec), encoding="utf-8")
print("fake-claude-ok")
raise SystemExit(int(os.environ.get("FAKE_WORKER_RC", "0")))
""",
    )

    fake_agy = make_exe(
        tmp_path / "bin" / "fake-agy",
        f"""#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    if os.environ.get("FAKE_AGY_LOGGED_OUT") == "1":
        print("not logged in", file=sys.stderr)
        raise SystemExit(1)
    print("Signed in as test@example.com")
    raise SystemExit(0)
if "-p" in args and "/usage" in args:
    usage_sleep = float(os.environ.get("FAKE_USAGE_SLEEP", "0"))
    if usage_sleep > 0:
        time.sleep(usage_sleep)
    if os.environ.get("FAKE_USAGE_GARBAGE") == "1":
        print("unexpected garbage without numbers")
        raise SystemExit(0)
    w = os.environ.get("FAKE_USAGE_WEEKLY", "82")
    f = os.environ.get("FAKE_USAGE_FIVEH", "95")
    print(f"Gemini Models | Weekly Limit Remaining: {{w}}%")
    print(f"Gemini Models | Five Hour Limit Remaining: {{f}}%")
    raise SystemExit(0)
sleep_s = float(os.environ.get("FAKE_WORKER_SLEEP", "0"))
if sleep_s > 0:
    time.sleep(sleep_s)
p_val = None
for a in args:
    if a.startswith("-p="):
        p_val = a[3:]
rec = {{
    "argv": args,
    "prompt": p_val,
    "env": {{
        "JATIN_AGENT_ID": os.environ.get("JATIN_AGENT_ID"),
        "JATIN_AGY_PROFILE": os.environ.get("JATIN_AGY_PROFILE"),
        "HOME": os.environ.get("HOME"),
        "PORT": os.environ.get("PORT"),
    }},
}}
out_file = Path({str(capture_dir)!r}) / f"agy-{{os.environ.get('JATIN_AGENT_ID', 'unknown').replace(':', '_')}}.json"
out_file.write_text(json.dumps(rec), encoding="utf-8")
print("fake-agy-ok")
raise SystemExit(int(os.environ.get("FAKE_WORKER_RC", "0")))
""",
    )

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(real_home),
            "JATIN_REAL_HOME": str(real_home),
            "JATIN_REPO": str(repo),
            "JATIN_WT_ROOT": str(wt_root),
            "JATIN_LOG_DIR": str(log_dir),
            "JATIN_DEFAULT_CLAUDE_DIR": str(cc_default),
            "JATIN_CLAUDE_PROFILES": str(cc_profiles),
            "JATIN_AGY_PROFILES": str(agy_profiles),
            "JATIN_CLAUDE_BIN": str(fake_claude),
            "JATIN_AGY_BIN": str(fake_agy),
            "JATIN_TALK_BIN": str(fake_talk),
            "JATIN_WT_BIN": str(fake_wt),
            "JATIN_TMUX_SESSION": "jatin-test",
            "JATIN_TMUX_SOCKET": sock,
            "JATIN_AGY_QUOTA_TIMEOUT": "2",
        }
    )

    try:
        yield {
            "env": env,
            "sock": sock,
            "tmp_path": tmp_path,
            "real_home": real_home,
            "repo": repo,
            "wt_root": wt_root,
            "log_dir": log_dir,
            "cc_profiles": cc_profiles,
            "agy_profiles": agy_profiles,
            "capture_dir": capture_dir,
            "talk_log": talk_log,
            "fake_claude": fake_claude,
            "fake_agy": fake_agy,
            "fake_talk": fake_talk,
            "fake_wt": fake_wt,
        }
    finally:
        kill_tmux_socket(sock)


def run_cli(script: Path, args: list[str], env: dict[str, str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(script), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# 1. Static Hygiene & Exact Installed CLI Flag Verification
# ---------------------------------------------------------------------------


def test_zero_em_dashes_and_executable_and_syntax():
    for path in (CLAUDE_DISPATCH, AGY_DISPATCH, THIS_TEST):
        text = path.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Found forbidden em dash U+2014 in {path}"
    for script in (CLAUDE_DISPATCH, AGY_DISPATCH):
        assert os.access(script, os.X_OK), f"{script} must be executable"
        py_compile.compile(str(script), doraise=True)


def test_real_installed_claude_and_agy_cli_flags_valid():
    r_cc = subprocess.run(["claude", "--help"], capture_output=True, text=True, timeout=10)
    assert r_cc.returncode == 0
    for flag in (
        "-p, --print",
        "--effort",
        "--model",
        "--fallback-model",
        "--strict-mcp-config",
        "--mcp-config",
        "--permission-mode",
        "--allowedTools",
    ):
        assert flag in r_cc.stdout, f"Missing expected claude flag {flag}"
    for lvl in ("low", "medium", "high", "xhigh", "max"):
        assert lvl in r_cc.stdout

    r_cc_auth = subprocess.run(["claude", "auth", "login", "--help"], capture_output=True, text=True, timeout=10)
    assert r_cc_auth.returncode == 0
    assert "--claudeai" in r_cc_auth.stdout
    assert "--console" in r_cc_auth.stdout

    agy_bin = "/home/ubuntu/.local/bin/agy"
    r_agy = subprocess.run([agy_bin, "--help"], capture_output=True, text=True, timeout=10)
    assert r_agy.returncode == 0
    agy_help = r_agy.stdout + r_agy.stderr
    for flag in ("-p", "--model", "--mode", "--effort", "--print-timeout"):
        assert flag in agy_help, f"Missing expected agy flag {flag}"
    for val in ("accept-edits", "auto", "plan", "none|low|medium|high|xhigh|max"):
        assert val in agy_help

    r_agy_login = subprocess.run([agy_bin, "help", "login"], capture_output=True, text=True, timeout=10)
    assert r_agy_login.returncode == 0
    agy_login_help = r_agy_login.stdout + r_agy_login.stderr
    assert "--status" in agy_login_help
    assert "--no-browser" in agy_login_help


# ---------------------------------------------------------------------------
# 2. Slug Injection, Traversal, Collisions & Containment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script_name", ["claude", "agy"])
@pytest.mark.parametrize(
    "bad_slug",
    [
        "../../../etc/passwd",
        "/etc/passwd",
        "foo/../../bar",
        "foo\\bar",
        "foo; rm -rf /",
        "$(touch /tmp/pwn)",
        "`whoami`",
        "foo | bar",
        "foo && bar",
        "foo\nbar",
        "---",
        "...",
        "   ",
        "",
        "🚀🔥💯",
    ],
)
def test_dangerous_and_empty_slugs_rejected(isolated_env, script_name: str, bad_slug: str):
    script = CLAUDE_DISPATCH if script_name == "claude" else AGY_DISPATCH
    r = run_cli(script, ["--dry-run", "--", bad_slug, "safe prompt"], isolated_env["env"])
    assert r.returncode == 2, f"Expected rc=2 for {bad_slug!r}, got {r.returncode}: {r.stdout} {r.stderr}"


def test_slug_unicode_spaces_and_200_char_collisions(cc_mod, agy_mod):
    for mod in (cc_mod, agy_mod):
        assert mod.sanitize_slug("Fix Café Bug 🚀") == "fix-cafe-bug"
        assert mod.sanitize_slug("  my   spaced   task  ") == "my-spaced-task"

        long_a = "a" * 200 + "-alpha"
        long_b = "a" * 200 + "-beta"
        sa = mod.sanitize_slug(long_a)
        sb = mod.sanitize_slug(long_b)
        assert len(sa) <= 32 and len(sb) <= 32
        assert not sa.endswith("-") and not sb.endswith("-")
        assert sa != sb

        # 18-char prefix collision on tmux window name
        c1 = mod.sanitize_slug("feature-relight-v2-alpha")
        c2 = mod.sanitize_slug("feature-relight-v2-beta")
        assert c1[:18] == c2[:18]
        w1 = mod.make_window_name(c1)
        w2 = mod.make_window_name(c2)
        assert w1 != w2, f"Window names collided: {w1} == {w2}"
        assert len(w1) <= 22 and len(w2) <= 22

        # Short slugs stay clean and readable
        short = mod.sanitize_slug("studio-sample")
        assert mod.make_window_name(short).endswith("-studio-sample")


def test_profile_name_sanitization_and_reserved_names(cc_mod, agy_mod):
    for bad in ("", "   ", "---", "../evil", "work;id", "auto", "a/b", "a\\b"):
        with pytest.raises(ValueError):
            cc_mod.sanitize_profile_name(bad)
        with pytest.raises(ValueError):
            agy_mod.sanitize_profile_name(bad)
    with pytest.raises(ValueError):
        cc_mod.sanitize_profile_name("default")
    assert cc_mod.sanitize_profile_name("work2") == "work2"
    assert agy_mod.sanitize_profile_name("personal_2") == "personal_2"


def test_symlink_planting_outside_log_dir_blocked(isolated_env):
    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    outside = isolated_env["tmp_path"] / "outside_secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (log_dir / "sneaky.prompt").symlink_to(outside)

    r = run_cli(CLAUDE_DISPATCH, ["sneaky", "hello", "--dry-run"], isolated_env["env"])
    assert r.returncode == 2
    assert "outside" in r.stderr.lower()
    assert outside.read_text(encoding="utf-8") == "secret"


# ---------------------------------------------------------------------------
# 3. Prompt Injection, Special Characters, Chmod-600 File & Real Isolated Tmux
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script_name", ["claude", "agy"])
def test_prompt_injection_and_special_chars_verbatim_over_real_tmux(isolated_env, script_name: str):
    pwn_dir = isolated_env["tmp_path"] / "pwn_check"
    pwn_dir.mkdir(exist_ok=True)
    pwn1 = pwn_dir / "pwn1"
    pwn2 = pwn_dir / "pwn2"
    pwn3 = pwn_dir / "pwn3"

    evil_prompt = (
        f"- leading dash line\n"
        f"--mode plan --model bogus\n"
        f"single 'quotes' and \"double quotes\" and '\"mixed\"'\n"
        f"backticks `touch {pwn1}` and subshell $(touch {pwn2})\n"
        f"env vars $HOME ${{PATH}} $$ $?\n"
        f"percent %s %n and semicolon ; touch {pwn3}\n"
        f"glob * ? [a-z] backslash \\n\\t and unicode café 🚀\n"
    )

    if script_name == "claude":
        script = CLAUDE_DISPATCH
        slug = "evil-prompt-cc"
        prefix = ""
        cap_file = isolated_env["capture_dir"] / f"claude-claude_default_{slug}.json"
        expected_guardrails = load_script_module(CLAUDE_DISPATCH, "cc_g").GUARDRAILS
    else:
        script = AGY_DISPATCH
        slug = "evil-prompt-agy"
        prefix = "agy-"
        cap_file = isolated_env["capture_dir"] / f"agy-agy_personal_{slug}.json"
        expected_guardrails = load_script_module(AGY_DISPATCH, "agy_g").GUARDRAILS

    r = run_cli(script, [slug, evil_prompt], isolated_env["env"])
    assert r.returncode == 0, f"Dispatch failed: {r.stdout}\n{r.stderr}"

    done_file = isolated_env["log_dir"] / f"{prefix}{slug}.done"
    assert wait_for_file(done_file, timeout_s=10.0), f"Worker did not finish; log={isolated_env['log_dir']}"
    assert wait_for_file(cap_file, timeout_s=5.0)

    # Zero shell injection side effects!
    assert not pwn1.exists()
    assert not pwn2.exists()
    assert not pwn3.exists()

    # Check strict chmod-600 prompt & meta, chmod-700 runner
    prompt_file = isolated_env["log_dir"] / f"{prefix}{slug}.prompt"
    runner_file = isolated_env["log_dir"] / f"{prefix}{slug}.run.sh"
    meta_file = isolated_env["log_dir"] / f"{prefix}{slug}.meta.json"
    assert stat.S_IMODE(prompt_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(runner_file.stat().st_mode) == 0o700
    assert stat.S_IMODE(meta_file.stat().st_mode) == 0o600

    # Prompt delivered 100% verbatim byte-for-byte
    expected_full = f"{evil_prompt}\n\nGuardrails: {expected_guardrails}"
    rec = json.loads(cap_file.read_text(encoding="utf-8"))
    received = rec["stdin"] if script_name == "claude" else rec["prompt"]
    assert received == expected_full

    # Done status valid
    done_txt = done_file.read_text(encoding="utf-8")
    assert "exit_code=0" in done_txt

    # Walkie-talkie got start before done, and agy talk kept real_home!
    talk_events = [json.loads(ln) for ln in isolated_env["talk_log"].read_text(encoding="utf-8").splitlines() if ln.strip()]
    kinds = [ev["argv"][ev["argv"].index("--kind") + 1] for ev in talk_events if "--kind" in ev["argv"]]
    assert "start" in kinds and "done" in kinds
    assert kinds.index("start") < kinds.index("done")
    if script_name == "agy":
        done_evs = [ev for ev in talk_events if "--kind" in ev["argv"] and ev["argv"][ev["argv"].index("--kind") + 1] == "done"]
        assert done_evs[-1]["home"] == str(isolated_env["real_home"])
        assert rec["env"]["HOME"] == str(isolated_env["agy_profiles"] / "personal")


def test_empty_nul_and_oversized_prompts(isolated_env, cc_mod, agy_mod):
    for mod in (cc_mod, agy_mod):
        for bad in ("", "   \n\t ", "hello\x00world"):
            with pytest.raises(ValueError):
                mod.validate_prompt(bad)
    # agy enforces argv byte limit cleanly
    with pytest.raises(ValueError):
        agy_mod.validate_prompt("x" * 130_000)
    # claude accepts large prompt cleanly (delivered via stdin)
    assert len(cc_mod.validate_prompt("x" * 150_000)) == 150_000


# ---------------------------------------------------------------------------
# 4. Duplicate Active Task Guard (Flock + Tmux Window + Concurrent Race + SIGKILL)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script_name", ["claude", "agy"])
def test_duplicate_active_task_rejected_then_allowed_after_finish(isolated_env, script_name: str):
    script = CLAUDE_DISPATCH if script_name == "claude" else AGY_DISPATCH
    prefix = "" if script_name == "claude" else "agy-"
    slug = f"dup-{script_name}"
    env = {**isolated_env["env"], "FAKE_WORKER_SLEEP": "1.5"}

    r1 = run_cli(script, [slug, "first run"], env)
    assert r1.returncode == 0, f"First dispatch failed: {r1.stdout}\n{r1.stderr}"

    # Immediately dispatch the EXACT same slug while first is running
    r2 = run_cli(script, [slug, "second colliding run"], env)
    assert r2.returncode == 3, f"Expected rc=3 duplicate rejection, got {r2.returncode}: {r2.stdout} {r2.stderr}"
    assert "already" in r2.stderr.lower()

    # Prompt file must NOT have been overwritten by the rejected duplicate
    prompt_file = isolated_env["log_dir"] / f"{prefix}{slug}.prompt"
    assert "first run" in prompt_file.read_text(encoding="utf-8")
    assert "second colliding run" not in prompt_file.read_text(encoding="utf-8")

    # Wait for first worker to finish and window to close
    done_file = isolated_env["log_dir"] / f"{prefix}{slug}.done"
    assert wait_for_file(done_file, timeout_s=8.0)
    time.sleep(0.3)

    # Re-dispatching same slug after completion must succeed cleanly
    env_fast = {**isolated_env["env"], "FAKE_WORKER_SLEEP": "0"}
    r3 = run_cli(script, [slug, "third run after completion"], env_fast)
    assert r3.returncode == 0, f"Re-dispatch after finish failed: {r3.stdout}\n{r3.stderr}"
    assert wait_for_file(done_file, timeout_s=8.0)


def test_concurrent_parallel_duplicate_dispatch_race(isolated_env):
    slug = "race-slug"
    env = {**isolated_env["env"], "FAKE_WORKER_SLEEP": "1.0"}

    def go(idx: int) -> int:
        r = run_cli(CLAUDE_DISPATCH, [slug, f"prompt {idx}"], env)
        return r.returncode

    with ThreadPoolExecutor(max_workers=4) as pool:
        rcs = list(pool.map(go, range(4)))

    assert rcs.count(0) == 1, f"Exactly 1 concurrent dispatch must win, got {rcs}"
    assert rcs.count(3) == 3, f"Remaining 3 concurrent dispatches must fail with rc=3, got {rcs}"
    assert wait_for_file(isolated_env["log_dir"] / f"{slug}.done", timeout_s=8.0)


def test_flock_only_and_stale_lock_recovery(isolated_env):
    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    lock_file = log_dir / "locked-task.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r_blocked = run_cli(CLAUDE_DISPATCH, ["locked-task", "should block"], isolated_env["env"])
        assert r_blocked.returncode == 3
        assert "already running" in r_blocked.stderr.lower()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # After lock is released (like after SIGKILL), dispatch succeeds even though .lock file still exists on disk
    r_ok = run_cli(CLAUDE_DISPATCH, ["locked-task", "should recover"], isolated_env["env"])
    assert r_ok.returncode == 0, r_ok.stderr
    assert wait_for_file(log_dir / "locked-task.done", timeout_s=8.0)


# ---------------------------------------------------------------------------
# 5. Active-Worker Counting (Exact Token Matching & Live /proc Isolation)
# ---------------------------------------------------------------------------


def test_ps_line_active_worker_counting_no_false_positives_or_prefix_collision(cc_mod, agy_mod):
    cc_lines = [
        # Real workers
        "JATIN_CLAUDE_PROFILE=work /usr/bin/claude -p --effort medium",
        "/usr/bin/claude -p --effort high PATH=/usr/bin JATIN_CLAUDE_PROFILE=work2",
        "/usr/bin/claude -p --effort medium",  # default profile (no env)
        "CLAUDE_CONFIG_DIR=/home/ubuntu/.claude-profiles/other /usr/bin/claude -p --effort medium",
        # False-positive traps that MUST NOT count
        'grep "JATIN_CLAUDE_PROFILE=work claude -p" /tmp/log',
        'tmux send-keys -t jatin-fleet:cc-x "JATIN_CLAUDE_PROFILE=work claude -p hi" C-m',
        'bash -c "JATIN_CLAUDE_PROFILE=work claude -p hi"',
        "tee /home/ubuntu/jatin-runs/foo.log JATIN_CLAUDE_PROFILE=work",
        "claude --version JATIN_CLAUDE_PROFILE=work",
        "claude auth status JATIN_CLAUDE_PROFILE=work",
        "claude -p -- JATIN_CLAUDE_PROFILE=work",  # positional prompt after --, NOT work env
    ]
    assert cc_mod.count_active_from_ps_lines(cc_lines, "work", claude_bin="/usr/bin/claude") == 1
    assert cc_mod.count_active_from_ps_lines(cc_lines, "work2", claude_bin="/usr/bin/claude") == 1
    assert cc_mod.count_active_from_ps_lines(cc_lines, "work3", claude_bin="/usr/bin/claude") == 0
    # default counts: bare `claude -p --effort medium` + `claude -p -- JATIN_CLAUDE_PROFILE=work` (no profile env),
    # and does NOT count `work`, `work2`, or non-default `CLAUDE_CONFIG_DIR`
    assert cc_mod.count_active_from_ps_lines(
        cc_lines, "default", claude_bin="/usr/bin/claude", default_cfg_dir=Path("/home/ubuntu/.claude")
    ) == 2

    agy_lines = [
        "JATIN_AGY_PROFILE=personal /home/ubuntu/.local/bin/agy --mode auto -p=hello",
        "/home/ubuntu/.local/bin/agy --mode plan --effort high -p=world JATIN_AGY_PROFILE=personal2",
        # Traps that MUST NOT count
        "JATIN_AGY_PROFILE=personal /home/ubuntu/.local/bin/agy -p /usage --print-timeout 15s",
        "JATIN_AGY_PROFILE=personal /home/ubuntu/.local/bin/agy -p=/usage --print-timeout 15s",
        "JATIN_AGY_PROFILE=personal /home/ubuntu/.local/bin/agy login --status",
        'grep "JATIN_AGY_PROFILE=personal agy" /tmp/log',
        'bash -c "JATIN_AGY_PROFILE=personal agy -p hi"',
        "tee /tmp/agy.log JATIN_AGY_PROFILE=personal",
    ]
    assert agy_mod.count_active_from_ps_lines(agy_lines, "personal", agy_bin="/home/ubuntu/.local/bin/agy") == 1
    assert agy_mod.count_active_from_ps_lines(agy_lines, "personal2", agy_bin="/home/ubuntu/.local/bin/agy") == 1
    assert agy_mod.count_active_from_ps_lines(agy_lines, "other", agy_bin="/home/ubuntu/.local/bin/agy") == 0


def test_real_proc_active_worker_counting_exact_env_and_wrapper_exclusion(isolated_env, cc_mod, agy_mod, monkeypatch):
    fake_cc = isolated_env["fake_claude"]
    fake_agy = isolated_env["fake_agy"]
    monkeypatch.setenv("JATIN_CLAUDE_BIN", str(fake_cc))
    monkeypatch.setenv("JATIN_AGY_BIN", str(fake_agy))

    env_w1 = {**os.environ, "JATIN_CLAUDE_PROFILE": "work", "FAKE_WORKER_SLEEP": "5"}
    env_w2 = {**os.environ, "JATIN_CLAUDE_PROFILE": "work2", "FAKE_WORKER_SLEEP": "5"}
    env_a1 = {**os.environ, "JATIN_AGY_PROFILE": "personal", "FAKE_WORKER_SLEEP": "5"}
    env_a2 = {**os.environ, "JATIN_AGY_PROFILE": "personal2", "FAKE_WORKER_SLEEP": "5"}

    procs = [
        subprocess.Popen([str(fake_cc), "-p", "--effort", "medium"], env=env_w1, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        subprocess.Popen([str(fake_cc), "-p", "--effort", "medium"], env=env_w2, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        # Decoy bash wrapper holding JATIN_CLAUDE_PROFILE=work (must NOT be counted!)
        subprocess.Popen(["/bin/bash", "-c", "sleep 5 # fake-claude -p"], env=env_w1, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        subprocess.Popen([str(fake_agy), "--mode", "auto", "-p=task1"], env=env_a1, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        subprocess.Popen([str(fake_agy), "--mode", "auto", "-p=task2"], env=env_a2, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
        # Decoy /usage probe holding JATIN_AGY_PROFILE=personal (must NOT be counted!)
        subprocess.Popen([str(fake_agy), "-p", "/usage"], env={**env_a1, "FAKE_USAGE_SLEEP": "5"}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
    ]
    try:
        time.sleep(0.25)
        assert cc_mod.count_active_workers("work", claude_bin=str(fake_cc)) == 1
        assert cc_mod.count_active_workers("work2", claude_bin=str(fake_cc)) == 1
        assert agy_mod.count_active_workers("personal", agy_bin=str(fake_agy)) == 1
        assert agy_mod.count_active_workers("personal2", agy_bin=str(fake_agy)) == 1
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(timeout=2)


# ---------------------------------------------------------------------------
# 6. jatin-agy-dispatch Quota Cache Corruption, Timeout & 0% Exhaustion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_cache_content",
    [
        "{not valid json",
        "null",
        "[1, 2, 3]",
        json.dumps({"ts": time.time()}),  # missing weekly_pct
        json.dumps({"ts": time.time(), "weekly_pct": "80", "fiveh_pct": 90}),  # string instead of int
        json.dumps({"ts": time.time(), "weekly_pct": True, "fiveh_pct": 90}),  # bool is subclass of int
        json.dumps({"ts": time.time(), "weekly_pct": -5, "fiveh_pct": 90}),  # negative pct
        json.dumps({"ts": time.time(), "weekly_pct": 150, "fiveh_pct": 90}),  # >100 pct
        json.dumps({"ts": time.time() + 3600, "weekly_pct": 99, "fiveh_pct": 99}),  # future timestamp
        json.dumps({"ts": -100, "weekly_pct": 99, "fiveh_pct": 99}),  # negative timestamp
        json.dumps({"ts": time.time() - 600, "weekly_pct": 99, "fiveh_pct": 99}),  # stale timestamp
        json.dumps({"ts": time.time(), "weekly_pct": 50, "fiveh_pct": 50, "ok": False}),  # failed marker
    ],
)
def test_agy_quota_corrupt_cache_triggers_clean_refresh(isolated_env, agy_mod, monkeypatch, bad_cache_content: str):
    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    cache = log_dir / ".agy-quota-personal.json"
    cache.write_text(bad_cache_content, encoding="utf-8")

    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)
    monkeypatch.setenv("FAKE_USAGE_WEEKLY", "77")
    monkeypatch.setenv("FAKE_USAGE_FIVEH", "88")

    q = agy_mod.get_agy_quota("personal", isolated_env["agy_profiles"] / "personal")
    assert q["ok"] is True
    assert q["weekly_pct"] == 77
    assert q["fiveh_pct"] == 88


def test_agy_quota_accepts_jatin_auto_cache_without_ok_key(isolated_env, agy_mod, monkeypatch):
    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    cache = log_dir / ".agy-quota-personal.json"
    # Format written by jatin-auto (no "ok" key)
    cache.write_text(json.dumps({"ts": time.time(), "weekly_pct": 42, "fiveh_pct": 91}), encoding="utf-8")

    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)
    # If cache wasn't hit, FAKE_USAGE_WEEKLY=99 would be returned instead of 42
    monkeypatch.setenv("FAKE_USAGE_WEEKLY", "99")
    q = agy_mod.get_agy_quota("personal", isolated_env["agy_profiles"] / "personal")
    assert q["weekly_pct"] == 42
    assert q["fiveh_pct"] == 91


def test_agy_quota_ansi_unparseable_and_timeout(isolated_env, agy_mod, monkeypatch):
    assert agy_mod.parse_usage_output(
        "\x1b[32mGemini Models\x1b[0m Weekly Limit Remaining: \x1b[1m7.4%\x1b[0m\n"
        "Gemini Models Five Hour Limit Remaining: 99%\n"
    ) == (7, 99)

    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)

    # Unparseable output
    monkeypatch.setenv("FAKE_USAGE_GARBAGE", "1")
    q_bad = agy_mod.get_agy_quota("personal", isolated_env["agy_profiles"] / "personal")
    assert q_bad["ok"] is False
    assert q_bad["weekly_pct"] is None
    monkeypatch.delenv("FAKE_USAGE_GARBAGE")

    # Timeout on `agy -p /usage` (timeout = 1 + 5 = 6s; fake sleeps 20s -> must abort cleanly around 6s)
    monkeypatch.setenv("JATIN_AGY_QUOTA_TIMEOUT", "1")
    monkeypatch.setenv("FAKE_USAGE_SLEEP", "20")
    t0 = time.monotonic()
    q_to = agy_mod.get_agy_quota("personal", isolated_env["agy_profiles"] / "personal")
    elapsed = time.monotonic() - t0
    assert q_to["ok"] is False
    assert q_to["weekly_pct"] is None
    assert elapsed < 10.0, f"Quota timeout did not bound runtime: {elapsed:.2f}s"


def test_agy_all_profiles_zero_quota_refused_in_auto_mode(isolated_env):
    env = {**isolated_env["env"], "FAKE_USAGE_WEEKLY": "0", "FAKE_USAGE_FIVEH": "99"}
    r = run_cli(AGY_DISPATCH, ["zero-quota-test", "do work", "--dry-run"], env)
    assert r.returncode != 0
    assert "0%" in r.stderr

    # Explicit --profile override still works
    r_override = run_cli(AGY_DISPATCH, ["zero-quota-test", "do work", "--profile", "personal", "--dry-run"], env)
    assert r_override.returncode == 0


def test_agy_pick_profile_skips_zero_and_protects_low_quota(isolated_env, agy_mod, monkeypatch):
    # Create three profiles: exhausted (0%), low (7%), healthy (80%)
    profs = isolated_env["agy_profiles"]
    (profs / "exhausted").mkdir(exist_ok=True)
    (profs / "low").mkdir(exist_ok=True)
    (profs / "healthy").mkdir(exist_ok=True)
    # Remove default personal for clean 3-way test
    for child in (profs / "personal").iterdir():
        child.unlink()
    (profs / "personal").rmdir()

    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    (log_dir / ".agy-quota-exhausted.json").write_text(json.dumps({"ts": now, "weekly_pct": 0, "fiveh_pct": 99, "ok": True}))
    (log_dir / ".agy-quota-low.json").write_text(json.dumps({"ts": now, "weekly_pct": 7, "fiveh_pct": 99, "ok": True}))
    (log_dir / ".agy-quota-healthy.json").write_text(json.dumps({"ts": now, "weekly_pct": 80, "fiveh_pct": 99, "ok": True}))

    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)

    # Even if healthy has 1 active worker and low/exhausted have 0, healthy must win!
    monkeypatch.setattr(agy_mod, "count_active_workers", lambda name, **kw: 1 if name == "healthy" else 0)
    chosen, _ = agy_mod.pick_profile("auto")
    assert chosen == "healthy"


# ---------------------------------------------------------------------------
# 7. prepare_profile_home Safety (Never Mutate REAL_HOME/.gemini)
# ---------------------------------------------------------------------------


def test_prepare_profile_home_safety_and_gemini_isolation(isolated_env, agy_mod, monkeypatch):
    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)

    real_home = isolated_env["real_home"]
    real_gemini = real_home / ".gemini"
    sentinel = real_gemini / "sentinel.txt"
    before_files = sorted(str(p.relative_to(real_gemini)) for p in real_gemini.rglob("*"))

    # Case A: broken symlinks repaired + pre-existing real file preserved
    p1 = isolated_env["agy_profiles"] / "repair_me"
    p1.mkdir()
    (p1 / ".ssh").symlink_to(isolated_env["tmp_path"] / "nonexistent_target")
    (p1 / ".gitconfig").write_text("custom-user-gitconfig", encoding="utf-8")
    (p1 / ".gemini" / "config").mkdir(parents=True)
    (p1 / ".gemini" / "config" / "hooks.json").symlink_to(isolated_env["tmp_path"] / "broken_hooks")

    agy_mod.prepare_profile_home(p1)
    assert (p1 / ".ssh").is_symlink() and (p1 / ".ssh").resolve() == (real_home / ".ssh").resolve()
    assert (p1 / ".gitconfig").read_text(encoding="utf-8") == "custom-user-gitconfig"
    assert not (p1 / ".gitconfig").is_symlink()
    assert (p1 / ".gemini" / "config" / "hooks.json").resolve() == (real_gemini / "config" / "hooks.json").resolve()
    assert not (p1 / ".gemini").is_symlink()

    # Case B: Refuse REAL_HOME directly or symlinked to REAL_HOME
    with pytest.raises(RuntimeError):
        agy_mod.prepare_profile_home(real_home)
    sym_home = isolated_env["tmp_path"] / "sym_real_home"
    sym_home.symlink_to(real_home)
    with pytest.raises(RuntimeError):
        agy_mod.prepare_profile_home(sym_home)

    # Case C: Refuse profile with .gemini symlinked to REAL_HOME/.gemini
    p_sym_gem = isolated_env["agy_profiles"] / "bad_gemini_sym"
    p_sym_gem.mkdir()
    (p_sym_gem / ".gemini").symlink_to(real_gemini)
    with pytest.raises(RuntimeError):
        agy_mod.prepare_profile_home(p_sym_gem)

    # Case D: Refuse pre-existing regular file blocking .config or .gemini
    p_file_cfg = isolated_env["agy_profiles"] / "file_cfg"
    p_file_cfg.mkdir()
    (p_file_cfg / ".config").write_text("blocking-file", encoding="utf-8")
    with pytest.raises(RuntimeError):
        agy_mod.prepare_profile_home(p_file_cfg)

    # Case E: Refuse non-writable profile directory cleanly
    p_ro = isolated_env["agy_profiles"] / "readonly_prof"
    p_ro.mkdir()
    p_ro.chmod(0o555)
    try:
        with pytest.raises(RuntimeError):
            agy_mod.prepare_profile_home(p_ro)
    finally:
        p_ro.chmod(0o755)

    # Prove REAL_HOME/.gemini was NEVER mutated!
    after_files = sorted(str(p.relative_to(real_gemini)) for p in real_gemini.rglob("*"))
    assert after_files == before_files
    assert sentinel.read_text(encoding="utf-8") == "do-not-touch"


# ---------------------------------------------------------------------------
# 8. tmux Dead Server Recovery, Exact Session Matching, wt.py Failure, Dry-Run & List Format
# ---------------------------------------------------------------------------


def test_tmux_dead_server_recovery_and_exact_session_matching(isolated_env):
    sock = isolated_env["sock"]
    # Start a DIFFERENT session whose name has our target session as a prefix!
    r_pre = subprocess.run(
        ["tmux", "-L", sock, "new-session", "-d", "-s", "jatin-test-other", "-n", "decoy", "-c", "/tmp"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert r_pre.returncode == 0

    # Dispatch to exact session "jatin-test" (must NOT hijack "jatin-test-other"!)
    r = run_cli(CLAUDE_DISPATCH, ["exact-sess", "check exact session"], isolated_env["env"])
    assert r.returncode == 0, r.stderr
    assert wait_for_file(isolated_env["log_dir"] / "exact-sess.done", timeout_s=8.0)

    r_ls = subprocess.run(["tmux", "-L", sock, "list-sessions", "-F", "#{session_name}"], capture_output=True, text=True, timeout=5)
    sessions = set(r_ls.stdout.splitlines())
    assert "jatin-test" in sessions and "jatin-test-other" in sessions

    # Now KILL the tmux server completely and dispatch again -> must auto-recover cleanly!
    kill_tmux_socket(sock)
    r2 = run_cli(AGY_DISPATCH, ["recover-srv", "recover dead tmux server"], isolated_env["env"])
    assert r2.returncode == 0, r2.stderr
    assert wait_for_file(isolated_env["log_dir"] / "agy-recover-srv.done", timeout_s=8.0)


@pytest.mark.parametrize("script_name", ["claude", "agy"])
def test_wt_failure_notifies_talk_and_creates_no_tmux_window(isolated_env, script_name: str):
    script = CLAUDE_DISPATCH if script_name == "claude" else AGY_DISPATCH
    env = {**isolated_env["env"], "FAKE_WT_FAIL": "1"}
    r = run_cli(script, ["wt-fail-slug", "should fail in wt"], env)
    assert r.returncode == 7
    assert "Failed to create worktree" in r.stderr

    # Must have posted walkie-talkie error notice
    talk_events = [json.loads(ln) for ln in isolated_env["talk_log"].read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any("--kind" in ev["argv"] and ev["argv"][ev["argv"].index("--kind") + 1] == "error" for ev in talk_events)

    # Must NOT have started tmux server or created any window or runner script
    r_ls = subprocess.run(
        ["tmux", "-L", isolated_env["sock"], "list-sessions"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert r_ls.returncode != 0
    prefix = "" if script_name == "claude" else "agy-"
    assert not (isolated_env["log_dir"] / f"{prefix}wt-fail-slug.run.sh").exists()


def test_wt_returns_zero_without_creating_dir_handled_cleanly(isolated_env):
    env = {**isolated_env["env"], "FAKE_WT_NO_DIR": "1"}
    r = run_cli(CLAUDE_DISPATCH, ["wt-ghost", "should detect missing dir"], env)
    assert r.returncode == 1
    assert "was not created" in r.stderr


def test_missing_tmux_binary_handled_cleanly(isolated_env):
    env = {**isolated_env["env"], "JATIN_TMUX_BIN": "/nonexistent/tmux-bin"}
    r = run_cli(CLAUDE_DISPATCH, ["no-tmux", "should report tmux error"], env)
    assert r.returncode == 1
    assert "tmux" in r.stderr.lower()
    talk_events = [json.loads(ln) for ln in isolated_env["talk_log"].read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any("--kind" in ev["argv"] and ev["argv"][ev["argv"].index("--kind") + 1] == "error" for ev in talk_events)


@pytest.mark.parametrize("script_name", ["claude", "agy"])
def test_dry_run_has_zero_filesystem_or_tmux_side_effects(isolated_env, script_name: str):
    script = CLAUDE_DISPATCH if script_name == "claude" else AGY_DISPATCH
    env = {**isolated_env["env"]}
    # For agy, pre-seed quota cache only if testing dry-run with explicit profile (no quota probe needed)
    args = ["dry-clean", "inspect only", "--dry-run"]
    if script_name == "agy":
        args += ["--profile", "personal"]
    r = run_cli(script, args, env)
    assert r.returncode == 0, r.stderr
    assert "[DRY-RUN]" in r.stdout
    assert not isolated_env["log_dir"].exists()
    assert not isolated_env["talk_log"].exists()
    assert list(isolated_env["wt_root"].iterdir()) == []


def test_list_profiles_format_contract_for_jatin_auto_and_status(isolated_env):
    r_cc = run_cli(CLAUDE_DISPATCH, ["--list-profiles"], isolated_env["env"])
    assert r_cc.returncode == 0
    lines_cc = [ln for ln in r_cc.stdout.splitlines() if "| LIVE" in ln]
    assert len(lines_cc) == 1
    parts_cc = [p.strip() for p in lines_cc[0].lstrip("- ").split("|")]
    assert parts_cc[0] == "default"
    assert "active=0" in parts_cc[2]

    r_agy = run_cli(AGY_DISPATCH, ["--list-profiles"], isolated_env["env"])
    assert r_agy.returncode == 0
    lines_agy = [ln for ln in r_agy.stdout.splitlines() if "| LIVE" in ln]
    assert len(lines_agy) == 1
    parts_agy = [p.strip() for p in lines_agy[0].lstrip("- ").split("|")]
    assert parts_agy[0] == "personal"
    assert "active=0" in parts_agy[2]
    assert "weekly=82%" in parts_agy[3] and "5h=95%" in parts_agy[3]
    assert "None%" not in r_agy.stdout
    assert Path(parts_agy[-1]) == isolated_env["agy_profiles"] / "personal"


def test_exact_cli_flags_passed_to_claude_and_agy_and_nonzero_exit_done(isolated_env):
    # Claude: lean MCP default + model + fallback-model + effort + `--` separator with leading-dash prompt
    r1 = run_cli(
        CLAUDE_DISPATCH,
        [
            "--model",
            "opus",
            "--fallback-model",
            "sonnet",
            "--effort",
            "xhigh",
            "--",
            "flags-cc-lean",
            "- check leading dash",
        ],
        {**isolated_env["env"], "FAKE_WORKER_RC": "42"},
    )
    assert r1.returncode == 0, r1.stderr
    done1 = isolated_env["log_dir"] / "flags-cc-lean.done"
    assert wait_for_file(done1, timeout_s=8.0)
    assert "exit_code=42" in done1.read_text(encoding="utf-8")

    cap1 = json.loads((isolated_env["capture_dir"] / "claude-claude_default_flags-cc-lean.json").read_text(encoding="utf-8"))
    argv1 = cap1["argv"]
    assert "-p" in argv1
    assert "--effort" in argv1 and argv1[argv1.index("--effort") + 1] == "xhigh"
    assert "--model" in argv1 and argv1[argv1.index("--model") + 1] == "opus"
    assert "--fallback-model" in argv1 and argv1[argv1.index("--fallback-model") + 1] == "sonnet"
    assert "--strict-mcp-config" in argv1
    assert "--mcp-config" in argv1 and argv1[argv1.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert "--permission-mode" in argv1 and argv1[argv1.index("--permission-mode") + 1] == "acceptEdits"
    assert "--allowedTools" in argv1

    # Claude with --with-mcp omits --strict-mcp-config
    r2 = run_cli(CLAUDE_DISPATCH, ["flags-cc-mcp", "keep mcp", "--with-mcp"], isolated_env["env"])
    assert r2.returncode == 0, r2.stderr
    assert wait_for_file(isolated_env["log_dir"] / "flags-cc-mcp.done", timeout_s=8.0)
    cap2 = json.loads((isolated_env["capture_dir"] / "claude-claude_default_flags-cc-mcp.json").read_text(encoding="utf-8"))
    assert "--strict-mcp-config" not in cap2["argv"]

    # Agy: --model, --mode plan, --effort xhigh, -p=...
    r3 = run_cli(
        AGY_DISPATCH,
        ["--model", "gemini-4-neon-xhigh", "--mode", "plan", "--effort", "xhigh", "--", "flags-agy", "- leading dash agy"],
        isolated_env["env"],
    )
    assert r3.returncode == 0, r3.stderr
    assert wait_for_file(isolated_env["log_dir"] / "agy-flags-agy.done", timeout_s=8.0)
    cap3 = json.loads((isolated_env["capture_dir"] / "agy-agy_personal_flags-agy.json").read_text(encoding="utf-8"))
    argv3 = cap3["argv"]
    assert "--model" in argv3 and argv3[argv3.index("--model") + 1] == "gemini-4-neon-xhigh"
    assert "--mode" in argv3 and argv3[argv3.index("--mode") + 1] == "plan"
    assert "--effort" in argv3 and argv3[argv3.index("--effort") + 1] == "xhigh"
    assert cap3["prompt"].startswith("- leading dash agy")


def test_parse_usage_rejects_negative_and_out_of_range_percentages(agy_mod):
    assert agy_mod.parse_usage_output(
        "Gemini Models Weekly Limit Remaining: -5%\n"
        "Gemini Models Five Hour Limit Remaining: 1000%\n"
    ) == (None, None)
    assert agy_mod.parse_usage_output(
        "Gemini Models Weekly Limit Remaining: 100.4%\n"
        "Gemini Models Five Hour Limit Remaining: 0.4%\n"
    ) == (None, 1)
    # Same-line both labels + unrelated percentage prefix before label
    assert agy_mod.parse_usage_output(
        "Gemini Models (99% uptime) | 5-hour limit remaining: 88% | Weekly limit remaining: 7%\n"
    ) == (7, 88)
    assert agy_mod.parse_usage_output(
        "Gemini Models (99% uptime) Weekly Limit Remaining: N/A\n"
    ) == (None, None)
    assert agy_mod.parse_usage_output(
        "Gemini Models | Weekly Limit Remaining: N/A | Five Hour Limit Remaining: 99%\n"
    ) == (None, 99)
    # Round 2 red-team repros: comma-separated N/A + Five-hour + 5h labels
    assert agy_mod.parse_usage_output(
        "Gemini Models - Weekly limit remaining: N/A, 5-hour limit remaining: 99%\n"
    ) == (None, 99)
    assert agy_mod.parse_usage_output(
        "Gemini Models - Five-hour limit remaining: 88%\n"
    ) == (None, 88)
    assert agy_mod.parse_usage_output(
        "Gemini Models - 5h limit remaining: 77%\n"
    ) == (None, 77)
    assert agy_mod.parse_usage_output(
        "Gemini Models Weekly Limit Remaining: 0%\n"
        "Gemini Models Five Hour Limit Remaining: 100%\n"
    ) == (0, 100)


def test_fifo_symlink_nonutf8_and_timeout_overflow_defenses(isolated_env, agy_mod, monkeypatch):
    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)

    # 1. FIFO at lock/log/quota-cache/profile.json must NEVER hang or crash
    fifo_log = log_dir / "fifo-task.log"
    os.mkfifo(fifo_log)
    r_fifo = run_cli(CLAUDE_DISPATCH, ["fifo-task", "should reject fifo"], isolated_env["env"], timeout=5.0)
    assert r_fifo.returncode == 1
    assert "non-regular" in r_fifo.stderr.lower()

    fifo_cache = log_dir / ".agy-quota-personal.json"
    os.mkfifo(fifo_cache)
    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)
    q = agy_mod.get_agy_quota("personal", isolated_env["agy_profiles"] / "personal")
    assert q["ok"] is True and q["weekly_pct"] == 82
    fifo_cache.unlink()

    # Symlinked quota cache pointing outside must NOT be read or overwritten
    outside_q = isolated_env["tmp_path"] / "outside_quota.json"
    outside_q.write_text(json.dumps({"ts": time.time(), "weekly_pct": 11, "fiveh_pct": 11, "ok": True}), encoding="utf-8")
    (log_dir / ".agy-quota-personal.json").symlink_to(outside_q)
    q_sym = agy_mod.get_agy_quota("personal", isolated_env["agy_profiles"] / "personal")
    assert q_sym["weekly_pct"] == 82  # bypassed symlink cache, queried live
    assert json.loads(outside_q.read_text(encoding="utf-8"))["weekly_pct"] == 11  # outside file untouched

    # 2. Huge JATIN_AGY_QUOTA_TIMEOUT clamped cleanly (no OverflowError)
    monkeypatch.setenv("JATIN_AGY_QUOTA_TIMEOUT", "999999999999999999999")
    assert agy_mod.get_quota_timeout_s() == 120

    # 3. Raw non-UTF8 bytes in argv (surrogateescape) must NOT raise UnicodeEncodeError
    r_bytes = subprocess.run(
        [bytes(CLAUDE_DISPATCH), b"nonutf8-slug", b"prompt-\xff-bytes"],
        env=isolated_env["env"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=15.0,
    )
    assert r_bytes.returncode == 0, r_bytes.stderr
    assert wait_for_file(log_dir / "nonutf8-slug.done", timeout_s=8.0)

    r_agy_bytes = subprocess.run(
        [bytes(AGY_DISPATCH), b"nonutf8-agy", b"prompt-\xff-bytes", b"--profile", b"personal"],
        env=isolated_env["env"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=15.0,
    )
    assert r_agy_bytes.returncode == 0, r_agy_bytes.stderr
    assert wait_for_file(log_dir / "agy-nonutf8-agy.done", timeout_s=8.0)


def test_add_profile_and_minimal_cron_path(isolated_env):
    # Test --add-profile for both dispatchers on isolated tmux socket
    r_cc = run_cli(CLAUDE_DISPATCH, ["--add-profile", "work2"], isolated_env["env"])
    assert r_cc.returncode == 0, r_cc.stderr
    p_cc = isolated_env["cc_profiles"] / "work2"
    assert p_cc.is_dir()
    assert (p_cc / "settings.json").is_symlink()

    r_agy = run_cli(AGY_DISPATCH, ["--add-profile", "work2", "--email", "w2@example.com"], isolated_env["env"])
    assert r_agy.returncode == 0, r_agy.stderr
    p_agy = isolated_env["agy_profiles"] / "work2"
    assert p_agy.is_dir()
    assert not (p_agy / ".gemini").is_symlink()
    assert json.loads((p_agy / "profile.json").read_text(encoding="utf-8"))["email"] == "w2@example.com"

    # Minimal cron PATH test
    cron_env = {
        **isolated_env["env"],
        "PATH": "/home/ubuntu/.sg-toolchain-venv/bin:/usr/local/bin:/usr/bin:/bin",
    }
    assert run_cli(CLAUDE_DISPATCH, ["--list-profiles"], cron_env).returncode == 0
    assert run_cli(AGY_DISPATCH, ["--list-profiles"], cron_env).returncode == 0


# ---------------------------------------------------------------------------
# 9. Round 2 Red-Team Regression Tests (Quota Ranking, Double-Call, Symlinks, Model Injection)
# ---------------------------------------------------------------------------


def test_rt2_agy_pick_profile_requires_both_weekly_and_fiveh_healthy_and_ranks_known_above_unknown(
    isolated_env, agy_mod, monkeypatch
):
    profs = isolated_env["agy_profiles"]
    for child in (profs / "personal").iterdir():
        child.unlink()
    (profs / "personal").rmdir()

    (profs / "low5h").mkdir()
    (profs / "healthy").mkdir()
    log_dir = isolated_env["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    (log_dir / ".agy-quota-low5h.json").write_text(json.dumps({"ts": now, "weekly_pct": 80, "fiveh_pct": 5, "ok": True}))
    (log_dir / ".agy-quota-healthy.json").write_text(json.dumps({"ts": now, "weekly_pct": 70, "fiveh_pct": 99, "ok": True}))

    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)
    monkeypatch.setattr(agy_mod, "count_active_workers", lambda name, **kw: 0)

    # Healthy (weekly>=15 AND fiveh>=15) must beat low5h (weekly=80, fiveh=5)
    chosen, _ = agy_mod.pick_profile("auto")
    assert chosen == "healthy"

    # Known positive low14 (14%) must beat unknown quota (None)
    (profs / "low5h").rmdir()
    (profs / "healthy").rmdir()
    (profs / "unknownq").mkdir()
    (profs / "low14").mkdir()
    (log_dir / ".agy-quota-low14.json").write_text(json.dumps({"ts": now, "weekly_pct": 14, "fiveh_pct": 99, "ok": True}))
    monkeypatch.setenv("FAKE_USAGE_GARBAGE", "1")
    chosen2, _ = agy_mod.pick_profile("auto")
    assert chosen2 == "low14"


def test_rt2_agy_list_profiles_emits_unknown_and_avoids_jatin_auto_double_usage_call(isolated_env):
    counter_file = isolated_env["tmp_path"] / "usage_calls.txt"
    failing_agy = make_exe(
        isolated_env["tmp_path"] / "bin" / "failing-usage-agy",
        f"""#!/usr/bin/env python3
import sys
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["login", "--status"]:
    print("Signed in as test@example.com")
    raise SystemExit(0)
if "-p" in args and "/usage" in args:
    with Path({str(counter_file)!r}).open("a", encoding="utf-8") as fh:
        fh.write("call\\n")
    print("usage error", file=sys.stderr)
    raise SystemExit(1)
raise SystemExit(0)
""",
    )
    env = {
        **isolated_env["env"],
        "JATIN_AGY_BIN": str(failing_agy),
        "JATIN_DISPATCH_BIN": str(CLAUDE_DISPATCH),
        "JATIN_AGY_DISPATCH_BIN": str(AGY_DISPATCH),
    }

    r_list = run_cli(AGY_DISPATCH, ["--list-profiles"], env)
    assert r_list.returncode == 0
    assert "weekly=unknown 5h=unknown" in r_list.stdout
    assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 1

    # Reset counter and run jatin-auto scout: must invoke agy -p /usage at most ONCE!
    counter_file.unlink()
    r_auto = subprocess.run(
        [str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-auto", "scout"],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20.0,
    )
    assert r_auto.returncode == 0, r_auto.stderr
    calls = counter_file.read_text(encoding="utf-8").splitlines() if counter_file.exists() else []
    assert len(calls) == 1, f"Expected 1 agy -p /usage call via jatin-auto, got {len(calls)}"


def test_rt2_symlink_escapes_in_config_and_discover_profiles_blocked(isolated_env, cc_mod, agy_mod, monkeypatch):
    for k, v in isolated_env["env"].items():
        if k.startswith("JATIN_"):
            monkeypatch.setenv(k, v)

    real_home = isolated_env["real_home"]
    outside_dir = isolated_env["tmp_path"] / "outside_victim"
    outside_dir.mkdir()

    # 1. p1/.config -> real_home MUST be refused without polluting real_home/gh
    p1 = isolated_env["agy_profiles"] / "sym_cfg_home"
    p1.mkdir()
    (p1 / ".config").symlink_to(real_home)
    with pytest.raises(RuntimeError):
        agy_mod.prepare_profile_home(p1)
    assert not (real_home / "gh").exists()
    assert not (real_home / "fleet-tokens").exists()

    # 2. p2/.config -> outside_dir MUST be refused without polluting outside_dir/gh
    p2 = isolated_env["agy_profiles"] / "sym_cfg_out"
    p2.mkdir()
    (p2 / ".config").symlink_to(outside_dir)
    with pytest.raises(RuntimeError):
        agy_mod.prepare_profile_home(p2)
    assert list(outside_dir.iterdir()) == []

    # 3. Symlinked profile dir inside PROFILES_ROOT skipped by discover_profiles() in BOTH dispatchers
    (isolated_env["cc_profiles"] / "evilprof").symlink_to(outside_dir)
    (isolated_env["agy_profiles"] / "evilprof").symlink_to(outside_dir)
    assert "evilprof" not in cc_mod.discover_profiles()
    assert "evilprof" not in agy_mod.discover_profiles()


def test_rt2_leading_dash_model_and_fallback_model_rejected(isolated_env):
    for args in (
        ["--profile", "default", "--model=-evil", "--dry-run", "--", "slug1", "hello"],
        ["--profile", "default", "--fallback-model=-evil", "--dry-run", "--", "slug1", "hello"],
        ["--profile", "default", "--fallback-model=sonnet,-evil", "--dry-run", "--", "slug1", "hello"],
        ["--profile", "default", "--model=opus bad", "--dry-run", "--", "slug1", "hello"],
    ):
        r = run_cli(CLAUDE_DISPATCH, args, isolated_env["env"])
        assert r.returncode == 2, f"Expected rc=2 for {args}, got {r.returncode}: {r.stdout} {r.stderr}"

    for args in (
        ["--profile", "personal", "--model=-evil", "--dry-run", "--", "slug1", "hello"],
        ["--profile", "personal", "--model=gemini bad", "--dry-run", "--", "slug1", "hello"],
    ):
        r = run_cli(AGY_DISPATCH, args, isolated_env["env"])
        assert r.returncode == 2, f"Expected rc=2 for {args}, got {r.returncode}: {r.stdout} {r.stderr}"


def test_e2e_worker_runner_exports_bin_path_and_safe_allowed_tools(isolated_env, cc_mod, agy_mod):
    # Verify SAFE_ALLOWED_TOOLS allows bare + full-path jatin-talk and git rev-parse
    allowed = cc_mod.SAFE_ALLOWED_TOOLS.split(",")
    assert "Bash(jatin-talk *)" in allowed
    assert "Bash(/home/ubuntu/bin/jatin-talk *)" in allowed
    assert "Bash(git rev-parse*)" in allowed

    # Verify BOTH generated runner scripts prepend dirname(talk_bin) and /home/ubuntu/bin onto PATH
    cc_runner = cc_mod.build_runner_script(
        lock_file=isolated_env["log_dir"] / "p.lock",
        prompt_file=isolated_env["log_dir"] / "p.prompt",
        log_file=isolated_env["log_dir"] / "p.log",
        done_file=isolated_env["log_dir"] / "p.done",
        claude_bin=str(isolated_env["fake_claude"]),
        talk_bin=str(isolated_env["fake_talk"]),
        agent_id="claude:default:p",
        prof_name="default",
        prof_dir=isolated_env["tmp_path"] / "claude_default",
        port=3200,
        model="",
        fallback_model="",
        effort="medium",
        with_mcp=False,
    )
    agy_runner = agy_mod.build_runner_script(
        lock_file=isolated_env["log_dir"] / "a.lock",
        prompt_file=isolated_env["log_dir"] / "a.prompt",
        log_file=isolated_env["log_dir"] / "a.log",
        done_file=isolated_env["log_dir"] / "a.done",
        agy_bin=str(isolated_env["fake_agy"]),
        talk_bin=str(isolated_env["fake_talk"]),
        agent_id="agy:personal:a",
        prof_name="personal",
        prof_dir=isolated_env["agy_profiles"] / "personal",
        port=4200,
        model="",
        effort="high",
        mode="accept-edits",
    )
    for body in (cc_runner, agy_runner):
        assert 'TALK_DIR="$(dirname "$TALK_BIN")"' in body
        assert 'export PATH="${TALK_DIR}:/home/ubuntu/bin:/home/ubuntu/.sg-toolchain-venv/bin:/home/ubuntu/.local/bin:' in body

    # End-to-end check under stripped tmux PATH: worker subprocess can find `fake-talk` via PATH!
    path_probe = make_exe(
        isolated_env["tmp_path"] / "bin" / "path-probe-claude",
        f"""#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path
if sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({{"loggedIn": True, "email": "p@example.com", "planTier": "max"}}))
    raise SystemExit(0)
sys.stdin.read()
out = {{
    "PATH": os.environ.get("PATH", ""),
    "which_fake_talk": shutil.which("fake-talk"),
    "which_jatin_talk": shutil.which("jatin-talk"),
}}
(Path({str(isolated_env["capture_dir"])!r}) / "path_probe.json").write_text(json.dumps(out), encoding="utf-8")
""",
    )
    minimal_env = {
        **isolated_env["env"],
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "JATIN_CLAUDE_BIN": str(path_probe),
    }
    r = run_cli(CLAUDE_DISPATCH, ["path-probe", "verify worker PATH"], minimal_env)
    assert r.returncode == 0, r.stderr
    assert wait_for_file(isolated_env["log_dir"] / "path-probe.done", timeout_s=8.0)
    probe = json.loads((isolated_env["capture_dir"] / "path_probe.json").read_text(encoding="utf-8"))
    assert "/home/ubuntu/bin" in probe["PATH"].split(":")
    assert probe["which_fake_talk"] == str(isolated_env["fake_talk"])
    assert probe["which_jatin_talk"] == "/home/ubuntu/bin/jatin-talk"



