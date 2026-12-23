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


def test_settings_normalize_no_probe_sites() -> None:
    settings = Settings.from_dict(
        {"no_probe_sites": ["Bagg102.ru", "bagg102.ru.", "bad.example."]}
    )
    assert settings.no_probe_sites == ["bagg102.ru", "bad.example"]
    assert Settings().hosts_auto_update is True
    assert Settings().ipset_auto_update is True


def test_telegram_proxy_is_encrypted_with_dpapi(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    secret = "tg://proxy?server=proxy.example&port=443&secret=SUPERSECRET123"
    config = Config(path)
    config.telegram_proxy = secret
    raw = path.read_text(encoding="utf-8")
    assert "SUPERSECRET123" not in raw
    assert "dpapi:" in raw
    loaded = Config(path)
    assert loaded.telegram_proxy == secret
    assert loaded.data["telegram_proxy"].startswith("dpapi:")


def test_legacy_plaintext_telegram_proxy_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"telegram_proxy": "legacy-secret-value"}', encoding="utf-8")
    config = Config(path)
    assert config.telegram_proxy == "legacy-secret-value"
    raw = path.read_text(encoding="utf-8")
    assert "legacy-secret-value" not in raw
    assert "dpapi:" in raw
