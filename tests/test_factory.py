"""Comprehensive unit, adversarial, and end-to-end tests for jatin-pipeline & jatin-factory."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"


def _load_script(name: str):
    path = BIN_DIR / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


pipeline = _load_script("jatin-pipeline")
factory = _load_script("jatin-factory")
status_mod = _load_script("jatin-status")


# ---------------------------------------------------------------------------
# 1. CLI --help regression tests across all scripts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "script",
    ["jatin-dispatch", "jatin-agy-dispatch", "jatin-auto", "jatin-talk", "jatin-status", "jatin-pipeline", "jatin-factory"],
)
def test_all_cli_help_exit_zero(script: str):
    proc = subprocess.run([str(BIN_DIR / script), "--help"], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"{script} --help failed: {proc.stderr}"
    assert "usage:" in proc.stdout.lower()


def test_claude_and_agy_binaries_resolve_to_real_executables():
    assert os.access(factory.get_claude_bin(), os.X_OK), f"factory claude not executable: {factory.get_claude_bin()}"
    assert os.access(pipeline.get_claude_bin(), os.X_OK), f"pipeline claude not executable: {pipeline.get_claude_bin()}"
    assert os.access(pipeline.get_agy_bin(), os.X_OK), f"pipeline agy not executable: {pipeline.get_agy_bin()}"


# ---------------------------------------------------------------------------
# 2. jatin-pipeline guards & parsers
# ---------------------------------------------------------------------------

def test_protected_paths_and_allowed_paths():
    assert pipeline.is_protected_path("trial/api/studio.js")
    assert pipeline.is_protected_path(".github/workflows/fleet-api.yml")
    assert pipeline.is_protected_path("./.github/workflows/pr-checks.yml")
    assert pipeline.is_protected_path(".github/ci/auto_merge_policy.py")
    assert factory.is_protected_path(".github/workflows/auto-merge.yml")
    assert factory.norm_path("file:.github/CODEOWNERS") == ".github/CODEOWNERS"
    assert pipeline.is_protected_path("trial/edits/gateway.cjs")
    assert pipeline.is_protected_path("ops/switches/registry.json")
    assert pipeline.is_protected_path("ops/fleet/promote.py")
    assert not pipeline.is_protected_path("trial/studio/cinema.js")
    assert not pipeline.is_protected_path("trial/tests/foo.test.cjs")
    assert not pipeline.is_protected_path("ops/world4d/foo.py")
    assert not pipeline.is_protected_path("ops/training/flywheel_run.py")


def test_scan_diff_hygiene_blocks_em_dash_and_ai_attribution_only_on_added_lines():
    clean_diff = (
        "diff --git a/a.js b/a.js\n"
        "--- a/a.js\n"
        "+++ b/a.js\n"
        "-// old em dash \u2014 removed\n"
        "-// Co-Authored-By: Someone\n"
        "+// clean dash - added\n"
    )
    assert pipeline.scan_diff_hygiene(clean_diff) == []

    bad_diff = (
        "diff --git a/a.js b/a.js\n"
        "+++ b/a.js\n"
        "+const msg = 'bad \u2014 dash';\n"
        "+// Co-Authored-By: Claude\n"
    )
    issues = pipeline.scan_diff_hygiene(bad_diff)
    assert len(issues) == 2
    assert any("em dash" in i.lower() for i in issues)
    assert any("attribution" in i.lower() for i in issues)


def test_foreign_leased_paths_filters_expired_and_self():
    now = time.time()
    my_host = os.uname().nodename
    leases = [
        {"path": "file:trial/edits/advance.cjs", "owner": "ip-172-31-1-51", "expires_at": now + 300},
        {"path": "file:trial/edits/server.cjs", "owner": "ip-172-31-1-51:platform", "expires_at": now + 300},
        {"path": "file:trial/studio/old.js", "owner": "ip-172-31-1-51", "expires_at": now - 10},
        {"path": "file:trial/studio/mine.js", "owner": "jatin", "expires_at": now + 300},
        {"path": "file:ops/world4d/self_hook.py", "owner": f"{my_host}:fae31787", "expires_at": now + 300},
    ]
    res = pipeline.foreign_leased_paths(leases)
    assert res == {"trial/edits/advance.cjs", "trial/edits/server.cjs"}


def test_clean_pr_title_enforces_why_and_strips_slop():
    assert pipeline.clean_pr_title("fix(studio): stop toast \u2014 bug", "WHY-1") == "fix(studio): WHY-1 stop toast - bug"
    assert pipeline.clean_pr_title("refactor(hub): WHY-2 slim code", "WHY-1") == "refactor(hub): WHY-2 slim code"
    assert pipeline.clean_pr_title("cleanup dead file", "WHY-1") == "fix(trial): WHY-1 cleanup dead file"


def test_parse_verifier_json_handles_fenced_raw_and_malformed():
    txt = 'Review notes\n```json\n{"verdict":"PASS","p0_count":0,"p1_count":0,"why_tag":"WHY-1","pr_title":"fix(a): WHY-1 ok","summary":"clean","issues":[]}\n```'
    parsed = pipeline.parse_verifier_json(txt)
    assert parsed is not None
    assert parsed["verdict"] == "PASS"
    assert parsed["p0_count"] == 0

    raw_fail = 'Verdict: {"verdict": "FAIL", "p0_count": 1, "issues": ["null crash"]}'
    parsed2 = pipeline.parse_verifier_json(raw_fail)
    assert parsed2 is not None
    assert parsed2["verdict"] == "FAIL"
    assert parsed2["p0_count"] == 1
    assert parsed2["issues"] == ["null crash"]

    assert pipeline.parse_verifier_json("no json here at all") is None


def test_choose_engine_parses_jatin_auto_json_and_respects_quota_protection():
    auto_json = json.dumps({
        "engine": "claude",
        "profile": "default",
        "model": "opus",
        "effort": "xhigh",
        "reason": "agy quota protected (<15%)",
    })
    with mock.patch.object(pipeline, "run_cmd", return_value=(0, auto_json, "")):
        cfg = pipeline.choose_engine("auto", kind="verify", built_by="claude")
    assert cfg == {"engine": "claude", "profile": "default", "model": "opus", "effort": "xhigh"}

    agy_json = json.dumps({
        "engine": "agy",
        "profile": "personal",
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
    })
    with mock.patch.object(pipeline, "run_cmd", return_value=(0, agy_json, "")):
        cfg2 = pipeline.choose_engine("auto", kind="verify", built_by="claude")
    assert cfg2["engine"] == "agy"
    assert cfg2["model"] == "gemini-4-neon-xhigh"


def _init_temp_git_repo(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    (repo / "trial" / "studio").mkdir(parents=True)
    (repo / "trial" / "studio" / "demo.js").write_text("export const x = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=repo, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=repo, check=True, capture_output=True)
    return repo, bare


def test_pipeline_end_to_end_gate_self_heal_and_verifier_pass(tmp_path: Path, monkeypatch):
    repo, _ = _init_temp_git_repo(tmp_path)
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("JATIN_REPO", str(repo))
    monkeypatch.setenv("JATIN_WT_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs_dir))
    monkeypatch.setenv("JATIN_TALK_BIN", str(tmp_path / "no-talk"))

    builder_calls = {"n": 0}
    verifier_calls = {"n": 0}

    def fake_invoke_ai(*, engine, profile, model, effort, prompt, cwd, read_only=False, timeout=480.0):
        if not read_only:
            builder_calls["n"] += 1
            if builder_calls["n"] == 1:
                # Round 1: introduce forbidden em dash so deterministic gate triggers auto-repair!
                (cwd / "trial" / "studio" / "demo.js").write_text("export const x = 2; // bad \u2014 dash\n", encoding="utf-8")
            else:
                assert "em dash" in prompt.lower()
                (cwd / "trial" / "studio" / "demo.js").write_text("export const x = 2; // clean fix\n", encoding="utf-8")
            return 0, "edited"
        verifier_calls["n"] += 1
        return 0, '```json\n{"verdict":"PASS","p0_count":0,"p1_count":0,"why_tag":"WHY-1","pr_title":"fix(studio): WHY-1 update demo","summary":"Verified clean.","issues":[]}\n```'

    with (
        mock.patch.object(pipeline, "fetch_active_leases", return_value=(True, [])),
        mock.patch.object(pipeline, "choose_engine", side_effect=[
            {"engine": "claude", "profile": "default", "model": "opus", "effort": "high"},
            {"engine": "agy", "profile": "personal", "model": "gemini-4-neon-xhigh", "effort": "xhigh"},
        ]),
        mock.patch.object(pipeline, "invoke_ai", side_effect=fake_invoke_ai),
        mock.patch.object(pipeline, "open_or_update_pr", return_value=(True, "https://github.com/org/repo/pull/999")),
    ):
        rc = pipeline.run_pipeline(
            slug="demo-fix",
            title="fix(studio): update demo",
            task_prompt="Update x to 2",
            max_rounds=2,
        )

    assert rc == 0
    assert builder_calls["n"] == 2
    assert verifier_calls["n"] == 1
    metrics = [json.loads(ln) for ln in (runs_dir / "factory-metrics.jsonl").read_text().splitlines()]
    assert metrics[-1]["status"] == "PR_OPENED"
    assert metrics[-1]["cross_engine"] is True
    assert metrics[-1]["rounds"] == 2


def test_pipeline_fails_closed_when_verifier_rejects_all_rounds(tmp_path: Path, monkeypatch):
    repo, _ = _init_temp_git_repo(tmp_path)
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("JATIN_REPO", str(repo))
    monkeypatch.setenv("JATIN_WT_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs_dir))
    monkeypatch.setenv("JATIN_TALK_BIN", str(tmp_path / "no-talk"))

    def fake_invoke_ai(*, engine, profile, model, effort, prompt, cwd, read_only=False, timeout=480.0):
        if not read_only:
            (cwd / "trial" / "studio" / "demo.js").write_text("export const x = 3;\n", encoding="utf-8")
            return 0, "edited"
        return 0, '```json\n{"verdict":"FAIL","p0_count":1,"p1_count":0,"issues":["Breaks caller"]}\n```'

    open_pr_mock = mock.MagicMock(return_value=(True, "should-not-run"))
    with (
        mock.patch.object(pipeline, "fetch_active_leases", return_value=(True, [])),
        mock.patch.object(pipeline, "choose_engine", side_effect=[
            {"engine": "claude", "profile": "default", "model": "opus", "effort": "high"},
            {"engine": "agy", "profile": "personal", "model": "gemini-4-neon-xhigh", "effort": "xhigh"},
        ]),
        mock.patch.object(pipeline, "invoke_ai", side_effect=fake_invoke_ai),
        mock.patch.object(pipeline, "open_or_update_pr", open_pr_mock),
    ):
        rc = pipeline.run_pipeline(
            slug="bad-fix",
            title="fix(studio): broken",
            task_prompt="Break something",
            max_rounds=2,
        )

    assert rc == 1
    assert not open_pr_mock.called
    metrics = [json.loads(ln) for ln in (runs_dir / "factory-metrics.jsonl").read_text().splitlines()]
    assert metrics[-1]["status"] == "FAILED_VERIFY"


# ---------------------------------------------------------------------------
# 3. jatin-factory coordinator, shepherd, lease collision, and freeze guard
# ---------------------------------------------------------------------------

def test_shepherd_triggers_quality_fail_and_protects_quality_pass_from_rebase():
    sha_fail = "aaaa111122223333444455556666777788889999"
    sha_pass = "bbbb111122223333444455556666777788889999"
    sha_ci = "cccc111122223333444455556666777788889999"
    sha_conf = "dddd111122223333444455556666777788889999"

    prs = [
        {
            "number": 101,
            "headRefOid": sha_fail,
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [],
            "comments": [{
                "body": f'```json\n{{"schema":"fleet.verifier.v3","pr":101,"head_sha":"{sha_fail}","verdict":"FAIL","blocking_issues":["P0 crash"]}}\n```'
            }],
        },
        {
            "number": 102,
            "headRefOid": sha_pass,
            "mergeable": "CONFLICTING",  # Must NOT rebase because quality PASS is bound to HEAD SHA!
            "statusCheckRollup": [{"name": "Canary gate", "conclusion": "TIMED_OUT"}],  # Spot flake ignored
            "comments": [{
                "body": f'```json\n{{"schema":"fleet.verifier.v3","pr":102,"head_sha":"{sha_pass}","verdict":"PASS","blocking_issues":[]}}\n```'
            }],
        },
        {
            "number": 103,
            "headRefOid": sha_ci,
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"name": "Fast lint", "conclusion": "FAILURE"}],
            "comments": [],
        },
        {
            "number": 104,
            "headRefOid": sha_conf,
            "mergeable": "CONFLICTING",  # No quality PASS yet => safe to rebase!
            "statusCheckRollup": [],
            "comments": [],
        },
    ]

    actions = factory.evaluate_shepherd_actions(prs, active_slugs=set(), shepherd_history={}, now=10000.0)
    by_pr = {a["pr"]: a for a in actions}
    assert set(by_pr.keys()) == {101, 103, 104}
    assert by_pr[101]["reason"] == "quality_fail"
    assert "P0 crash" in by_pr[101]["details"]
    assert by_pr[103]["reason"] == "ci_fail"
    assert by_pr[104]["reason"] == "rebase_conflict"

    # Loop breaker: max attempts blocks re-triggering on same SHA
    hist = {f"101:{sha_fail[:12]}": {"attempts": 2, "last_ts": 100.0}}
    actions2 = factory.evaluate_shepherd_actions(prs, active_slugs={"fix-pr-103"}, shepherd_history=hist, now=10000.0)
    assert [a["pr"] for a in actions2] == [104]


def test_queue_skips_teammate_leased_paths_and_rejects_protected(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JATIN_LOG_DIR", str(tmp_path / "runs"))

    with pytest.raises(ValueError, match="protected"):
        factory.enqueue_task(slug="bad", title="x", prompt="y", target_paths=["trial/api/studio.js"])

    factory.enqueue_task(slug="leased-task", title="A", prompt="p1", priority=1, target_paths=["trial/edits/advance.cjs"])
    factory.enqueue_task(slug="free-task", title="B", prompt="p2", priority=2, target_paths=["trial/studio/cinema.js"])

    picked = factory.pop_non_colliding_task(
        leased={"trial/edits/advance.cjs"},
        active_paths=set(),
        active_slugs=set(),
    )
    assert picked is not None
    assert picked["slug"] == "free-task"
    # Leased task stays safely queued until Teammate releases lease
    assert [x["slug"] for x in factory.load_queue()] == ["leased-task"]


def test_bus_freeze_auto_pauses_factory_tick(tmp_path: Path, monkeypatch):
    runs_dir = tmp_path / "runs"
    bus_log = tmp_path / "bus.jsonl"
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs_dir))
    monkeypatch.setenv("JATIN_BUS_LOG", str(bus_log))
    monkeypatch.setenv("JATIN_REPO", str(tmp_path / "no-repo"))
    monkeypatch.setenv("JATIN_TALK_BIN", str(tmp_path / "no-talk"))
    monkeypatch.setenv("JATIN_STATUS_BIN", str(tmp_path / "no-status"))

    factory.enqueue_task(slug="ready-task", title="T", prompt="P", target_paths=["trial/studio/a.js"])
    bus_log.write_text(
        json.dumps({
            "id": 99,
            "sender": "coordinator",
            "recipient": "all",
            "body": "Founder directive: Feature freeze on main for 2h while we run nuclear cleanup.",
        }) + "\n",
        encoding="utf-8",
    )

    with mock.patch.object(factory, "fetch_foreign_leases", return_value=set()):
        res = factory.run_tick(dry_run=False, no_auto_scout=True)

    assert res["state"]["status"] == "PAUSED"
    assert res["dispatched"] == []
    assert (runs_dir / "FACTORY_PAUSED").is_file()
    # Task was NOT popped because freeze paused dispatch
    assert len(factory.load_queue()) == 1


def test_pause_resume_and_ensure_watchdog(tmp_path: Path, monkeypatch):
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs_dir))
    monkeypatch.setenv("JATIN_TALK_BIN", str(tmp_path / "no-talk"))

    assert factory.main(["pause", "--reason", "manual_test"]) == 0
    assert factory.is_paused()[0] is True
    # start refuses while paused
    assert factory.main(["start"]) == 1
    # ensure silently exits 0 without starting daemon while paused
    with mock.patch.object(factory, "cmd_start") as m_start:
        assert factory.main(["ensure"]) == 0
        assert not m_start.called


# ---------------------------------------------------------------------------
# 4. jatin-status SpaceX Factory & 24h Speedometer rendering
# ---------------------------------------------------------------------------

def test_status_summarizes_factory_state_and_speedometer(tmp_path: Path):
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    (runs_dir / "factory-state.json").write_text(
        json.dumps({
            "tick_count": 12,
            "last_tick_at": "2026-12-11T17:40:00Z",
            "open_pr_count": 2,
            "max_open_prs": 3,
            "max_workers": 3,
            "queue_depth": 1,
            "leased_count": 4,
            "active_workers": {"demo": {"pid": 12345}},
            "speedometer_24h": {
                "jatin": {"merged_24h": 4, "median_min": 8.5, "net_loc": -120},
                "teammate": {"merged_24h": 151, "median_min": 6.2, "net_loc": -89743},
            },
        }),
        encoding="utf-8",
    )
    (runs_dir / "factory-metrics.jsonl").write_text(
        json.dumps({
            "slug": "studio-fix",
            "status": "PR_OPENED",
            "elapsed_s": 95.4,
            "net_loc": -14,
            "verifier": "agy/gemini-4-neon-xhigh",
        }) + "\n",
        encoding="utf-8",
    )

    lines = status_mod.summarize_factory(runs_dir)
    joined = "\n".join(lines)
    assert "STOPPED" in joined
    assert "workers=1/3" in joined
    assert "Jatin: 4 merged (med 8.5m), net -120 LOC" in joined
    assert "Teammate: 151 merged (med 6.2m), net -89743 LOC" in joined
    assert "studio-fix" in joined
    assert "PR_OPENED" in joined


def test_detect_changed_files_and_diff_ignore_advancing_origin_main(tmp_path: Path):
    """Advancing origin/main must NEVER pollute a worker worktree's changed files or LOC delta."""
    repo, _ = _init_temp_git_repo(tmp_path)
    wt = tmp_path / "wt-worker"
    subprocess.run(
        ["git", "worktree", "add", "-b", "feat/worker-change", str(wt), "origin/main"],
        cwd=repo, check=True, capture_output=True,
    )
    # Worker edits only trial/studio/demo.js
    (wt / "trial" / "studio" / "demo.js").write_text("export const x = 2;\n", encoding="utf-8")

    # Meanwhile Teammate merges a protected workflow file onto origin/main and factory fetches it
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "pr-checks.yml").write_text("name: pr\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "teammate workflow update"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "fetch", "origin", "main", "--quiet"], cwd=repo, check=True, capture_output=True)

    changed = pipeline.detect_changed_files(wt, base_ref="origin/main")
    assert changed == ["trial/studio/demo.js"]
    adds, dels = pipeline.diff_loc_delta(wt, base_ref="origin/main")
    assert (adds, dels) == (1, 1)
    diff_text = pipeline.get_full_diff(wt, base_ref="origin/main")
    assert "pr-checks.yml" not in diff_text
    assert "trial/studio/demo.js" in diff_text


def test_classify_merge_lane_matches_jeeevan11_policy():
    assert factory.classify_merge_lane(["trial/studio/cinema.css", "trial/tests/studio-live-qa-fixes.test.cjs"]) == "tier_a_auto"
    assert factory.classify_merge_lane(["ops/world4d/ground.py", "trial/tests/foo.test.cjs", "docs/notes.md"]) == "tier_a_auto"
    # Infra/hub/workflow/protected paths stay out of auto-scout tier_a_auto
    assert factory.classify_merge_lane(["ops/dev/foo.py"]) == "manual_review"
    assert factory.classify_merge_lane([".github/ci/fast_lint.py"]) == "manual_review"
    assert factory.classify_merge_lane(["ops/unified-hub/hub_server.py"]) == "manual_review"
    assert factory.classify_merge_lane(["trial/api/studio.js"]) == "manual_review"
    assert factory.classify_merge_lane([]) == "manual_review"


def test_evaluate_quality_pings_fires_once_when_required_ci_green():
    sha1 = "1111222233334444555566667777888899990000"
    sha2 = "aaaa222233334444555566667777888899990000"
    green_rollup = [
        {"name": "Fast lint", "conclusion": "SUCCESS"},
        {"name": "JavaScript", "conclusion": "SUCCESS"},
        {"name": "Python (Debian bookworm, like production)", "conclusion": "SUCCESS"},
    ]
    prs = [
        {
            "number": 501,
            "title": "fix(studio): WHY-3 portrait header",
            "headRefOid": sha1,
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "statusCheckRollup": green_rollup,
            "comments": [],
            "files": [{"path": "trial/studio/cinema.css"}],
            "url": "https://github.com/org/repo/pull/501",
        },
        {
            "number": 502,  # Pending CI -> must NOT ping yet
            "title": "fix(world4d): WHY-1 pending",
            "headRefOid": sha2,
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"name": "Fast lint", "conclusion": "SUCCESS"}],
            "comments": [],
            "files": [{"path": "ops/world4d/ground.py"}],
            "url": "https://github.com/org/repo/pull/502",
        },
        {
            "number": 503,  # Already stamped PASS -> must NOT ping
            "title": "fix(world4d): WHY-1 stamped",
            "headRefOid": sha2,
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "statusCheckRollup": green_rollup,
            "comments": [{
                "body": f'```json\n{{"schema":"fleet.verifier.v3","pr":503,"head_sha":"{sha2}","verdict":"PASS"}}\n```'
            }],
            "files": [{"path": "ops/world4d/ground.py"}],
            "url": "https://github.com/org/repo/pull/503",
        },
    ]
    ready = factory.evaluate_quality_pings(prs, quality_pinged={})
    assert len(ready) == 1
    assert ready[0]["pr"] == 501
    assert ready[0]["lane"] == "tier_a_auto"

    # Second tick with key recorded -> deduplicated, zero repeat pings
    ready2 = factory.evaluate_quality_pings(prs, quality_pinged={ready[0]["key"]: "2026-12-12T03:40:00Z"})
    assert ready2 == []


