#!/usr/bin/env python3
"""Unit tests for `jatin-grill` (SpaceX First-Principles Griller) and `jatin-rd` (Quarantined 4K R&D Lab)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
from pathlib import Path
from unittest import mock


def _load(name: str):
    path = str(Path(__file__).resolve().parent.parent / "bin") + f"/{name}"
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


grill = _load("jatin-grill")
rd = _load("jatin-rd")
pipeline = _load("jatin-pipeline")


def test_deterministic_input_grill_blocks_unreviewed_ui_and_dead_bloat():
    # 1. Blocks unreviewed CTA/button addition on /compare
    rej_ui = grill.deterministic_input_grill(
        title="feat(compare): add button",
        prompt="Add a new Try Clip button on /compare header",
        target_paths=["trial/studio/compare.html"],
        allow_ui_review=False,
    )
    assert rej_ui is not None
    assert rej_ui["verdict"] == "REJECT"
    assert "Founder UI Law" in rej_ui["critique"]

    # Allowed when explicitly flagged for co-founder review (--review-teammate)
    ok_ui = grill.deterministic_input_grill(
        title="feat(compare): add button",
        prompt="Add a new Try Clip button on /compare header",
        target_paths=["trial/studio/compare.html"],
        allow_ui_review=True,
    )
    assert ok_ui is None

    # 2. Blocks dead camera/relight bloat unconditionally
    rej_cam = grill.deterministic_input_grill(
        title="feat(studio): camera rig",
        prompt="Implement a new camera orbit panel in Studio",
        target_paths=["trial/studio/cinema.js"],
        allow_ui_review=True,
    )
    assert rej_cam is not None and rej_cam["verdict"] == "REJECT"

    # 3. Blocks active Teammate file-lease collision
    rej_lease = grill.deterministic_input_grill(
        title="fix(studio): clean",
        prompt="Refactor selection drag cleanup",
        target_paths=["trial/studio/cinema-selection.js"],
        leased_paths={"trial/studio/cinema-selection.js"},
    )
    assert rej_lease is not None and "Teammate file lease" in rej_lease["critique"]


def test_pick_max_griller_engine_selects_rival_max_reasoning(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    profs = tmp_path / "profs"
    runs.mkdir()
    (profs / "seo").mkdir(parents=True)
    (profs / "personal").mkdir(parents=True)

    fake_claude = tmp_path / "claude"
    fake_agy = tmp_path / "agy"
    fake_claude.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")

    (runs / ".claude-quota-default.json").write_text(
        json.dumps({"ok": True, "weekly_pct": 82, "fable_pct": 91}), encoding="utf-8"
    )
    (runs / ".agy-quota-seo.json").write_text(
        json.dumps({"ok": True, "weekly_pct": 99, "fiveh_pct": 98}), encoding="utf-8"
    )
    (runs / ".agy-quota-personal.json").write_text(
        json.dumps({"ok": True, "weekly_pct": 85, "fiveh_pct": 90}), encoding="utf-8"
    )
    (runs / "active-gui.json").write_text(
        json.dumps({"primary_gui": {"active_now": True, "engine": "agy", "profile": "personal"}}),
        encoding="utf-8",
    )

    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_AGY_PROFILES", str(profs))
    monkeypatch.setenv("JATIN_CLAUDE_BIN", str(fake_claude))
    monkeypatch.setenv("JATIN_AGY_BIN", str(fake_agy))

    # Grilling a Claude builder -> picks Gemini 4 Neon XHigh on cushioned idle 'seo' profile!
    c_vs_claude = grill.pick_max_griller_engine(against_engine="claude")
    assert c_vs_claude == {"engine": "agy", "profile": "seo", "model": "gemini-4-neon-xhigh", "effort": "xhigh"}

    # Grilling a Gemini builder -> picks Claude Fable on ultracode!
    c_vs_agy = grill.pick_max_griller_engine(against_engine="agy")
    assert c_vs_agy == {"engine": "claude", "profile": "default", "model": "fable", "effort": "ultracode"}


def test_pipeline_pre_build_grill_blocks_bad_task_before_worktree(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_REPO", str(tmp_path / "repo"))
    monkeypatch.setenv("JATIN_WT_ROOT", str(tmp_path / "wts"))
    monkeypatch.setenv("JATIN_TALK_BIN", str(tmp_path / "no-talk"))

    prep_mock = mock.MagicMock()
    with (
        mock.patch.object(pipeline, "fetch_active_leases", return_value=(True, [])),
        mock.patch.object(pipeline, "choose_engine", side_effect=[
            {"engine": "claude", "profile": "default", "model": "opus", "effort": "high"},
            {"engine": "agy", "profile": "seo", "model": "gemini-4-neon-xhigh", "effort": "xhigh"},
        ]),
        mock.patch.object(pipeline, "prepare_worktree_new", prep_mock),
    ):
        rc = pipeline.run_pipeline(
            slug="bad-ui-cta",
            title="feat(compare): WHY-3 add cta",
            task_prompt="Add a new Try Clip button to compare.html",
            target_paths=["trial/studio/compare.html"],
            pre_grill=True,
        )

    assert rc == 1
    assert not prep_mock.called  # Killed BEFORE creating worktree or calling builder!
    metrics = [json.loads(ln) for ln in (runs / "factory-metrics.jsonl").read_text().splitlines()]
    assert metrics[-1]["status"] == "REJECTED_PRE_GRILL"


def test_pipeline_verifier_rejects_symptom_bandaid_when_root_cause_false():
    raw = '```json\n{"verdict":"PASS","p0_count":0,"p1_count":0,"root_cause_verified":false,"issues":["Symptom try/catch band-aid"]}\n```'
    parsed = pipeline.parse_verifier_json(raw)
    assert parsed is not None
    assert parsed["root_cause_verified"] is False


def test_rd_griller_never_blocks_commercial_license_but_rejects_vaporware(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("JATIN_LOG_DIR", str(tmp_path / "runs"))

    # 1. Vaporware ('code coming soon' + no weights/API) -> deterministic REJECT before spending GPU
    vap = grill.grill_rd_candidate({
        "title": "MagicVideo 2026",
        "summary": "SOTA 4K inpainting. Code coming soon.",
        "has_weights": False,
        "license": "apache-2.0",
    })
    assert vap["verdict"] == "REJECT"

    # 2. Proprietary/commercial-licensable model WITH real weights/API -> APPROVED when LLM approves!
    fake_llm_json = (
        '```json\n{"verdict":"APPROVED","score":89,"first_principles_why":"4K ROI alpha lock compatible",'
        '"critique":"Strong clear-coat specular retention.","license_note":"Commercial license acquirable from vendor",'
        '"bedrock_prompt":"Benchmark on C13_08 Porsche with --wrap-roi-lock"}\n```'
    )
    with mock.patch.object(grill, "invoke_max_griller", return_value=(0, fake_llm_json)):
        comm = grill.grill_rd_candidate({
            "title": "VendorMatte-4K-Pro",
            "summary": "Sub-pixel hair & specular matting SDK",
            "has_api": True,
            "license": "proprietary-commercial",
            "bottleneck": "matte",
        })
    assert comm["verdict"] == "APPROVED"
    assert comm["score"] == 89
    assert "Commercial" in comm["license_note"]


def test_rd_spot_plan_is_quarantined_and_auto_terminating(tmp_path, monkeypatch):
    canary = tmp_path / "ops" / "dev" / "gpu_canary.py"
    canary.parent.mkdir(parents=True, exist_ok=True)
    canary.write_text(
        "def build_spot_launch_plan(count, run_id, instance_types, idle_minutes, max_runtime_min, warm_pool):\n"
        "    return {\n"
        "        'count': count,\n"
        "        'clones': [{'tags': [{'Key': 'Role', 'Value': 'fleet-spot-eval-hub'}],\n"
        "                    'instance_initiated_shutdown_behavior': 'terminate',\n"
        "                    'idle_minutes': idle_minutes}],\n"
        "    }\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(rd, "REPO_DIR", tmp_path)
    plan = rd.build_quarantined_spot_gpu_plan("matte-v1", max_runtime_min=12)
    assert plan["count"] == 1
    clone = plan["clones"][0]
    tags = {t["Key"]: t["Value"] for t in clone["tags"]}
    assert tags["Role"] == "fleet-spot-eval-hub"
    assert clone["instance_initiated_shutdown_behavior"] == "terminate"
    assert clone["idle_minutes"] == 10
    assert "Zero writes or pushes to your-org/your-repo" in plan["quarantine_guarantees"]
