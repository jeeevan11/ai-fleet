"""Comprehensive chaos & hardening test suite for /home/ubuntu/bin/jatin-auto
and /home/ubuntu/jatin_ai_router_guide.md.

Strictly offline: mocks/injects all dispatcher, agy CLI, and quota cache calls so
real agy quota is NEVER burned and real ~/jatin-runs is NEVER touched.
"""
from __future__ import annotations

import concurrent.futures
import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

ROUTER_PATH = Path(str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-auto")
GUIDE_PATH = Path("/home/ubuntu/jatin_ai_router_guide.md")
TEST_FILE_PATH = Path(__file__).resolve()


def load_router_module() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("jatin_auto_mod", str(ROUTER_PATH))
    spec = importlib.util.spec_from_loader("jatin_auto_mod", loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


router = load_router_module()


def _make_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _claude(profile: str = "default", active: int = 0) -> dict:
    return {"engine": "claude", "profile": profile, "active": active, "info": "max_20x"}


def _agy(
    profile: str = "personal",
    active: int = 0,
    weekly: int | None = 50,
    fiveh: int | None = 50,
) -> dict:
    return {
        "engine": "agy",
        "profile": profile,
        "active": active,
        "weekly_pct": weekly,
        "fiveh_pct": fiveh,
        "info": "user@example.com",
    }


def _run_cli(
    argv: list[str],
    *,
    tmp_path: Path,
    claude_script: str | None = None,
    agy_script: str | None = None,
    agy_bin_script: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    log_dir = tmp_path / "logs"
    log_dir.mkdir(exist_ok=True)
    agy_profs = tmp_path / "agy-profiles"
    agy_profs.mkdir(exist_ok=True)

    env["JATIN_LOG_DIR"] = str(log_dir)
    env["JATIN_AGY_PROFILES"] = str(agy_profs)

    if claude_script is not None:
        cbin = _make_executable(tmp_path / "mock-claude-dispatch", claude_script)
        env["JATIN_DISPATCH_BIN"] = str(cbin)
    else:
        env["JATIN_DISPATCH_BIN"] = str(tmp_path / "missing-claude-dispatch")

    if agy_script is not None:
        abin = _make_executable(tmp_path / "mock-agy-dispatch", agy_script)
        env["JATIN_AGY_DISPATCH_BIN"] = str(abin)
    else:
        env["JATIN_AGY_DISPATCH_BIN"] = str(tmp_path / "missing-agy-dispatch")

    if agy_bin_script is not None:
        ag = _make_executable(tmp_path / "mock-agy", agy_bin_script)
        env["JATIN_AGY_BIN"] = str(ag)
    else:
        # Fail loudly if agy is ever called unexpectedly in tests
        ag = _make_executable(
            tmp_path / "forbid-agy",
            "#!/usr/bin/env bash\necho 'UNEXPECTED AGY CALL' >&2\nexit 99\n",
        )
        env["JATIN_AGY_BIN"] = str(ag)

    if extra_env:
        env.update(extra_env)

    return subprocess.run(
        [sys.executable, str(ROUTER_PATH), *argv],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


# ---------------------------------------------------------------------------
# 1. Quota Boundary Matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("weekly", [0, 7, 14, 15, 50, 100, None])
@pytest.mark.parametrize("fiveh", [0, 10, 15, 99, None])
def test_quota_boundary_matrix_verify_claude_built(weekly: int | None, fiveh: int | None) -> None:
    """agy is healthy IFF both weekly and fiveh are known ints >= 15."""
    expected_healthy = (
        weekly is not None and fiveh is not None and weekly >= 15 and fiveh >= 15
    )
    decision = router.choose_route(
        "verify",
        built_by="claude",
        claudes=[_claude("default", active=0)],
        agys=[_agy("personal", active=0, weekly=weekly, fiveh=fiveh)],
    )
    if expected_healthy:
        assert decision["engine"] == "agy"
        assert decision["profile"] == "personal"
        assert decision["model"] == "gemini-4-neon-xhigh"
        assert decision["effort"] == "xhigh"
        assert decision["mode"] == "plan"
        assert not decision.get("degraded")
    else:
        # Must protect low/unknown/exhausted agy and fall back to fresh Claude Opus XHigh
        assert decision["engine"] == "claude"
        assert decision["profile"] == "default"
        assert decision["model"] == "opus"
        assert decision["fallback"] == "sonnet"
        assert decision["effort"] == "xhigh"
        assert "50%" not in decision["reason"] or weekly == 50
        assert "None%" not in decision["reason"]
        assert "n/a%" not in decision["reason"]


def test_multiple_agy_profiles_mixed_quotas_and_active() -> None:
    # Low-quota idle account MUST NOT beat a healthy busy account
    decision = router.choose_route(
        "standard",
        claudes=[],
        agys=[
            _agy("low_idle", active=0, weekly=7, fiveh=99),
            _agy("unknown_idle", active=0, weekly=None, fiveh=None),
            _agy("exhausted_idle", active=0, weekly=0, fiveh=99),
            _agy("healthy_busy", active=2, weekly=20, fiveh=20),
            _agy("healthy_mid", active=1, weekly=50, fiveh=40),
            _agy("healthy_best", active=1, weekly=80, fiveh=90),
        ],
    )
    assert decision["engine"] == "agy"
    assert decision["profile"] == "healthy_best"
    assert decision["model"] == "gemini-4-neon-high"
    assert decision["effort"] == "high"
    assert decision["mode"] == "accept-edits"
    assert not decision.get("degraded")


def test_multiple_healthy_agy_tiebreakers() -> None:
    # Least active beats higher weekly; on equal active, higher weekly beats lower;
    # on equal weekly, higher fiveh beats lower; on full tie, alphabetical wins.
    d1 = router.choose_route(
        "hard",
        claudes=[],
        agys=[
            _agy("busy_rich", active=1, weekly=100, fiveh=100),
            _agy("idle_ok", active=0, weekly=15, fiveh=15),
        ],
    )
    assert d1["profile"] == "idle_ok"

    d2 = router.choose_route(
        "hard",
        claudes=[],
        agys=[
            _agy("same_w_low_5h", active=0, weekly=50, fiveh=20),
            _agy("same_w_high_5h", active=0, weekly=50, fiveh=95),
        ],
    )
    assert d2["profile"] == "same_w_high_5h"

    d3 = router.choose_route(
        "hard",
        claudes=[],
        agys=[
            _agy("zeta", active=0, weekly=50, fiveh=50),
            _agy("alpha", active=0, weekly=50, fiveh=50),
        ],
    )
    assert d3["profile"] == "alpha"


def test_scout_prefers_healthy_agy_over_low_quota_agy_when_no_claude() -> None:
    decision = router.choose_route(
        "scout",
        claudes=[],
        agys=[
            _agy("low_idle", active=0, weekly=7, fiveh=99),
            _agy("healthy_busy", active=1, weekly=80, fiveh=80),
        ],
    )
    assert decision["engine"] == "agy"
    assert decision["profile"] == "healthy_busy"
    assert decision["model"] == "gemini-4-neon-medium"
    assert decision["effort"] == "medium"
    assert decision["mode"] == "plan"
    assert not decision.get("degraded")


# ---------------------------------------------------------------------------
# 2. Claude Load & Concurrency Caps
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["scout", "standard", "hard", "verify"])
@pytest.mark.parametrize("active", [0, 1, 2, 3, 5])
def test_single_claude_concurrency_cap_with_healthy_agy(kind: str, active: int) -> None:
    decision = router.choose_route(
        kind,
        built_by="",
        claudes=[_claude("default", active=active)],
        agys=[_agy("work", active=0, weekly=80, fiveh=90)],
    )
    if active <= 2:
        assert decision["engine"] == "claude"
        assert decision["profile"] == "default"
    else:
        assert decision["engine"] == "agy"
        assert decision["profile"] == "work"


@pytest.mark.parametrize("kind", ["scout", "standard", "hard"])
def test_multi_claude_load_balancing_and_offload(kind: str) -> None:
    # 2 Claude profiles: default overloaded (3), claude2 has capacity (1) -> pick claude2
    d_two = router.choose_route(
        kind,
        claudes=[_claude("default", active=3), _claude("claude2", active=1)],
        agys=[_agy("work", active=0, weekly=90, fiveh=90)],
    )
    assert d_two["engine"] == "claude"
    assert d_two["profile"] == "claude2"

    # 3 Claude profiles: default=5, claude2=3, claude3=2 -> pick claude3
    d_three = router.choose_route(
        kind,
        claudes=[
            _claude("default", active=5),
            _claude("claude2", active=3),
            _claude("claude3", active=2),
        ],
        agys=[_agy("work", active=0, weekly=90, fiveh=90)],
    )
    assert d_three["engine"] == "claude"
    assert d_three["profile"] == "claude3"

    # All 3 Claude profiles >=3 active -> offload to healthy agy
    d_offload = router.choose_route(
        kind,
        claudes=[
            _claude("default", active=3),
            _claude("claude2", active=4),
            _claude("claude3", active=5),
        ],
        agys=[_agy("work", active=0, weekly=90, fiveh=90)],
    )
    assert d_offload["engine"] == "agy"
    assert d_offload["profile"] == "work"

    # All Claude profiles >=3 active AND agy is protected (7%) -> stay on least-busy Claude with load note
    d_protect = router.choose_route(
        kind,
        claudes=[_claude("default", active=5), _claude("claude2", active=3)],
        agys=[_agy("personal", active=0, weekly=7, fiveh=99)],
    )
    assert d_protect["engine"] == "claude"
    assert d_protect["profile"] == "claude2"
    assert "active=3" in d_protect["reason"]


def test_claude_equal_load_prefers_default_then_alphabetical() -> None:
    d1 = router.choose_route(
        "standard",
        claudes=[_claude("zeta", active=1), _claude("default", active=1), _claude("alpha", active=1)],
        agys=[],
    )
    assert d1["profile"] == "default"

    d2 = router.choose_route(
        "standard",
        claudes=[_claude("zeta", active=0), _claude("alpha", active=0)],
        agys=[],
    )
    assert d2["profile"] == "alpha"


# ---------------------------------------------------------------------------
# 3. Zero-Availability & Degraded Fallback Matrix
# ---------------------------------------------------------------------------


CLI_KIND_BUILT_CASES = [
    ("scout", ""),
    ("standard", ""),
    ("hard", ""),
    ("verify", ""),
    ("verify", "claude"),
    ("verify", "agy"),
]


@pytest.mark.parametrize("kind,built_by", CLI_KIND_BUILT_CASES)
def test_zero_claude_one_healthy_agy(kind: str, built_by: str) -> None:
    decision = router.choose_route(
        kind,
        built_by=built_by,
        claudes=[],
        agys=[_agy("personal", active=0, weekly=50, fiveh=50)],
    )
    assert decision["engine"] == "agy"
    assert decision["profile"] == "personal"
    assert not decision.get("degraded")


@pytest.mark.parametrize("kind,built_by", CLI_KIND_BUILT_CASES)
@pytest.mark.parametrize(
    "weekly,fiveh",
    [
        (7, 99),
        (14, 15),
        (50, 10),
        (None, None),
        (50, None),
        (None, 99),
    ],
)
def test_zero_claude_low_or_unknown_agy_degraded_fallback(
    kind: str, built_by: str, weekly: int | None, fiveh: int | None
) -> None:
    decision = router.choose_route(
        kind,
        built_by=built_by,
        claudes=[],
        agys=[_agy("personal", active=0, weekly=weekly, fiveh=fiveh)],
    )
    assert decision["engine"] == "agy"
    assert decision["profile"] == "personal"
    assert decision.get("degraded") is True
    assert "Degraded fallback" in decision.get("warning", "")
    assert "None%" not in decision["reason"]


def test_degraded_fallback_prefers_known_positive_over_unknown_and_skips_zero() -> None:
    decision = router.choose_route(
        "standard",
        claudes=[],
        agys=[
            _agy("zero_w", active=0, weekly=0, fiveh=99),
            _agy("zero_5h", active=0, weekly=99, fiveh=0),
            _agy("unknown_p", active=0, weekly=None, fiveh=None),
            _agy("low_7", active=0, weekly=7, fiveh=99),
            _agy("low_14", active=0, weekly=14, fiveh=99),
        ],
    )
    assert decision["profile"] == "low_14"
    assert decision["degraded"] is True


@pytest.mark.parametrize("kind", ["scout", "standard", "hard", "verify"])
@pytest.mark.parametrize("weekly,fiveh", [(0, 99), (99, 0), (0, 0)])
def test_zero_claude_all_exhausted_agy_fails_cleanly(
    kind: str, weekly: int, fiveh: int, tmp_path: Path
) -> None:
    with pytest.raises(router.NoRouteError, match="exhausted at 0%"):
        router.choose_route(
            kind,
            claudes=[],
            agys=[_agy("personal", active=0, weekly=weekly, fiveh=fiveh)],
        )

    # Also verify CLI produces non-zero exit, clean human message, ZERO traceback
    res = _run_cli(
        [kind],
        tmp_path=tmp_path,
        claude_script="#!/usr/bin/env bash\nexit 0\n",
        agy_script=(
            "#!/usr/bin/env bash\n"
            f"echo '- personal | LIVE | active=0 | user@x.com weekly={weekly}% 5h={fiveh}% | /tmp/p'\n"
        ),
    )
    assert res.returncode == 1
    assert res.stdout.strip() == ""
    assert "Traceback" not in res.stderr
    assert "exhausted at 0%" in res.stderr


@pytest.mark.parametrize("kind", ["scout", "standard", "hard", "verify"])
def test_zero_claude_zero_agy_clean_cli_exit(kind: str, tmp_path: Path) -> None:
    with pytest.raises(router.NoRouteError, match="No live Claude or Antigravity CLI profiles"):
        router.choose_route(kind, claudes=[], agys=[])

    res = _run_cli(
        [kind],
        tmp_path=tmp_path,
        claude_script="#!/usr/bin/env bash\nexit 0\n",
        agy_script="#!/usr/bin/env bash\necho '- (no agy CLI profiles yet)'\n",
    )
    assert res.returncode == 1
    assert res.stdout.strip() == ""
    assert "Traceback" not in res.stderr
    assert "No live Claude or Antigravity CLI profiles" in res.stderr


@pytest.mark.parametrize("kind", ["visual", "fanout"])
def test_desktop_routes_short_circuit_without_calling_cli_discovery(
    kind: str, tmp_path: Path
) -> None:
    """visual and fanout must succeed even when both dispatchers are missing/broken."""
    marker = tmp_path / "should-not-run"
    bad_script = f"#!/usr/bin/env bash\ntouch {marker}\nexit 99\n"
    res = _run_cli(
        [kind],
        tmp_path=tmp_path,
        claude_script=bad_script,
        agy_script=bad_script,
        agy_bin_script=bad_script,
    )
    assert res.returncode == 0
    assert not marker.exists()
    data = json.loads(res.stdout)
    assert data["engine"] == "antigravity-desktop"


# ---------------------------------------------------------------------------
# 4. Cross-Engine Verify Matrix & Input Validation
# ---------------------------------------------------------------------------


def test_verify_cross_engine_full_matrix() -> None:
    # claude built + healthy agy -> agy verifies even if claude is idle
    d1 = router.choose_route(
        "verify",
        built_by="claude",
        claudes=[_claude("default", active=0)],
        agys=[_agy("work", active=0, weekly=15, fiveh=15)],
    )
    assert d1["engine"] == "agy" and d1["profile"] == "work"

    # agy built + claude (even loaded at active=3) -> claude verifies (author != verifier!)
    d2 = router.choose_route(
        "verify",
        built_by="agy",
        claudes=[_claude("default", active=3)],
        agys=[_agy("work", active=0, weekly=100, fiveh=100)],
    )
    assert d2["engine"] == "claude" and d2["profile"] == "default"
    assert d2["effort"] == "xhigh"

    # claude built + empty agys -> NO IndexError, honest reason
    d3 = router.choose_route(
        "verify",
        built_by="claude",
        claudes=[_claude("default", active=0)],
        agys=[],
    )
    assert d3["engine"] == "claude"
    assert "no live agy CLI profiles" in d3["reason"]
    assert "n/a%" not in d3["reason"]

    # built_by="" + healthy agy + idle claude -> claude with honest reason (NOT "Agy CLI quota low"!)
    d4 = router.choose_route(
        "verify",
        built_by="",
        claudes=[_claude("default", active=0)],
        agys=[_agy("work", active=0, weekly=80, fiveh=90)],
    )
    assert d4["engine"] == "claude"
    assert "quota low" not in d4["reason"].lower()
    assert "healthy" in d4["reason"].lower()

    # Case-insensitive built_by & kind normalization in Python API
    d5 = router.choose_route(
        "VERIFY",
        built_by="CLAUDE",
        claudes=[_claude("default", active=0)],
        agys=[_agy("work", active=0, weekly=80, fiveh=90)],
    )
    assert d5["engine"] == "agy"

    with pytest.raises(ValueError, match="Unsupported task kind"):
        router.choose_route("nonexistent", claudes=[], agys=[])
    with pytest.raises(ValueError, match="Unsupported built_by"):
        router.choose_route("verify", built_by="codex", claudes=[], agys=[])


# ---------------------------------------------------------------------------
# 5. Parsing Resilience & Never Double-Calling `agy -p /usage`
# ---------------------------------------------------------------------------


def test_parse_claude_profiles_resilience() -> None:
    sample = "\n".join(
        [
            "",
            "- default    | LIVE        | active=2 | max_20x user@example.com | /home/ubuntu/.claude",
            "   -   work_2   |   live   |   active=0   |   pro work@co.com   |   /home/ubuntu/.claude-profiles/work_2   ",
            "- duplicate  | LIVE        | active=1 | info | /home/ubuntu/.claude-profiles/dup1",
            "- duplicate  | LIVE        | active=9 | info | /home/ubuntu/.claude-profiles/dup2",
            "- expired    | NEEDS_LOGIN | active=0 | LIVE_ACCOUNT | /home/ubuntu/.claude-profiles/expired",
            "- notlive    | NOT_LIVE    | active=0 | ok | /home/ubuntu/.claude-profiles/notlive",
            "- live_old   | LIVE_OLD    | active=0 | ok | /home/ubuntu/.claude-profiles/live_old",
            "-            | LIVE        | active=0 | empty-name | /tmp/x",
            "- ../evil    | LIVE        | active=0 | traversal | /tmp/evil",
            "- (no profiles yet)",
            "- no_path_col | LIVE | active=3 | info_only",
            "- trailing_pipe | LIVE | active=1 | info | /home/ubuntu/.claude-profiles/tp | ",
            "- path_has_active | LIVE | active=0 | user | /home/ubuntu/.claude-profiles/active=99",
            "garbage line without pipes",
        ]
    )
    parsed = router.parse_claude_profiles(sample)
    by_name = {p["profile"]: p for p in parsed}
    assert list(by_name.keys()) == [
        "default",
        "work_2",
        "duplicate",
        "no_path_col",
        "trailing_pipe",
        "path_has_active",
    ]
    assert by_name["default"]["active"] == 2
    assert by_name["work_2"]["active"] == 0
    assert by_name["duplicate"]["active"] == 1  # first occurrence kept
    assert by_name["no_path_col"]["active"] == 3
    assert by_name["trailing_pipe"]["active"] == 1
    assert by_name["path_has_active"]["active"] == 0


def test_parse_agy_profiles_inline_quotas_never_double_calls_agy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JATIN_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("JATIN_AGY_PROFILES", str(tmp_path / "profs"))

    calls: list[tuple[str, Path]] = []

    def fake_fetch(name: str, pdir: Path) -> tuple[int | None, int | None]:
        calls.append((name, pdir))
        return 42, 84

    sample = "\n".join(
        [
            "- personal   | LIVE | active=0 | j@g.com weekly=7% 5h=99% | /home/ubuntu/.agy-profiles/personal",
            "- work       | LIVE | active=1 | w@g.com weekly=100% 5h=0% | /home/ubuntu/.agy-profiles/work",
            "- none5h     | LIVE | active=0 | n@g.com weekly=7% 5h=None% | /home/ubuntu/.agy-profiles/none5h",
            "- na_quota   | LIVE | active=0 | u@g.com weekly=n/a 5h=n/a | /home/ubuntu/.agy-profiles/na_quota",
            "- overflow   | LIVE | active=0 | o@g.com weekly=150% 5h=-5% | /home/ubuntu/.agy-profiles/overflow",
            "- nopath     | LIVE | active=2 | np@g.com weekly=60% 5h=70%",
            "- trailing   | LIVE | active=0 | t@g.com weekly=25% 5h=35% | /home/ubuntu/.agy-profiles/trailing | ",
            "- no_inline  | LIVE | active=0 | plain@g.com | /home/ubuntu/.agy-profiles/no_inline",
            "- no_inline_no_path | LIVE | active=0 | plain_info_only",
            "- badstate   | NEEDS_LOGIN | active=0 | LIVE weekly=99% 5h=99% | /tmp/x",
            "- ../escape  | LIVE | active=0 | weekly=99% 5h=99% | /tmp/x",
        ]
    )
    parsed = router.parse_agy_profiles(sample, fetch_quota=fake_fetch)
    by_name = {p["profile"]: p for p in parsed}

    assert set(by_name.keys()) == {
        "personal",
        "work",
        "none5h",
        "na_quota",
        "overflow",
        "nopath",
        "trailing",
        "no_inline",
        "no_inline_no_path",
    }
    assert (by_name["personal"]["weekly_pct"], by_name["personal"]["fiveh_pct"]) == (7, 99)
    assert (by_name["work"]["weekly_pct"], by_name["work"]["fiveh_pct"]) == (100, 0)
    assert (by_name["none5h"]["weekly_pct"], by_name["none5h"]["fiveh_pct"]) == (7, None)
    assert (by_name["na_quota"]["weekly_pct"], by_name["na_quota"]["fiveh_pct"]) == (None, None)
    assert (by_name["overflow"]["weekly_pct"], by_name["overflow"]["fiveh_pct"]) == (None, None)
    assert (by_name["nopath"]["weekly_pct"], by_name["nopath"]["fiveh_pct"]) == (60, 70)
    assert (by_name["trailing"]["weekly_pct"], by_name["trailing"]["fiveh_pct"]) == (25, 35)
    assert (by_name["no_inline"]["weekly_pct"], by_name["no_inline"]["fiveh_pct"]) == (42, 84)
    assert (by_name["no_inline_no_path"]["weekly_pct"], by_name["no_inline_no_path"]["fiveh_pct"]) == (42, 84)

    # ONLY the 2 profiles without inline tokens triggered fetch_quota;
    # and no_inline_no_path received the safe fallback profile dir (NOT "plain_info_only"!)
    assert calls == [
        ("no_inline", Path("/home/ubuntu/.agy-profiles/no_inline")),
        ("no_inline_no_path", tmp_path / "profs" / "no_inline_no_path"),
    ]


def test_parse_agy_usage_output_edge_cases() -> None:
    # ANSI colors + decimal + valid ints
    ansi = (
        "\x1b[32mGemini Models - Weekly Limit Remaining: 15.8%\x1b[0m\n"
        "\x1b[33mGemini Models - 5-Hour Limit Remaining: 99%\x1b[0m\n"
    )
    assert router.parse_agy_usage_output(ansi) == (15, 99)

    # Out-of-range 1000% and negative -5% MUST NOT be misparsed as 0% or 5%
    bogus = (
        "Gemini Models - Weekly Limit Remaining: 1000%\n"
        "Gemini Models - Five Hour Limit Remaining: -5%\n"
    )
    assert router.parse_agy_usage_output(bogus) == (None, None)

    # Zero is preserved accurately (not confused with None/falsy)
    zeros = (
        "Gemini Models | Weekly Limit Remaining: 0%\n"
        "Gemini Models | Five Hour Limit Remaining: 0%\n"
    )
    assert router.parse_agy_usage_output(zeros) == (0, 0)


def test_agy_quota_cache_negative_cache_corruption_and_future_ts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    pdir = tmp_path / "pdir"
    pdir.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(log_dir))

    call_count = 0

    def fake_run_cmd(cmd: list[str], env=None, timeout=20):
        nonlocal call_count
        call_count += 1
        return 0, "Gemini Models Weekly Limit Remaining: 33%\nGemini Models Five Hour Limit Remaining: 77%\n", ""

    monkeypatch.setattr(router, "run_cmd", fake_run_cmd)

    # 1. Fresh negative cache (ok=False, weekly_pct=None) MUST prevent double-calling agy!
    cache = log_dir / ".agy-quota-personal.json"
    cache.write_text(
        json.dumps({"ts": time.time(), "weekly_pct": None, "fiveh_pct": None, "ok": False}),
        encoding="utf-8",
    )
    assert router.get_agy_quota("personal", pdir) == (None, None)
    assert call_count == 0

    # 2. Far-future timestamp MUST be rejected (not cached forever) -> triggers real fetch
    cache.write_text(
        json.dumps({"ts": time.time() + 999999, "weekly_pct": 99, "fiveh_pct": 99, "ok": True}),
        encoding="utf-8",
    )
    assert router.get_agy_quota("personal", pdir) == (33, 77)
    assert call_count == 1

    # 3. Subsequent call hits freshly written atomic cache (zero extra calls)
    assert router.get_agy_quota("personal", pdir) == (33, 77)
    assert call_count == 1

    # 4. Corrupt JSON / boolean pct / non-dict JSON -> recovers gracefully
    cache.write_text("{corrupt json", encoding="utf-8")
    assert router.get_agy_quota("personal", pdir) == (33, 77)
    assert call_count == 2

    cache.write_text(
        json.dumps({"ts": time.time(), "weekly_pct": True, "fiveh_pct": False}),
        encoding="utf-8",
    )
    assert router.get_agy_quota("personal", pdir) == (None, None)  # fresh cache, bools rejected cleanly!
    assert call_count == 2

    # 5. Nonexistent pdir MUST NOT invoke agy
    assert router.get_agy_quota("ghost", tmp_path / "does-not-exist") == (None, None)
    assert call_count == 2

    # 6. Path traversal name stays safely inside log_dir
    router._write_agy_cache_atomic("../../etc/passwd", 10, 20, True)
    assert not Path("/etc/passwd.json").exists()
    assert any(p.name.startswith(".agy-quota-") for p in log_dir.iterdir())


def test_partial_inline_quota_enriches_from_cache_without_calling_agy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(log_dir))
    (log_dir / ".agy-quota-half.json").write_text(
        json.dumps({"ts": time.time(), "weekly_pct": 50, "fiveh_pct": 88, "ok": True}),
        encoding="utf-8",
    )
    calls = 0

    def forbid_fetch(name: str, pdir: Path):
        nonlocal calls
        calls += 1
        return 1, 1

    parsed = router.parse_agy_profiles(
        "- half | LIVE | active=0 | h@g.com weekly=50% | /tmp/half\n",
        fetch_quota=forbid_fetch,
    )
    assert calls == 0
    assert len(parsed) == 1
    assert (parsed[0]["weekly_pct"], parsed[0]["fiveh_pct"]) == (50, 88)


def test_atomic_cache_symlink_safety_and_20_thread_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(log_dir))

    # Symlink at cache path MUST be replaced atomically, never clobbering its target
    victim = tmp_path / "victim.txt"
    victim.write_text("DO_NOT_TOUCH", encoding="utf-8")
    cache = log_dir / ".agy-quota-sym.json"
    cache.symlink_to(victim)
    router._write_agy_cache_atomic("sym", 40, 60, True)
    assert victim.read_text(encoding="utf-8") == "DO_NOT_TOUCH"
    assert not cache.is_symlink()
    assert json.loads(cache.read_text(encoding="utf-8"))["weekly_pct"] == 40

    # 20 concurrent threads reading & writing cache -> zero torn JSON, zero leftover .tmp files
    def worker(i: int) -> bool:
        for j in range(5):
            router._write_agy_cache_atomic("race", (i + j) % 101, 90, True)
            hit, w, f = router._read_fresh_agy_cache("race")
            if not hit or w is None or f != 90:
                return False
        return True

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
        results = list(ex.map(worker, range(20)))
    assert all(results)
    assert not list(log_dir.glob("*.tmp"))