def test_detect_pr_close_pause_catches_teammate_step5_pause_and_respects_resume_time():
    closed_prs = [
        {
            "number": 2399,
            "closedAt": "2026-12-11T20:49:14Z",
            "mergedAt": None,
            "comments": [
                {
                    "author": {"login": "TeammateBalbin"},
                    "body": "Closed under Founder Step 5 Pause (fleet-flywheel.timer disabled during Pure SpaceX Step 2/3/4 sprint).",
                }
            ],
        },
        {
            "number": 2403,
            "closedAt": "2026-12-11T21:04:49Z",
            "mergedAt": None,
            "comments": [
                {
                    "author": {"login": "jeeevan11"},
                    "body": "Closing to honor Founder Step 5 Pause.",
                }
            ],
        },
    ]
    # Before closure -> triggers pause on Teammate's #2399 comment (ignores Jatin's own #2403 comment)
    hit = factory.detect_pr_close_pause(closed_prs, since_ts=1797021000.0, my_author="jeeevan11")
    assert hit is not None
    assert hit["pr"] == 2399
    assert hit["author"] == "teammatebalbin"

    # After manual resume -> old closure must NOT re-trigger pause
    hit_after = factory.detect_pr_close_pause(closed_prs, since_ts=1797023000.0, my_author="jeeevan11")
    assert hit_after is None


