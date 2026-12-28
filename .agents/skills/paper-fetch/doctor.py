"""Offline capability checks. The base CLI must not require Tk or PDF libraries."""
from importlib import import_module, metadata
import os
from pathlib import Path
import sys

import vault
from net import Failure


def browser():
    for var in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if os.environ.get(var):
            for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                exe = Path(os.environ[var]) / relative
                if exe.is_file():
                    return exe
    raise Failure("missing_browser", "本机未找到 Chrome 或 Edge，无法离线打印。")


def _available(module, package=None, minimum=None, before=None):
    """Import native extensions too: package metadata alone can survive a broken install."""
    try:
        import_module(module)
        if not package:
            return True
        version = tuple(map(int, metadata.version(package).split(".")[:2]))
        return version >= minimum and (before is None or version < before)
    except Exception:
        # Optional modules may fail at import time. Do not surface exception details.
        return False


def run():
    suggestions = []
    supported = sys.version_info >= (3, 10)
    if not supported:
        suggestions.append("请使用 Python 3.10 或更高版本。")
    try:
        configured = vault.status(vault.load())["configured"]
        settings_ok = True
    except (vault.SettingsError, OSError):
        configured = dict.fromkeys(vault.FIELDS, False)
        settings_ok = False
        suggestions.append("本地设置不可读。请在原 Windows 账户下检查 LOCALAPPDATA 和配置权限。")

    tk = _available("tkinter.ttk")
    if not tk:
        suggestions.append("设置窗口需要 Python 的 Tcl/Tk 组件，命令行无需 Tk。")
    try:
        has_browser = bool(browser())
    except (Failure, OSError):
        has_browser = False
    if not has_browser:
        suggestions.append("阅读版需要本机安装 Chrome 或 Edge 以打印 PDF。")
    packages = {
        "lxml": _available("lxml.etree", "lxml", (5, 2)),
        "Pillow": _available("PIL.Image", "Pillow", (10, 3)),
        "pypdf": _available("pypdf.generic", "pypdf", (6, 0), (7, 0)),
    }
    missing = [name for name, ready in packages.items() if not ready]
    if missing:
        suggestions.append("请在当前 Python 环境按 requirements-reading.txt 安装或修复：" + "、".join(missing) + "。")
    return {
        "ok": supported and settings_ok,
        "python": ".".join(map(str, sys.version_info[:3])),
        "tk": tk, "browser": has_browser, "packages": packages,
        "configured": configured,
        "reading_ready": supported and has_browser and not missing,
        "suggestions": suggestions,
    }
