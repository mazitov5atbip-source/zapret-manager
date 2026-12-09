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


def test_saved_youtube_ws_overrides_shipped_file(tmp_path: Path) -> None:
    """«Авто (по zapret)» = ws-disorder, как в service.bat при отсутствии файла."""
    from core import service_lists

    root = _make_root(tmp_path)
    (root / "lua").mkdir()
    for name in (
        "blobs.lua",
        "zapret-lib.lua",
        "zapret-antidpi.lua",
        "wssize-compensate.lua",
        "wssize-retry.lua",
    ):
        (root / "lua" / name).write_text("-- lua", encoding="utf-8")
    bat = root / "general.bat"
    bat.write_text(
        'bin\\winws2.exe --wf-tcp=80 --filter-tcp=80 --new '
        '%YoutubeWSProfile% --name="Domain TLS" --filter-tcp=443',
        encoding="utf-8",
    )

    # Чужая сборка принесла другой режим, а у пользователя настройка "auto".
    (root / "utils").mkdir()
    (root / "utils" / "youtube_ws.enabled").write_text(
        "mode=ws-fake\n", encoding="utf-8"
    )
    service_lists.set_youtube_ws(root, "auto")
    assert (root / "utils" / "youtube_ws.enabled").read_text(
        encoding="utf-8"
    ) == "mode=ws-disorder\n"

    strategy = parse_strategy_file(bat, root)
    assert strategy is not None
    assert any("GooglevideoWS" in arg for arg in strategy.args)

    # Явное «Выключен» действительно убирает профиль.
    service_lists.set_youtube_ws(root, "disabled")
    strategy = parse_strategy_file(bat, root)
    assert strategy is not None
    assert not any("GooglevideoWS" in arg for arg in strategy.args)


def test_missing_youtube_ws_file_defaults_to_ws_disorder(tmp_path: Path) -> None:
    """Без файла zapret включает ws-disorder — менеджер обязан так же."""
    root = _make_root(tmp_path)
    (root / "lua").mkdir()
    for name in (
        "blobs.lua",
        "zapret-lib.lua",
        "zapret-antidpi.lua",
        "wssize-compensate.lua",
        "wssize-retry.lua",
    ):
        (root / "lua" / name).write_text("-- lua", encoding="utf-8")
    bat = root / "general.bat"
    bat.write_text(
        'bin\\winws2.exe --wf-tcp=80 --filter-tcp=80 --new '
        '%YoutubeWSProfile% --name="Domain TLS" --filter-tcp=443',
        encoding="utf-8",
    )

    assert not (root / "utils" / "youtube_ws.enabled").exists()
    strategy = parse_strategy_file(bat, root)
    assert strategy is not None
    assert any("GooglevideoWS" in arg for arg in strategy.args)