def test_missing_paths_on_origin_main_detects_deleted_files(tmp_path: Path):
    repo, _ = _init_temp_git_repo(tmp_path)
    assert factory.missing_paths_on_origin_main(repo, ["trial/studio/demo.js"]) == []
    assert factory.missing_paths_on_origin_main(repo, ["trial/studio/demo.js", "ops/world4d/deleted.py"]) == [
        "ops/world4d/deleted.py"
    ]


def test_open_source_toolkit_binaries_and_gh_extensions_present():
    import shutil
    env_path = "/home/ubuntu/.local/bin:/usr/local/bin:/usr/bin:/bin"
    for tool in ("fd", "bat", "fzf", "hyperfine", "shellcheck", "delta", "uv", "ast-grep", "vulture", "cloc"):
        assert shutil.which(tool, path=env_path) is not None, f"Missing open-source tool: {tool}"
    assert Path("/home/ubuntu/.config/gh-dash/config.yml").is_file()
    for tool_name in ("ast-grep", "hyperfine", "vulture", "shellcheck"):
        assert f"Bash({tool_name} *)" in pipeline.BUILDER_CLAUDE_TOOLS
        assert f"Bash({tool_name} *)" in pipeline.VERIFIER_CLAUDE_TOOLS


def test_pipeline_shellcheck_gate_blocks_broken_shell_script(tmp_path: Path):
    repo, _ = _init_temp_git_repo(tmp_path)
    bad_sh = repo / "trial" / "studio" / "broken.sh"
    bad_sh.write_text("#!/usr/bin/env bash\nif [ $x = 1 ]\n", encoding="utf-8")
    ok, errs, receipts = pipeline.run_deterministic_gates(repo)
    assert not ok
    assert any("shellcheck" in e.lower() for e in errs)
    assert receipts["checks"]["shellcheck"]["ok"] is False


