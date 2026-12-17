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


def test_chatgpt_toggle_adds_and_removes(tmp_path: Path) -> None:
    root = _root(tmp_path)
    message = service_lists.set_chatgpt(root, True)
    path = root / "lists" / "list-general-user.txt"
    text = path.read_text(encoding="utf-8")
    for domain in (
        "chatgpt.com",
        "openai.com",
        "oaistatic.com",
        "oaiusercontent.com",
        "challenges.cloudflare.com",
    ):
        assert domain in text
    assert message and "ChatGPT" in message
    # Повторное включение ничего не дублирует.
    assert service_lists.set_chatgpt(root, True) is None
    assert [line.strip() for line in text.splitlines()].count("chatgpt.com") == 1
    # Блок Rutracker при этом не затрагивается.
    service_lists.set_rutracker(root, True)
    text = path.read_text(encoding="utf-8")
    assert "rutracker.org" in text and "chatgpt.com" in text
    message = service_lists.set_chatgpt(root, False)
    text = path.read_text(encoding="utf-8")
    assert message and "ChatGPT" in message
    assert "chatgpt.com" not in text
    assert "openai.com" not in text
    assert "rutracker.org" in text


def test_build_warnings_for_ipset_stub(tmp_path: Path) -> None:
    root = _root(tmp_path)
    (root / "bin").mkdir()
    (root / "bin" / "winws2.exe").write_bytes(b"MZ")
    (root / "lists" / "ipset-all.txt").write_text(
        "203.0.113.113/32\n", encoding="utf-8"
    )
    warnings = service_lists.build_warnings(root)
    assert any("IPSet" in warning for warning in warnings)
