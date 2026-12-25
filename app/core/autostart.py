"""Регистрация RetailCore для запуска при входе текущего пользователя Windows."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .. import APP_TITLE
from .updater import is_frozen

try:
    import winreg
except ImportError:
    winreg = None

STARTUP_FLAG = "--autostart"
_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_COMMAND_LIMIT = 260


def enabled() -> bool:
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, kind = winreg.QueryValueEx(key, APP_TITLE)
    except FileNotFoundError:
        return False
    return kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and bool(value.strip())


def _launch_command() -> str:
    executable = Path(sys.executable).absolute()
    args = [str(executable)]
    if not is_frozen():
        windowed = executable.with_name("pythonw.exe")
        if windowed.is_file():
            args[0] = str(windowed)
        args.append(str(Path(__file__).resolve().parents[2] / "run.py"))
    args.append(STARTUP_FLAG)
    return subprocess.list2cmdline(args)


def set_enabled(wanted: bool) -> None:
    if winreg is None:
        raise OSError("Автозапуск RetailCore доступен в Windows.")
    if wanted:
        command = _launch_command()
        if len(command.encode("utf-16-le")) // 2 > _RUN_COMMAND_LIMIT:
            raise OSError("Путь к программе слишком длинный для автозапуска Windows.")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_TITLE, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_TITLE)
        except FileNotFoundError:
            pass
