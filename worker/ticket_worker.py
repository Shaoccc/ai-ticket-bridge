#!/usr/bin/env python3
"""Watch inbox dirs, serially invoke the configured executor CLI (agy / codebuddy / codex), archive to done/failed."""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import sys
import threading
import subprocess
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.environ.get("AI_TICKETS_CONFIG", ROOT / "config" / "config.json"))

_config_mtime: float | None = None


def refresh_config_if_changed() -> None:
    """每轮扫描前检查 config.json，热更新 project_workspaces（新增项目无需重启 Worker）。"""
    global CFG, TICKETS_ROOT, PROJECT_WORKSPACES, _config_mtime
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
    old_keys = set(PROJECT_WORKSPACES)
    try:
        old_exec = executor_table(CFG)
    except Exception:
        old_exec = None
    CFG = new_cfg
    TICKETS_ROOT = Path(CFG["tickets_root"]).resolve()
    PROJECT_WORKSPACES = {
        str(k): Path(v) for k, v in (CFG.get("project_workspaces") or {}).items()
    }
    _config_mtime = m
    added = set(PROJECT_WORKSPACES) - old_keys
    if added:
        say(f"[配置] 检测到新项目映射: {sorted(added)}")
    try:
        new_exec = executor_table(CFG)
        if old_exec is not None and (new_exec[0], new_exec[1]) != (old_exec[0], old_exec[1]):
            say(f"[配置] 执行器选择已更新: default={new_exec[0]} per_project={new_exec[1]}")
    except Exception:
        pass


# ---------------- executors (agy / codebuddy / codex) ----------------
SUPPORTED_EXECUTOR_TYPES = ("agy", "codebuddy", "codex")


def executor_table(cfg: dict[str, Any] | None = None) -> tuple[str, dict[str, str], dict[str, dict[str, Any]]]:
    """Return (default_name, per_project, executors).

    New shape:  "executor": {"default": "agy", "per_project": {...}}, "executors": {name: {...}}
    Old shape:  top-level "agy": {...}  -> treated as executors.agy with default=agy.
    """
    cfg = CFG if cfg is None else cfg
    executors: dict[str, dict[str, Any]] = {}
    for name, spec in (cfg.get("executors") or {}).items():
        if isinstance(spec, dict):
            executors[str(name)] = dict(spec)
    legacy = cfg.get("agy")
    if isinstance(legacy, dict) and "agy" not in executors:
        spec = dict(legacy)
        spec.setdefault("type", "agy")
        executors["agy"] = spec
    sel = cfg.get("executor") or {}
    default = str(sel.get("default") or "agy")
    per_project = {str(k): str(v) for k, v in (sel.get("per_project") or {}).items()}
    return default, per_project, executors


def resolve_executor(project: str) -> tuple[str, dict[str, Any]]:
    default, per_project, executors = executor_table()
    name = per_project.get(project) or default
    spec = executors.get(name)
    if spec is None:
        raise RuntimeError(
            f"executor '{name}' 未在 config.json 的 executors 中配置（已配置: {sorted(executors)}）"
        )
    typ = str(spec.get("type") or name).lower()
    if typ not in SUPPORTED_EXECUTOR_TYPES:
        raise RuntimeError(f"executor '{name}' 的 type='{typ}' 不支持，支持: {SUPPORTED_EXECUTOR_TYPES}")
    return name, spec


_CMD_SHIM_JS_RE = re.compile(r'"%dp0%[\\/]([^"]+)"', re.IGNORECASE)


def _unwrap_npm_cmd_shim(path: str) -> list[str] | None:
    """npm .cmd shims forward args with `%*`, and cmd.exe cuts arguments at a newline.
    Our prompt is multi-line, so call `node <cli.js>` directly instead of the .cmd shim.
    """
    p = Path(path)
    if os.name != "nt" or p.suffix.lower() not in (".cmd", ".bat"):
        return None
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    js = None
    for m in _CMD_SHIM_JS_RE.finditer(text):
        rel = m.group(1)
        if "node_modules" not in rel.lower():
            continue  # skip "%dp0%\node.exe"
        cand = (p.parent / rel).resolve()
        if cand.is_file():
            js = cand
            break
    if js is None:
        return None
    try:
        with open(js, "rb") as f:
            head = f.read(64)
    except OSError:
        return None
    if not head.startswith(b"#!") or b"node" not in head.splitlines()[0]:
        return None  # native binary shim; let the .cmd handle it
    local_node = p.parent / "node.exe"
    node = str(local_node) if local_node.exists() else (shutil.which("node") or "")
    if not node:
        return None
    return [node, str(js)]


