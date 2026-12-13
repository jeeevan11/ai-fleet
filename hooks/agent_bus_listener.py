#!/usr/bin/env python3
"""5s SSE push-wakeup listener for private VPC fleet-agent-bus (127.0.0.1:8787)."""
from __future__ import annotations
import json, os, socket, sys, time, urllib.request
from pathlib import Path

ENV_FILE = Path.home() / ".config/fleet-tokens/agent-bus.env"
OUT_LOG = Path.home() / ".claude/coordination/fleet/bus-events.jsonl"
CURSOR_FILE = Path.home() / ".claude/coordination/fleet/.bus-cursor"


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


def _read_cursor() -> int:
    try:
        return int(CURSOR_FILE.read_text().strip())
    except Exception:
        return 0


def _write_cursor(seq: int) -> None:
    CURSOR_FILE.parent.mkdir(parents=True, exist_ok=True)
    CURSOR_FILE.write_text(str(seq))


def _record(ev: dict) -> None:
    OUT_LOG.parent.mkdir(parents=True, exist_ok=True)
    with OUT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev, separators=(",", ":")) + "\n")


def stream_once(url: str, tok: str, since: int, max_seconds: int = 0) -> int:
    req = urllib.request.Request(
        f"{url}/stream?since={since}",
        headers={"Authorization": f"Bearer {tok}", "Accept": "text/event-stream"},
    )
    t0 = time.monotonic()
    last_id = since
    with urllib.request.urlopen(req, timeout=15) as resp:
        cur_id = last_id
        for raw in resp:
            if max_seconds and (time.monotonic() - t0) >= max_seconds:
                break
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("id:"):
                try:
                    cur_id = int(line[3:].strip())
                except ValueError:
                    pass
            elif line.startswith("data:"):
                data_s = line[5:].strip()
                try:
                    ev = json.loads(data_s)
                except Exception:
                    ev = {"raw": data_s}
                ev["_received_host"] = socket.gethostname()
                ev["_received_ts"] = round(time.time(), 3)
                _record(ev)
                if cur_id > last_id:
                    last_id = cur_id
                    _write_cursor(last_id)
    return last_id


def main() -> int:
    once = "--once" in sys.argv
    url, tok = _load_env()
    if not url or not tok:
        print("missing FLEET_AGENT_BUS_URL/TOKEN", file=sys.stderr)
        return 1
    seq = _read_cursor()
    if once:
        try:
            seq = stream_once(url, tok, seq, max_seconds=3)
        except Exception as e:
            if "timed out" not in str(e).lower():
                print(f"stream_once_err: {e}", file=sys.stderr)
        print(json.dumps({"ok": True, "cursor": seq, "log": str(OUT_LOG)}))
        return 0
    while True:
        try:
            seq = stream_once(url, tok, seq)
        except Exception as e:
            print(f"[bus-listener] reconnect in 5s ({e})", file=sys.stderr, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
