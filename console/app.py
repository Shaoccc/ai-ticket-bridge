#!/usr/bin/env python3
"""AI Ticket Bridge desktop console (tkinter, stdlib only).

Tabs: Receiver / Worker / 执行日志 / 设置
- Starts/stops receiver and worker as child processes and streams their output.
- Detects Receiver/Worker started elsewhere (bat/ps1) and does not start duplicates.
"""

from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
import re
from tkinter import filedialog, messagebox, simpledialog, ttk

BRIDGE_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = Path(os.environ.get("AI_TICKETS_CONFIG", BRIDGE_ROOT / "config" / "config.json"))
IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0
MAX_LOG_LINES = 5000
STATUS_INTERVAL_MS = 2500


def executor_table(cfg: dict) -> tuple[str, dict[str, str], dict[str, dict]]:
    """Same rules as worker: new executor/executors keys, legacy top-level "agy" = executors.agy."""
    executors: dict[str, dict] = {}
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


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def find_python() -> str:
    cand = Path.home() / ".local" / "bin" / "python3.13.exe"
    if cand.exists():
        return str(cand)
    exe = Path(sys.executable)
    # if launched by pythonw, prefer python.exe for child stdio pipes
    if exe.name.lower() == "pythonw.exe":
        alt = exe.with_name("python.exe")
        if alt.exists():
            return str(alt)
    return str(exe)


def hidden_kwargs() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if IS_WIN else {}


RUN_DIR = BRIDGE_ROOT / "run"
PID_FILES = {
    "receiver": RUN_DIR / "receiver.pid",
    "worker": RUN_DIR / "worker.pid",
}


def pid_alive(pid: int) -> bool:
    """Check a PID is alive without spawning anything. Never uses os.kill on Windows
    (os.kill there calls TerminateProcess)."""
    if pid <= 0:
        return False
    if IS_WIN:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            # access denied (5) means the process exists but we cannot query it
            return k32.GetLastError() == 5
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def read_pid_file(kind: str) -> int | None:
    path = PID_FILES[kind]
    try:
        raw = path.read_text(encoding="utf-8").strip()
        pid = int(raw)
    except (OSError, ValueError):
        return None
    return pid if pid_alive(pid) else None


def port_in_use(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def set_normal_priority() -> None:
    if not IS_WIN:
        return
    try:
        import ctypes

        NORMAL_PRIORITY_CLASS = 0x00000020
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), NORMAL_PRIORITY_CLASS)
    except Exception:
        pass



_SCRIPT_NAMES = {"receiver": "spec_receiver.py", "worker": "ticket_worker.py"}
_fallback_cache: dict[str, tuple[float, int | None]] = {}


def find_python_script_pid(kind: str) -> int | None:
    """Fallback when no pid file exists (service started by an older build).
    Uses Toolhelp32 + NtQueryInformationProcess(ProcessCommandLineInformation).
    No child process is spawned. Runs only in a background thread."""
    if not IS_WIN:
        return None
    now = time.time()
    cached = _fallback_cache.get(kind)
    if cached and now - cached[0] < 5:
        if cached[1] is None or pid_alive(cached[1]):
            return cached[1]
    import ctypes
    from ctypes import wintypes

    needle = _SCRIPT_NAMES[kind].lower()
    k32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    TH32CS_SNAPPROCESS = 0x2

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT), ("Buffer", ctypes.c_void_p)]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == ctypes.c_void_p(-1).value or snap == -1:
        return None
    found: int | None = None
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            exe = pe.szExeFile.lower()
            if exe.startswith("python"):
                pid = int(pe.th32ProcessID)
                cmd = _process_command_line(pid, k32, ntdll, UNICODE_STRING)
                if cmd and needle in cmd.lower():
                    found = pid
                    break
            ok = k32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        k32.CloseHandle(snap)
    _fallback_cache[kind] = (now, found)
    return found


def _process_command_line(pid: int, k32, ntdll, UNICODE_STRING) -> str | None:
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        size = ctypes.c_ulong(0)
        ntdll.NtQueryInformationProcess(h, 60, None, 0, ctypes.byref(size))
        if size.value == 0 or size.value > 1 << 20:
            return None
        buf = ctypes.create_string_buffer(size.value)
        status = ntdll.NtQueryInformationProcess(h, 60, buf, size.value, ctypes.byref(size))
        if status != 0:
            return None
        us = UNICODE_STRING.from_buffer_copy(buf.raw[: ctypes.sizeof(UNICODE_STRING)])
        if not us.Buffer or us.Length == 0:
            return None
        return ctypes.wstring_at(us.Buffer, us.Length // 2)
    except Exception:
        return None
    finally:
        k32.CloseHandle(h)


def detect_service_pid(kind: str) -> int | None:
    return read_pid_file(kind) or find_python_script_pid(kind)


def kill_tree(pid: int) -> None:
    if IS_WIN:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            **hidden_kwargs(),
        )
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass


