#!/usr/bin/env python3
"""<50ms PreToolUse file-lease hook backed by private VPC fleet-agent-bus (127.0.0.1:8787).
Fail-closed ONLY on real HTTP 409 Conflict (another active agent holds the exact file lease).
Fail-open on network/timeout (>40ms) so local dev is never stalled if the bus is unreachable.
"""
from __future__ import annotations
import json, os, re, socket, sys, urllib.error, urllib.request
from pathlib import Path

ENV_FILE = Path.home() / ".config/fleet-tokens/agent-bus.env"
TIMEOUT_S = 0.045
TTL_S = 300


def _load_env() -> tuple[str, str]:
    url = os.environ.get("FLEET_AGENT_BUS_URL", "").strip()
    tok = os.environ.get("FLEET_AGENT_BUS_TOKEN", "").strip()
    if (not url or not tok) and ENV_FILE.is_file():
        for line in ENV_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k == "FLEET_AGENT_BUS_URL" and not url:
                url = v
            elif k == "FLEET_AGENT_BUS_TOKEN" and not tok:
                tok = v
    return url.rstrip("/"), tok


def _normalize_resource(raw_path: str) -> str:
    if not raw_path:
        return ""
    p = raw_path.replace("\\", "/")
    # Strip worktree or repo prefixes to canonical repo-relative path
    m = re.search(r"/(?:your-repo(?:/\.claude/worktrees/[^/]+)?|tmp/wt-[^/]+)/(.+)$", p)
    if m:
        return "file:" + m.group(1).lstrip("/")
    return ""


def _extract_path(payload: dict) -> str:
    ti = payload.get("tool_input") or payload.get("arguments") or payload.get("input") or {}
    if isinstance(ti, str):
        try:
            ti = json.loads(ti)
        except Exception:
            ti = {}
    if not isinstance(ti, dict):
        return ""
    for k in ("Path", "file_path", "path", "TargetFile"):
        v = ti.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _holder_id(payload: dict) -> str:
    for env_k in ("FLEET_AGENT_ROLE", "FLEET_ROLE", "AGY_ROLE", "USER"):
        v = os.environ.get(env_k, "").strip()
        if v and v != "ubuntu":
            return f"{socket.gethostname()}:{v}"
    cid = str(payload.get("session_id") or payload.get("conversation_id") or "")[:8]
    host = socket.gethostname()
    return f"{host}:{cid}" if cid else host


def main() -> int:
    raw = sys.stdin.read()
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except Exception:
        return 0
    target = _extract_path(payload)
    res = _normalize_resource(target)
    if not res:
        return 0
    url, tok = _load_env()
    if not url or not tok:
        return 0
    holder = _holder_id(payload)
    body = json.dumps({"path": res, "owner": holder, "ttl_s": TTL_S}).encode("utf-8")
    req = urllib.request.Request(
        f"{url}/lease",
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            if resp.status in (200, 201):
                return 0
    except urllib.error.HTTPError as e:
        if e.code == 409:
            try:
                err = json.loads(e.read().decode("utf-8", "replace"))
            except Exception:
                err = {}
            other = err.get("owner") or err.get("holder") or "another-agent"
            exp = err.get("expires_in_s") or "?"
            sys.stderr.write(
                f"[fleet-agent-bus] LEASE CONFLICT on {res}: held by '{other}' (expires in {exp}s). "
                f"Coordinate via agent-bus or wait before editing.\n"
            )
            return 2
    except Exception:
        # Fail-open on network error or >45ms timeout
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
