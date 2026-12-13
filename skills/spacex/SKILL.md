---
name: spacex
description: Run Elon Musk's 5-Step SpaceX Engineering Algorithm, Software Idiot Index X-Ray, and One-In One-Out anti-bloat gate (`jatin-spacex-guard`, `vulture`, `knip`, `complexipy`, `jscpd`, `hyperfine`, `ast-grep`).
---

# SpaceX 5-Step & One-In, One-Out Runbook

Use these fast deterministic commands on `dev-vm` instead of writing ad-hoc meta scripts:

## 1. Software Idiot Index & Dead-Code X-Ray (`<3s`)
Ranks active modules by **Idiot Index** (`LOC * branch_density * env_knobs`) and scans for 90%+ confidence dead Python (`vulture`) and duplicate blocks (`jscpd`):
```bash
/home/ubuntu/bin/jatin-spacex-guard xray --repo /home/ubuntu/github-repos/your-repo
```
Targeted deep scans:
```bash
vulture ops/world4d ops/unified-hub --min-confidence 90
complexipy ops/world4d --max-complexity-allowed 25
jscpd trial/studio ops/world4d --min-lines 12
ast-grep --pattern '<pattern>' trial/ ops/
```

## 2. Per-Diff SpaceX Steps 1-4 & One-In, One-Out Gate (`<3s`)
Run inside any worktree before committing or opening a PR:
```bash
/home/ubuntu/bin/jatin-spacex-guard check --worktree . --title "refactor(scope): WHY-1 ..."
python3 .github/ci/fast_lint.py
python3 ops/dev/preflight_gate.py pr
```
- Refactors/cleanups must satisfy `net_active_loc <= 0`.
- Bugfixes/features must satisfy `net_active_loc <= +15` (delete redundant code to earn every added line) and `<= 6` changed files.
- Prove any `perf(...)` speedup statistically with `hyperfine --warmup 2 --runs 5 '<old>' '<new>'`.

## 3. Step 5 Earn-Your-Automation Readiness
```bash
/home/ubuntu/bin/jatin-spacex-guard can-automate
```

## 4. Max-Strength First-Principles Griller (`jatin-grill`)
Refuses "yes-man" AI execution. Runs on rival max reasoning (`Claude Fable/Opus` `ultracode`/`xhigh` <-> `Gemini 4 Neon XHigh`) to grill inputs, edge cases, deletion opportunities, and root-cause fixes before building or pushing:
```bash
/home/ubuntu/bin/jatin-grill prompt "<idea or feature prompt>"
/home/ubuntu/bin/jatin-grill task --title "fix(studio): WHY-3 ..." --prompt "..." --target-paths "trial/studio/cinema.js" --built-by claude
/home/ubuntu/bin/jatin-grill stats
```

## 5. Quarantined 4K R&D Paper/Model Scout & GPU Test-Stand (`jatin-rd`)
100% isolated inside `/home/ubuntu/jatin-runs/rd-lab/` (zero writes to `your-repo`). Hunts arXiv, HuggingFace weights, and GitHub/commercial models strictly for our measured 4K bottlenecks vs Competitor 2.5 (`removal`, `matte`, `recolor`, `distill`), ignores license barriers (any winning license can be acquired), rejects vaporware via `jatin-grill rd-candidate`, and produces 1:1 + 400% ROI Zoom Before/After boards:
```bash
/home/ubuntu/bin/jatin-rd scout --topic all --limit 3
/home/ubuntu/bin/jatin-rd bench --shot C13_08 --name "cand-slug" --candidate-video /path/to/take.mp4 --wrap-roi-lock
/home/ubuntu/bin/jatin-rd spot-plan --name "cand-slug" --max-minutes 15
/home/ubuntu/bin/jatin-rd status
```
