"""Unit & integration tests for jatin-brain cross-chat memory, FTS5 search, hooks, and reversible builder."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

BIN_DIR = Path(__file__).resolve().parent.parent / "bin"


def _load(name: str):
    p = BIN_DIR / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(p))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


brain = _load("jatin-brain")
factory = _load("jatin-factory")


def test_cross_chat_harvest_agy_and_claude_and_fts_search(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    runs = home / "jatin-runs"
    monkeypatch.setenv("JATIN_REAL_HOME", str(home))
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_BUS_LOG", str(home / "bus.jsonl"))

    # 1. Fake Antigravity human chat
    agy_t = home / ".gemini" / "antigravity" / "brain" / "conv-1111" / ".system_generated" / "logs" / "transcript.jsonl"
    agy_t.parent.mkdir(parents=True)
    agy_t.write_text(
        json.dumps({
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "status": "DONE",
            "content": "<USER_REQUEST>\nRender Full HD 7-shot Competitor comparison\n</USER_REQUEST>",
        }) + "\n" + json.dumps({
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "content": "Rendered Full HD 1920x1080 comparison video cleanly.",
        }) + "\n",
        encoding="utf-8",
    )

    # 2. Fake Claude human chat + fake automated scout chat (scout must be filtered out!)
    c_dir = home / ".claude" / "projects" / "-home-ubuntu-github-repos-your-repo"
    c_dir.mkdir(parents=True)
    (c_dir / "human-claude.jsonl").write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "Clean up Porsche specular reflections"}}) + "\n"
        + json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Fixed Porsche hood specular highlights."}]}}) + "\n",
        encoding="utf-8",
    )
    (c_dir / "auto-scout.jsonl").write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "You are Jatin's SpaceX Task Scout on your-org/your-repo."}}) + "\n",
        encoding="utf-8",
    )

    # 3. Fake xray + bus
    runs.mkdir(parents=True)
    (runs / "spacex-xray.json").write_text(
        json.dumps({"top_idiot_index": [{"file": "trial/studio/cinema-selection.js", "loc": 310, "idiot_index": 12.4}]}),
        encoding="utf-8",
    )
    (home / "bus.jsonl").write_text(
        json.dumps({"id": 200, "sender": "coordinator", "recipient": "jatin", "body": "Blind 4K v6 ready on S3"}) + "\n",
        encoding="utf-8",
    )

    data, md = brain.write_live_brief()
    assert "\u2014" not in md
    assert len(data["recent_chats"]) == 2
    engines = {c["engine"] for c in data["recent_chats"]}
    assert engines == {"gemini:gui", "claude:default"}
    assert len(data["suggestions"]) == 3
    assert any("cinema-selection.js" in s for s in data["suggestions"])

    # Remember + FTS5 search
    assert brain.cmd_remember("Always test reversible Claude to Gemini builder mode") == 0
    proc = subprocess.run(
        [str(BIN_DIR / "jatin-brain"), "search", "Porsche Competitor reversible"],
        env={"JATIN_REAL_HOME": str(home), "JATIN_LOG_DIR": str(runs), "JATIN_BUS_LOG": str(home / "bus.jsonl"), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0
    assert "Porsche" in proc.stdout or "Competitor" in proc.stdout or "reversible" in proc.stdout


def test_session_start_hook_protojson_contract_and_cli_skip(tmp_path: Path):
    home = tmp_path / "home"
    runs = home / "jatin-runs"
    env = {"JATIN_REAL_HOME": str(home), "JATIN_LOG_DIR": str(runs), "PATH": "/usr/bin:/bin"}

    # 1. Interactive GUI session -> valid protojson injectSteps
    gui_in = json.dumps({
        "conversationId": "abc-123",
        "transcriptPath": str(home / ".gemini/antigravity/brain/abc-123/transcript.jsonl"),
    })
    p1 = subprocess.run([str(BIN_DIR / "jatin-brain"), "hook-session-start"], input=gui_in, env=env, capture_output=True, text=True, timeout=10)
    assert p1.returncode == 0
    out1 = json.loads(p1.stdout)
    assert set(out1.keys()) == {"injectSteps"}
    assert "Jatin Shared Cross-Chat Brain" in out1["injectSteps"][0]["systemMessage"]["systemMessage"]

    # 2. Headless CLI verifier session -> empty {} so JSON verifier isn't polluted
    cli_in = json.dumps({
        "conversationId": "cli-999",
        "transcriptPath": str(home / ".agy-profiles/seo/.gemini/antigravity-cli/brain/cli-999/transcript.jsonl"),
    })
    p2 = subprocess.run([str(BIN_DIR / "jatin-brain"), "hook-session-start"], input=cli_in, env=env, capture_output=True, text=True, timeout=10)
    assert p2.returncode == 0
    assert json.loads(p2.stdout) == {}

    # 3. Malformed stdin -> fail-open {}
    p3 = subprocess.run([str(BIN_DIR / "jatin-brain"), "hook-session-start"], input="{broken json", env=env, capture_output=True, text=True, timeout=10)
    assert p3.returncode == 0
    assert json.loads(p3.stdout) == {}


def test_factory_reversible_builder_direction(tmp_path: Path, monkeypatch):
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.delenv("JATIN_FACTORY_BUILDER", raising=False)

    assert factory.get_builder_mode() == "auto"
    assert factory.main(["set-builder", "agy"]) == 0
    assert factory.get_builder_mode() == "agy"
    assert factory.main(["set-builder", "claude"]) == 0
    assert factory.get_builder_mode() == "claude"
    assert factory.main(["set-builder", "auto"]) == 0
    assert factory.get_builder_mode() == "auto"


jatin_up = _load("jatin-up")


def test_jatin_up_chaos_file_deletion_and_account_churn_self_heal(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    kit = home / ".jatin-kit"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    monkeypatch.setenv("JATIN_REAL_HOME", str(home))
    monkeypatch.setenv("JATIN_KIT_DIR", str(kit))
    monkeypatch.setenv("JATIN_BIN_DIR", str(bin_dir))

    # First run seeds golden vault from embedded fallback templates even on an empty home!
    repaired_1 = jatin_up.heal_golden_files(home)
    assert (home / ".gemini" / "GEMINI.md").is_file()
    assert (home / ".claude" / "CLAUDE.md").is_file()
    assert (home / ".gemini" / "config" / "plugins" / "jatin-brain" / "hooks.json").is_file()
    assert len(repaired_1) >= 4

    # Chaos: delete GEMINI.md, CLAUDE.md, and plugin hooks.json -> heal_golden_files restores all from vault!
    (home / ".gemini" / "GEMINI.md").unlink()
    (home / ".claude" / "CLAUDE.md").unlink()
    (home / ".gemini" / "config" / "plugins" / "jatin-brain" / "hooks.json").unlink()
    repaired_2 = jatin_up.heal_golden_files(home)
    assert "GEMINI.md:restored_from_vault" in repaired_2
    assert "CLAUDE.md:restored_from_vault" in repaired_2
    assert "hooks.json:restored_from_vault" in repaired_2
    assert (home / ".gemini" / "GEMINI.md").stat().st_size > 200

    # Simulate new agy login in default HOME + Claude logout -> auto-imports new profile & flips builder to agy
    fake_agy = home / ".local" / "bin" / "agy"
    fake_agy.parent.mkdir(parents=True)
    fake_agy.write_text(
        "#!/usr/bin/env bash\n"
        "if [ \"$1\" = \"login\" ] && [ \"$2\" = \"--status\" ]; then\n"
        "  if [ -f \"$HOME/.gemini/antigravity-cli/antigravity-oauth-token-unified\" ]; then\n"
        "    cat \"$HOME/.gemini/antigravity-cli/antigravity-oauth-token-unified\"\n"
        "    exit 0\n"
        "  fi\n"
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)
    dtok = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token-unified"
    dtok.parent.mkdir(parents=True)
    dtok.write_text("Signed in as brandnew@gmail.com (Google OAuth).\n", encoding="utf-8")

    runs = home / "jatin-runs"
    runs.mkdir(parents=True)
    (runs / "factory-state.json").write_text(json.dumps({"builder_mode": "claude"}), encoding="utf-8")

    orig_which = jatin_up.shutil.which
    monkeypatch.setattr(jatin_up.shutil, "which", lambda name: "/nonexistent/claude" if name == "claude" else orig_which(name))
    acc = jatin_up.discover_and_heal_accounts(home)
    assert any(a["profile"] == "brandnew" and a["live"] for a in acc["agy"])
    assert (home / ".agy-profiles" / "brandnew" / ".gemini" / "GEMINI.md").is_symlink()
    assert json.loads((runs / "factory-state.json").read_text(encoding="utf-8"))["builder_mode"] == "agy"


def test_jatin_up_mac_installer_passes_shellcheck_and_installs_cleanly(tmp_path: Path):
    script = jatin_up.emit_mac_installer(ssh_host="127.0.0.1")
    sc = subprocess.run(["shellcheck", "-s", "bash", "-"], input=script, capture_output=True, text=True, timeout=10)
    assert sc.returncode == 0, sc.stdout + sc.stderr

    # Execute mac installer inside isolated fake MacBook HOME (passing --from-local so it doesn't SSH out)
    mac_home = tmp_path / "mac_home"
    mac_home.mkdir()
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    (fake_bin / "launchctl").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fake_bin / "launchctl").chmod(0o755)

    env = {"HOME": str(mac_home), "PATH": f"{fake_bin}:/usr/local/bin:/usr/bin:/bin"}
    proc = subprocess.run(["bash", "-s", "--", "--from-local"], input=script, env=env, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert (mac_home / ".local" / "bin" / "jatin-up").is_file()
    assert (mac_home / ".local" / "bin" / "jatin-brain").is_file()
    assert (mac_home / ".gemini" / "GEMINI.md").is_file()
    assert (mac_home / ".claude" / "CLAUDE.md").is_file()
    assert (mac_home / ".gemini" / "config" / "plugins" / "jatin-brain" / "hooks.json").is_file()
    assert (mac_home / "Library" / "LaunchAgents" / "com.jatin.brain-sync.plist").is_file()


def test_compute_trajectory_forecast_from_git_and_bus_signals(tmp_path: Path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Teammate Balbin"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "teammate@example.com"], cwd=repo, check=True)
    (repo / "ops" / "world4d").mkdir(parents=True)
    (repo / "ops" / "world4d" / "ground.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "ops" / "training").mkdir(parents=True)
    (repo / "ops" / "training" / "train.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "fix(world4d): Pure-4K FSDP grounding"], cwd=repo, check=True, capture_output=True)

    bus_msgs = [
        {"id": 154, "sender": "velocity-lead", "body": "[COMPANY_BRAIN_SYNC] pointer=normalized_0_1 forbidden=intent,task_mode"},
        {"id": 162, "sender": "coordinator", "body": "Our side is full throttle on Pure-4K v2 -> Wave-1 16-GPU Full-Weight FSDP."},
    ]
    fc = brain.compute_trajectory_forecast(repo, bus_msgs, ["claude:default=LIVE"], leased_count=0)
    assert "ACTIVE_SPRINT" in fc["teammate_phase"]
    assert "ops/world4d" in fc["hot_collision_dirs"]
    assert "Wave-1 16-GPU" in fc["announced_roadmap"]
    assert "pointer=normalized_0_1" in fc["contract_guardrail"]


def test_detect_active_gui_identifies_macbook_antigravity_profile_and_model(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    runs = home / "jatin-runs"
    runs.mkdir(parents=True)
    monkeypatch.setenv("JATIN_REAL_HOME", str(home))
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))

    for name, w, f in (("personal", 96, 82), ("seo", 99, 100), ("spam365", 19, 95)):
        (runs / f".agy-quota-{name}.json").write_text(
            json.dumps({"weekly_pct": w, "fiveh_pct": f, "ok": True}),
            encoding="utf-8",
        )

    tpath = home / ".gemini" / "antigravity" / "brain" / "f57597d2-test" / ".system_generated" / "logs" / "transcript.jsonl"
    tpath.parent.mkdir(parents=True)
    tpath.write_text(
        json.dumps({
            "type": "USER_INPUT",
            "content": "<USER_SETTINGS_CHANGE>\nThe user switched the model to Gemini 4 Carbon (High).\n</USER_SETTINGS_CHANGE>\n<USER_REQUEST>\nwhat gui am I using?\n</USER_REQUEST>",
        }) + "\n",
        encoding="utf-8",
    )

    res = brain.detect_active_gui()
    pg = res["primary_gui"]
    assert pg["surface"] == "Antigravity MacBook GUI (Remote SSH)"
    assert pg["engine"] == "agy"
    assert pg["profile"] == "personal"
    assert pg["email"] == "account1@example.com"
    assert pg["model"] == "Gemini 4 Carbon (High)"
    assert pg["active_now"] is True
    assert (runs / "active-gui.json").is_file()

    proc = subprocess.run(
        [str(BIN_DIR / "jatin-brain"), "gui"],
        env={"JATIN_REAL_HOME": str(home), "JATIN_LOG_DIR": str(runs), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0
    assert "Antigravity MacBook GUI (Remote SSH) -> account1@example.com (agy:personal)" in proc.stdout
    assert "Gemini 4 Carbon (High)" in proc.stdout


def test_jatin_watch_all_five_tabs_fit_80x24_and_panoramic_130x38():
    from io import StringIO
    from rich.console import Console

    watch_mod = _load("jatin-watch")
    fake_snap = {
        "fetched_at": "12:20:00 UTC",
        "brain": {
            "active_gui": {
                "primary_gui": {
                    "surface": "Antigravity MacBook GUI (Remote SSH)",
                    "engine": "agy",
                    "profile": "personal",
                    "email": "account1@example.com",
                    "model": "Gemini 4 Carbon (High)",
                    "ago": "2s ago",
                    "active_now": True,
                },
                "connected_surfaces": [
                    {"surface": "Antigravity MacBook GUI (Remote SSH)", "engine": "agy", "profile": "personal"},
                    {"surface": "Claude Desktop App (Remote SSH)", "engine": "claude", "profile": "default", "model": "Claude Opus 5.5"},
                ],
            },
            "factory_state": {
                "status": "PAUSED",
                "pause_reason": "standby",
                "builder_mode": "auto",
                "tick_count": 42,
                "leased_count": 0,
                "active_workers": {},
                "open_prs": [],
                "speedometer_24h": {
                    "jatin": {"merged_24h": 59, "median_min": 1.1, "net_loc": 196},
                    "teammate": {"merged_24h": 161, "median_min": 1.7, "net_loc": 4359},
                },
            },
            "forecast": {
                "teammate_phase": "ACTIVE_SPRINT (last merge 2m ago, leases=0)",
                "announced_roadmap": "Pure-4K v2 -> Wave-1 16-GPU Full-Weight FSDP",
                "hot_collision_summary": "Stay clear of ops/world4d/, ops/training/",
                "contract_guardrail": "pointer=normalized_0_1",
                "intercept_strategy": "Keep / and /compare minimal",
            },
            "suggestions": ["Move one", "Move two", "Move three"],
            "recent_chats": [{"engine": "gemini:personal(gui)", "ago": "now", "active_now": True, "user_text": "make this cockpit complete"}],
            "notes": [{"created_at": "2026-12-13", "note": "Keep /compare pure"}],
        },
        "busd": {"running": True, "pid": 2269862, "state": {"high_water": 162}},
        "claude_quota": {"ok": True, "weekly_pct": 86, "weekly_used_pct": 14, "fable_pct": 99, "resets": "Dec 16, 8am (UTC)"},
        "quotas": {"personal": (94, 80), "seo": (99, 100), "spam365": (19, 95)},
        "queue": [],
        "metrics": [
            {"pr_num": 2663, "slug": "remove-studio-sample-clip", "builder": "claude/opus", "verifier": "agy/gemini-4-neon-xhigh", "elapsed_s": 128.1, "net_loc": -28, "status": "PR_OPENED"},
            {"pr_num": None, "slug": "failed-check", "builder": "agy/neon", "verifier": "claude/opus", "elapsed_s": 90.0, "net_loc": 0, "status": "FAILED_VERIFY"},
        ],
        "bus_events": [{"id": 162, "sender": "coordinator", "recipient": "jatin", "body": "Ack bus_id=161."}],
        "talk_lines": ["#475 jatin-agent -> all: PR_OPENED"],
        "xray": {"top_idiot_index": [{"file": "trial/studio/cinema-selection.js", "loc": 315, "branches": 130, "idiot_index": 10.44}]},
        "vm": {
            "cores": 8, "load1": 0.12, "load5": 0.15, "cpu_pct": 1.5,
            "mem_used_gb": 2.7, "mem_total_gb": 30.8, "mem_pct": 8.8,
            "disk_used_gb": 11.0, "disk_total_gb": 115.0, "disk_free_gb": 104.0, "disk_pct": 9.5,
            "linger": "YES", "tmux_wins": "0:radar, 3:factory, 4:bus", "aws_role": "LIVE (dev-vm-ssm)",
            "wt_count": 1, "factory_pid": 2046839, "kit_count": 13,
        },
    }

    # 1. Compact MacBook SSH window (80x24): every tab (1..6, including 6:Map) MUST fit in <= 24 rows with zero clipping!
    for tab_idx in (1, 2, 3, 4, 5, 6):
        buf = StringIO()
        c80 = Console(file=buf, width=80, height=24, force_terminal=False, color_system=None)
        c80.print(watch_mod.build_dashboard(fake_snap, active_tab=tab_idx, width=80, height=24))
        rendered = buf.getvalue()
        lines = rendered.rstrip("\n").splitlines()
        assert len(lines) <= 24, f"Tab {tab_idx} overflowed 24 rows ({len(lines)} lines):\n{rendered}"
        assert "\u2014" not in rendered
        assert "[1-6/m] Map/View" in rendered

    # 2. Panoramic fullscreen windows (130x38 and 180x47): Tab 6 renders all 4 transparent Glass-Box worker lanes cleanly
    for tab_idx, must_have in ((1, "Build+Verify"), (6, "Live Agent Mind-Map")):
        buf_w = StringIO()
        c130 = Console(file=buf_w, width=130, height=38, force_terminal=False, color_system=None)
        c130.print(watch_mod.build_dashboard(fake_snap, active_tab=tab_idx, width=130, height=38))
        wide_txt = buf_w.getvalue()
        assert len(wide_txt.rstrip("\n").splitlines()) <= 38
        assert must_have in wide_txt
        assert "\u2014" not in wide_txt

    buf_xl = StringIO()
    c180 = Console(file=buf_xl, width=180, height=47, force_terminal=False, color_system=None)
    c180.print(watch_mod.build_dashboard(fake_snap, active_tab=6, width=180, height=47))
    xl_txt = buf_xl.getvalue()
    assert 40 <= len(xl_txt.rstrip("\n").splitlines()) <= 47
    for lane_hdr in ("LANE 1:", "LANE 2:", "LANE 3:", "LANE 4:", "TASK DIVIDER & IDEA GRILLER", "RIVAL AI BUG CHECKER"):
        assert lane_hdr in xl_txt
    assert "\u2014" not in xl_txt

    # 3. Verify jatin-map Apple-grade HTML export embeds live graph, draggable cards, Activity Rings & zero em dashes
    map_mod = _load("jatin-map")
    graph = watch_mod.build_live_flow_graph(fake_snap)
    assert len(graph["links"]) >= 4
    html_out = map_mod.render_html_with_graph(graph)
    assert "Swarm Flow Studio" in html_out
    assert "attachNodeDrag" in html_out
    assert "renderActivityRings" in html_out
    assert "animateMotion" in html_out
    assert "/vendor/d3.min.js" not in html_out  # CSP-safe inline chat export omits local /vendor scripts
    assert "\u2014" not in html_out
    html_web = map_mod.render_html_with_graph(graph, include_vendor_scripts=True)
    assert "/vendor/d3.min.js" in html_web
    assert "/vendor/lucide.min.js" in html_web

    # 4. Verify SGR MacBook trackpad click + scroll-wheel parsing in jatin-watch
    assert watch_mod.parse_sgr_mouse_token("64;20;10M", active_tab=2) == "UP"
    assert watch_mod.parse_sgr_mouse_token("65;20;10M", active_tab=2) == "DOWN"
    assert watch_mod.parse_sgr_mouse_token("0;6;4M", active_tab=1) == "1"
    assert watch_mod.parse_sgr_mouse_token("0;15;4M", active_tab=1) == "2"
    assert watch_mod.parse_sgr_mouse_token("0;46;4M", active_tab=1) == "6"
    assert watch_mod.parse_sgr_mouse_token("0;30;12M", active_tab=6) == "DOWN"
    assert watch_mod.parse_sgr_mouse_token("0;6;4m", active_tab=1) == ""  # ignore button release


def test_parse_claude_usage_output_ultra_and_five_hour_formats(tmp_path: Path, monkeypatch):
    dispatch_mod = _load("jatin-dispatch")
    ultra_raw = (
        "Settings Status   Config   Usage   Stats\n"
        "Current week (all models)\n"
        "███████                      ┃                    14%used\n"
        "Resets Dec 16, 8am (UTC) · day 5 of 7\n"
        "Current week (Fable)\n"
        "▌                            ┃                    1%used\n"
        "Resets Dec 16, 7:59am (UTC)\n"
    )
    p_ultra = dispatch_mod.parse_claude_usage_output(ultra_raw)
    assert p_ultra["ok"] is True
    assert p_ultra["weekly_pct"] == 86
    assert p_ultra["weekly_used_pct"] == 14
    assert p_ultra["fiveh_pct"] is None
    assert p_ultra["fable_pct"] == 99
    assert p_ultra["fable_used_pct"] == 1
    assert p_ultra["resets"] == "Dec 16, 8am (UTC)"

    max_raw = (
        "Current session\n"
        "████                         ┃                    22% used\n"
        "Current week (all models)\n"
        "██████████                   ┃                    35% used\n"
    )
    p_max = dispatch_mod.parse_claude_usage_output(max_raw)
    assert p_max["ok"] is True
    assert p_max["fiveh_pct"] == 78
    assert p_max["fiveh_used_pct"] == 22
    assert p_max["weekly_pct"] == 65
    assert p_max["weekly_used_pct"] == 35

    # Verify jatin-brain read_quota_summary surfaces cached .claude-quota-default.json
    runs = tmp_path / "runs"
    runs.mkdir()
    (runs / ".claude-quota-default.json").write_text(json.dumps({**p_ultra, "ts": 9999999999.0}), encoding="utf-8")
    monkeypatch.setenv("JATIN_LOG_DIR", str(runs))
    monkeypatch.setenv("JATIN_REAL_HOME", str(tmp_path))
    q_sum = brain.read_quota_summary()
    assert q_sum[0] == "claude:default=86%w(14%used)/99%fable"