def test_pipeline_extract_pr_number_and_enable_auto_merge(tmp_path: Path):
    assert pipeline.extract_pr_number("https://github.com/your-org/your-repo/pull/2525") == 2525
    assert pipeline.extract_pr_number("invalid", fallback=42) == 42
    assert pipeline.extract_pr_number("invalid") is None
    with mock.patch.object(pipeline, "run_cmd", return_value=(0, "auto-merge enabled", "")) as m:
        ok, msg = pipeline.enable_auto_merge(tmp_path, 2525)
    assert ok is True
    assert "auto-merge" in msg
    cmd = m.call_args.args[0]
    assert cmd == ["gh", "pr", "merge", "2525", "--auto", "--squash", "--delete-branch"]


def test_pipeline_agy_headless_includes_skip_permissions_flag(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JATIN_LOG_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("JATIN_AGY_PROFILES", str(tmp_path / "agy-profs"))
    with mock.patch.object(pipeline, "run_cmd", return_value=(0, '{"verdict":"PASS","p0_count":0,"p1_count":0}', "")) as m:
        rc, _ = pipeline.invoke_ai(
            engine="agy",
            profile="seo",
            model="gemini-4-neon-xhigh",
            effort="xhigh",
            prompt="verify diff",
            cwd=tmp_path,
            read_only=True,
            timeout=120.0,
        )
        rc_rw, _ = pipeline.invoke_ai(
            engine="agy",
            profile="seo",
            model="gemini-4-neon-xhigh",
            effort="xhigh",
            prompt="apply fix",
            cwd=tmp_path,
            read_only=False,
            timeout=120.0,
        )
    assert rc == 0 and rc_rw == 0
    cmd = m.call_args_list[0].args[0]
    cmd_rw = m.call_args_list[1].args[0]
    assert "--dangerously-skip-permissions" in cmd
    assert "--disable-slash-commands" not in cmd
    assert "--mode" in cmd and cmd[cmd.index("--mode") + 1] == "plan"
    assert "--effort" in cmd and cmd[cmd.index("--effort") + 1] == "xhigh"
    assert "--disable-slash-commands" in cmd_rw
    assert "--mode" in cmd_rw and cmd_rw[cmd_rw.index("--mode") + 1] == "accept-edits"


def test_pick_least_busy_healthy_agy_profile_spreads_concurrent_verifiers(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    profs = tmp_path / "profs"
    runs.mkdir()
    for name, w, f in (("seo", 99, 98), ("spam365", 24, 90), ("personal", 7, 100)):
        (profs / name).mkdir(parents=True)
        (runs / f".agy-quota-{name}.json").write_text(
            json.dumps({"ts": time.time(), "weekly_pct": w, "fiveh_pct": f, "ok": True}),
            encoding="utf-8",
        )
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_AGY_PROFILES", str(profs))

    p1, fh1 = pipeline.pick_least_busy_healthy_agy_profile("seo")
    assert p1 == "seo" and fh1 is not None
    try:
        # While seo is locked by worker 1, worker 2 spills over to spam365 (and skips <15% personal!)
        p2, fh2 = pipeline.pick_least_busy_healthy_agy_profile("seo")
        assert p2 == "spam365" and fh2 is not None
        fh2.close()
    finally:
        fh1.close()


def test_evaluate_teammate_review_need_and_request_reviewer(tmp_path: Path):
    # Safe Studio bugfix -> auto-merge allowed
    need, reason = pipeline.evaluate_teammate_review_need(
        ["trial/studio/cinema.css"],
        {"verdict": "PASS", "needs_teammate_review": False, "review_reason": ""},
    )
    assert need is False and reason == ""

    # Shared backend file -> holds auto-merge and tags Teammate automatically
    need2, reason2 = pipeline.evaluate_teammate_review_need(
        ["ops/world4d/matte.py"],
        {"verdict": "PASS", "needs_teammate_review": False},
    )
    assert need2 is True and "ops/world4d/matte.py" in reason2

    # Visible Studio / /compare CTA or UI flow additions MUST hold auto-merge for human review (never bypassed)
    need_studio, reason_studio = pipeline.evaluate_teammate_review_need(
        ["trial/studio/compare.html", "trial/tests/studio-static-cache.test.cjs"],
        {"verdict": "PASS", "needs_teammate_review": True, "review_reason": "Updates /compare CTA"},
    )
    assert need_studio is True and "CTA" in reason_studio

    # Non-Studio sensitive change flagged by verifier still holds auto-merge
    need3, reason3 = pipeline.evaluate_teammate_review_need(
        ["trial/scripts/build.cjs"],
        {"verdict": "PASS", "needs_teammate_review": True, "review_reason": "Updates build pipeline"},
    )
    assert need3 is True and "build" in reason3

    with mock.patch.object(pipeline, "run_cmd", return_value=(0, "ok", "")) as m:
        ok, _ = pipeline.request_teammate_review(tmp_path, 2530)
    assert ok is True
    assert m.call_args.args[0] == [
        "gh",
        "api",
        "-X",
        "POST",
        "repos/your-org/your-repo/pulls/2530/requested_reviewers",
        "-f",
        "reviewers[]=TeammateBalbin",
    ]


def test_run_tick_defers_queued_task_overlapping_open_pr_files(tmp_path: Path, monkeypatch):
    repo, _ = _init_temp_git_repo(tmp_path)
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("JATIN_REPO", str(repo))
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs_dir))
    monkeypatch.setenv("JATIN_BUS_LOG", str(tmp_path / "empty-bus.jsonl"))
    monkeypatch.setenv("JATIN_TALK_BIN", str(tmp_path / "no-talk"))
    monkeypatch.setenv("JATIN_STATUS_BIN", str(tmp_path / "no-status"))

    (repo / "trial" / "studio" / "other.js").write_text("export const y = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add other"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True, capture_output=True)

    factory.enqueue_task(
        slug="overlapping-pr-task",
        title="fix(studio): WHY-3 overlap",
        prompt="Edit demo.js",
        priority=1,
        target_paths=["trial/studio/demo.js"],
    )
    factory.enqueue_task(
        slug="disjoint-pr-task",
        title="fix(studio): WHY-3 disjoint",
        prompt="Edit other.js",
        priority=2,
        target_paths=["trial/studio/other.js"],
    )

    open_prs = [
        {
            "number": 2525,
            "title": "fix(studio): WHY-3 in-flight demo",
            "headRefOid": "1234567890abcdef1234567890abcdef12345678",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "statusCheckRollup": [],
            "comments": [],
            "files": [{"path": "trial/studio/demo.js"}],
            "url": "https://github.com/org/repo/pull/2525",
        }
    ]

    with (
        mock.patch.object(factory, "fetch_foreign_leases", return_value=set()),
        mock.patch.object(factory, "fetch_open_prs", return_value=open_prs),
        mock.patch.object(factory, "fetch_recent_closed_prs", return_value=[]),
        mock.patch.object(factory, "fetch_24h_speedometer", return_value={}),
        mock.patch.object(factory, "spawn_pipeline_worker", return_value=(True, 99999, "/tmp/fake.log")) as m_spawn,
    ):
        res = factory.run_tick(dry_run=False, no_auto_scout=True)

    assert res["dispatched"] == ["build:disjoint-pr-task"]
    assert m_spawn.call_count == 1
    assert [x["slug"] for x in factory.load_queue()] == ["overlapping-pr-task"]


