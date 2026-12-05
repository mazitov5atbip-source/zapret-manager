# -*- coding: utf-8 -*-
from pathlib import Path

from core.config import Config, Settings
from core.service_lists import normalize_site


def test_normalize_site() -> None:
    assert normalize_site("https://www.Example.com/forum?x=1") == "example.com"
    assert normalize_site("http://sub.example.com:8080/path") == "sub.example.com"
    assert normalize_site("example.com/") == "example.com"
    assert normalize_site("пример.рф") == "xn--e1afmkfd.xn--p1ai"
    assert normalize_site("1.2.3.4") is None
    assert normalize_site("not a link") is None


def test_settings_dedupe_and_overlap() -> None:
    settings = Settings.from_dict(
        {
            "custom_sites": ["example.com", "EXAMPLE.com", "example.com"],
            "excluded_sites": ["example.com", "bad.example.org"],
        }
    )
    assert settings.custom_sites == ["example.com"]
    assert settings.excluded_sites == ["bad.example.org"]


def test_config_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    config.update_settings(custom_sites=["example.com"], rutracker=True)
    loaded = Config(path)
    assert loaded.settings.custom_sites == ["example.com"]
    assert loaded.settings.rutracker is True
