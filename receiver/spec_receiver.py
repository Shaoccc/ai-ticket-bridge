#!/usr/bin/env python3
"""Local HTTP bridge: receive tickets from browser extension, expose receipts."""

from __future__ import annotations

import atexit
import json
import os
import re
import secrets
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.environ.get("AI_TICKETS_CONFIG", ROOT / "config" / "config.json"))


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise SystemExit(
            f"Missing config: {CONFIG_PATH}\n"
            f"Copy config/config.example.json to config/config.json and set token."
        )
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


CFG = load_config()
TICKETS_ROOT = Path(CFG["tickets_root"]).resolve()
HOST = CFG.get("host", "127.0.0.1")
PORT = int(CFG.get("port", 47821))
TOKEN = str(CFG.get("token") or "").strip()
ALLOW_ORIGINS = [str(x) for x in CFG.get("allow_origins") or []]
PROJECT_WORKSPACES = {
    str(k): str(v) for k, v in (CFG.get("project_workspaces") or {}).items()
}

_config_mtime: float | None = None


def refresh_config_if_changed() -> None:
    """config.json 变化时热更新 project_workspaces 等（token/端口变更仍需重启）。"""
    global CFG, TICKETS_ROOT, PROJECT_WORKSPACES, ALLOW_ORIGINS, _config_mtime
    try:
        m = CONFIG_PATH.stat().st_mtime
    except OSError:
        return
    if _config_mtime is not None and m == _config_mtime:
        return
    try:
        new_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    CFG = new_cfg
    TICKETS_ROOT = Path(CFG["tickets_root"]).resolve()
    PROJECT_WORKSPACES = {
        str(k): str(v) for k, v in (CFG.get("project_workspaces") or {}).items()
    }
    ALLOW_ORIGINS = [str(x) for x in CFG.get("allow_origins") or []]
    _config_mtime = m


try:
    _config_mtime = CONFIG_PATH.stat().st_mtime
except OSError:
    _config_mtime = None


PROJECT_RE = re.compile(r"^project:\s*([a-zA-Z0-9_-]+)\s*$", re.MULTILINE)
TICKET_ID_RE = re.compile(r"^ticket_id:\s*(.+?)\s*$", re.MULTILINE)
SOURCE_URL_RE = re.compile(r"^source_url:\s*(.+?)\s*$", re.MULTILINE)
SOURCE_TITLE_RE = re.compile(r"^source_title:\s*(.+?)\s*$", re.MULTILINE)
SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")


def project_dirs(project: str) -> dict[str, Path]:
    base = TICKETS_ROOT / project
    return {
        "base": base,
        "inbox": base / "inbox",
        "doing": base / "doing",
        "done": base / "done",
        "failed": base / "failed",
    }


def ensure_project_dirs(project: str) -> dict[str, Path]:
    dirs = project_dirs(project)
    for key in ("inbox", "doing", "done", "failed"):
        dirs[key].mkdir(parents=True, exist_ok=True)
    return dirs


def list_known_projects() -> list[str]:
    known = set(PROJECT_WORKSPACES.keys())
    if TICKETS_ROOT.exists():
        for p in TICKETS_ROOT.iterdir():
            if p.is_dir() and not p.name.startswith("_") and not p.name.startswith("."):
                known.add(p.name)
    return sorted(known)


def extract_project_key(content: str) -> str | None:
    m = PROJECT_RE.search(content)
    return m.group(1) if m else None


def extract_ticket_id(content: str) -> str | None:
    m = TICKET_ID_RE.search(content)
    if not m:
        return None
    raw = m.group(1).strip()
    # strip accidental markdown links
    if raw.startswith("[") and "](" in raw:
        raw = raw.split("](", 1)[0].lstrip("[").strip()
    return raw or None


def sanitize_filename_part(value: str, fallback: str) -> str:
    cleaned = SAFE_NAME_RE.sub("-", value.strip())
    cleaned = cleaned.strip(".-_")
    return cleaned[:80] or fallback


def strip_markdown_url(value: str) -> str:
    value = value.strip()
    # [text](url) -> url
    m = re.match(r"^\[([^\]]*)\]\(([^)]+)\)\s*$", value)
    if m:
        return m.group(2).strip()
    return value


