# -*- coding: utf-8 -*-
"""进程与微信状态探测（给 GUI 用）。"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

from .config import PROJECT_ROOT

ROOT_CONFIG_NAME = "wxagent_root.txt"
WECHAT_TITLE = ("微信", "WeChat", "Weixin")
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


def _candidate_dirs() -> list[Path]:
    """可以放 wxagent_root.txt 的位置：exe/项目同级 + %APPDATA%/WxAgent。"""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
    dirs.append(PROJECT_ROOT)
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(Path(appdata) / "WxAgent")
    return dirs


def _looks_like_project(path: Path) -> bool:
    return (path / "run.py").is_file() and (path / ".venv").is_dir()


def resolve_project_root() -> Path | None:
    """找到真正的项目目录（含 run.py 和 .venv）。

    优先级：环境变量 WXAGENT_ROOT > 源码/项目内运行 > 保存过的路径。
    exe 被拷到桌面等位置时，就靠最后一项。
    """
    env_root = os.environ.get("WXAGENT_ROOT")
    if env_root:
        candidate = Path(env_root)
        if _looks_like_project(candidate):
            return candidate

    if _looks_like_project(PROJECT_ROOT):
        return PROJECT_ROOT

    for folder in _candidate_dirs():
        config = folder / ROOT_CONFIG_NAME
        try:
            saved = Path(config.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        if _looks_like_project(saved):
            return saved
    return None


def set_project_root(path: str | Path) -> bool:
    """记住项目目录，写到 exe 同级和 %APPDATA%/WxAgent。"""
    target = Path(path).resolve()
    if not _looks_like_project(target):
        return False
    written = False
    for folder in _candidate_dirs():
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / ROOT_CONFIG_NAME).write_text(str(target), encoding="utf-8")
            written = True
        except OSError:
            continue
    return written


def _root_or_default() -> Path:
    return resolve_project_root() or PROJECT_ROOT


def _pid_file() -> Path:
    return _root_or_default() / "data" / "gateway.pid"


def _pause_flag() -> Path:
    return _root_or_default() / "data" / "pause.flag"


def _log_file() -> Path:
    return _root_or_default() / "logs" / "bot.log"


def is_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        kernel32.CloseHandle(handle)


def gateway_mutex_held(name: str = "wxagent-uia-gateway") -> bool:
    """直接探测单实例互斥体是否存在——比 pid 文件可靠。"""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    exists = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    if handle:
        kernel32.CloseHandle(handle)
    return exists


def gateway_running() -> bool:
    return gateway_pid() is not None or gateway_mutex_held()


def gateway_pid() -> int | None:
    try:
        pid = int(_pid_file().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid if is_alive(pid) else None


def is_paused() -> bool:
    return _pause_flag().exists()


def wechat_state() -> str:
    """返回「未运行 / 等待扫码 / 已登录」。"""
    user32 = ctypes.windll.user32
    found: list[str] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if (buf.value or "").strip() not in WECHAT_TITLE:
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        found.append(cls.value or "")
        return True

    user32.EnumWindows(callback, 0)
    if not found:
        return "未运行"
    if any("Login" in cls for cls in found):
        return "等待扫码"
    return "已登录"


def _kill_orphan_gateways() -> int:
    """清理没有 pid 文件的遗留网关实例（旧版本启动的，会一直占着互斥体）。

    用 PowerShell 按命令行匹配，避免误杀其它 python 程序。
    """
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -like '*run.py --mode uia*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, creationflags=CREATE_NO_WINDOW, timeout=30,
        )
    except Exception:
        return 0
    killed = [line for line in (result.stdout or "").splitlines() if line.strip().isdigit()]
    return len(killed)


def start_gateway() -> tuple[bool, str]:
    """以无控制台方式启动网关，等待 pid 文件出现。"""
    if gateway_running():
        pid = gateway_pid()
        if pid:
            return True, f"网关已在运行（PID {pid}）"
        return False, "检测到没有 PID 记录的旧网关实例，请先点「停止网关」清理"
    root = resolve_project_root()
    if root is None:
        return False, "没找到项目目录（需要包含 run.py 和 .venv），请点「选择项目目录」指定"

    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.is_file():
        return False, f"项目目录里缺少启动器：{pythonw}"

    subprocess.Popen(
        [str(pythonw), "run.py", "--mode", "uia"],
        cwd=str(root),
        creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    for _ in range(40):
        if gateway_pid():
            return True, "网关已启动"
        import time
        time.sleep(0.5)
    return False, "启动超时，请查看 logs\\bot.log"


def stop_gateway() -> tuple[bool, str]:
    import time

    pid = gateway_pid()
    if not pid:
        try:
            _pid_file().unlink()
        except OSError:
            pass
        if gateway_mutex_held():
            killed = _kill_orphan_gateways()
            for _ in range(20):
                if not gateway_mutex_held():
                    break
                time.sleep(0.25)
            if gateway_mutex_held():
                return False, "发现旧实例但清理失败，请在任务管理器结束 pythonw.exe"
            return True, f"已清理 {killed} 个旧网关实例"
        return True, "网关未在运行"

    # 先温和地杀整棵进程树（venv 的 pythonw 是启动器，会再拉起解释器）
    subprocess.run(
        ["taskkill", "/PID", str(pid), "/T", "/F"],
        capture_output=True,
        creationflags=CREATE_NO_WINDOW,
    )
    for _ in range(40):
        if not is_alive(pid):
            break
        time.sleep(0.25)

    # 兜底：仍然活着就自己 TerminateProcess
    if is_alive(pid):
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if handle:
            kernel32.TerminateProcess(handle, 1)
            kernel32.CloseHandle(handle)
        for _ in range(20):
            if not is_alive(pid):
                break
            time.sleep(0.25)

    alive = is_alive(pid)
    try:
        _pid_file().unlink()
    except OSError:
        pass
    return (not alive), ("网关已停止" if not alive else "网关仍在运行，请手动结束进程")


def set_paused(paused: bool) -> None:
    flag = _pause_flag()
    if paused:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("paused", encoding="utf-8")
    else:
        try:
            flag.unlink()
        except OSError:
            pass


def tail_log(lines: int = 200) -> str:
    path = _log_file()
    if not path.is_file():
        return "(暂无日志)"
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            content = handle.readlines()
    except OSError as exc:
        return f"(读取日志失败: {exc})"
    return "".join(content[-lines:]).strip() or "(日志为空)"


def open_path(path: Path) -> None:
    os.startfile(str(path))  # noqa: S606 - 仅用于打开本地文件