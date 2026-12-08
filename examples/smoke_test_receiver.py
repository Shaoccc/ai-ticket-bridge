import json
import os
import urllib.request
from pathlib import Path

# Paths are resolved relative to this repository; override with AI_TICKETS_CONFIG.
BRIDGE_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.environ.get("AI_TICKETS_CONFIG", BRIDGE_ROOT / "config" / "config.json"))
cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
token = cfg["token"]
content = (BRIDGE_ROOT / "examples" / "sample_ticket.md").read_text(encoding="utf-8")


def call(method, path, body=None, auth=True):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(
        f"http://127.0.0.1:47821{path}",
        data=data,
        method=method,
        headers=headers,
    )
    if auth:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            print(method, path, resp.status, raw[:800])
            return resp.status, raw
    except Exception as e:
        code = getattr(e, "code", None)
        raw = ""
        if hasattr(e, "read"):
            try:
                raw = e.read().decode("utf-8", errors="replace")
            except Exception:
                raw = ""
        print(method, path, code or "ERR", raw[:800] or e)
        return code, raw


call("GET", "/health", auth=False)
call("GET", "/receipts")
call(
    "POST",
    "/tickets",
    {
        "project": "demo-project",
        "source_url": "https://gemini.google.com/app/demo-conv",
        "source_title": "demo bridge",
        "content": content,
    },
)
call(
    "POST",
    "/tickets",
    {
        "project": "no-such-proj",
        "content": "---\nticket_id: X\nproject: no-such-proj\n---\n# [工单] x\n",
    },
)
call("GET", "/receipts", auth=False)

tickets_root = Path(cfg.get("tickets_root") or (BRIDGE_ROOT.parent))
inbox = list((tickets_root / "demo-project" / "inbox").glob("*.md"))
print("inbox_count", len(inbox))
if inbox:
    newest = max(inbox, key=lambda p: p.stat().st_mtime)
    print("newest", newest.name)
    print("---FILE HEAD---")
    print(newest.read_text(encoding="utf-8")[:500])