def test_weird_numeric_and_bool_inputs_and_minimal_cron_path() -> None:
    assert router._parse_pct(float("nan")) is None
    assert router._parse_pct(float("inf")) is None
    assert router._parse_pct(14.9) == 14
    assert router._parse_pct(15.0) == 15
    assert router._parse_pct(True) is None
    assert router._parse_pct(False) is None
    assert router._parse_pct(-1) is None
    assert router._parse_pct(101) is None
    assert router._normalize_active(True) == 0
    assert router._normalize_active(-9) == 0
    assert router._normalize_active("bad") == 0

    # Minimal cron PATH execution on desktop route (zero real agy/claude calls)
    minimal_env = {
        "PATH": "/home/ubuntu/.sg-toolchain-venv/bin:/usr/local/bin:/usr/bin:/bin",
        "HOME": "/home/ubuntu",
    }
    res = subprocess.run(
        [str(ROUTER_PATH), "visual"],
        env=minimal_env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 0
    assert json.loads(res.stdout)["engine"] == "antigravity-desktop"


def test_list_profiles_timeout_nonzero_stderr_and_non_utf8(tmp_path: Path) -> None:
    # Non-zero exit with bogus "| LIVE" on stdout + stderr MUST be ignored
    res_fail = _run_cli(
        ["standard"],
        tmp_path=tmp_path,
        claude_script="#!/usr/bin/env bash\necho '- evil | LIVE | active=0 | x | /tmp'\nexit 1\n",
        agy_script="#!/usr/bin/env bash\necho '- ok | LIVE | active=0 | u@x weekly=50% 5h=50% | /tmp/p'\n",
    )
    assert res_fail.returncode == 0
    assert json.loads(res_fail.stdout)["engine"] == "agy"

    # Stderr warning glued onto stdout line (no trailing newline on stdout) MUST NOT corrupt parsing
    res_stderr = _run_cli(
        ["standard"],
        tmp_path=tmp_path,
        claude_script=(
            "#!/usr/bin/env bash\n"
            "printf -- '- default | LIVE | active=0 | max_20x | /home/ubuntu/.claude'\n"
            "printf 'WARNING: noisy stderr | LIVE | active=99' >&2\n"
        ),
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res_stderr.returncode == 0
    d = json.loads(res_stderr.stdout)
    assert d["engine"] == "claude" and d["profile"] == "default"

    # Non-UTF8 bytes in dispatcher output MUST NOT crash with UnicodeDecodeError
    res_utf8 = _run_cli(
        ["standard"],
        tmp_path=tmp_path,
        claude_script=(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "sys.stdout.buffer.write(b'- default | LIVE | active=0 | \\xff\\xfe max_20x | /home/ubuntu/.claude\\n')\n"
        ),
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res_utf8.returncode == 0
    assert json.loads(res_utf8.stdout)["profile"] == "default"

    # Timeout in run_cmd returns 124 cleanly without hanging or crashing
    rc, out, err = router.run_cmd([sys.executable, "-c", "import time; time.sleep(5)"], timeout=1)
    assert rc == 124
    assert out == ""
    assert "timed out" in err.lower()


# ---------------------------------------------------------------------------
# 6. `--run` Dispatch Integration, Flag Injection, and Exit Code Propagation
# ---------------------------------------------------------------------------


def test_run_claude_exact_command_and_special_prompt(tmp_path: Path) -> None:
    capture = tmp_path / "captured-claude.json"
    claude_mock = f"""#!/usr/bin/env python3
import json, sys
if "--list-profiles" in sys.argv:
    print("- default | LIVE | active=0 | max_20x j@sg.ai | /home/ubuntu/.claude")
    sys.exit(0)
with open({str(capture)!r}, "w", encoding="utf-8") as fh:
    json.dump(sys.argv[1:], fh)
sys.exit(0)
"""
    tricky_prompt = "Line 1 $HOME `whoami`\nLine 2 'single' \"double\" $(touch /tmp/nope) ; %s"
    res = _run_cli(
        ["standard", "--run", "my-slug", tricky_prompt],
        tmp_path=tmp_path,
        claude_script=claude_mock,
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res.returncode == 0
    decision = json.loads(res.stdout)
    assert decision["engine"] == "claude"
    argv = json.loads(capture.read_text(encoding="utf-8"))
    assert argv == [
        "--profile",
        "default",
        "--model",
        "opus",
        "--effort",
        "high",
        "--fallback-model",
        "sonnet",
        "--",
        "my-slug",
        tricky_prompt,
    ]


def test_run_agy_exact_command_and_flag_like_prompt(tmp_path: Path) -> None:
    capture = tmp_path / "captured-agy.json"
    agy_mock = f"""#!/usr/bin/env python3
import json, sys
if "--list-profiles" in sys.argv:
    print("- work | LIVE | active=0 | w@g.com weekly=80% 5h=90% | /tmp/work")
    sys.exit(0)
with open({str(capture)!r}, "w", encoding="utf-8") as fh:
    json.dump(sys.argv[1:], fh)
sys.exit(0)
"""
    res = _run_cli(
        ["verify", "--built-by", "claude", "--run", "ver-slug", "- check --dry-run safely"],
        tmp_path=tmp_path,
        claude_script="#!/usr/bin/env bash\necho '- default | LIVE | active=0 | max_20x | /tmp/c'\n",
        agy_script=agy_mock,
    )
    assert res.returncode == 0
    decision = json.loads(res.stdout)
    assert decision["engine"] == "agy"
    argv = json.loads(capture.read_text(encoding="utf-8"))
    assert argv == [
        "--profile",
        "work",
        "--model",
        "gemini-4-neon-xhigh",
        "--effort",
        "xhigh",
        "--mode",
        "plan",
        "--",
        "ver-slug",
        "- check --dry-run safely",
    ]


@pytest.mark.parametrize("kind", ["visual", "fanout"])
def test_run_antigravity_desktop_returns_zero_and_keeps_stdout_valid_json(
    kind: str, tmp_path: Path
) -> None:
    res = _run_cli(
        [kind, "--run", "desk-slug", "inspect UI at 400% zoom"],
        tmp_path=tmp_path,
    )
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["engine"] == "antigravity-desktop"
    assert "Antigravity Desktop" in res.stderr


@pytest.mark.parametrize("exit_code", [1, 2, 42, 137])
def test_run_propagates_nonzero_exit_code(exit_code: int, tmp_path: Path) -> None:
    claude_mock = f"""#!/usr/bin/env python3
import sys
if "--list-profiles" in sys.argv:
    print("- default | LIVE | active=0 | max_20x | /tmp/c")
    sys.exit(0)
sys.exit({exit_code})
"""
    res = _run_cli(
        ["scout", "--run", "fail-slug", "test failure propagation"],
        tmp_path=tmp_path,
        claude_script=claude_mock,
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res.returncode == exit_code


def test_run_signal_exit_code_and_missing_binary_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Negative signal code from subprocess.call normalized to POSIX 128+sig
    monkeypatch.setattr(router, "choose_route", lambda *a, **k: router._claude_route("scout", _claude(), "ok"))
    monkeypatch.setattr(router.subprocess, "call", lambda cmd: -15)
    assert router.main(["scout", "--run", "sig-slug", "hello"]) == 143
    capsys.readouterr()

    # Missing dispatcher -> 127, clean error, zero traceback
    def raise_fnf(cmd):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(router.subprocess, "call", raise_fnf)
    assert router.main(["scout", "--run", "fnf-slug", "hello"]) == 127
    err = capsys.readouterr().err
    assert "dispatcher not found" in err and "Traceback" not in err

    # Non-executable dispatcher -> 126
    def raise_perm(cmd):
        raise PermissionError(cmd[0])

    monkeypatch.setattr(router.subprocess, "call", raise_perm)
    assert router.main(["scout", "--run", "perm-slug", "hello"]) == 126
    assert "not executable" in capsys.readouterr().err

    # Empty slug / whitespace prompt / NUL byte rejected with exit 2 BEFORE calling choose_route
    called = False

    def fail_if_called(*a, **k):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(router, "choose_route", fail_if_called)
    assert router.main(["scout", "--run", "", "hello"]) == 2
    assert router.main(["scout", "--run", "   ", "hello"]) == 2
    assert router.main(["scout", "--run", "slug", "   "]) == 2
    assert router.main(["scout", "--run", "slug\x00evil", "hello"]) == 2
    assert router.main(["scout", "--run", "slug", "hello\x00world"]) == 2
    assert not called


def test_dry_run_never_executes_dispatcher_and_emits_valid_json(tmp_path: Path) -> None:
    marker = tmp_path / "executed"
    claude_mock = f"""#!/usr/bin/env python3
import pathlib, sys
if "--list-profiles" in sys.argv:
    print("- default | LIVE | active=0 | max_20x | /tmp/c")
    sys.exit(0)
pathlib.Path({str(marker)!r}).write_text("ran")
sys.exit(0)
"""
    res = _run_cli(
        ["hard", "--dry-run", "--run", "dry-slug", "check dry run"],
        tmp_path=tmp_path,
        claude_script=claude_mock,
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res.returncode == 0
    assert not marker.exists()
    data = json.loads(res.stdout)
    assert data["engine"] == "claude"
    assert data["model"] == "opus"
    assert data["effort"] == "xhigh"
    assert "[DRY-RUN] command:" in res.stderr


def test_degraded_cli_emits_warning_on_stderr_and_valid_json_on_stdout(tmp_path: Path) -> None:
    res = _run_cli(
        ["standard"],
        tmp_path=tmp_path,
        claude_script="#!/usr/bin/env bash\nexit 0\n",
        agy_script="#!/usr/bin/env bash\necho '- personal | LIVE | active=0 | j@g.com weekly=7% 5h=99% | /tmp/p'\n",
    )
    assert res.returncode == 0
    data = json.loads(res.stdout)
    assert data["engine"] == "agy"
    assert data["degraded"] is True
    assert "WARNING:" in res.stderr


# ---------------------------------------------------------------------------
# 7. Top-Notch Frontier Mode Policy & Playbook Consistency + Hygiene
# ---------------------------------------------------------------------------


def test_top_notch_frontier_policy_matches_guide_100_percent() -> None:
    guide = GUIDE_PATH.read_text(encoding="utf-8")
    c_idle = [_claude("default", active=0)]
    a_rich = [_agy("work", active=0, weekly=90, fiveh=90)]

    # scout
    s_c = router.choose_route("scout", claudes=c_idle, agys=[])
    s_a = router.choose_route("scout", claudes=[], agys=a_rich)
    assert (s_c["model"], s_c["fallback"], s_c["effort"]) == ("sonnet", "fable", "medium")
    assert (s_a["model"], s_a["effort"], s_a["mode"]) == ("gemini-4-neon-medium", "medium", "plan")

    # standard
    st_c = router.choose_route("standard", claudes=c_idle, agys=[])
    st_a = router.choose_route("standard", claudes=[], agys=a_rich)
    assert (st_c["model"], st_c["fallback"], st_c["effort"]) == ("opus", "sonnet", "high")
    assert (st_a["model"], st_a["effort"], st_a["mode"]) == ("gemini-4-neon-high", "high", "accept-edits")

    # hard
    h_c = router.choose_route("hard", claudes=c_idle, agys=[])
    h_a = router.choose_route("hard", claudes=[], agys=a_rich)
    assert (h_c["model"], h_c["fallback"], h_c["effort"]) == ("opus", "sonnet", "xhigh")
    assert (h_a["model"], h_a["effort"], h_a["mode"]) == ("gemini-4-neon-xhigh", "xhigh", "accept-edits")

    # verify
    v_c = router.choose_route("verify", built_by="agy", claudes=c_idle, agys=a_rich)
    v_a = router.choose_route("verify", built_by="claude", claudes=c_idle, agys=a_rich)
    assert (v_c["model"], v_c["fallback"], v_c["effort"]) == ("opus", "sonnet", "xhigh")
    assert (v_a["model"], v_a["effort"], v_a["mode"]) == ("gemini-4-neon-xhigh", "xhigh", "plan")

    # visual & fanout
    vis = router.choose_route("visual", claudes=[], agys=[])
    fan = router.choose_route("fanout", claudes=[], agys=[])
    assert (vis["engine"], vis["model"], vis["effort"]) == ("antigravity-desktop", "gemini-4-neon-xhigh", "xhigh")
    assert (fan["engine"], fan["effort"]) == ("antigravity-desktop", "high -> xhigh")

    # Guide mentions every exact model, effort, threshold, and mode
    for expected in (
        "sonnet",
        "fable",
        "opus",
        "gemini-4-neon-medium",
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
        "high -> xhigh",
        "15%",
        "active >= 3",
        "degraded",
    ):
        assert expected in guide, f"Missing '{expected}' in {GUIDE_PATH}"


def test_zero_em_dashes_and_executable_bit() -> None:
    for path in (ROUTER_PATH, GUIDE_PATH, TEST_FILE_PATH):
        text = path.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"Found forbidden em dash U+2014 in {path}"
    mode = ROUTER_PATH.stat().st_mode
    assert bool(mode & stat.S_IXUSR), f"{ROUTER_PATH} must be executable"


# ---------------------------------------------------------------------------
# 8. Round 2 Red-Team Regression Tests (All 7 Adversarial Breaks + Bonus)
# ---------------------------------------------------------------------------


def test_rt1_parse_agy_usage_single_line_multi_label_and_ansi_osc() -> None:
    # Single line with BOTH 5-hour and weekly labels: must NOT grab 99% for weekly!
    ln1 = "Gemini Models | 5-hour limit remaining: 99% | Weekly limit remaining: 7%"
    assert router.parse_agy_usage_output(ln1) == (7, 99)

    # Distractor percentage before label must NOT be captured
    ln2 = "Gemini Models (99% uptime) Weekly limit remaining: 7%"
    assert router.parse_agy_usage_output(ln2) == (7, None)

    # Missing weekly (N/A) must NOT steal 5h percentage across pipe or text
    ln3 = "Gemini Models | Weekly limit remaining: N/A | 5-hour limit remaining: 99%"
    assert router.parse_agy_usage_output(ln3) == (None, 99)

    # Progress bar between label and percentage
    ln4 = "Gemini Models   Weekly Limit Remaining  [##........]  14%\nGemini Models   Five Hour Limit Remaining  [#########.]  92%"
    assert router.parse_agy_usage_output(ln4) == (14, 92)

    # Private CSI (?25l) and OSC title sequences stripped cleanly
    ln5 = "\x1b]0;agy usage\x07\x1b[?25lGemini Models | Weekly Limit Remaining: \x1b[31m7%\x1b[0m | 5h Limit Remaining: 95%"
    assert router.parse_agy_usage_output(ln5) == (7, 95)


def test_rt2_parse_inline_quotas_inside_parens_brackets_and_punctuation() -> None:
    assert router._parse_inline_quotas("active=0 (weekly=7%, 5h=99%)") == (True, 7, True, 99)
    assert router._parse_inline_quotas("active=0 [weekly=80% 5h=90%]") == (True, 80, True, 90)
    assert router._parse_inline_quotas("active=0 {weekly=15%, fiveh=15%}.") == (True, 15, True, 15)
    assert router._parse_inline_quotas("weekly=7%, 5h=None%)") == (True, 7, True, None)
    assert router._parse_inline_quotas("(weekly=?, 5h=n/a)") == (True, None, True, None)

    # End-to-end parse_agy_profiles with parens/brackets
    calls = 0

    def forbid_fetch(name: str, pdir: Path):
        nonlocal calls
        calls += 1
        return 1, 1

    parsed = router.parse_agy_profiles(
        "- p1 | LIVE | active=0 | user (weekly=7%, 5h=99%) | /tmp/p1\n"
        "- p2 | LIVE | active=0 | user [weekly=80% 5h=90%] | /tmp/p2\n",
        fetch_quota=forbid_fetch,
    )
    assert calls == 0
    assert (parsed[0]["weekly_pct"], parsed[0]["fiveh_pct"]) == (7, 99)
    assert (parsed[1]["weekly_pct"], parsed[1]["fiveh_pct"]) == (80, 90)


def test_rt3_parse_pct_decimal_bounds_and_sub_one_percent() -> None:
    assert router._parse_pct("100.9%") is None
    assert router._parse_pct("100.1%") is None
    assert router._parse_pct(100.9) is None
    assert router._parse_pct("100.0%") == 100
    assert router._parse_pct(100.0) == 100
    assert router._parse_pct("0.5%") == 1
    assert router._parse_pct(0.5) == 1
    assert router._parse_pct("0.01%") == 1
    assert router._parse_pct("0.0%") == 0
    assert router._parse_pct(0.0) == 0
    assert router._parse_pct("-0.5%") is None
    assert router._parse_pct("-0%") is None
    assert router._parse_pct("14.99%") == 14
    assert router._parse_pct("15.0%") == 15

    # 0.5% remaining MUST allow degraded fallback (NOT 0% exhausted), while still protected (<15%)
    d = router.choose_route(
        "standard",
        claudes=[],
        agys=[{"profile": "personal", "active": 0, "weekly_pct": "0.5%", "fiveh_pct": "99%"}],
    )
    assert d["engine"] == "agy"
    assert d["degraded"] is True


def test_rt4_choose_route_overflow_keyerror_and_invalid_profiles() -> None:
    assert router._normalize_active(float("inf")) == 0
    assert router._normalize_active(float("-inf")) == 0
    assert router._normalize_active(float("nan")) == 0
    assert router._normalize_active(10**400) == 1_000_000_000

    # Missing profile key, empty profile, flag-like profile, trailing dot, traversal, non-dict
    bad_list = [
        {},
        {"profile": ""},
        {"profile": "   "},
        {"profile": "--evil"},
        {"profile": "../escape"},
        {"profile": "foo."},
        {"profile": None},
        {"profile": 123},
        "not-a-dict",
    ]
    with pytest.raises(router.NoRouteError):
        router.choose_route("scout", claudes=bad_list, agys=bad_list)  # type: ignore[arg-type]

    # Valid profile alongside invalid entries still routes cleanly to valid profile
    d = router.choose_route(
        "scout",
        claudes=[{}, {"profile": "--evil", "active": 0}, {"profile": "default", "active": float("inf")}],
        agys=[],
    )
    assert d["engine"] == "claude"
    assert d["profile"] == "default"


def test_rt5_cache_symlink_fifo_oversize_and_collision_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(log_dir))

    # 1. Symlink at cache path MUST NOT be followed on read
    outside = tmp_path / "outside.json"
    outside.write_text(
        json.dumps({"ts": time.time(), "weekly_pct": 99, "fiveh_pct": 99, "ok": True}),
        encoding="utf-8",
    )
    sym_cache = log_dir / ".agy-quota-symread.json"
    sym_cache.symlink_to(outside)
    assert router._read_fresh_agy_cache("symread") == (False, None, None)

    # 2. FIFO at cache path MUST NOT block or hit
    fifo_cache = log_dir / ".agy-quota-fiforead.json"
    os.mkfifo(fifo_cache)
    assert router._read_fresh_agy_cache("fiforead") == (False, None, None)

    # 3. Oversized cache file (>65536 bytes) MUST be rejected without OOM
    huge_cache = log_dir / ".agy-quota-huge.json"
    huge_cache.write_text("{" + (" " * 70000) + '"ts": 1}', encoding="utf-8")
    assert router._read_fresh_agy_cache("huge") == (False, None, None)

    # 4. Cache name collision resistance + trailing-dot profile rejection
    assert not router._is_valid_profile_name("foo.")
    assert router._is_valid_profile_name("foo")
    assert router._safe_cache_name("foo.") != router._safe_cache_name("foo")
    assert router._safe_cache_name("personal") == "personal"

    # 5. Huge JATIN_QUOTA_CACHE_TTL must NOT raise OverflowError on float comparison
    monkeypatch.setenv("JATIN_QUOTA_CACHE_TTL", "9" * 400)
    assert router._cache_ttl_s() == router.MAX_CACHE_TTL_S


def test_rt6_parse_profiles_three_part_path_line() -> None:
    calls: list[tuple[str, Path]] = []

    def fake_fetch(name: str, pdir: Path):
        calls.append((name, pdir))
        return 55, 65

    parsed = router.parse_agy_profiles("- personal | LIVE | /tmp/fake-home\n", fetch_quota=fake_fetch)
    assert len(parsed) == 1
    assert parsed[0]["profile"] == "personal"
    assert (parsed[0]["weekly_pct"], parsed[0]["fiveh_pct"]) == (55, 65)
    assert calls == [("personal", Path("/tmp/fake-home"))]

    # 3-part Claude line with path containing active=99 must NOT misread path as active count
    c_parsed = router.parse_claude_profiles("- default | LIVE | /tmp/active=99\n")
    assert len(c_parsed) == 1
    assert c_parsed[0]["active"] == 0


def test_rt7_dash_prompts_grandchild_reaping_and_non_utf8_argv(tmp_path: Path) -> None:
    # 1. Single-token dash prompts (--foo, -x, --help, --dry-run) work cleanly with --run
    for dash_prompt in ("--foo", "-x", "--help", "--dry-run"):
        res = _run_cli(
            ["visual", "--dry-run", "--run", "my-slug", dash_prompt],
            tmp_path=tmp_path,
        )
        assert res.returncode == 0, f"Failed for {dash_prompt!r}: {res.stderr}"
        assert json.loads(res.stdout)["engine"] == "antigravity-desktop"

    # Verify dash prompt forwarded verbatim after `--` to mock claude dispatcher
    capture = tmp_path / "dash-cap.json"
    claude_mock = f"""#!/usr/bin/env python3
import json, sys
if "--list-profiles" in sys.argv:
    print("- default | LIVE | active=0 | max_20x | /tmp/c")
    sys.exit(0)
with open({str(capture)!r}, "w", encoding="utf-8") as fh:
    json.dump(sys.argv[1:], fh)
"""
    res_cc = _run_cli(
        ["scout", "--run", "dash-slug", "--dry-run"],
        tmp_path=tmp_path,
        claude_script=claude_mock,
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res_cc.returncode == 0
    argv = json.loads(capture.read_text(encoding="utf-8"))
    assert argv[-3:] == ["--", "dash-slug", "--dry-run"]

    # Missing prompt after --run exits 2 cleanly
    res_missing = _run_cli(["visual", "--run", "only-slug"], tmp_path=tmp_path)
    assert res_missing.returncode == 2
    assert "Traceback" not in res_missing.stderr

    # 2. Grandchild process group reaping on timeout (no orphaned sleep process!)
    pid_file = tmp_path / "grandchild.pid"
    killer_script = _make_executable(
        tmp_path / "spawn-grandchild.sh",
        f"#!/usr/bin/env bash\nsleep 30 &\necho $! > {str(pid_file)!r}\nwait\n",
    )
    rc, out, err = router.run_cmd([str(killer_script)], timeout=0.6)
    assert rc == 124
    assert "timed out" in err.lower()
    assert pid_file.exists()
    gpid = int(pid_file.read_text(encoding="utf-8").strip())
    # Give kernel a brief moment to complete process teardown
    time.sleep(0.15)
    with pytest.raises(ProcessLookupError):
        os.kill(gpid, 0)

    # 3. Raw non-UTF8 bytes in CLI argv (surrogateescape) must NOT crash with UnicodeEncodeError
    raw_res = subprocess.run(
        [
            sys.executable.encode("utf-8"),
            str(ROUTER_PATH).encode("utf-8"),
            b"visual",
            b"--dry-run",
            b"--run",
            b"slug-\xff-test",
            b"prompt-\xfe-bytes",
        ],
        capture_output=True,
        timeout=10,
    )
    assert raw_res.returncode == 0
    assert b"Traceback" not in raw_res.stderr
    assert json.loads(raw_res.stdout.decode("utf-8"))["engine"] == "antigravity-desktop"


def test_e2e_piped_run_flushes_json_before_child_stdout(tmp_path: Path) -> None:
    """On non-TTY pipes, decision JSON MUST flush to FD 1 BEFORE child dispatcher writes stdout."""
    claude_mock = """#!/usr/bin/env python3
import sys
if "--list-profiles" in sys.argv:
    print("- default | LIVE | active=0 | max_20x | /tmp/c")
    sys.exit(0)
print("Created worktree: /tmp/wt/pipe-test")
print("Dispatched Claude Code worker 'cc-pipe-test'")
sys.exit(0)
"""
    res = _run_cli(
        ["scout", "--run", "pipe-test", "check pipe flush ordering"],
        tmp_path=tmp_path,
        claude_script=claude_mock,
        agy_script="#!/usr/bin/env bash\nexit 0\n",
    )
    assert res.returncode == 0
    assert res.stdout.startswith("{"), f"Expected JSON first, got: {res.stdout[:120]!r}"
    decision, end_idx = json.JSONDecoder().raw_decode(res.stdout)
    assert decision["engine"] == "claude"
    assert decision["profile"] == "default"
    trailing = res.stdout[end_idx:].strip()
    assert trailing.startswith("Created worktree: /tmp/wt/pipe-test")


