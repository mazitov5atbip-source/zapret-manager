# -*- coding: utf-8 -*-
from pathlib import Path

import pytest

from core import ipset_sync, paths


def _big_list(count: int = 1010) -> str:
    lines = []
    for index in range(count):
        a, b = divmod(index, 256)
        lines.append(f"10.{a}.{b}.0/24")
    lines.append("2001:db8::/32")
    return "\n".join(lines) + "\n"


def _lists(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "zapret"
    (root / "lists").mkdir(parents=True)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(paths, "data_dir", lambda: data_dir)
    return root


def test_parse_list_accepts_and_deduplicates() -> None:
    entries = ipset_sync.parse_list(_big_list())
    assert len(entries) == 1011
    assert entries[0] == "10.0.0.0/24"
    assert "2001:db8::/32" in entries
    assert len(set(entries)) == len(entries)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<html>blocked</html>",
        "10.0.0.0/24 extra-token\n" * 1001,
        "not-a-cidr\n" * 1001,
        "10.0.0.0/24\n10.0.1.0/24\n",  # слишком мало
    ],
)
def test_parse_list_rejects_invalid(text: str) -> None:
    with pytest.raises(ipset_sync.IpSetError):
        ipset_sync.parse_list(text)


def test_apply_loaded_mode_updates_active_and_backup(tmp_path: Path, monkeypatch) -> None:
    root = _lists(tmp_path, monkeypatch)
    lists = root / "lists"
    (lists / "ipset-all.txt").write_text("1.1.1.0/24\n", encoding="utf-8")
    (lists / "ipset-all.txt.backup").write_text("1.1.1.0/24\n", encoding="utf-8")
    entries = ["2.2.2.0/24", "3.3.3.0/24", "2001:db8::/32"]
    result = ipset_sync.apply_list(root, entries)
    assert result == {
        "mode": "loaded",
        "entries": 3,
        "changed": True,
        "active_changed": True,
        "backup_changed": True,
    }
    assert (lists / "ipset-all.txt").read_text(encoding="utf-8").splitlines() == entries
    assert (lists / "ipset-all.txt.backup").read_text(encoding="utf-8").splitlines() == entries
    backups = list((tmp_path / "data" / "backup").glob("ipset-all-*.bak"))
    assert backups and "1.1.1.0/24" in backups[0].read_text(encoding="utf-8")
    # повторное применение ничего не меняет
    again = ipset_sync.apply_list(root, entries)
    assert again["changed"] is False
    assert ipset_sync.current_status(root) == {
        "mode": "loaded",
        "entries": 3,
        "backup_entries": 3,
    }


def test_apply_none_mode_keeps_placeholder_and_updates_backup(
    tmp_path: Path, monkeypatch
) -> None:
    root = _lists(tmp_path, monkeypatch)
    lists = root / "lists"
    placeholder = "203.0.113.113/32\n"
    (lists / "ipset-all.txt").write_text(placeholder, encoding="utf-8")
    entries = ["2.2.2.0/24", "3.3.3.0/24"]
    result = ipset_sync.apply_list(root, entries)
    assert result["mode"] == "none"
    assert result["changed"] is True
    assert result["active_changed"] is False
    assert (lists / "ipset-all.txt").read_text(encoding="utf-8") == placeholder
    assert (lists / "ipset-all.txt.backup").read_text(encoding="utf-8").splitlines() == entries
    status = ipset_sync.current_status(root)
    assert status == {"mode": "none", "entries": 0, "backup_entries": 2}
    again = ipset_sync.apply_list(root, entries)
    assert again["changed"] is False


def test_apply_any_mode_keeps_file_empty(tmp_path: Path, monkeypatch) -> None:
    root = _lists(tmp_path, monkeypatch)
    lists = root / "lists"
    (lists / "ipset-all.txt").write_text("", encoding="utf-8")
    entries = ["2.2.2.0/24"]
    result = ipset_sync.apply_list(root, entries)
    assert result["mode"] == "any"
    assert result["active_changed"] is False
    assert (lists / "ipset-all.txt").read_text(encoding="utf-8") == ""
    assert (lists / "ipset-all.txt.backup").read_text(encoding="utf-8").splitlines() == entries


def test_sync_uses_fetch(tmp_path: Path, monkeypatch) -> None:
    root = _lists(tmp_path, monkeypatch)
    entries = ["2.2.2.0/24", "3.3.3.0/24"]
    monkeypatch.setattr(
        ipset_sync, "fetch_list", lambda timeout=15.0, log=None: (entries, ipset_sync.RAW_URL)
    )
    result = ipset_sync.sync(root, log=lambda *_: None)
    assert result["entries"] == 2
    assert result["source"] == ipset_sync.RAW_URL
    assert result["changed"] is True
    assert result["mode"] in ("none", "loaded", "any")
