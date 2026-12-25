"""Настройки автозапуска без записи в рабочий реестр Windows."""
from __future__ import annotations

import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import APP_TITLE
from app.core import autostart


def test_registration_toggles_only_retailcore(monkeypatch) -> None:
    values = {"OtherApp": ("other.exe", 1)}

    def query(_key, name):
        if name not in values:
            raise FileNotFoundError(name)
        return values[name]

    def remove(_key, name):
        query(_key, name)
        del values[name]

    registry = SimpleNamespace(
        HKEY_CURRENT_USER=1, KEY_SET_VALUE=2, REG_SZ=1, REG_EXPAND_SZ=2,
        OpenKey=lambda *args: nullcontext(), CreateKeyEx=lambda *args: nullcontext(),
        QueryValueEx=query, DeleteValue=remove,
        SetValueEx=lambda _key, name, _reserved, kind, value: values.update({name: (value, kind)}),
    )
    monkeypatch.setattr(autostart, "winreg", registry)
    monkeypatch.setattr(autostart, "_launch_command", lambda: '"C:/My Apps/RetailCore.exe" --autostart')

    assert not autostart.enabled()
    autostart.set_enabled(True)
    assert autostart.enabled()
    assert values[APP_TITLE] == ('"C:/My Apps/RetailCore.exe" --autostart', registry.REG_SZ)
    autostart.set_enabled(False)
    autostart.set_enabled(False)
    assert not autostart.enabled()
    assert values == {"OtherApp": ("other.exe", 1)}


def test_frozen_executable_is_quoted(monkeypatch, tmp_path: Path) -> None:
    executable = tmp_path / "Retail Core & Tools" / "RetailCore.exe"
    monkeypatch.setattr(autostart.sys, "executable", str(executable))
    monkeypatch.setattr(autostart, "is_frozen", lambda: True)

    assert autostart._launch_command() == f'"{executable}" {autostart.STARTUP_FLAG}'


def test_source_start_prefers_pythonw_and_uses_absolute_script(monkeypatch, tmp_path: Path) -> None:
    windowed = tmp_path / "pythonw.exe"
    windowed.touch()
    monkeypatch.setattr(autostart.sys, "executable", str(tmp_path / "python.exe"))
    monkeypatch.setattr(autostart, "is_frozen", lambda: False)

    command = autostart._launch_command()
    script = Path(__file__).resolve().parents[1] / "run.py"
    assert str(windowed) in command and str(script) in command
    assert command.endswith(autostart.STARTUP_FLAG)


def test_too_long_command_is_rejected_before_touching_registry(monkeypatch) -> None:
    monkeypatch.setattr(autostart, "winreg", object())
    monkeypatch.setattr(autostart, "_launch_command", lambda: "a" * 261)

    with pytest.raises(OSError, match="путь|Путь"):
        autostart.set_enabled(True)
