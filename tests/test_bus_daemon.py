"""Adversarial anti-loop, anti-replay, specialist routing, and presigned-S3 tests for jatin-bus-daemon."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import stat
from pathlib import Path

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"


def _load(name: str):
    p = BIN_DIR / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(p))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


busd = _load("jatin-bus-daemon")


def test_anti_loop_and_anti_replay_four_locks():
    now = 1_800_000_000.0

    # Lock 1: Historical message <= high_water_id -> NEVER replay
    ok, why = busd.should_auto_reply(
        {"id": 162, "sender": "coordinator", "recipient": "jatin", "body": "Can you check status?"},
        high_water_id=162,
        replied_ids=set(),
        reply_timestamps=[],
        now=now,
    )
    assert not ok and why == "historical_or_missing_id"

    # Lock 2: Self messages, pure Acks, and untargeted COMPANY_BRAIN_SYNC broadcasts -> NEVER ping-pong
    for ev in (
        {"id": 165, "sender": "jatin", "recipient": "coordinator", "body": "Can you check PR #2663?"},
        {"id": 166, "sender": "coordinator", "recipient": "jatin", "body": "Ack bus_id=161. Great call keeping /compare clean!"},
        {"id": 167, "sender": "velocity-lead", "recipient": "jatin", "body": "[COMPANY_BRAIN_SYNC] pointer=normalized_0_1 please check"},
        {"id": 168, "sender": "platform", "recipient": "all", "body": "Can someone check GPU slot 2?"},
    ):
        ok_i, _ = busd.should_auto_reply(ev, high_water_id=162, replied_ids=set(), reply_timestamps=[], now=now)
        assert not ok_i, f"Must not auto-reply to: {ev}"

    # Valid actionable messages route to exact specialist persona
    ok_s, role_s = busd.should_auto_reply(
        {"id": 170, "sender": "vfx-models-lead", "recipient": "jatin", "body": "Wave-1 checkpoint ready -- can you run Competitor Blind 4K forensics?"},
        high_water_id=162,
        replied_ids=set(),
        reply_timestamps=[],
        now=now,
    )
    assert ok_s and role_s == "competitor-forensics"

    ok_u, role_u = busd.should_auto_reply(
        {"id": 171, "sender": "coordinator", "recipient": "jatin", "body": "What is your Studio /compare upload status right now?"},
        high_water_id=162,
        replied_ids=set(),
        reply_timestamps=[],
        now=now,
    )
    assert ok_u and role_u == "studio-ux"

    # Lock 3: Duplicate ID blocked
    ok_d, why_d = busd.should_auto_reply(
        {"id": 171, "sender": "coordinator", "recipient": "jatin", "body": "What is your status?"},
        high_water_id=162,
        replied_ids={"171"},
        reply_timestamps=[],
        now=now,
    )
    assert not ok_d and why_d == "already_replied"

    # Lock 4: 20s cooldown & 3-per-10m rate cap enforced
    ok_cd, why_cd = busd.should_auto_reply(
        {"id": 172, "sender": "coordinator", "recipient": "jatin", "body": "Please check lease status?"},
        high_water_id=162,
        replied_ids=set(),
        reply_timestamps=[now - 5.0],
        now=now,
    )
    assert not ok_cd and why_cd == "cooldown_20s"

    ok_rc, why_rc = busd.should_auto_reply(
        {"id": 173, "sender": "coordinator", "recipient": "jatin", "body": "Please check lease status?"},
        high_water_id=162,
        replied_ids=set(),
        reply_timestamps=[now - 300.0, now - 200.0, now - 100.0],
        now=now,
    )
    assert not ok_rc and why_rc == "rate_capped_10m"


def test_presigned_s3_capture_and_deduped_event_log(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    bus_log = tmp_path / "bus-events.jsonl"
    cursor = tmp_path / ".bus-cursor"
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_BUS_LOG", str(bus_log))
    monkeypatch.setenv("JATIN_BUS_CURSOR", str(cursor))

    ev = {
        "id": 250,
        "sender": "coordinator",
        "recipient": "jatin",
        "body": "Upload via https://sg-private-edit-gpu-956966432891-us-east-2.s3.amazonaws.com/site-assets/sample/compare-s4-competitor.mp4?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef1234 right now!",
    }
    assert busd.append_bus_event_deduped(ev) is True
    assert busd.append_bus_event_deduped(ev) is False
    assert len(bus_log.read_text(encoding="utf-8").splitlines()) == 1
    assert cursor.read_text(encoding="utf-8").strip() == "250"

    key = busd.capture_presigned_url_if_present(ev)
    assert key == "site-assets/sample/compare-s4-competitor.mp4"
    vf = runs / "last-presigned-s3.json"
    assert vf.is_file()
    assert stat.S_IMODE(vf.stat().st_mode) == 0o600