def test_pick_behind_automerge_pr_serializes_one_at_a_time_and_skips_held_reviews():
    prs = [
        {
            "number": 2528,
            "headRefOid": "aaaa111122223333",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "BEHIND",
            "autoMergeRequest": {"mergeMethod": "SQUASH"},
            "statusCheckRollup": [],
        },
        {
            "number": 2529,
            "headRefOid": "bbbb111122223333",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "BEHIND",
            "autoMergeRequest": {"mergeMethod": "SQUASH"},
            "statusCheckRollup": [],
        },
        {
            "number": 2526,  # Held for @TeammateBalbin review -> autoMergeRequest is None, must NEVER auto-update/merge
            "headRefOid": "cccc111122223333",
            "isDraft": False,
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "BEHIND",
            "autoMergeRequest": None,
            "statusCheckRollup": [],
        },
    ]
    chosen = factory.pick_behind_automerge_pr(prs, updated_shas={}, now=1000.0)
    assert chosen is not None and chosen["pr"] == 2528

    # If a sibling auto-merge PR is already up-to-date and running CI (BLOCKED with 0 failures), wait for it to land
    prs_landing = [
        {**prs[0], "mergeStateStatus": "BLOCKED"},
        prs[1],
    ]
    assert factory.pick_behind_automerge_pr(prs_landing, updated_shas={}, now=1000.0) is None