def _resolve_executable(exe: str) -> list[str]:
    """Return argv prefix for the executable (usually one element).

    Bare names are resolved via PATH/PATHEXT; npm .cmd shims are unwrapped to node + js.
    """
    if not exe:
        return [exe]
    found = shutil.which(exe) or exe
    unwrapped = _unwrap_npm_cmd_shim(found)
    if unwrapped:
        return unwrapped
    return [found]


def _ticket_extra_dirs(workspace: Path, ticket_path: Path) -> list[str]:
    """Ticket files live under tickets_root/<project>/doing, which may be outside the workspace."""
    tdir = ticket_path.parent.resolve()
    try:
        tdir.relative_to(workspace.resolve())
        return []
    except ValueError:
        return [str(tdir)]



TICKET_ID_RE = re.compile(r"^ticket_id:\s*(.+?)\s*$", re.MULTILINE)
SUMMARY_MARK = "## 执行总结"

EXECUTOR_PROMPT = """你现在是接单执行工程师。请读取工单文件 `{ticket_path}`，严格按以下工作流执行：

1. **先对齐，不直接写代码**：阅读工单后，结合当前仓库实际代码检查是否存在冲突、缺失依赖或路径不一致。若有冲突，先在工单末尾记录异常并停止改动；若无冲突，按计划推进。
2. **严格遵守边界**：严禁修改工单中未提及的模块，严禁违背「明确不做（Out of Scope）」和「硬性约束」。
3. **逐项推进与勾选**：严格按照工单第 4 节的 Task 顺序执行。每完成一个 Task，运行对应自检验证通过后，再进入下一个 Task，并同步更新工单中的 `[ ]` 为 `[x]`。
4. **最终验收与回执总结**：所有 Task 完成后，按第 6 节验收测试逐条验证，最后在工单文件末尾追加 `## 执行总结`（包含：完成状态、改动文件列表、自检与验收结果、遗留问题，控制在 300 字以内）。

工作区目录：`{workspace}`
工单路径：`{ticket_path}`
"""


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise SystemExit(f"Missing config: {CONFIG_PATH}")
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


CFG = load_config()
TICKETS_ROOT = Path(CFG["tickets_root"]).resolve()
PROJECT_WORKSPACES = {
    str(k): Path(v) for k, v in (CFG.get("project_workspaces") or {}).items()
}
AGY = CFG.get("agy") or {}
GIT_CFG = CFG.get("git") or {}
POLL = float(CFG.get("worker_poll_seconds") or 2)
WORKER_CFG = CFG.get("worker") or {}
VISIBLE = bool(WORKER_CFG.get("visible", True))
OPEN_LOG_VIEWER = bool(WORKER_CFG.get("open_log_viewer", True))
# 桌面控制台启动 Worker 时可设 AI_TICKETS_OPEN_LOG_VIEWER=0，禁止弹出独立日志窗口
if os.environ.get("AI_TICKETS_OPEN_LOG_VIEWER", "").strip() == "0":
    OPEN_LOG_VIEWER = False
LOG_DIR = Path(WORKER_CFG.get("log_dir") or (ROOT / "logs"))
LOG_DIR.mkdir(parents=True, exist_ok=True)

_console_lock = threading.Lock()


def ts() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def say(msg: str) -> None:
    with _console_lock:
        try:
            print(msg, flush=True)
        except (OSError, ValueError):
            pass  # stdout pipe gone (console exited); keep working


class TicketLog:
    """实时把 Worker / agy 输出追加到 logs/<ticket>.log（UTF-8）。"""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, line: str, echo: bool = True) -> None:
        line = line.rstrip("\r\n")
        with self._lock:
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line + "\n")
                f.flush()
        if echo:
            say(line)


