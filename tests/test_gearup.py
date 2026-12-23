# -*- coding: utf-8 -*-
from pathlib import Path

import ipaddress

from core import gearup


def _hosts(tmp_path: Path, monkeypatch, content: bytes) -> Path:
    path = tmp_path / "hosts"
    path.write_bytes(content)
    monkeypatch.setattr(gearup, "HOSTS_PATH", path)
    monkeypatch.setattr(gearup.subprocess, "run", lambda *a, **k: None)
    return path


def test_dns_overrides_are_unique_and_valid() -> None:
    hosts = [host for host, _ in gearup.DNS_OVERRIDES]
    assert len(hosts) == len(set(hosts))
    for host, ips in gearup.DNS_OVERRIDES:
        assert ips, host
        for ip in ips:
            ipaddress.IPv4Address(ip)
    # ключевые домены GearUP и апекс сайта
    assert "service.booster.gearupportal.com" in hosts
    assert "gearupbooster.com" in hosts
    assert "www.gearupbooster.com" in hosts


def test_apply_dns_overrides_writes_and_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    hosts = _hosts(tmp_path, monkeypatch, b"# base\r\n127.0.0.1 localhost\r\n")
    assert gearup.apply_dns_overrides() is True
    first = hosts.read_bytes().decode("utf-8")
    assert gearup.HOSTS_BEGIN in first and gearup.HOSTS_END in first
    assert "# base" in first and "127.0.0.1 localhost" in first
    for host, ips in gearup.DNS_OVERRIDES:
        for ip in ips:
            assert f"{ip} {host}" in first
    assert gearup.apply_dns_overrides() is False
    assert hosts.read_bytes().decode("utf-8") == first


def test_apply_replaces_old_block(tmp_path: Path, monkeypatch) -> None:
    old = (
        b"127.0.0.1 localhost\r\n\r\n"
        b"# ZapretManager GearUP Booster begin\r\n"
        b"23.73.2.92 service.booster.gearupportal.com\r\n"
        b"# ZapretManager GearUP Booster end\r\n"
    )
    hosts = _hosts(tmp_path, monkeypatch, old)
    assert gearup.apply_dns_overrides() is True
    text = hosts.read_bytes().decode("utf-8")
    assert "23.73.2.92" not in text
    assert text.count(gearup.HOSTS_BEGIN) == 1
    assert "127.0.0.1 localhost" in text


def test_apply_preserves_non_utf8_bytes(tmp_path: Path, monkeypatch) -> None:
    legacy = b"# \xcf\xf0\xe8\xe2\xe5\xf2\r\n127.0.0.1 localhost\r\n"
    hosts = _hosts(tmp_path, monkeypatch, legacy)
    assert gearup.apply_dns_overrides() is True
    raw = hosts.read_bytes()
    assert b"\xcf\xf0\xe8\xe2\xe5\xf2" in raw
    assert gearup.HOSTS_BEGIN.encode() in raw


def test_remove_dns_overrides(tmp_path: Path, monkeypatch) -> None:
    hosts = _hosts(tmp_path, monkeypatch, b"# base\r\n127.0.0.1 localhost\r\n")
    assert gearup.remove_dns_overrides() is False
    gearup.apply_dns_overrides()
    assert gearup.remove_dns_overrides() is True
    text = hosts.read_bytes().decode("utf-8")
    assert gearup.HOSTS_BEGIN not in text
    assert "# base" in text and "127.0.0.1 localhost" in text
    assert gearup.remove_dns_overrides() is False


def test_gearup_domain_guard() -> None:
    for domain in (
        "gearupbooster.com",
        "www.gearupbooster.com",
        "service.booster.gearupportal.com",
        "sentry.guinfra.com",
    ):
        assert gearup.is_gearup_domain(domain), domain
    for domain in ("example.com", "notgearupbooster.com", "twitch.tv", ""):
        assert not gearup.is_gearup_domain(domain), domain


def test_gearup_network_drivers_shape() -> None:
    drivers = gearup.network_drivers()
    assert isinstance(drivers, list)
    for item in drivers:
        assert set(item) == {"name", "state", "path"}
        assert item["state"] in ("running", "stopped", "installed")
