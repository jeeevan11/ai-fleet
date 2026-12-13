---
name: ai-fleet
description: Verified official CLI reference for driving Claude Code (v2.1.337) and Antigravity CLI (agy 1.5.30) smoothly across Jatin's multi-account VM pool (`jatin-auto`, `jatin-dispatch`, `jatin-agy-dispatch`, `jatin-pipeline`).
---

# Claude Code & Antigravity CLI Mastery Reference

## 1. Claude Code (`claude` v2.1.337, `/usr/bin/claude`)
- **Headless build / read-only verify:**
  ```bash
  # Always put `--` after `--mcp-config` (variadic) or pipe prompt via stdin!
  # Verified top frontier max setting: `--model fable --fallback-model opus,sonnet --effort ultracode`
  claude -p --model fable --fallback-model opus,sonnet --effort ultracode \
    --strict-mcp-config --mcp-config '{"mcpServers":{}}' \
    --permission-mode acceptEdits --allowedTools "Agent,Read,Glob,Grep,Edit,Write,Bash(pytest *)" \
    -- "Your prompt"
  ```
- **Guaranteed JSON output:** `--output-format json --json-schema '<schema>'` (structured payload returned in `.structured_output`).
- **Native isolation & multi-agent:**
  - `--worktree <name>`: isolated branch/worktree under `.claude/worktrees/<name>`.
  - `--agents '<json>'`: inline specialized subagents; include `Agent` in `--allowedTools`.
  - `--bg` / `claude agents` / `claude logs <id>` / `claude stop <id>`: background sessions.
  - `claude ultrareview [pr|branch]`: cloud multi-agent code review.
- **Multi-account isolation:** set `CLAUDE_CONFIG_DIR=/home/ubuntu/.claude-profiles/<name>` (default is `~/.claude`).
- **Live `/usage` quota tracking (5-min auto-cache):** `jatin-dispatch --list-profiles` (and `jatin-dispatch --refresh-usage`) runs Claude's interactive `/usage` in an isolated PTY and caches remaining/used weekly + Fable percentages in `/home/ubuntu/jatin-runs/.claude-quota-<name>.json`.

## 2. Antigravity CLI (`agy` 1.5.30, `/home/ubuntu/.local/bin/agy`)
- **Fast native quota check (`1.8s`!):** `HOME=~/.agy-profiles/<name> agy usage`
- **Live model list:** `HOME=~/.agy-profiles/<name> agy models`
  - Gemini: `gemini-4-neon-{xhigh,high,medium,low}`, `gemini-4-carbon-{high,medium,low}`, `gemini-4-hydrogen-{xhigh,high,medium,low}`, `gemini-pro-orchestrator-neon`
  - Claude inside Google Ultra quota: `claude-opus-5-5-{high,medium,low}`, `claude-sonnet-5-5-{high,medium,low}`
- **Headless print mode (always pass `--dangerously-skip-permissions` and `--print-timeout`; omit `--disable-slash-commands` when `--mode plan`):**
  ```bash
  HOME=/home/ubuntu/.agy-profiles/seo agy \
    --model gemini-4-neon-xhigh --mode plan --effort xhigh \
    --dangerously-skip-permissions --print-timeout 300s \
    --output-format text -p="Your prompt"
  ```
- **Structured JSON:** `--output-format json --json-schema '<schema>'` (or file path).
- **Multi-account pool on this VM:** `seo` (`account2@example.com`), `spam365` (`account3@example.com`), `personal` (`account1@example.com`). Use `jatin-auto` to auto-route by live quota and cross-engine `author != verifier`.

## 3. Unified Cross-Chat Brain & Symmetric Coordinator (`jatin-brain`)
- **Any-account Coordinator & Live GUI Detector:** Any Gemini profile (`personal`, `seo`, `spam365`) OR `claude` can act as Coordinator. Run `jatin-brain gui` to see which GUI app (`Antigravity MacBook GUI`, `Claude Desktop App`, or `Interactive SSH CLI`), account email, and model Jatin is actively typing on right now.
- **50/50 Dual-Engine Builders (`auto` mode):** In `auto` mode, `jatin-factory` load-balances builds 50/50 across `Claude Max 20x` AND healthy (`>=25%`) `Gemini Ultra` accounts (`Claude builds -> Gemini verifies` and `Gemini builds -> Claude verifies`), while automatically cushioning Jatin's active GUI account (`active-gui.json`) so background builds run on idle accounts (like `seo`) first. Override anytime via `jatin-factory set-builder auto|claude|agy` or `jatin-pipeline run --builder auto|claude|agy`.
- **Cross-chat memory & `<5ms` FTS5 search:** `jatin-brain brief`, `jatin-brain predict`, `jatin-brain search "<topic>"`, `jatin-brain remember "<note>"`, `jatin-up`.
- **Real-time `<5s` SSE Agent Bus Daemon (`jatin-bus-daemon`):** Always-on in `tmux =jatin-fleet:bus` (`jatin-bus-daemon status`), auto-captures presigned S3 PUT URLs (`jatin-talk request-s3-put <s3_key>` -> `jatin-bus-daemon upload-presigned <local_file>`), pauses factory in `<0.1s` on freeze directives, and auto-replies to actionable Teammate fleet queries via 4 anti-ping-pong locks.
- **SpaceX First-Principles Griller (`jatin-grill`) & Quarantined 4K R&D Test-Stand (`jatin-rd`):** `jatin-grill` grills founder prompts (`jatin-grill prompt "..."`), pre-build factory tasks (`jatin-pipeline run --grill`), R&D candidates (`jatin-grill rd-candidate`), and pre-push root-cause proofs on max reasoning (`fable`/`ultracode` & `gemini-4-neon-xhigh`). `jatin-rd` scouts arXiv/HuggingFace/GitHub every 6h for 4K `removal`/`matte`/`recolor`/`distill` breakthroughs and benchmarks candidates in `/home/ubuntu/jatin-runs/rd-lab/` with 400% ROI zoom Before/After boards without touching `your-repo`.