def safe_log_name(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", name).strip("-") or "ticket"


def open_log_viewer(log_path: Path) -> None:
    """弹出一个 PowerShell 窗口，用 Get-Content -Wait 实时跟踪该工单日志。"""
    if not (VISIBLE and OPEN_LOG_VIEWER) or os.name != "nt":
        return
    lp = str(log_path).replace("'", "''")
    ps = (
        "$Host.UI.RawUI.WindowTitle = 'agy 执行日志 - " + log_path.name.replace("'", "''") + "'; "
        "try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}; "
        f"Write-Host '实时跟踪: {lp}  (关闭本窗口不影响执行；Ctrl+C 停止跟踪)'; "
        f"Get-Content -LiteralPath '{lp}' -Wait -Tail 200 -Encoding UTF8"
    )
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoExit", "-NoProfile", "-Command", ps],
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            close_fds=True,
        )
    except Exception as e:
        say(f"[warn] 无法打开日志跟踪窗口: {e}")


def project_dirs(project: str) -> dict[str, Path]:
    base = TICKETS_ROOT / project
    return {
        "base": base,
        "inbox": base / "inbox",
        "doing": base / "doing",
        "done": base / "done",
        "failed": base / "failed",
    }


def ensure_dirs(project: str) -> dict[str, Path]:
    dirs = project_dirs(project)
    for k in ("inbox", "doing", "done", "failed"):
        dirs[k].mkdir(parents=True, exist_ok=True)
    return dirs


def discover_projects() -> list[str]:
    names = set(PROJECT_WORKSPACES.keys())
    if TICKETS_ROOT.exists():
        for p in TICKETS_ROOT.iterdir():
            if p.is_dir() and not p.name.startswith("_") and not p.name.startswith("."):
                names.add(p.name)
    return sorted(names)


def workspace_for(project: str) -> Path:
    if project in PROJECT_WORKSPACES:
        return PROJECT_WORKSPACES[project].resolve()
    return (TICKETS_ROOT / project).resolve()


def extract_ticket_id(text: str, fallback: str) -> str:
    m = TICKET_ID_RE.search(text)
    if not m:
        return fallback
    raw = m.group(1).strip()
    if raw.startswith("[") and "](" in raw:
        raw = raw.split("](", 1)[0].lstrip("[").strip()
    cleaned = re.sub(r"[^a-zA-Z0-9._/-]+", "-", raw).strip("-")
    return cleaned or fallback


def append_log(path: Path, body: str) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(body if body.startswith("\n") else "\n" + body)