def open_in_explorer(path: Path) -> None:
    if IS_WIN:
        os.startfile(str(path))  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", str(path)])


def mask_token(token: str) -> str:
    token = (token or "").strip()
    if not token or token.startswith("CHANGE_ME"):
        return "未配置"
    return f"已配置（末 4 位 …{token[-4:]}）"


class LogPane(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.text = tk.Text(self, wrap="none", state="disabled", font=("Consolas", 10), undo=False)
        ysb = ttk.Scrollbar(self, orient="vertical", command=self.text.yview)
        xsb = ttk.Scrollbar(self, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

    def append(self, lines: list[str]) -> None:
        if not lines:
            return
        at_bottom = self.text.yview()[1] >= 0.999
        self.text.configure(state="normal")
        self.text.insert("end", "\n".join(lines) + "\n")
        total = int(self.text.index("end-1c").split(".")[0])
        if total > MAX_LOG_LINES:
            self.text.delete("1.0", f"{total - MAX_LOG_LINES}.0")
        self.text.configure(state="disabled")
        if at_bottom:
            self.text.see("end")

    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")


class ServicePanel(ttk.Frame):
    """One tab for Receiver or Worker."""

    def __init__(self, master, app: "ConsoleApp", kind: str):
        super().__init__(master, padding=8)
        self.app = app
        self.kind = kind  # "receiver" | "worker"
        self.script = (
            BRIDGE_ROOT / "receiver" / "spec_receiver.py"
            if kind == "receiver"
            else BRIDGE_ROOT / "worker" / "ticket_worker.py"
        )
        self.script_name = self.script.name
        self.proc: subprocess.Popen | None = None
        self.out_queue: queue.Queue[str] = queue.Queue()
        self.external_pid: int | None = None
        self.detected_external = False

        top = ttk.Frame(self)
        top.pack(fill="x")
        self.status_var = tk.StringVar(value="状态：检测中…")
        self.status_lbl = ttk.Label(top, textvariable=self.status_var, font=("Microsoft YaHei UI", 11, "bold"))
        self.status_lbl.pack(side="left")

        btns = ttk.Frame(self)
        btns.pack(fill="x", pady=(6, 6))
        self.start_btn = ttk.Button(btns, text="启动", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(btns, text="停止", command=self.stop)
        self.stop_btn.pack(side="left", padx=(6, 0))
        ttk.Button(btns, text="清空显示", command=lambda: self.log.clear()).pack(side="left", padx=(6, 0))

        if kind == "worker":
            self.popup_var = tk.BooleanVar(value=False)
            ttk.Checkbutton(
                btns,
                text="接单时弹出独立日志窗口（默认关，日志在下方和「执行日志」Tab 显示）",
                variable=self.popup_var,
            ).pack(side="left", padx=(16, 0))

        self.note_var = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.note_var, foreground="#555").pack(fill="x")

        self.log = LogPane(self)
        self.log.pack(fill="both", expand=True, pady=(4, 0))

    # ---------- process state ----------
    def own_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def apply_snapshot(self, snap: dict) -> None:
        """UI thread: update labels from a snapshot computed in the background."""
        own = self.own_running()
        ext_pid = snap.get("pid")
        listening = bool(snap.get("listening"))
        external = (not own) and (ext_pid is not None or (self.kind == "receiver" and listening))
        self.external_pid = ext_pid if not own else None
        self.detected_external = external
        port = int(self.app.cfg.get("port") or 47821)
        if own:
            txt = f"状态：运行中（本控制台启动，PID {self.proc.pid}）"
            if self.kind == "receiver" and not listening:
                txt += "，端口尚未监听"
            color = "#15803d"
        elif external:
            who = f"PID {ext_pid}" if ext_pid else "PID 未知"
            txt = f"状态：已在运行（外部启动，{who}）"
            if self.kind == "receiver":
                txt += f"，端口 {port} {'已监听' if listening else '未监听'}"
            color = "#b45309"
        else:
            txt = "状态：未运行"
            color = "#b91c1c"
        if txt != self.status_var.get():
            self.status_var.set(txt)
            self.status_lbl.configure(foreground=color)
        running_any = own or external
        start_state = "disabled" if running_any else "normal"
        stop_state = "normal" if running_any else "disabled"
        if str(self.start_btn.cget("state")) != start_state:
            self.start_btn.configure(state=start_state)
        if str(self.stop_btn.cget("state")) != stop_state:
            self.stop_btn.configure(state=stop_state)
        note = (
            "外部启动的进程（bat/ps1）输出不经过本控制台；Worker 的执行过程可在「执行日志」Tab 查看。可点「停止」结束外部进程。"
            if external
            else ""
        )
        if note != self.note_var.get():
            self.note_var.set(note)

    # ---------- start / stop ----------
    def start(self) -> None:
        if self.own_running():
            return
        self.start_btn.configure(state="disabled")
        port = int(self.app.cfg.get("port") or 47821)
        kind = self.kind

        def check():
            pid = detect_service_pid(kind)
            listening = port_in_use("127.0.0.1", port) if kind == "receiver" else False
            self.app.ui(lambda: self._start_after_check(pid, listening, port))

        threading.Thread(target=check, daemon=True).start()

    def _start_after_check(self, pid: int | None, listening: bool, port: int) -> None:
        if pid is not None or listening:
            who = f"PID {pid}" if pid else f"端口 {port} 已被占用"
            messagebox.showwarning("已在运行", f"{self.kind} 已在运行（{who}），不再重复启动。")
            self.app.request_status_refresh()
            return
        py = find_python()
        env = dict(os.environ)
        env["AI_TICKETS_CONFIG"] = str(CONFIG_PATH)
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        if self.kind == "worker" and not self.popup_var.get():
            env["AI_TICKETS_OPEN_LOG_VIEWER"] = "0"
        # Redirect child output to a file instead of a pipe. A pipe breaks when the
        # console exits ("保持运行并退出"), and the child's next print() then fails,
        # which made the Receiver drop every HTTP request.
        out_path = BRIDGE_ROOT / "logs" / f"{self.kind}-stdout.log"
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_fh = open(out_path, "a", encoding="utf-8", errors="replace")
        except OSError:
            out_fh = subprocess.DEVNULL
        try:
            self.proc = subprocess.Popen(
                [py, str(self.script)],
                cwd=str(BRIDGE_ROOT),
                stdout=out_fh,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                **hidden_kwargs(),
            )
        except Exception as e:
            messagebox.showerror("启动失败", str(e))
            self.app.request_status_refresh()
            return
        self.log.append([f"[{time.strftime('%H:%M:%S')}] 控制台启动 {self.kind}，PID {self.proc.pid}"])
        if out_fh is not subprocess.DEVNULL:
            try:
                start_pos = out_path.stat().st_size
            except OSError:
                start_pos = 0
            threading.Thread(target=self._tail_file, args=(out_path, start_pos, self.proc), daemon=True).start()
        self.app.request_status_refresh()

    def _tail_file(self, path: Path, pos: int, proc: subprocess.Popen) -> None:
        """Follow the child's output file from the background; push new lines to the UI queue."""
        while True:
            try:
                with open(path, "rb") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
            except OSError:
                chunk = b""
            if chunk:
                text = chunk.decode("utf-8", errors="replace")
                for line in text.splitlines():
                    self.out_queue.put(line.rstrip("\r"))
            rc = proc.poll()
            if rc is not None and not chunk:
                self.out_queue.put(f"[{time.strftime('%H:%M:%S')}] {self.kind} 已退出，退出码 {rc}")
                return
            time.sleep(1.0)

    def drain(self) -> None:
        lines = []
        while True:
            try:
                lines.append(self.out_queue.get_nowait())
            except queue.Empty:
                break
        self.log.append(lines)

    def stop(self, confirm: bool = True) -> None:
        own = self.own_running()
        targets: list[int] = []
        if own and self.proc:
            targets.append(self.proc.pid)
        elif self.external_pid:
            targets.append(self.external_pid)
        if not targets:
            if self.kind == "receiver" and self.detected_external:
                messagebox.showinfo(
                    "无法停止",
                    "检测到端口在监听，但没有 PID 记录（该 Receiver 是旧版本启动的）。\n"
                    "请在任务管理器结束它，或用新版本重新启动 Receiver。",
                )
            return
        if confirm:
            src = "本控制台启动" if own else "外部启动"
            if not messagebox.askyesno("停止", f"确定停止 {self.kind}？（{src}，PID {', '.join(map(str, targets))}）"):
                return
        self.stop_btn.configure(state="disabled")

        def work():
            for pid in targets:
                kill_tree(pid)
            _fallback_cache.pop(self.kind, None)
            self.app.ui(lambda: self.log.append(
                [f"[{time.strftime('%H:%M:%S')}] 已请求停止 {self.kind}：PID {', '.join(map(str, targets))}"]
            ))
            self.app.request_status_refresh()

        threading.Thread(target=work, daemon=True).start()


class LogsTab(ttk.Frame):
    def __init__(self, master, app: "ConsoleApp"):
        super().__init__(master, padding=8)
        self.app = app
        left = ttk.Frame(self)
        left.pack(side="left", fill="y")
        ttk.Label(left, text="logs\\ 下的日志（新→旧）").pack(anchor="w")
        self.listbox = tk.Listbox(left, width=46, exportselection=False, font=("Consolas", 10))
        self.listbox.pack(fill="y", expand=True, pady=(4, 4))
        self.listbox.bind("<<ListboxSelect>>", self.on_select)
        row = ttk.Frame(left)
        row.pack(fill="x")
        ttk.Button(row, text="刷新列表", command=self.refresh_list).pack(side="left")
        ttk.Button(row, text="打开日志目录", command=self.open_dir).pack(side="left", padx=(6, 0))
        self.follow_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(left, text="自动跟随最新日志", variable=self.follow_var).pack(anchor="w", pady=(4, 0))

        self.view = LogPane(self)
        self.view.pack(side="left", fill="both", expand=True, padx=(8, 0))
        self.files: list[Path] = []
        self.current: Path | None = None
        self.current_sig: tuple[str, int, float] | None = None
        self.list_sig: tuple | None = None
        self._list_mtimes: dict[Path, float] = {}
        self.scanning = False
        self._programmatic_select = False

    def log_dir(self) -> Path:
        w = self.app.cfg.get("worker") or {}
        return Path(w.get("log_dir") or (BRIDGE_ROOT / "logs"))

    def on_select(self, _event=None) -> None:
        if self._programmatic_select:
            return
        sel = self.listbox.curselection()
        if not sel:
            return
        chosen = self.files[sel[0]]
        if chosen != self.current:
            self.current = chosen
            # 手动选了旧日志就停止自动跟随；选最新的则继续跟随
            self.follow_var.set(sel[0] == 0)
        self.load_current(force=True)

    def _render_list(self) -> None:
        self._programmatic_select = True
        try:
            self.listbox.delete(0, "end")
            for p in self.files:
                mt = self._list_mtimes.get(p, 0)
                ts = time.strftime("%m-%d %H:%M:%S", time.localtime(mt)) if mt else "--"
                self.listbox.insert("end", f"{ts}  {p.name}")
        finally:
            self.after_idle(self._clear_programmatic)

    def _select_index(self, idx: int) -> None:
        self._programmatic_select = True
        try:
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(idx)
            self.listbox.see(idx)
        finally:
            # <<ListboxSelect>> is delivered via the event queue; clear the flag after it
            self.after_idle(self._clear_programmatic)

    def _clear_programmatic(self) -> None:
        self._programmatic_select = False

    def refresh_list(self) -> None:
        """Scan log dir in a background thread; update widgets only when something changed."""
        if self.scanning:
            return
        self.scanning = True
        d = self.log_dir()
        current = self.current

        def scan():
            entries: list[tuple[Path, int, float]] = []
            try:
                if d.exists():
                    for p in d.glob("*.log"):
                        try:
                            st = p.stat()
                        except OSError:
                            continue
                        entries.append((p, st.st_size, st.st_mtime))
            except OSError:
                pass
            entries.sort(key=lambda e: e[2], reverse=True)
            self.app.ui(lambda: self._apply_scan(entries))

        threading.Thread(target=scan, daemon=True).start()

    def _apply_scan(self, entries: list[tuple[Path, int, float]]) -> None:
        self.scanning = False
        files = [e[0] for e in entries]
        # list only depends on names/order, not on content growth
        list_sig = tuple(e[0].name for e in entries)
        self._list_mtimes = {e[0]: e[2] for e in entries}
        if list_sig != self.list_sig:
            self.list_sig = list_sig
            self.files = files
            self._render_list()
        else:
            self.files = files
        if not self.files:
            return
        if self.follow_var.get() or self.current is None or self.current not in self.files:
            self.current = self.files[0]
        idx = self.files.index(self.current)
        if self.listbox.curselection() != (idx,):
            self._select_index(idx)
        # only re-read content if size/mtime changed
        for p, size, mtime in entries:
            if p == self.current:
                sig = (str(p), size, mtime)
                if sig != self.current_sig:
                    self.current_sig = sig
                    self._show_text(p)
                break

    def _show_text(self, path: Path) -> None:
        def read():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                text = f"[读取失败] {e}"
            lines = text.splitlines()
            if len(lines) > MAX_LOG_LINES:
                lines = lines[-MAX_LOG_LINES:]
            self.app.ui(lambda: self._replace_view(path, lines))

        threading.Thread(target=read, daemon=True).start()

    def _replace_view(self, path: Path, lines: list[str]) -> None:
        if path != self.current:
            return
        self.view.clear()
        self.view.append(lines)

    def load_current(self, force: bool = False) -> None:
        if not self.current:
            return
        self.current_sig = None if force else self.current_sig
        self._show_text(self.current)

    def open_dir(self) -> None:
        d = self.log_dir()
        d.mkdir(parents=True, exist_ok=True)
        open_in_explorer(d)


class SettingsTab(ttk.Frame):
    def __init__(self, master, app: "ConsoleApp"):
        super().__init__(master, padding=12)
        self.app = app
        self.tree = ttk.Treeview(self, columns=("k", "v"), show="headings", height=16)
        self.tree.heading("k", text="配置项")
        self.tree.heading("v", text="值")
        self.tree.column("k", width=240, anchor="w")
        self.tree.column("v", width=620, anchor="w")
        self.tree.pack(fill="both", expand=True)
        row = ttk.Frame(self)
        row.pack(fill="x", pady=(8, 0))
        ttk.Button(row, text="重新读取 config.json", command=self.reload).pack(side="left")
        ttk.Button(row, text="打开 config.json", command=lambda: open_in_explorer(CONFIG_PATH)).pack(side="left", padx=(6, 0))
        ttk.Label(row, text="只读显示。token 只显示是否已配置和末 4 位。", foreground="#555").pack(side="left", padx=(12, 0))
        self.reload()

    def reload(self) -> None:
        self.app.cfg = load_config()
        cfg = self.app.cfg
        agy = cfg.get("agy") or {}
        worker = cfg.get("worker") or {}
        rows = [
            ("配置文件", str(CONFIG_PATH)),
            ("tickets_root（工单根目录）", str(cfg.get("tickets_root", ""))),
            ("Receiver 地址", f"{cfg.get('host', '127.0.0.1')}:{cfg.get('port', 47821)}"),
            ("token", mask_token(str(cfg.get("token") or ""))),
            ("allow_origins", ", ".join(cfg.get("allow_origins") or [])),
            ("project_workspaces", json.dumps(cfg.get("project_workspaces") or {}, ensure_ascii=False)),
            ("agy（旧顶层字段，兼容）", str(agy.get("executable", "agy"))) if agy else ("agy（旧顶层字段）", "未配置"),
        ]
        default_exec, per_project_exec, executors = executor_table(cfg)
        rows.append(("executor.default（默认执行器）", default_exec + ("" if default_exec in executors else "  ⚠ 未在 executors 中配置")))
        rows.append((
            "executor.per_project（按项目指定）",
            ", ".join(f"{k} → {v}" for k, v in per_project_exec.items()) or "（无，全部用默认）",
        ))
        for name in sorted(executors):
            spec = executors[name]
            typ = str(spec.get("type") or name)
            bits = [f"type={typ}", f"executable={spec.get('executable', typ)}"]
            if spec.get("extra_args"):
                bits.append("extra_args=" + " ".join(str(x) for x in spec.get("extra_args")))
            if spec.get("print_timeout"):
                bits.append(f"print_timeout={spec.get('print_timeout')}")
            bits.append(f"timeout_seconds={spec.get('timeout_seconds', 2700)}")
            mark = "  ★默认" if name == default_exec else ""
            rows.append((f"executors.{name}{mark}", "  ".join(bits)))
        rows += [
            ("web_sites（网页站点，派单条生效域名）", json.dumps(cfg.get("web_sites") if "web_sites" in cfg else {"host_suffixes": ["gemini.google.com", "chat.deepseek.com"], "url_prefixes": []}, ensure_ascii=False)),
            ("worker.log_dir", str(worker.get("log_dir") or (BRIDGE_ROOT / "logs"))),
            ("worker.open_log_viewer（配置值）", str(worker.get("open_log_viewer", True))),
            ("Python（子进程）", find_python()),
        ]
        self.tree.delete(*self.tree.get_children())
        for k, v in rows:
            self.tree.insert("", "end", values=(k, v))


class ConsoleApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = load_config()
        root.title("AI Ticket Bridge")
        root.geometry("1080x680")
        try:
            ttk.Style().theme_use("vista" if IS_WIN else "clam")
        except Exception:
            pass
        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True)
        self.receiver = ServicePanel(nb, self, "receiver")
        self.worker = ServicePanel(nb, self, "worker")
        self.logs = LogsTab(nb, self)
        self.settings = SettingsTab(nb, self)
        nb.add(self.receiver, text="  Receiver  ")
        nb.add(self.worker, text="  Worker  ")
        nb.add(self.logs, text="  执行日志  ")
        nb.add(self.settings, text="  设置  ")
        self.build_menu()
        self._status_busy = False
        self._status_pending = False
        nb.bind("<<NotebookTabChanged>>", self.on_tab_changed)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tick()
        self.status_tick()


    # ---------- 项目菜单 ----------
    def build_menu(self) -> None:
        menubar = tk.Menu(self.root)
        proj_menu = tk.Menu(menubar, tearoff=0)
        proj_menu.add_command(label="添加项目…", command=self.add_project)
        proj_menu.add_command(label="默认执行器…", command=self.choose_default_executor)
        proj_menu.add_command(label="网页站点…", command=self.edit_web_sites)
        proj_menu.add_separator()
        proj_menu.add_command(label="打开工单根目录", command=self.open_tickets_root)
        menubar.add_cascade(label="项目", menu=proj_menu)
        self.root.config(menu=menubar)

    # ---------- 网页站点 ----------
    @staticmethod
    def _normalize_site_entry(raw: str) -> tuple[str, str] | None:
        """Return (kind, value): host_suffixes for domains, url_prefixes for URLs with a path."""
        from urllib.parse import urlparse

        v = (raw or "").strip()
        if not v:
            return None
        if v.lower().startswith(("http://", "https://")):
            u = urlparse(v)
            if u.path and u.path != "/":
                return ("url_prefixes", v)
            host = (u.hostname or "").lower()
        else:
            host = v.lower()
        host = host[2:] if host.startswith("*.") else host
        host = host.split("/")[0].split(":")[0]
        if "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
            return None
        return ("host_suffixes", host)

    def edit_web_sites(self) -> None:
        """项目 → 网页站点…: add/remove domains where the browser dispatch bar appears."""
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception as e:
            messagebox.showerror("读取配置失败", str(e), parent=self.root)
            return
        ws_raw = cfg.get("web_sites") if "web_sites" in cfg else {"host_suffixes": ["gemini.google.com", "chat.deepseek.com"], "url_prefixes": []}
        ws_raw = ws_raw if isinstance(ws_raw, dict) else {}
        entries: list[tuple[str, str]] = []
        for h in ws_raw.get("host_suffixes") or []:
            entries.append(("host_suffixes", str(h)))
        for pfx in ws_raw.get("url_prefixes") or []:
            entries.append(("url_prefixes", str(pfx)))

        dlg = tk.Toplevel(self.root)
        dlg.title("网页站点")
        dlg.transient(self.root)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill="both", expand=True)
        ttk.Label(
            frm,
            text="浏览器派单条只在下列站点显示。域名按后缀匹配（gemini.google.com 也包含 www.gemini.google.com）；\n"
            "带路径的网址按前缀匹配。保存后写入 config.json 的 web_sites，并同步 allow_origins（CORS）。",
            justify="left",
        ).pack(anchor="w")
        lb = tk.Listbox(frm, width=60, height=10, exportselection=False)
        lb.pack(fill="both", expand=True, pady=(6, 6))

        def render() -> None:
            lb.delete(0, "end")
            for kind, val in entries:
                lb.insert("end", val + ("  （前缀）" if kind == "url_prefixes" else ""))

        render()
        row = ttk.Frame(frm)
        row.pack(fill="x")
        new_var = tk.StringVar()
        ent = ttk.Entry(row, textvariable=new_var, width=42)
        ent.pack(side="left", fill="x", expand=True)
        msg = tk.StringVar(value="")

        def add() -> None:
            item = self._normalize_site_entry(new_var.get())
            if not item:
                msg.set("格式不对：请输入域名（如 kimi.com）或 https:// 开头的网址")
                return
            if item in entries:
                msg.set("已存在")
                return
            entries.append(item)
            new_var.set("")
            msg.set("")
            render()

        def remove() -> None:
            sel = lb.curselection()
            if not sel:
                return
            del entries[sel[0]]
            render()

        ttk.Button(row, text="添加", command=add).pack(side="left", padx=(6, 0))
        ttk.Button(row, text="删除选中", command=remove).pack(side="left", padx=(6, 0))
        ent.bind("<Return>", lambda _e: add())
        ttk.Label(frm, textvariable=msg, foreground="#b45309").pack(anchor="w")

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=(8, 0))

        def save() -> None:
            try:
                raw = CONFIG_PATH.read_text(encoding="utf-8")
                cfg2 = json.loads(raw)
                old_ws = cfg2.get("web_sites") if "web_sites" in cfg2 else {"host_suffixes": ["gemini.google.com", "chat.deepseek.com"]}
                old_ws = old_ws if isinstance(old_ws, dict) else {}
                new_ws = {
                    "host_suffixes": [v for k, v in entries if k == "host_suffixes"],
                    "url_prefixes": [v for k, v in entries if k == "url_prefixes"],
                }

                def origins_of(w: dict) -> list[str]:
                    from urllib.parse import urlparse

                    out = [f"https://{h}" for h in (w.get("host_suffixes") or [])]
                    for pfx in w.get("url_prefixes") or []:
                        u = urlparse(str(pfx))
                        if u.scheme and u.netloc:
                            out.append(f"{u.scheme}://{u.netloc}")
                    return out

                old_site = set(origins_of(old_ws))
                new_site = origins_of(new_ws)
                origins = [str(o) for o in (cfg2.get("allow_origins") or [])]
                kept = [o for o in origins if not (o in old_site and o not in new_site)]
                for o in new_site:
                    if o not in kept:
                        kept.append(o)
                cfg2["web_sites"] = new_ws
                cfg2["allow_origins"] = kept
                backup_dir = BRIDGE_ROOT / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                (backup_dir / f"config-before-web-sites-{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(raw, encoding="utf-8")
                tmp = CONFIG_PATH.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(cfg2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp, CONFIG_PATH)
            except Exception as e:
                messagebox.showerror("保存失败", str(e), parent=dlg)
                return
            dlg.destroy()
            self.cfg = load_config()
            try:
                self.settings.reload()
            except Exception:
                pass
            messagebox.showinfo(
                "已保存",
                "网页站点已保存。\n\n"
                "扩展会在几十秒内从 Receiver 同步这份列表。\n"
                "新增的域名还需要在浏览器扩展弹窗点一次「授权并启用」，然后刷新该网页。",
                parent=self.root,
            )

        ttk.Button(btns, text="保存", command=save).pack(side="right")
        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="right", padx=(0, 6))
        dlg.grab_set()
        ent.focus_set()

    def choose_default_executor(self) -> None:
        """项目 → 默认执行器…: pick executor.default and write it back to config.json."""
        try:
            raw = CONFIG_PATH.read_text(encoding="utf-8")
            cfg = json.loads(raw)
        except Exception as e:
            messagebox.showerror("读取配置失败", str(e), parent=self.root)
            return
        default_exec, per_project, executors = executor_table(cfg)
        names = sorted(executors)
        if not names:
            messagebox.showwarning("没有执行器", "config.json 里没有配置 executors。", parent=self.root)
            return

        dlg = tk.Toplevel(self.root)
        dlg.title("默认执行器")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="默认执行器（没有在 per_project 单独指定的项目都用它）：").grid(row=0, column=0, sticky="w")
        var = tk.StringVar(value=default_exec if default_exec in names else names[0])
        combo = ttk.Combobox(frm, textvariable=var, values=names, state="readonly", width=28)
        combo.grid(row=1, column=0, sticky="w", pady=(4, 8))

        lines = []
        for n in names:
            spec = executors[n]
            lines.append(f"• {n}  (type={spec.get('type') or n})  {spec.get('executable', '')}")
        if per_project:
            lines.append("")
            lines.append("按项目指定（per_project，改这里请编辑 config.json）：")
            lines += [f"  {k} → {v}" for k, v in per_project.items()]
        lines.append("")
        lines.append("保存后 Worker 下一轮扫描会自动读取新配置，无需重启。")
        ttk.Label(frm, text="\n".join(lines), justify="left", foreground="#444").grid(row=2, column=0, sticky="w")

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, sticky="e", pady=(10, 0))

        def save() -> None:
            chosen = var.get().strip()
            if chosen not in names:
                return
            try:
                raw2 = CONFIG_PATH.read_text(encoding="utf-8")
                cfg2 = json.loads(raw2)
                sel = dict(cfg2.get("executor") or {})
                sel["default"] = chosen
                sel.setdefault("per_project", dict(per_project))
                cfg2["executor"] = sel
                # make sure the legacy agy block is also represented under executors,
                # so the new shape is self-contained
                if "executors" not in cfg2 or not isinstance(cfg2.get("executors"), dict):
                    cfg2["executors"] = {}
                if "agy" not in cfg2["executors"] and isinstance(cfg2.get("agy"), dict):
                    spec = dict(cfg2["agy"])
                    spec.setdefault("type", "agy")
                    cfg2["executors"]["agy"] = spec
                backup_dir = BRIDGE_ROOT / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                backup = backup_dir / f"config-before-executor-{time.strftime('%Y%m%d-%H%M%S')}.json"
                backup.write_text(raw2, encoding="utf-8")
                tmp = CONFIG_PATH.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(cfg2, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                os.replace(tmp, CONFIG_PATH)
            except Exception as e:
                messagebox.showerror("保存失败", str(e), parent=dlg)
                return
            dlg.destroy()
            self.cfg = load_config()
            try:
                self.settings.reload()
            except Exception:
                pass
            messagebox.showinfo("已保存", f"默认执行器已设为：{chosen}\nWorker 会在下一轮扫描时自动读取。", parent=self.root)

        ttk.Button(btns, text="保存", command=save).pack(side="left")
        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side="left", padx=(6, 0))
        dlg.grab_set()
        combo.focus_set()

    def open_tickets_root(self) -> None:
        root_dir = Path(self.cfg.get("tickets_root") or r"D:\ai-tickets")
        root_dir.mkdir(parents=True, exist_ok=True)
        open_in_explorer(root_dir)

    def add_project(self) -> None:
        self.cfg = load_config()
        tickets_root = Path(self.cfg.get("tickets_root") or r"D:\ai-tickets")
        chosen = filedialog.askdirectory(
            parent=self.root,
            title="选择项目的真实仓库 / 工作区目录（agy 在这里改代码）",
            mustexist=True,
        )
        if not chosen:
            return
        workspace = Path(chosen).resolve()
        default_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", workspace.name).strip("-") or "project"
        while True:
            name = simpledialog.askstring(
                "项目名",
                f"工作区：{workspace}\n\n项目名（只允许字母、数字、_、-）：",
                initialvalue=default_name,
                parent=self.root,
            )
            if name is None:
                return
            name = name.strip()
            if re.fullmatch(r"[a-zA-Z0-9_-]+", name) and not name.startswith(("_", ".")):
                break
            messagebox.showerror(
                "项目名无效",
                "项目名只能包含字母、数字、下划线、短横线，且不能以 _ 或 . 开头。",
                parent=self.root,
            )
            default_name = name or default_name

        workspaces = dict(self.cfg.get("project_workspaces") or {})
        proj_dir = tickets_root / name
        existing_ws = workspaces.get(name)
        if existing_ws or proj_dir.exists():
            detail = f"已有映射：{existing_ws}" if existing_ws else f"目录已存在：{proj_dir}"
            if not messagebox.askyesno(
                "项目已存在",
                f"项目「{name}」已存在。\n{detail}\n\n是否把工作区改为：\n{workspace}",
                parent=self.root,
            ):
                return

        try:
            for sub in ("inbox", "doing", "done", "failed"):
                (proj_dir / sub).mkdir(parents=True, exist_ok=True)
            # 备份 config 再原子写回
            raw = CONFIG_PATH.read_text(encoding="utf-8")
            cfg = json.loads(raw)
            ws = dict(cfg.get("project_workspaces") or {})
            ws[name] = str(workspace)
            cfg["project_workspaces"] = ws
            backup_dir = BRIDGE_ROOT / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = backup_dir / f"config-before-add-{name}-{time.strftime('%Y%m%d-%H%M%S')}.json"
            backup.write_text(raw, encoding="utf-8")
            tmp = CONFIG_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, CONFIG_PATH)
        except Exception as e:
            messagebox.showerror("添加项目失败", str(e), parent=self.root)
            return

        self.cfg = load_config()
        try:
            self.settings.reload()
        except Exception:
            pass
        messagebox.showinfo(
            "添加项目成功",
            f"项目：{name}\n"
            f"工单目录：{proj_dir}\\{{inbox,doing,done,failed}}\n"
            f"工作区：{workspace}\n\n"
            "Receiver 的 GET /projects 和 Worker 的工作区映射会自动热更新，无需重启。\n"
            "Gemini 派单条的下拉：点开下拉即可刷新出新项目。",
            parent=self.root,
        )

    # ---------- UI-thread dispatch ----------
    def ui(self, fn) -> None:
        try:
            self.root.after(0, fn)
        except RuntimeError:
            pass

    # ---------- periodic refresh ----------
    def tick(self) -> None:
        # cheap: flush child stdout queues on UI thread
        self.receiver.drain()
        self.worker.drain()
        self.root.after(1000, self.tick)

    def status_tick(self) -> None:
        self.request_status_refresh()
        self.root.after(STATUS_INTERVAL_MS, self.status_tick)

    def request_status_refresh(self) -> None:
        if self._status_busy:
            self._status_pending = True
            return
        self._status_busy = True
        port = int(self.cfg.get("port") or 47821)
        host = str(self.cfg.get("host") or "127.0.0.1")

        def probe():
            rpid = detect_service_pid("receiver")
            # Only probe the port when no live PID is known (avoids a TCP connect every cycle)
            listening = True if rpid is not None else port_in_use(host, port)
            result = {
                "receiver": {"pid": rpid, "listening": listening},
                "worker": {"pid": detect_service_pid("worker"), "listening": False},
            }
            self.ui(lambda: self._apply_status(result))

        threading.Thread(target=probe, daemon=True).start()
        try:
            self.logs.refresh_list()
        except Exception:
            pass

    def _apply_status(self, result: dict) -> None:
        self._status_busy = False
        self.receiver.apply_snapshot(result["receiver"])
        self.worker.apply_snapshot(result["worker"])
        if self._status_pending:
            self._status_pending = False
            self.root.after(300, self.request_status_refresh)

    def on_tab_changed(self, _event=None) -> None:
        self.request_status_refresh()

    def on_close(self) -> None:
        own = []
        if self.receiver.own_running() and self.receiver.proc:
            own.append(("Receiver", self.receiver))
        if self.worker.own_running() and self.worker.proc:
            own.append(("Worker", self.worker))
        if own:
            names = "、".join(n for n, _ in own)
            ans = messagebox.askyesnocancel(
                "退出 AI Ticket Bridge",
                f"本控制台启动的 {names} 仍在运行。\n\n"
                "「是」：一并停止并退出\n「否」：保持运行并退出\n「取消」：不退出",
            )
            if ans is None:
                return
            if ans:
                for _, panel in own:
                    panel.stop(confirm=False)
        self.root.destroy()


_instance_lock: socket.socket | None = None


def acquire_single_instance() -> bool:
    """Bind a local port as a mutex so only one console window runs."""
    global _instance_lock
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 47820))
        s.listen(1)
    except OSError:
        return False
    _instance_lock = s
    return True


def main() -> None:
    if not acquire_single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo("AI Ticket Bridge", "桌面控制台已经打开了。")
        root.destroy()
        return
    set_normal_priority()
    root = tk.Tk()
    ConsoleApp(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # pythonw has no console; show error
        try:
            messagebox.showerror("AI Ticket Bridge 启动失败", repr(e))
        finally:
            raise
