"""Unit and integration tests for jatin-spacex-guard (SpaceX 5-Step & One-In, One-Out harness)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
from pathlib import Path

BIN_PATH = Path(str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-spacex-guard")
loader = importlib.machinery.SourceFileLoader("jatin_spacex_guard", str(BIN_PATH))
spec = importlib.util.spec_from_loader(loader.name, loader)
assert spec is not None
guard = importlib.util.module_from_spec(spec)
loader.exec_module(guard)


def _init_repo(tmp_path: Path) -> Path:
    bare = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    (repo / "ops" / "world4d").mkdir(parents=True)
    base_lines = "\n".join(f"def fn_{i}(x):\n    return x + {i}" for i in range(25)) + "\n"
    (repo / "ops" / "world4d" / "core.py").write_text(base_lines, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "remote", "add", "origin", str(bare)], cwd=repo, check=True)
    subprocess.run(["git", "push", "-u", "origin", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "checkout", "-b", "feat/test"], cwd=repo, check=True, capture_output=True)
    return repo


def test_step1_why_gate_and_sprawl_guard(tmp_path: Path):
    repo = _init_repo(tmp_path)
    (repo / "ops" / "world4d" / "core.py").write_text("def fn_0(x):\n    return x\n", encoding="utf-8")

    ok_no_why, errs, _ = guard.check_diff(repo, title="refactor(world4d): drop dead fns")
    assert not ok_no_why
    assert any("WHY Gate" in e for e in errs)

    ok_with_why, errs2, facts = guard.check_diff(repo, title="refactor(world4d): WHY-1 drop dead fns")
    assert ok_with_why, errs2
    assert facts["net_active_loc"] < 0


def test_step2_refactor_must_be_net_non_positive_and_one_in_one_out_cap(tmp_path: Path):
    repo = _init_repo(tmp_path)
    p = repo / "ops" / "world4d" / "core.py"
    orig = p.read_text(encoding="utf-8")

    # Refactor that adds net +4 active lines -> rejected!
    p.write_text(orig + "\ndef extra_a(y):\n    return y * 2\ndef extra_b(y):\n    return extra_a(y)\n", encoding="utf-8")
    ok, errs, _ = guard.check_diff(repo, title="refactor(world4d): WHY-1 add helpers")
    assert not ok
    assert any("Refactors must be net <= 0" in e for e in errs)

    # Fix that adds net +22 active lines (> +15 cap) without deleting bloat -> rejected!
    big_add = "\n".join(f"def big_{i}(z):\n    return z + {i}" for i in range(11)) + "\n"
    p.write_text(orig + big_add, encoding="utf-8")
    ok2, errs2, _ = guard.check_diff(repo, title="fix(world4d): WHY-1 bloated patch")
    assert not ok2
    assert any("One-In, One-Out" in e for e in errs2)


def test_step2_vulture_dead_code_and_step3_silent_swallow_rejected(tmp_path: Path):
    repo = _init_repo(tmp_path)
    p = repo / "ops" / "world4d" / "core.py"
    p.write_text(
        "def run_job(x):\n"
        "    unused_dead_local = 42\n"
        "    try:\n"
        "        return x + 1\n"
        "    except Exception: pass\n",
        encoding="utf-8",
    )
    ok, errs, _ = guard.check_diff(repo, title="fix(world4d): WHY-1 quick patch")
    assert not ok
    assert any("vulture" in e.lower() or "ruff" in e.lower() for e in errs)
    assert any("silent" in e.lower() for e in errs)


def test_step3_idiot_index_ranks_branch_knob_spaghetti_above_clean_module(tmp_path: Path):
    repo = _init_repo(tmp_path)
    clean_p = repo / "ops" / "world4d" / "clean.py"
    clean_p.write_text("\n".join(f"x_{i} = {i}" for i in range(60)) + "\n", encoding="utf-8")

    messy_p = repo / "ops" / "world4d" / "spaghetti.py"
    messy_lines = ["import os"]
    for i in range(80):
        messy_lines.append(f"if os.environ.get('PRECISION_K{i}'): y = {i}")
    messy_p.write_text("\n".join(messy_lines) + "\n", encoding="utf-8")

    xr = guard.compute_idiot_index(repo)
    top_files = [r["file"] for r in xr["top_idiot_index"]]
    assert top_files[0] == "ops/world4d/spaghetti.py"


def test_step5_can_automate_checks_pause_and_clean_tree(tmp_path: Path):
    repo = _init_repo(tmp_path)
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
    pause = tmp_path / "FACTORY_PAUSED"
    pause.write_text("manual_pause\n", encoding="utf-8")

    ok1, reasons1 = guard.can_automate(repo, pause)
    assert not ok1
    assert any("Paused" in r for r in reasons1)

    pause.unlink()
    ok2, reasons2 = guard.can_automate(repo, pause)
    assert ok2, reasons2


def test_jatin_hygiene_syncs_profiles_sweeps_bloat_and_trims_logs(tmp_path: Path):
    hygiene_loader = importlib.machinery.SourceFileLoader("jatin_hygiene", str(Path(__file__).resolve().parent.parent / "bin") + "/jatin-hygiene")
    h_spec = importlib.util.spec_from_loader(hygiene_loader.name, hygiene_loader)
    assert h_spec is not None
    hygiene = importlib.util.module_from_spec(h_spec)
    hygiene_loader.exec_module(hygiene)

    fake_home = tmp_path / "home"
    (fake_home / ".gemini" / "config" / "skills" / "spacex").mkdir(parents=True)
    (fake_home / ".gemini" / "GEMINI.md").write_text("# SpaceX Law\n", encoding="utf-8")
    (fake_home / ".gemini" / "config" / "skills" / "spacex" / "SKILL.md").write_text("# Skill\n", encoding="utf-8")
    (fake_home / ".claude" / "skills" / "spacex").mkdir(parents=True)
    (fake_home / ".claude" / "CLAUDE.md").write_text("# SpaceX Law\n", encoding="utf-8")
    (fake_home / ".claude" / "skills" / "spacex" / "SKILL.md").write_text("# Skill\n", encoding="utf-8")

    # Simulate an isolated agy profile + re-injected Notion semester bloat + oversized 11MB log
    (fake_home / ".agy-profiles" / "personal" / ".gemini" / "config").mkdir(parents=True)
    bloat_dir = fake_home / ".gemini" / "config" / "plugins" / "notion" / "skills" / "notion-organize-my-semester"
    bloat_dir.mkdir(parents=True)
    (bloat_dir / "SKILL.md").write_text("bloat\n", encoding="utf-8")

    runs_dir = fake_home / "jatin-runs"
    runs_dir.mkdir(parents=True)
    big_log = runs_dir / "worker.log"
    big_log.write_text(("line of output\n" * 800_000), encoding="utf-8")
    assert big_log.stat().st_size > hygiene.MAX_LOG_BYTES

    hygiene.ARCHIVE = tmp_path / "archive"
    prof_res = hygiene.sync_all_profiles(fake_home)
    assert prof_res["agy_profiles"] == 1
    assert (fake_home / ".agy-profiles" / "personal" / ".gemini" / "GEMINI.md").is_symlink()

    swept = hygiene.sweep_skill_bloat(fake_home)
    assert swept == 1
    assert not bloat_dir.exists()

    log_res = hygiene.trim_logs_and_snapshots(fake_home)
    assert log_res["logs_trimmed"] == 1
    assert big_log.stat().st_size < 200_000

