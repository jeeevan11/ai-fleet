# AI Fleet

A multi-account, dual-engine autonomous engineering system that coordinates **Claude Code** and **Antigravity CLI (`agy`)** across multiple accounts with live quota routing, cross-engine adversarial verification (`author != verifier`), a shared cross-chat memory brain, a 24/7 PR factory, a first-principles griller, and a SpaceX 5-step anti-bloat gate.

## Architecture

```
                         +-----------------------------------+
                         |   Symmetric Coordinator (GUI/CLI) |
                         |   Claude Desktop / Antigravity    |
                         +-----------------+-----------------+
                                           |
                                           v
+--------------------+    +----------------------------------+    +-----------------------+
|  Cross-Chat Brain  |<-->|   Auto Router & Dual Dispatch    |<-->|  SpaceX Anti-Bloat &  |
|   (jatin-brain)    |    |   jatin-auto / jatin-dispatch /  |    | First-Principles Grill|
| FTS5 + GUI detect  |    |   jatin-agy-dispatch             |    | jatin-spacex-guard    |
+--------------------+    +----------------+-----------------+    | jatin-grill           |
                                           |                      +-----------------------+
                    +----------------------+----------------------+
                    |                                             |
                    v                                             v
     +-----------------------------+               +-----------------------------+
     |    24/7 Autonomous Factory  |               |   Real-Time Agent Bus &     |
     |  jatin-factory / pipeline / |               |   Quarantined R&D Lab       |
     |  jatin-overnight / watch    |               | jatin-bus-daemon / jatin-rd |
     +-----------------------------+               +-----------------------------+
```

## Core Components (`bin/`)

| Tool | Purpose |
| --- | --- |
| `jatin-brain` | Unified cross-chat memory with `<5ms` SQLite FTS5 search, live GUI/account detector, trajectory forecasting, and session briefing (`brief`, `predict`, `search`, `remember`, `gui`). |
| `jatin-auto` | Smart quota-aware router across Claude Code and Antigravity (`agy`) profiles with automatic cross-engine `author != verifier` pairing. |
| `jatin-dispatch` | Multi-account Claude Code launcher with isolated `CLAUDE_CONFIG_DIR` profiles and live `/usage` PTY quota tracking. |
| `jatin-agy-dispatch` | Multi-account Antigravity CLI launcher with isolated `HOME` profiles and `agy usage` quota tracking. |
| `jatin-factory` | 24/7 autonomous PR factory daemon with 50/50 dual-engine load balancing, GUI-account cushioning, worktree isolation, and queue management. |
| `jatin-pipeline` | End-to-end build -> grill -> adversarial verify -> PR pipeline (`--builder auto|claude|agy`, `--grill`). |
| `jatin-grill` | Max-reasoning first-principles griller (`prompt`, `task`, `rd-candidate`, `stats`) that rejects weak assumptions and enforces root-cause fixes before building or pushing. |
| `jatin-spacex-guard` | Software Idiot Index X-Ray (`LOC * branch_density * env_knobs`), dead-code scan (`vulture`/`knip`/`jscpd`), and One-In, One-Out diff gate (`check`, `xray`, `can-automate`). |
| `jatin-bus-daemon` | Always-on SSE agent-to-agent message bus daemon for fleet coordination, file leases, and freeze directives. |
| `jatin-talk` | CLI client for sending/reading messages and leases on the agent bus. |
| `jatin-rd` | Quarantined R&D scout and benchmark harness for evaluating papers, models, and candidates without touching production repos. |
| `jatin-up` | One-command health check and self-healing bootstrap for tmux sessions, daemons, and brain sync. |
| `jatin-status` | Compact dashboard for 4-account quota fuel, active workers, open PRs, and bus status. |
| `jatin-watch` | Live watcher for factory workers, PR checks, and queue state. |
| `jatin-map` | Live map of active worktrees, leases, and repo hot-zones to prevent multi-agent collisions. |
| `jatin-overnight` | Unattended overnight run supervisor with safety caps and summary reports. |
| `jatin-hygiene` | Automated cleanup of stale worktrees, logs, and temporary artifacts. |

## Repository Layout

- `bin/` - 17 standalone Python CLI tools.
- `tests/` - Unit and integration test suites (`pytest`).
- `skills/` - Agent skills (`ai-fleet`, `spacex`) for Antigravity / Claude Code.
- `hooks/` - Optional agent-bus file-lease hook (`agent_bus_lease_hook.py`) and bus listener (`agent_bus_listener.py`).
- `templates/` - Sanitized starter `GEMINI.md` and `CLAUDE.md` global rule files.

## Quickstart

### 1. Prerequisites
- Python 3.10+
- `git`, `gh` (GitHub CLI), `tmux`, `pytest`
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`) and/or Antigravity CLI (`agy`)
- Optional for `jatin-spacex-guard`: `vulture`, `complexipy`, `jscpd`, `hyperfine`, `ast-grep`

### 2. Install

```bash
git clone git@github.com:jeeevan11/ai-fleet.git
cd ai-fleet
./install.sh
```

Ensure `~/bin` is on your `PATH`:
```bash
export PATH="$HOME/bin:$PATH"
```

### 3. Configure Profiles & Environment

1. Copy `.env.example` to `~/.config/fleet-tokens/agent-bus.env` (optional, only if using the agent bus).
2. Set up isolated CLI profiles if using multiple accounts:
   - Claude Code: `~/.claude-profiles/<profile-name>` (`CLAUDE_CONFIG_DIR`)
   - Antigravity: `~/.agy-profiles/<profile-name>` (`HOME`)
3. Update repo defaults in `bin/` (search for `your-org/your-repo`) to point to your target repository.
4. Copy `templates/GEMINI.md.example` or `templates/CLAUDE.md.example` into your agent rules if you want the shared brain wake-up protocol and engineering rules.

### 4. Run Tests

```bash
pytest -q tests/ --ignore=tests/test_live_e2e.py
```

## Notes on Sanitization

This repository has been sanitized for sharing: all personal emails, internal IP addresses, private company/repo names, and credentials have been removed or replaced with placeholders (`example.com`, `127.0.0.1`, `your-org/your-repo`).