def upsert_frontmatter(content: str, updates: dict[str, str]) -> str:
    """Insert or overwrite YAML frontmatter keys. source_url from plugin wins."""
    text = content.replace("\r\n", "\n")
    if text.startswith("---\n"):
        parts = text.split("---\n", 2)
        if len(parts) >= 3:
            fm = parts[1]
            body = parts[2]
        else:
            fm = ""
            body = text
    else:
        fm = ""
        body = text

    lines = [ln for ln in fm.splitlines() if ln.strip() != ""]
    keys_done: set[str] = set()
    new_lines: list[str] = []
    for ln in lines:
        key = ln.split(":", 1)[0].strip()
        if key in updates:
            new_lines.append(f"{key}: {updates[key]}")
            keys_done.add(key)
        else:
            # normalize existing source_url if markdown-linked
            if key == "source_url" and ":" in ln:
                val = ln.split(":", 1)[1].strip()
                new_lines.append(f"source_url: {strip_markdown_url(val)}")
            else:
                new_lines.append(ln)
    for key, val in updates.items():
        if key not in keys_done and val != "":
            new_lines.append(f"{key}: {val}")
    header = "---\n" + "\n".join(new_lines) + "\n---\n"
    body = body.lstrip("\n")
    return header + "\n" + body if body else header + "\n"


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".ticket_", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content if content.endswith("\n") else content + "\n")
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


DEFAULT_WEB_SITES = {"host_suffixes": ["gemini.google.com", "chat.deepseek.com"], "url_prefixes": []}
_config_write_lock = threading.Lock()


def _normalize_host_entry(value: str) -> str:
    v = str(value or "").strip().lower()
    if not v:
        return ""
    if v.startswith("http://") or v.startswith("https://"):
        v = urlparse(v).hostname or ""
    v = v[2:] if v.startswith("*.") else v
    v = v.split("/")[0].split(":")[0]
    if "." not in v or not re.fullmatch(r"[a-z0-9.-]+", v):
        return ""
    return v


def normalize_web_sites(raw: Any) -> dict[str, list[str]]:
    src = raw if isinstance(raw, dict) else {}
    hosts: list[str] = []
    for h in src.get("host_suffixes") or []:
        v = _normalize_host_entry(h)
        if v and v not in hosts:
            hosts.append(v)
    prefixes: list[str] = []
    for p in src.get("url_prefixes") or []:
        v = str(p or "").strip()
        if v.lower().startswith(("http://", "https://")) and v not in prefixes:
            prefixes.append(v)
    return {"host_suffixes": hosts, "url_prefixes": prefixes}


