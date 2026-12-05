# -*- coding: utf-8 -*-
from pathlib import Path

from core.strategies import parse_strategy_file, scan_strategies


def _make_root(tmp_path: Path) -> Path:
    root = tmp_path / "zapret"
    (root / "bin").mkdir(parents=True)
    (root / "lists").mkdir()
    (root / "bin" / "winws.exe").write_bytes(b"MZ")
    (root / "bin" / "winws2.exe").write_bytes(b"MZ")
    return root


def test_missing_lua_is_invalid(tmp_path: Path) -> None:
    root = _make_root(tmp_path)
    bat = root / "general.bat"
    bat.write_text(
        'bin\\winws2.exe --wf-tcp=80 --filter-tcp=80 '
        '--lua-init=@"%ROOT%lua\\missing.lua"',
        encoding="utf-8",
    )
    strategy = parse_strategy_file(bat, root)
    assert strategy is not None
    assert strategy.exe_name == "winws2.exe"
    assert not strategy.valid
    assert any("Lua" in error for error in strategy.validation_errors)


def test_lua_variable_expands(tmp_path: Path) -> None:
    root = _make_root(tmp_path)
    (root / "lua").mkdir()
    (root / "lua" / "blobs.lua").write_text("-- lua", encoding="utf-8")
    bat = root / "general.bat"
    bat.write_text(
        'bin\\winws2.exe --wf-tcp=80 --filter-tcp=80 '
        '--lua-init=@"%LUA%blobs.lua"',
        encoding="utf-8",
    )
    strategy = parse_strategy_file(bat, root)
    assert strategy is not None
    assert strategy.valid
    assert any(str(root / "lua" / "blobs.lua") in arg for arg in strategy.args)


def test_scan_reports_count(tmp_path: Path) -> None:
    root = _make_root(tmp_path)
    (root / "general.bat").write_text(
        "bin\\winws.exe --wf-tcp=80 --filter-tcp=80", encoding="utf-8"
    )
    (root / "general (ALT).bat").write_text(
        "bin\\winws.exe --wf-tcp=443 --filter-tcp=443", encoding="utf-8"
    )
    strategies, warnings = scan_strategies(root)
    assert len(strategies) == 2
    assert isinstance(warnings, list)
