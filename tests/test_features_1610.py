# -*- coding: utf-8 -*-
import socket
from pathlib import Path

import pytest

from core import conflicts, probes, selfupdate, updater
from core.winws import ProcessInfo


def test_site_error_classification() -> None:
    assert probes._classify_site_error(socket.gaierror("x"))[0] == "dns"
    assert probes._classify_site_error(TimeoutError("timed out"))[0] == "timeout"
    assert probes._classify_site_error(ConnectionResetError())[0] == "reset"
    assert probes._classify_site_error(ConnectionRefusedError())[0] == "refused"
    import ssl

    assert probes._classify_site_error(ssl.SSLError("bad"))[0] == "tls"


def test_telegram_web_and_mtproto_are_separate_groups(tmp_path: Path) -> None:
    specs = probes.build_probe_list(tmp_path, include_extra=True)
    by_name = {spec.name: spec for spec in specs}
    assert by_name["Telegram Web"].group == "telegram"
    assert by_name["Telegram MTProto"].group == "telegram_mtproto"
    assert by_name["Telegram MTProto"].url == probes.MTPROTO_TAG
    assert not by_name["Telegram MTProto"].critical


def test_missing_services_reports_split_labels() -> None:
    report = probes.Report(
        results=[
            probes.ProbeResult(
                "Telegram Web", "https://web.telegram.org", "telegram", False, True
            ),
            probes.ProbeResult(
                "Telegram MTProto", probes.MTPROTO_TAG, "telegram_mtproto", False, False
            ),
        ]
    )
    assert report.missing_services() == ["Telegram MTProto"]


def test_rust_manager_detection(monkeypatch) -> None:
    monkeypatch.setattr(
        conflicts,
        "list_processes",
        lambda: [
            ProcessInfo(10, "ZapretManagerRS.exe"),
            ProcessInfo(11, "ZapretManager.exe"),
            ProcessInfo(12, "winws2.exe"),
        ],
    )
    assert conflicts.rust_manager_pids() == [10]
    monkeypatch.setattr(
        conflicts,
        "list_processes",
        lambda: [ProcessInfo(11, "ZapretManager.exe")],
    )
    assert conflicts.rust_manager_pids() == []


def test_selfupdate_requires_sha256_digest(tmp_path: Path) -> None:
    release = selfupdate.ManagerRelease(
        tag="v9.9.9",
        page_url="https://example.invalid",
        asset_url="https://example.invalid/ZapretManager.exe",
        size=1,
        digest="",
    )
    with pytest.raises(selfupdate.SelfUpdateError):
        selfupdate._expected_sha256(release)
    with pytest.raises(selfupdate.SelfUpdateError):
        selfupdate.download(release, tmp_path / "x.exe")
    ok = selfupdate.ManagerRelease(
        tag="v9.9.9",
        page_url="https://example.invalid",
        asset_url="https://example.invalid/ZapretManager.exe",
        digest="sha256:" + "a" * 64,
    )
    assert selfupdate._expected_sha256(ok) == "a" * 64


def test_updater_release_from_api() -> None:
    release = updater._release_from_api(
        {
            "tag_name": "v1.2.3",
            "html_url": "https://example.invalid/r",
            "assets": [
                {
                    "name": "zapret-discord-youtube-1.2.3.zip",
                    "browser_download_url": "https://example.invalid/zip",
                    "size": 123,
                    "digest": "sha256:abc",
                }
            ],
        }
    )
    assert release.tag == "v1.2.3"
    assert release.zip_url == "https://example.invalid/zip"
    assert release.digest == "sha256:abc"
