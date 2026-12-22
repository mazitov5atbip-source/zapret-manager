# -*- coding: utf-8 -*-
import base64
import json
from pathlib import Path

import pytest

from core import flowseal_hosts, paths

SAMPLE = """# Flowseal .service/hosts
149.154.167.220 telegram.org
149.154.167.220 t.me
149.154.167.220 t.me
162.159.138.232 discord.com
162.159.138.232 cdn.discordapp.com
"""


def _hosts(tmp_path: Path, monkeypatch, content: bytes) -> Path:
    hosts = tmp_path / "hosts"
    hosts.write_bytes(content)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(flowseal_hosts, "HOSTS_PATH", hosts)
    monkeypatch.setattr(paths, "data_dir", lambda: data_dir)
    monkeypatch.setattr(flowseal_hosts.subprocess, "run", lambda *a, **k: None)
    return hosts


def test_parse_hosts_file_deduplicates_and_counts() -> None:
    entries = flowseal_hosts.parse_hosts_file(SAMPLE)
    assert entries == [
        ("149.154.167.220", "telegram.org"),
        ("149.154.167.220", "t.me"),
        ("162.159.138.232", "discord.com"),
        ("162.159.138.232", "cdn.discordapp.com"),
    ]
    counts = flowseal_hosts.count_entries(entries)
    assert counts == {"entries": 4, "telegram": 2, "discord": 2, "other": 0}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "<html><body>blocked</body></html>",
        "not-an-ip telegram.org\n162.159.138.232 discord.com",
        "149.154.167.220 telegram.org extra-token\n162.159.138.232 discord.com",
        "149.154.167.220 telegram.org",
        "162.159.138.232 discord.com",
        "999.1.1.1 telegram.org\n162.159.138.232 discord.com",
        "149.154.167.220 bad_host!\n162.159.138.232 discord.com",
    ],
)
def test_parse_rejects_invalid_sources(text: str) -> None:
    with pytest.raises(flowseal_hosts.FlowsealHostsError):
        flowseal_hosts.parse_hosts_file(text)


def test_apply_entries_writes_block_idempotently(tmp_path: Path, monkeypatch) -> None:
    hosts = _hosts(
        tmp_path,
        monkeypatch,
        b"# base\r\n127.0.0.1 localhost\r\n\r\n# ZapretManager GearUP Booster begin\r\n1.2.3.4 gearup.example\r\n# ZapretManager GearUP Booster end\r\n",
    )
    entries = flowseal_hosts.parse_hosts_file(SAMPLE)
    assert flowseal_hosts.apply_entries(entries) is True
    text = hosts.read_bytes().decode("utf-8")
    assert text.count(flowseal_hosts.BLOCK_BEGIN) == 1
    assert text.count(flowseal_hosts.BLOCK_END) == 1
    assert "149.154.167.220 t.me" in text
    assert "162.159.138.232 cdn.discordapp.com" in text
    assert "1.2.3.4 gearup.example" in text
    assert "127.0.0.1 localhost" in text
    assert flowseal_hosts.SOURCE_NOTE in text
    assert flowseal_hosts.apply_entries(entries) is False
    assert hosts.read_bytes().decode("utf-8") == text
    backups = list((tmp_path / "data" / "backup").glob("hosts-flowseal-*.bak"))
    assert len(backups) == 1


def test_apply_replaces_old_block_and_preserves_non_utf8(tmp_path: Path, monkeypatch) -> None:
    old = (
        b"# \xcf\xf0\xe8\xe2\xe5\xf2\r\n"
        b"# ZapretManager Telegram/Discord begin\r\n"
        b"1.1.1.1 old.example\r\n"
        b"# ZapretManager Telegram/Discord end\r\n"
        b"# tail\r\n"
    )
    hosts = _hosts(tmp_path, monkeypatch, old)
    entries = flowseal_hosts.parse_hosts_file(SAMPLE)
    assert flowseal_hosts.apply_entries(entries) is True
    raw = hosts.read_bytes()
    assert b"\xcf\xf0\xe8\xe2\xe5\xf2" in raw
    assert b"1.1.1.1 old.example" not in raw
    text = raw.decode("utf-8", errors="surrogateescape")
    assert text.count(flowseal_hosts.BLOCK_BEGIN) == 1
    assert "# tail" in text


def test_current_status(tmp_path: Path, monkeypatch) -> None:
    hosts = _hosts(tmp_path, monkeypatch, b"127.0.0.1 localhost\r\n")
    assert flowseal_hosts.current_status()["present"] is False
    flowseal_hosts.apply_entries(flowseal_hosts.parse_hosts_file(SAMPLE))
    status = flowseal_hosts.current_status()
    assert status == {
        "present": True,
        "entries": 4,
        "telegram": 2,
        "discord": 2,
        "other": 0,
    }
    assert hosts.read_bytes().count(flowseal_hosts.BLOCK_BEGIN.encode()) == 1


def test_decode_payload_accepts_raw_and_github_api_base64() -> None:
    assert flowseal_hosts._decode_payload(SAMPLE.encode("utf-8")) == SAMPLE
    api = json.dumps(
        {"encoding": "base64", "content": base64.b64encode(SAMPLE.encode()).decode()}
    ).encode()
    assert flowseal_hosts._decode_payload(api) == SAMPLE
    with pytest.raises(flowseal_hosts.FlowsealHostsError):
        flowseal_hosts._decode_payload(b'{"message": "Not Found"}')
    with pytest.raises(flowseal_hosts.FlowsealHostsError):
        flowseal_hosts._decode_payload(b"\xff\xfe\x00")


def test_sync_updates_hosts(monkeypatch) -> None:
    entries = flowseal_hosts.parse_hosts_file(SAMPLE)
    calls = []

    def fake_fetch(timeout=7.0, log=None):
        calls.append(timeout)
        return entries, flowseal_hosts.RAW_URL

    applied = []

    def fake_apply(items, log=None, backup=True):
        applied.append(items)
        return True

    monkeypatch.setattr(flowseal_hosts, "fetch_source", fake_fetch)
    monkeypatch.setattr(flowseal_hosts, "apply_entries", fake_apply)
    result = flowseal_hosts.sync(log=lambda *_: None)
    assert calls == [7.0]
    assert applied == [entries]
    assert result["changed"] is True
    assert result["source"] == flowseal_hosts.RAW_URL
    assert result["entries"] == 4
    assert result["telegram"] == 2 and result["discord"] == 2