def web_sites_origins(ws: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for h in ws.get("host_suffixes") or []:
        o = f"https://{h}"
        if o not in out:
            out.append(o)
    for p in ws.get("url_prefixes") or []:
        u = urlparse(p)
        if u.scheme and u.netloc:
            o = f"{u.scheme}://{u.netloc}"
            if o not in out:
                out.append(o)
    return out


def current_web_sites() -> dict[str, list[str]]:
    if "web_sites" not in CFG:
        return normalize_web_sites(DEFAULT_WEB_SITES)
    return normalize_web_sites(CFG.get("web_sites"))


def save_web_sites(ws: dict[str, list[str]]) -> dict[str, list[str]]:
    """Write web_sites to config.json and align allow_origins (keep chrome-extension:// etc.)."""
    global CFG, ALLOW_ORIGINS
    with _config_write_lock:
        raw = CONFIG_PATH.read_text(encoding="utf-8")
        cfg = json.loads(raw)
        old_ws = normalize_web_sites(cfg.get("web_sites") if "web_sites" in cfg else DEFAULT_WEB_SITES)
        old_site_origins = set(web_sites_origins(old_ws))
        new_site_origins = web_sites_origins(ws)
        origins = [str(o) for o in (cfg.get("allow_origins") or [])]
        # drop origins that belonged to removed sites, keep everything else (e.g. chrome-extension://)
        kept = [o for o in origins if not (o in old_site_origins and o not in new_site_origins)]
        for o in new_site_origins:
            if o not in kept:
                kept.append(o)
        cfg["web_sites"] = ws
        cfg["allow_origins"] = kept
        backup_dir = ROOT / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        (backup_dir / f"config-before-web-sites-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(raw, encoding="utf-8")
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
        CFG = cfg
        ALLOW_ORIGINS = [str(x) for x in kept]
    return ws


def origin_allowed(origin: str | None) -> bool:
    if not origin:
        # curl / non-browser clients: allow when authenticated
        return True
    for rule in ALLOW_ORIGINS:
        if rule.endswith("://"):
            # prefix match e.g. chrome-extension://
            if origin.startswith(rule):
                return True
        elif origin == rule or origin.startswith(rule.rstrip("/") + "/"):
            return True
        else:
            # allow exact host match ignoring path
            try:
                o = urlparse(origin)
                r = urlparse(rule if "://" in rule else f"https://{rule}")
                if o.scheme == r.scheme and o.netloc == r.netloc:
                    return True
            except Exception:
                pass
    return False


def cors_origin(request_origin: str | None) -> str | None:
    if request_origin and origin_allowed(request_origin):
        return request_origin
    return None


def extract_bearer(auth_header: str | None) -> str | None:
    if not auth_header:
        return None
    parts = auth_header.strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None


def collect_receipts() -> list[dict[str, Any]]:
    receipts: list[dict[str, Any]] = []
    if not TICKETS_ROOT.exists():
        return receipts
    for proj_dir in sorted(TICKETS_ROOT.iterdir()):
        if not proj_dir.is_dir() or proj_dir.name.startswith("_") or proj_dir.name.startswith("."):
            continue
        done_dir = proj_dir / "done"
        if not done_dir.exists():
            continue
        for md_file in sorted(done_dir.glob("*.md")):
            text = md_file.read_text(encoding="utf-8", errors="replace")
            url_m = SOURCE_URL_RE.search(text)
            id_m = TICKET_ID_RE.search(text)
            title_m = SOURCE_TITLE_RE.search(text)
            summary_idx = text.find("## 执行总结")
            summary = (
                text[summary_idx:].strip()
                if summary_idx != -1
                else text[-400:].strip()
            )
            source_url = strip_markdown_url(url_m.group(1)) if url_m else ""
            ticket_id = id_m.group(1).strip() if id_m else md_file.stem
            if ticket_id.startswith("[") and "](" in ticket_id:
                ticket_id = ticket_id.split("](", 1)[0].lstrip("[").strip()
            receipts.append(
                {
                    "receiptKey": f"{proj_dir.name}/{md_file.name}",
                    "ticketId": ticket_id,
                    "project": proj_dir.name,
                    "sourceUrl": source_url,
                    "sourceTitle": title_m.group(1).strip() if title_m else "",
                    "summary": summary,
                    "completedAt": int(md_file.stat().st_mtime),
                    "path": str(md_file),
                }
            )
    receipts.sort(key=lambda r: r["completedAt"], reverse=True)
    return receipts


# ---------- 工单进度（供扩展显示「处理中 / 已完成 / 失败」） ----------

FAIL_REASON_RE = re.compile(r"^- \*\*说明\*\*:\s*(.+?)\s*$", re.MULTILINE)


def _failure_reason(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    idx = text.rfind("## 流水线执行日志")
    tail = text[idx:] if idx != -1 else text[-3000:]
    m = FAIL_REASON_RE.search(tail)
    if m:
        return m.group(1)[:300]
    m = re.search(r"^- \*\*状态\*\*:\s*失败\s*$", tail, re.MULTILINE)
    return "执行失败，详见工单文件与日志" if m else ""


def ticket_status(project: str, file_name: str, saved_to: str = "") -> dict[str, Any]:
    """按派单时返回的文件名，查它现在在 inbox / doing / done / failed 哪个目录。"""
    file_name = Path(file_name.replace("\\", "/")).name if file_name else ""
    if saved_to and not file_name:
        file_name = Path(saved_to.replace("\\", "/")).name
    if not project and saved_to:
        parts = [x for x in saved_to.replace("\\", "/").split("/") if x]
        if len(parts) >= 3:
            project = parts[-3]
    if not project or not re.fullmatch(r"[a-zA-Z0-9_-]+", project):
        return {"ok": False, "error": "invalid or missing project"}
    if not file_name or not file_name.endswith(".md") or file_name.startswith("."):
        return {"ok": False, "error": "invalid or missing file"}
    dirs = project_dirs(project)
    stem = file_name[:-3]
    # 终态优先：移动过程中若短暂同时存在，以 done/failed 为准
    for state in ("done", "failed", "doing", "inbox"):
        d = dirs[state]
        if not d.is_dir():
            continue
        cand = d / file_name
        hit = cand if cand.is_file() else None
        if hit is None:
            # 同名冲突时 worker 会改名为 <stem>-<ts>.md 或 <stem>-reclaim-<ts>.md
            # 只认 worker 的改名格式：<stem>-<unix秒>.md 或 <stem>-reclaim-<unix秒>.md
            rename_re = re.compile(rf"^{re.escape(stem)}-(?:reclaim-)?\d+\.md$")
            alts = sorted(
                (x for x in d.glob(f"{glob_escape(stem)}-*.md") if x.is_file() and rename_re.match(x.name)),
                key=lambda x: x.stat().st_mtime,
                reverse=True,
            )
            hit = alts[0] if alts else None
        if hit is not None:
            out: dict[str, Any] = {
                "ok": True,
                "state": state,
                "project": project,
                "file": hit.name,
                "path": str(hit),
                "updatedAt": int(hit.stat().st_mtime),
            }
            if state == "done":
                out["receiptKey"] = f"{project}/{hit.name}"
            if state == "failed":
                out["reason"] = _failure_reason(hit)
            return out
    return {"ok": True, "state": "missing", "project": project, "file": file_name}


def glob_escape(s: str) -> str:
    return re.sub(r"([\[\]\*\?])", r"[\1]", s)



class TicketBridgeHandler(BaseHTTPRequestHandler):
    server_version = "AITicketBridge/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # send_response() calls this before writing headers; if the console that owned
        # our stdout pipe has exited, the write fails. Never let logging kill a request.
        try:
            print(f"[{time.strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}", flush=True)
        except (OSError, ValueError):
            pass

    def _send_json(self, code: int, payload: dict[str, Any], origin: str | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        allow = cors_origin(origin if origin is not None else self.headers.get("Origin"))
        if allow:
            self.send_header("Access-Control-Allow-Origin", allow)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Authorization",
            )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if code != 204:
            self.wfile.write(body)

    def _unauthorized(self) -> None:
        self._send_json(401, {"ok": False, "error": "unauthorized"})

    def _forbidden_origin(self) -> None:
        self._send_json(403, {"ok": False, "error": "origin not allowed"})

    def _check_auth_and_origin(self) -> bool:
        if not TOKEN:
            self._send_json(500, {"ok": False, "error": "server token not configured"})
            return False
        origin = self.headers.get("Origin")
        if origin and not origin_allowed(origin):
            self._forbidden_origin()
            return False
        bearer = extract_bearer(self.headers.get("Authorization"))
        if bearer != TOKEN:
            self._unauthorized()
            return False
        return True

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin")
        if origin and not origin_allowed(origin):
            self._send_json(403, {"ok": False, "error": "origin not allowed"}, origin=None)
            return
        # preflight: echo allowed origin, no auth required for OPTIONS
        self.send_response(204)
        allow = cors_origin(origin)
        if allow:
            self.send_header("Access-Control-Allow-Origin", allow)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self) -> None:
        refresh_config_if_changed()
        path = urlparse(self.path).path
        if path in ("/health", "/"):
            self._send_json(
                200,
                {
                    "ok": True,
                    "service": "ai-ticket-bridge",
                    "projects": list_known_projects(),
                },
            )
            return
        if path == "/receipts":
            if not self._check_auth_and_origin():
                return
            self._send_json(200, {"ok": True, "receipts": collect_receipts()})
            return
        if path == "/web-sites":
            if not self._check_auth_and_origin():
                return
            ws = current_web_sites()
            self._send_json(200, {"ok": True, "web_sites": ws, "origins": web_sites_origins(ws)})
            return
        if path == "/ticket-status":
            if not self._check_auth_and_origin():
                return
            qs = parse_qs(urlparse(self.path).query)
            result = ticket_status(
                (qs.get("project") or [""])[0].strip(),
                (qs.get("file") or [""])[0].strip(),
                (qs.get("saved_to") or [""])[0].strip(),
            )
            self._send_json(200 if result.get("ok") else 400, result)
            return
        if path == "/projects":
            if not self._check_auth_and_origin():
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "projects": list_known_projects(),
                    "tickets_root": str(TICKETS_ROOT),
                },
            )
            return
        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        refresh_config_if_changed()
        path = urlparse(self.path).path
        if path == "/web-sites":
            if not self._check_auth_and_origin():
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0 or length > 200_000:
                self._send_json(400, {"ok": False, "error": "invalid content length"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "error": "invalid json"})
                return
            ws = normalize_web_sites(body.get("web_sites") if isinstance(body, dict) and "web_sites" in body else body)
            try:
                save_web_sites(ws)
            except Exception as e:
                self._send_json(500, {"ok": False, "error": f"write config failed: {e}"})
                return
            self._send_json(200, {"ok": True, "web_sites": ws, "allow_origins": ALLOW_ORIGINS})
            return
        if path != "/tickets":
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        if not self._check_auth_and_origin():
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > 2_000_000:
            self._send_json(400, {"ok": False, "error": "invalid content length"})
            return
        try:
            raw = self.rfile.read(length).decode("utf-8")
            data = json.loads(raw)
        except Exception as e:
            self._send_json(400, {"ok": False, "error": f"invalid json: {e}"})
            return

        content = str(data.get("content") or "").strip()
        project = str(data.get("project") or "").strip()
        source_url = strip_markdown_url(str(data.get("source_url") or "").strip())
        source_title = str(data.get("source_title") or "").strip()

        if not content:
            self._send_json(400, {"ok": False, "error": "empty content"})
            return

        proj_key = project or extract_project_key(content) or ""
        if not proj_key:
            self._send_json(
                400,
                {
                    "ok": False,
                    "error": "missing project: set body.project or frontmatter project:",
                },
            )
            return
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", proj_key):
            self._send_json(400, {"ok": False, "error": "invalid project name"})
            return

        known = set(list_known_projects())
        # Allow first-time project only if explicitly listed in project_workspaces
        # OR if directory already exists under tickets_root.
        # Unknown + not in map -> 400 (no silent default).
        if proj_key not in known and proj_key not in PROJECT_WORKSPACES:
            # Auto-create only when client explicitly asks? Spec says unknown -> 400.
            self._send_json(
                400,
                {
                    "ok": False,
                    "error": (
                        f"unknown project '{proj_key}'. "
                        f"Add it under tickets_root or project_workspaces. "
                        f"known={sorted(known)}"
                    ),
                },
            )
            return

        dirs = ensure_project_dirs(proj_key)
        ticket_id = extract_ticket_id(content) or f"T-{time.strftime('%Y%m%d-%H%M%S')}"
        updates = {
            "project": proj_key,
            "ticket_id": ticket_id,
        }
        if source_url:
            updates["source_url"] = source_url
        if source_title:
            updates["source_title"] = source_title

        final_content = upsert_frontmatter(content, updates)
        ticket_id = extract_ticket_id(final_content) or ticket_id
        fname = (
            f"{sanitize_filename_part(ticket_id, 'ticket')}-"
            f"{time.strftime('%Y%m%d-%H%M%S')}-"
            f"{secrets.token_hex(3)}.md"
        )
        target = dirs["inbox"] / fname
        try:
            atomic_write(target, final_content)
        except Exception as e:
            self._send_json(500, {"ok": False, "error": f"write failed: {e}"})
            return

        self._send_json(
            200,
            {
                "ok": True,
                "project": proj_key,
                "ticket_id": ticket_id,
                "saved_to": str(target),
            },
        )


RUN_DIR = ROOT / "run"
RECEIVER_PID_FILE = RUN_DIR / "receiver.pid"


def write_receiver_pid() -> None:
    try:
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        RECEIVER_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return

    def cleanup() -> None:
        try:
            if RECEIVER_PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                RECEIVER_PID_FILE.unlink()
        except OSError:
            pass

    atexit.register(cleanup)


def main() -> None:
    if not TOKEN or TOKEN.startswith("CHANGE_ME"):
        raise SystemExit("Set a real token in config/config.json before starting.")
    TICKETS_ROOT.mkdir(parents=True, exist_ok=True)
    # ensure configured projects exist
    for proj in PROJECT_WORKSPACES:
        ensure_project_dirs(proj)
    server = ThreadingHTTPServer((HOST, PORT), TicketBridgeHandler)
    write_receiver_pid()
    print(f"Ticket Bridge listening on http://{HOST}:{PORT}", flush=True)
    print(f"tickets_root={TICKETS_ROOT}", flush=True)
    print(f"projects={list_known_projects()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nshutting down")
        server.server_close()


if __name__ == "__main__":
    main()
