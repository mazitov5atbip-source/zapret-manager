# -*- coding: utf-8 -*-
from pathlib import Path

from core import service_lists


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "zapret"
    (root / "lists").mkdir(parents=True)
    return root


def test_core_domains_cannot_be_excluded(tmp_path: Path) -> None:
    root = _root(tmp_path)
    message = service_lists.set_excluded_sites(
        root, ["youtube.com", "www.discord.com", "example.com"]
    )
    text = (root / "lists" / "list-exclude-user.txt").read_text(encoding="utf-8")
    assert "example.com" in text
    assert "youtube.com" not in text
    assert "discord.com" not in text
    assert message and "нельзя исключать" in message.lower()


def test_strip_core_exclusions(tmp_path: Path) -> None:
    root = _root(tmp_path)
    path = root / "lists" / "list-exclude-user.txt"
    path.write_text(
        "domain.example.abc\nyoutube.com\ngooglevideo.com\nmy.site\n",
        encoding="utf-8",
    )
    message = service_lists.strip_core_exclusions(root)
    text = path.read_text(encoding="utf-8")
    assert message and "youtube.com" in message
    assert "youtube.com" not in text
    assert "googlevideo.com" not in text
    assert "my.site" in text
    assert "domain.example.abc" in text


def test_ensure_required_domains_appends_missing(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "lists" / "list-google.txt").write_text(
        "example.com\nyoutube.com\n", encoding="utf-8"
    )
    (root / "lists" / "list-general.txt").write_text(
        "example.org\n", encoding="utf-8"
    )
    messages = service_lists.ensure_required_domains(root)
    google = (root / "lists" / "list-google.txt").read_text(encoding="utf-8")
    general = (root / "lists" / "list-general.txt").read_text(encoding="utf-8")
    assert "googlevideo.com" in google
    assert "discord.com" in general
    assert google.count("youtube.com") == 1
    assert messages
    assert service_lists.ensure_required_domains(root) == []


def test_cleanup_general_user_dedupes_and_removes_placeholder(tmp_path: Path) -> None:
    root = _root(tmp_path)
    path = root / "lists" / "list-general-user.txt"
    path.write_text(
        "# Never leave this file empty\n"
        "domain.example.abc\n\n"
        "# zapret-manager: Telegram, WhatsApp, Instagram\n"
        "telegram.org\n"
        "# zapret-manager: Telegram, WhatsApp, Instagram\n"
        "telegram.org\n"
        "t.me\n"
        "T.ME\n"
        "# meta\n# meta\n"
        "custom.example\n",
        encoding="utf-8",
    )
    message = service_lists.cleanup_general_user(root)
    assert message and "дублей" in message and "domain.example.abc" in message
    text = path.read_text(encoding="utf-8")
    assert "domain.example.abc" not in text
    assert text.count("telegram.org") == 1
    assert text.count("t.me") == 1
    assert text.count("# zapret-manager: Telegram") == 1
    assert text.count("# meta") == 1
    assert "custom.example" in text
    assert service_lists.cleanup_general_user(root) is None


def test_cleanup_general_user_keeps_placeholder_if_no_domains(tmp_path: Path) -> None:
    root = _root(tmp_path)
    path = root / "lists" / "list-general-user.txt"
    original = "# Never leave this file empty\ndomain.example.abc\n"
    path.write_text(original, encoding="utf-8")
    assert service_lists.cleanup_general_user(root) is None
    assert path.read_text(encoding="utf-8") == original


def test_build_warnings_for_ipset_stub(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "bin").mkdir()
    (root / "bin" / "winws2.exe").write_bytes(b"MZ")
    (root / "lists" / "ipset-all.txt").write_text(
        "203.0.113.113/32\n", encoding="utf-8"
    )
    warnings = service_lists.build_warnings(root)
    assert any("IPSet" in warning for warning in warnings)