def test_pipeline_invoke_engine_sets_per_worktree_lease_role(tmp_path):
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("jatin_pipeline_mod", str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-pipeline")
    spec = importlib.util.spec_from_loader("jatin_pipeline_mod", loader)
    assert spec is not None
    pipeline_mod = importlib.util.module_from_spec(spec)
    loader.exec_module(pipeline_mod)

    wt_a = tmp_path / ".claude" / "worktrees" / "studio-mobile-ux"
    wt_b = tmp_path / ".claude" / "worktrees" / "studio-chat-fix"
    wt_a.mkdir(parents=True)
    wt_b.mkdir(parents=True)

    seen_envs: list[dict[str, str]] = []

    def _fake_run(cmd, *, cwd=None, env=None, stdin_text=None, timeout=60.0):
        seen_envs.append(dict(env or {}))
        return 0, "ok", ""

    with mock.patch.object(pipeline_mod, "run_cmd", side_effect=_fake_run):
        rc1, _ = pipeline_mod.invoke_ai(
            engine="claude",
            profile="default",
            model="opus",
            effort="high",
            prompt="round 1",
            cwd=wt_a,
            read_only=False,
        )
        rc2, _ = pipeline_mod.invoke_ai(
            engine="claude",
            profile="default",
            model="opus",
            effort="high",
            prompt="round 2 repair",
            cwd=wt_a,
            read_only=False,
        )
        rc3, _ = pipeline_mod.invoke_ai(
            engine="claude",
            profile="default",
            model="opus",
            effort="high",
            prompt="other worker",
            cwd=wt_b,
            read_only=False,
        )

    assert (rc1, rc2, rc3) == (0, 0, 0)
    assert seen_envs[0]["FLEET_AGENT_ROLE"] == "pipeline-studio-mobile-ux"
    assert seen_envs[1]["FLEET_AGENT_ROLE"] == "pipeline-studio-mobile-ux"
    assert seen_envs[2]["FLEET_AGENT_ROLE"] == "pipeline-studio-chat-fix"


def test_run_auto_scout_uses_fresh_origin_main_worktree(tmp_path):
    scout_wt = tmp_path / ".claude" / "worktrees" / "_scout"
    scout_wt.mkdir(parents=True)
    seen_cwds: list[Path] = []

    def _fake_run(cmd, *, cwd=None, env=None, stdin_text=None, timeout=60.0):
        if cmd and "claude" in str(cmd[0]):
            seen_cwds.append(Path(cwd))
            return (
                0,
                '```json\n{"slug":"clean-css","title":"refactor(studio): WHY-1 trim css","why":"WHY-1","target_paths":["trial/studio/cinema.css"],"prompt":"Trim dead css"}\n```',
                "",
            )
        return 0, "", ""

    with (
        mock.patch.object(factory, "prepare_scout_worktree", return_value=scout_wt) as m_prep,
        mock.patch.object(factory, "gather_live_signals", return_value="RECENT_MAIN_COMMITS:\nabc"),
        mock.patch.object(factory, "run_cmd", side_effect=_fake_run),
    ):
        task = factory.run_auto_scout(tmp_path, set())

    assert m_prep.called
    assert seen_cwds == [scout_wt]
    assert task is not None and task["slug"] == "clean-css"


def test_pipeline_builder_prompt_respects_allow_protected():
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("jatin_pipeline_mod2", str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-pipeline")
    spec = importlib.util.spec_from_loader("jatin_pipeline_mod2", loader)
    assert spec is not None
    pipeline_mod = importlib.util.module_from_spec(spec)
    loader.exec_module(pipeline_mod)

    auto_p = pipeline_mod.build_builder_prompt(
        title="fix: test",
        task_prompt="do thing",
        why_tag="WHY-3",
        leased_paths=set(),
        allow_protected=False,
    )
    rev_p = pipeline_mod.build_builder_prompt(
        title="feat: compare",
        task_prompt="update trial/api/studio.js",
        why_tag="WHY-3",
        leased_paths=set(),
        allow_protected=True,
    )
    assert "NEVER edit protected files (trial/api/*" in auto_p
    assert "NEVER edit protected files (trial/api/*" not in rev_p


def test_pipeline_sync_worktree_to_base_rebases_when_base_advances(tmp_path: Path):
    import importlib.machinery
    import importlib.util

    loader = importlib.machinery.SourceFileLoader("jatin_pipeline_mod3", str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-pipeline")
    spec = importlib.util.spec_from_loader("jatin_pipeline_mod3", loader)
    assert spec is not None
    pipeline_mod = importlib.util.module_from_spec(spec)
    loader.exec_module(pipeline_mod)

    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: /tmp/fake\n", encoding="utf-8")
    calls: list[list[str]] = []

    def _fake_run(cmd, **_kw):
        calls.append(list(cmd))
        if cmd[:2] == ["git", "rev-parse"] and cmd[2] == "HEAD":
            return 0, "aaaa1111\n", ""
        if cmd[:2] == ["git", "rev-parse"] and cmd[2] == "origin/main":
            return 0, "bbbb2222\n", ""
        if cmd[:2] == ["git", "merge-base"]:
            return 0, "aaaa1111\n", ""
        if cmd[:3] == ["git", "rebase", "--autostash"]:
            return 0, "Successfully rebased\n", ""
        return 0, "", ""

    with mock.patch.object(pipeline_mod, "run_cmd", side_effect=_fake_run):
        assert pipeline_mod.sync_worktree_to_base(wt, "origin/main") is True

    assert ["git", "rebase", "--autostash", "origin/main"] in calls


def test_factory_pick_balanced_builder_engine_50_50_and_claude_gui_cushion(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    fake_claude = tmp_path / "claude"
    fake_agy = tmp_path / "agy"
    fake_claude.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_CLAUDE_BIN", str(fake_claude))
    monkeypatch.setenv("JATIN_AGY_BIN", str(fake_agy))
    monkeypatch.delenv("JATIN_FACTORY_BUILDER", raising=False)

    # 1. All Gemini accounts <25% -> falls back cleanly to Claude
    (runs / ".agy-quota-spam365.json").write_text(json.dumps({"weekly_pct": 19, "fiveh_pct": 95}), encoding="utf-8")
    eng0, seq0 = factory.pick_balanced_builder_engine({"builder_mode": "auto", "build_seq": 0}, {})
    assert (eng0, seq0) == ("claude", 0)

    # 2. Healthy Gemini Ultra (>=25%) present -> alternates 50/50 and balances active workers
    (runs / ".agy-quota-seo.json").write_text(json.dumps({"weekly_pct": 99, "fiveh_pct": 100}), encoding="utf-8")
    eng1, seq1 = factory.pick_balanced_builder_engine({"builder_mode": "auto", "build_seq": 0}, {})
    eng2, seq2 = factory.pick_balanced_builder_engine({"builder_mode": "auto", "build_seq": seq1}, {})
    assert (eng1, seq1) == ("claude", 1)
    assert (eng2, seq2) == ("agy", 2)

    active_claude = {"w1": {"kind": "build", "builder_engine": "claude"}}
    eng3, _ = factory.pick_balanced_builder_engine({"builder_mode": "auto", "build_seq": 0}, active_claude)
    assert eng3 == "agy"

    # 3. Active Claude Desktop GUI -> cushions Claude by picking Gemini builder first on tie
    (runs / "active-gui.json").write_text(
        json.dumps({"primary_gui": {"engine": "claude", "profile": "default", "active_now": True}}),
        encoding="utf-8",
    )
    eng_cush, _ = factory.pick_balanced_builder_engine({"builder_mode": "auto", "build_seq": 0}, {})
    assert eng_cush == "agy"


def test_pipeline_cushions_active_gui_agy_profile_in_favor_of_idle_healthy_profile(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    profs = tmp_path / "profs"
    runs.mkdir()
    for name, w, f in (("personal", 96, 82), ("seo", 99, 100), ("spam365", 19, 95)):
        (profs / name).mkdir(parents=True)
        (runs / f".agy-quota-{name}.json").write_text(
            json.dumps({"weekly_pct": w, "fiveh_pct": f, "ok": True}),
            encoding="utf-8",
        )
    (runs / "active-gui.json").write_text(
        json.dumps({"primary_gui": {"engine": "agy", "profile": "personal", "active_now": True}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_AGY_PROFILES", str(profs))

    cfg = pipeline.choose_engine("agy", kind="hard")
    assert cfg["profile"] == "seo"

    # Even when preferred='personal' (from jatin-auto), active GUI cushioning picks idle 'seo' first!
    p1, fh1 = pipeline.pick_least_busy_healthy_agy_profile("personal")
    assert p1 == "seo" and fh1 is not None
    try:
        p2, fh2 = pipeline.pick_least_busy_healthy_agy_profile("personal")
        assert p2 == "spam365" and fh2 is not None
        try:
            # Only after idle healthy profiles are busy does it spill over to active GUI 'personal'
            p3, fh3 = pipeline.pick_least_busy_healthy_agy_profile("personal")
            assert p3 == "personal" and fh3 is not None
            fh3.close()
        finally:
            fh2.close()
    finally:
        fh1.close()


def test_pipeline_promotes_claude_to_fable_ultracode_when_quota_healthy(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.delenv("JATIN_DISABLE_FABLE_PROMOTE", raising=False)

    cfg_no_q = pipeline.choose_engine("claude", kind="hard")
    assert (cfg_no_q["model"], cfg_no_q["effort"]) == ("opus", "xhigh")

    (runs / ".claude-quota-default.json").write_text(
        json.dumps({"ok": True, "weekly_pct": 86, "fable_pct": 99}),
        encoding="utf-8",
    )
    cfg_fab = pipeline.choose_engine("claude", kind="hard")
    assert (cfg_fab["model"], cfg_fab["effort"]) == ("fable", "ultracode")


def test_get_verifier_diff_compacts_minified_long_line_diffs(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    prefix = "".join(f".c{i}{{color:#111;padding:{i}px}}" for i in range(120))
    suffix = "".join(f".d{i}{{margin:{i}px;opacity:1}}" for i in range(120))
    (repo / "cinema.css").write_text(prefix + "#shot{width:240px}" + suffix + "\n", encoding="utf-8")
    (repo / "app.js").write_text("const a = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    (repo / "cinema.css").write_text(prefix + "#shot{width:348px}" + suffix + "\n", encoding="utf-8")
    (repo / "app.js").write_text("const a = 2;\n", encoding="utf-8")

    raw = pipeline.get_full_diff(repo, base_ref="HEAD")
    compact = pipeline.get_verifier_diff(repo, base_ref="HEAD")
    assert len(raw) > 10000
    assert len(compact) < 1500
    assert "minified-rule-word-diff" in compact
    assert "240px" in compact and "348px" in compact
    assert "-const a = 1;\n+const a = 2;" in compact


def test_run_tick_creates_tick_lock_and_preserves_live_disk_workers(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_REPO", str(repo))

    def inject_concurrent_worker(*_a, **_kw):
        disk = json.loads((runs / "factory-state.json").read_text(encoding="utf-8")) if (runs / "factory-state.json").exists() else {}
        disk["active_workers"] = {
            "concurrent-worker": {
                "pid": os.getpid(),
                "kind": "build",
                "builder_engine": "claude",
                "started_at": "2026-12-13T16:04:23Z",
            }
        }
        (runs / "factory-state.json").write_text(json.dumps(disk), encoding="utf-8")
        return []

    with (
        mock.patch.object(factory, "fetch_foreign_leases", return_value=set()),
        mock.patch.object(factory, "fetch_open_prs", side_effect=inject_concurrent_worker),
        mock.patch.object(factory, "fetch_recent_closed_prs", return_value=[]),
        mock.patch.object(factory, "fetch_24h_speedometer", return_value={}),
        mock.patch.object(factory, "run_cmd", return_value=(0, "", "")),
    ):
        res = factory.run_tick(dry_run=False, no_auto_scout=True)

    assert (runs / ".factory.tick.lock").is_file()
    assert "concurrent-worker" in res["state"]["active_workers"]


def test_run_tick_unlocks_during_auto_scout_and_prefers_newly_queued_task(tmp_path: Path, monkeypatch):
    import fcntl as _fcntl

    runs = tmp_path / "runs"
    runs.mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_REPO", str(repo))

    def fake_auto_scout(*_a, **_kw):
        # Verify tick lock is NOT held while auto-scout runs, and enqueue a higher-priority task mid-scout!
        fd = os.open(str(runs / ".factory.tick.lock"), os.O_RDWR)
        try:
            _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
            _fcntl.flock(fd, _fcntl.LOCK_UN)
        finally:
            os.close(fd)
        factory.enqueue_task(
            slug="manual-preempt",
            title="fix(studio): WHY-3 manual task",
            prompt="Fix manual bug",
            why="WHY-3",
            target_paths=["trial/studio/cinema.js"],
        )
        return {
            "slug": "auto-scouted-low",
            "title": "refactor(studio): WHY-1 auto task",
            "prompt": "Auto prompt",
            "why": "WHY-1",
            "target_paths": ["trial/studio/cinema.js"],
        }

    with (
        mock.patch.object(factory, "fetch_foreign_leases", return_value=set()),
        mock.patch.object(factory, "fetch_open_prs", return_value=[]),
        mock.patch.object(factory, "fetch_recent_closed_prs", return_value=[]),
        mock.patch.object(factory, "fetch_24h_speedometer", return_value={}),
        mock.patch.object(factory, "missing_paths_on_origin_main", return_value=[]),
        mock.patch.object(factory, "run_auto_scout", side_effect=fake_auto_scout),
        mock.patch.object(factory, "spawn_pipeline_worker", return_value=(True, os.getpid(), str(runs / "w.log"))),
        mock.patch.object(factory, "run_cmd", return_value=(0, "", "")),
    ):
        res = factory.run_tick(dry_run=False, no_auto_scout=False)

    assert res["dispatched"] == ["build:manual-preempt"]
    assert "manual-preempt" in res["state"]["active_workers"]