def git_ok(workspace: Path, branch: str) -> tuple[bool, str]:
    if not GIT_CFG.get("enabled", True):
        return True, "git disabled"
    if not (workspace / ".git").exists():
        return True, "not a git repo; skip branch"
    try:
        st = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except Exception as e:
        return False, f"git status failed: {e}"
    dirty = bool(st.stdout.strip())
    if dirty and GIT_CFG.get("fail_if_dirty", True):
        return False, "working tree dirty; refuse to switch branch (fail_if_dirty=true)"
    if dirty and GIT_CFG.get("skip_if_dirty", False):
        return True, "working tree dirty; skip branch switch"
    try:
        # create/switch branch
        exists = subprocess.run(
            ["git", "rev-parse", "--verify", branch],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if exists.returncode == 0:
            r = subprocess.run(
                ["git", "checkout", branch],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        else:
            r = subprocess.run(
                ["git", "checkout", "-b", branch],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        if r.returncode != 0:
            return False, f"git checkout failed: {r.stderr or r.stdout}"
        return True, f"on branch {branch}"
    except Exception as e:
        return False, f"git checkout error: {e}"


def _executor_prompt(workspace: Path, ticket_path: Path) -> str:
    return EXECUTOR_PROMPT.format(ticket_path=str(ticket_path), workspace=str(workspace))


def build_cmd(
    executor: dict[str, Any], workspace: Path, ticket_path: Path
) -> tuple[list[str], str | None]:
    """Build argv for the executor. Returns (cmd, stdin_text).

    - agy:       agy -p <prompt> [extra_args] [--print-timeout 45m] [--add-dir workspace]
    - codebuddy: codebuddy -p <prompt> [extra_args] [--add-dir workspace [ticket dir]]
    - codex:     codex exec [extra_args] --cd workspace [--skip-git-repo-check] [--add-dir ticket dir] -
                 prompt is passed on stdin (codex reads instructions from stdin when arg is `-`).
    """
    typ = str(executor.get("type") or "agy").lower()
    exe_prefix = _resolve_executable(str(executor.get("executable") or typ))
    extra = [str(x) for x in (executor.get("extra_args") or [])]
    prompt = _executor_prompt(workspace, ticket_path)

    if typ == "agy":
        cmd = [*exe_prefix, "-p", prompt, *extra]
        if "--print-timeout" not in extra:
            cmd.extend(["--print-timeout", str(executor.get("print_timeout") or "45m")])
        if "--add-dir" not in extra:
            cmd.extend(["--add-dir", str(workspace)])
        return cmd, None

    if typ == "codebuddy":
        cmd = [*exe_prefix, "-p", prompt, *extra]
        if "--add-dir" not in extra:
            dirs = [str(workspace), *_ticket_extra_dirs(workspace, ticket_path)]
            cmd.append("--add-dir")
            cmd.extend(dirs)
        return cmd, None

    if typ == "codex":
        cmd = [*exe_prefix, "exec", *extra]
        if "--cd" not in extra and "-C" not in extra:
            cmd.extend(["--cd", str(workspace)])
        if "--skip-git-repo-check" not in extra:
            cmd.append("--skip-git-repo-check")
        if "--color" not in extra:
            cmd.extend(["--color", "never"])
        if "--add-dir" not in extra:
            for d in _ticket_extra_dirs(workspace, ticket_path):
                cmd.extend(["--add-dir", d])
        cmd.append("-")
        return cmd, prompt

    raise RuntimeError(f"unsupported executor type: {typ}")


def build_agy_cmd(workspace: Path, ticket_path: Path) -> list[str]:
    """Backward-compatible helper: build the agy command using the resolved default executor."""
    _, _, executors = executor_table()
    spec = dict(executors.get("agy") or AGY or {})
    spec.setdefault("type", "agy")
    cmd, _ = build_cmd(spec, workspace, ticket_path)
    return cmd


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def run_executor(
    name: str, executor: dict[str, Any], workspace: Path, ticket_path: Path, log: TicketLog
) -> tuple[bool, str, str]:
    typ = str(executor.get("type") or name).lower()
    tag = f"{name}" if name == typ else f"{name}/{typ}"
    try:
        cmd, stdin_text = build_cmd(executor, workspace, ticket_path)
    except Exception as e:
        msg = f"无法构造 {tag} 命令: {e}"
        log.write(f"[{ts()}] [error] {msg}")
        return False, "", msg
    timeout = int(executor.get("timeout_seconds") or 2700)

    # redact prompt in the logged command line
    shown = []
    prompt = _executor_prompt(workspace, ticket_path)
    for part in cmd:
        shown.append("<prompt>" if part == prompt else part)
    prefix_len = len(_resolve_executable(str(executor.get("executable") or typ)))
    log.write(f"[{ts()}] [executor] 使用执行器: {tag}  executable={' '.join(cmd[:prefix_len])}")
    log.write(f"[{ts()}] [{tag}] cwd={workspace}")
    log.write(f"[{ts()}] [{tag}] cmd={' '.join(shown)}" + ("  (prompt 经 stdin 传入)" if stdin_text is not None else ""))

    out_lines: list[str] = []
    err_lines: list[str] = []

    def pump(stream, ptag: str, sink: list[str]) -> None:
        try:
            for raw in iter(stream.readline, ""):
                sink.append(raw)
                log.write(f"[{ptag}] {raw.rstrip()}")
        except Exception as e:  # pragma: no cover
            log.write(f"[warn] read {ptag} failed: {e}")
        finally:
            try:
                stream.close()
            except Exception:
                pass

    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    for k, v in (executor.get("env") or {}).items():
        env[str(k)] = str(v)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(workspace),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
    except FileNotFoundError:
        msg = f"{tag} executable not found: {executor.get('executable')}"
        log.write(f"[{ts()}] [error] {msg}")
        return False, "", msg
    except Exception as e:
        msg = f"{tag} failed to start: {e}"
        log.write(f"[{ts()}] [error] {msg}")
        return False, "", msg

    if stdin_text is not None and proc.stdin is not None:
        def feed() -> None:
            try:
                proc.stdin.write(stdin_text)
                proc.stdin.close()
            except Exception as e:
                log.write(f"[warn] write prompt to {tag} stdin failed: {e}")
        threading.Thread(target=feed, daemon=True).start()

    t_out = threading.Thread(target=pump, args=(proc.stdout, f"{tag} stdout", out_lines), daemon=True)
    t_err = threading.Thread(target=pump, args=(proc.stderr, f"{tag} stderr", err_lines), daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        log.write(f"[{ts()}] [error] {tag} timeout after {timeout}s, killing")
        _kill_proc_tree(proc)
        rc = proc.wait()
    t_out.join(timeout=5)
    t_err.join(timeout=5)

    out = "".join(out_lines)
    err = "".join(err_lines)
    if timed_out:
        err = (err + "\n" if err else "") + f"timeout after {timeout}s"
        return False, out, err

    text = ticket_path.read_text(encoding="utf-8", errors="replace")
    has_summary = SUMMARY_MARK in text
    ok = rc == 0 and has_summary
    if rc == 0 and not has_summary:
        err = (err + "\n" if err else "") + (
            f"{tag} exited 0 but ticket missing '## 执行总结'; treat as incomplete"
        )
    log.write(f"[{ts()}] [{tag}] exit={rc} has_summary={has_summary} -> {'成功' if ok else '失败'}")
    return ok, out, err


def run_agy(workspace: Path, ticket_path: Path, log: TicketLog) -> tuple[bool, str, str]:
    """Backward-compatible wrapper."""
    _, _, executors = executor_table()
    spec = dict(executors.get("agy") or AGY or {})
    spec.setdefault("type", "agy")
    return run_executor("agy", spec, workspace, ticket_path, log)


def claim_ticket(ticket: Path, doing_dir: Path) -> Path:
    doing_path = doing_dir / ticket.name
    # handle name collision
    if doing_path.exists():
        stem = ticket.stem
        doing_path = doing_dir / f"{stem}-reclaim-{int(time.time())}.md"
    shutil.move(str(ticket), str(doing_path))
    return doing_path


def finish(ticket_path: Path, dest_dir: Path) -> Path:
    dest = dest_dir / ticket_path.name
    if dest.exists():
        dest = dest_dir / f"{ticket_path.stem}-{int(time.time())}.md"
    shutil.move(str(ticket_path), str(dest))
    return dest


def process_one(project: str, ticket: Path) -> None:
    dirs = ensure_dirs(project)
    workspace = workspace_for(project)
    workspace.mkdir(parents=True, exist_ok=True)
    doing_path = claim_ticket(ticket, dirs["doing"])
    log = TicketLog(LOG_DIR / f"{safe_log_name(doing_path.stem)}.log")
    log.write(f"[{ts()}] [接单] {project}/{doing_path.name}")
    log.write(f"[{ts()}] 工单文件: {doing_path}")
    open_log_viewer(log.path)

    text = doing_path.read_text(encoding="utf-8", errors="replace")
    ticket_id = extract_ticket_id(text, doing_path.stem)
    branch = f"ticket/{ticket_id}"

    ok_git, git_msg = git_ok(workspace, branch)
    if not ok_git:
        append_log(
            doing_path,
            f"\n\n---\n## 流水线执行日志\n- **状态**: 失败\n- **阶段**: git\n- **说明**: {git_msg}\n",
        )
        dest = finish(doing_path, dirs["failed"])
        log.write(f"[{ts()}] [失败] git: {git_msg} -> {dest}")
        return

    try:
        exec_name, exec_spec = resolve_executor(project)
    except Exception as e:
        append_log(
            doing_path,
            f"\n\n---\n## 流水线执行日志\n- **状态**: 失败\n- **阶段**: executor\n- **说明**: {e}\n",
        )
        dest = finish(doing_path, dirs["failed"])
        log.write(f"[{ts()}] [失败] executor: {e} -> {dest}")
        return
    exec_type = str(exec_spec.get("type") or exec_name)
    exec_label = exec_name if exec_name == exec_type else f"{exec_name}（{exec_type}）"
    log.write(f"[{ts()}] [executor] 项目 {project} -> {exec_label}")
    ok, out, err = run_executor(exec_name, exec_spec, workspace, doing_path, log)
    status = "成功" if ok else "失败"
    pipeline_log = [
        "\n\n---\n## 流水线执行日志\n",
        f"- **状态**: {status}\n",
        f"- **执行器**: {exec_label}\n",
        f"- **git**: {git_msg}\n",
        f"- **workspace**: `{workspace}`\n",
        f"- **时间**: {time.strftime('%Y-%m-%d %H:%M:%S')}\n",
    ]
    if out:
        pipeline_log.append(f"\n### {exec_name} stdout（截断）\n```text\n{out[-2000:]}\n```\n")
    if err:
        pipeline_log.append(f"\n### {exec_name} stderr / 错误（截断）\n```text\n{err[-2000:]}\n```\n")
    # If failed and still no summary, add a minimal one for receipt polling of failures? Spec says receipts from done/. Keep failed without forcing summary.
    if ok and SUMMARY_MARK not in doing_path.read_text(encoding="utf-8", errors="replace"):
        append_log(
            doing_path,
            f"\n\n## 执行总结\n- 状态：成功（流水线补记；{exec_name} 未写入总结）\n",
        )
    append_log(doing_path, "".join(pipeline_log))
    dest = finish(doing_path, dirs["done"] if ok else dirs["failed"])
    log.write(f"[{ts()}] [归档] {status} -> {dest}")
    log.write(f"[{ts()}] 日志文件: {log.path}")


def pending_tickets() -> list[tuple[str, Path]]:
    items: list[tuple[str, Path]] = []
    for project in discover_projects():
        inbox = ensure_dirs(project)["inbox"]
        for md in inbox.glob("*.md"):
            items.append((project, md))
    items.sort(key=lambda x: x[1].stat().st_mtime)
    return items


RUN_DIR = ROOT / "run"
WORKER_PID_FILE = RUN_DIR / "worker.pid"


def write_worker_pid() -> None:
    """写 run/worker.pid，供桌面控制台轻量检测 Worker 是否在跑（不扫进程）。"""
    try:
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        WORKER_PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return

    def cleanup() -> None:
        try:
            if WORKER_PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                WORKER_PID_FILE.unlink()
        except OSError:
            pass

    atexit.register(cleanup)


def watch_loop() -> None:
    write_worker_pid()
    say(f"Worker started. tickets_root={TICKETS_ROOT}")
    say(f"projects={discover_projects()}")
    default_exec, per_project_exec, executors = executor_table()
    say(f"executor default={default_exec} per_project={per_project_exec} configured={sorted(executors)}")
    say(f"logs={LOG_DIR} visible={VISIBLE} open_log_viewer={OPEN_LOG_VIEWER}")
    while True:
        refresh_config_if_changed()
        batch = pending_tickets()
        if not batch:
            time.sleep(POLL)
            continue
        # serial: one at a time across all projects
        project, ticket = batch[0]
        try:
            process_one(project, ticket)
        except Exception as e:
            say(f"[error] {project}/{ticket.name}: {e}")
            try:
                dirs = ensure_dirs(project)
                if ticket.exists():
                    doing = claim_ticket(ticket, dirs["doing"])
                else:
                    doing = dirs["doing"] / ticket.name
                if doing.exists():
                    append_log(
                        doing,
                        f"\n\n---\n## 流水线执行日志\n- **状态**: 失败\n- **说明**: worker exception: {e}\n",
                    )
                    finish(doing, dirs["failed"])
            except Exception as e2:
                say(f"[error] recovery failed: {e2}")
        time.sleep(0.2)


if __name__ == "__main__":
    watch_loop()
