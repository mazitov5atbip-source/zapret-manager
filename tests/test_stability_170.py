# -*- coding: utf-8 -*-
from pathlib import Path
from types import SimpleNamespace

import pytest
import urllib.error

from core import activity, config as config_mod, health, probes, rating, updater, youtube
from core.config import Config
from core.controller import Controller
from core.health import HealthState


def _report(results: list[probes.ProbeResult]) -> probes.Report:
    return probes.Report(results=results)


def _fake_controller(telegram_proxy: str = "") -> SimpleNamespace:
    ctrl = SimpleNamespace(
        _components={},
        config=SimpleNamespace(telegram_proxy=telegram_proxy),
        SERVICE_GROUPS=Controller.SERVICE_GROUPS,
        REQUIRED_COMPONENTS=Controller.REQUIRED_COMPONENTS,
    )
    ctrl._ingest_report = lambda report: Controller._ingest_report(ctrl, report)
    ctrl._service_states = lambda: Controller._service_states(ctrl)
    return ctrl


def test_health_combine_states() -> None:
    H, D, F, U, C = (
        HealthState.HEALTHY, HealthState.DEGRADED, HealthState.FAILED,
        HealthState.UNKNOWN, HealthState.CHECKING,
    )
    assert health.combine([H, H]) == H
    assert health.combine([H, F]) == D
    assert health.combine([F, F]) == F
    assert health.combine([U, U]) == U
    assert health.combine([C, C]) == C
    assert health.combine([C, H]) == H


def test_skipped_probe_is_not_success() -> None:
    result = probes.ProbeResult(
        "Discord API", "https://discord.com/api/v10/gateway", "discord", True,
        False, state=HealthState.UNKNOWN.value, error="проверка пропущена",
    )
    assert not result.ok
    assert result.state == "unknown"
    rep = _report(
        [
            result,
            probes.ProbeResult("YouTube", "u", "youtube", True, True),
        ]
    )
    assert rep.succeeded == 1
    assert rep.total == 2
    assert len(rep.known) == 1  # unknown исключён из знаменателя
    assert rep.ok(0.6) is False  # пропущенная критичная проверка — не успех
    # ошибка получения ссылки yt-dlp/CDN не валит рабочую стратегию
    yt_unknown = _report(
        [
            probes.ProbeResult("Discord API", "u", "discord", True, True),
            probes.ProbeResult("YouTube", "u", "youtube", True, True),
            probes.ProbeResult(
                "YouTube Video Data", probes.VIDEO_DATA_TAG, "youtube", True, False,
                state=HealthState.UNKNOWN.value, error="yt-dlp: Sign in required",
            ),
        ]
    )
    assert yt_unknown.ok(0.6) is True
    assert yt_unknown.succeeded == 2  # пропуск не засчитан успехом


def test_youtube_ytdlp_error_is_unknown_not_failure(monkeypatch) -> None:
    monkeypatch.setattr(youtube, "prepare", lambda timeout=8.0: "")
    monkeypatch.setattr(youtube, "_last_error", "ERROR: Sign in required")
    media = youtube.check_media(timeout=3, segments=1)
    assert media.ok is False
    assert media.state == "unknown"
    assert media.error_code == "yt-dlp"
    ok, ms, error, size = youtube.check_download(timeout=3)
    assert ok is False and ms is None and "yt-dlp" in error and size == 0


def test_youtube_media_download_and_failure_states(monkeypatch) -> None:
    monkeypatch.setattr(youtube, "prepare", lambda timeout=8.0: "https://cdn.example/video")
    monkeypatch.setattr(
        youtube, "_download_segment",
        lambda url, start, length, timeout: (1, 120, length, 0.5),
    )
    media = youtube.check_media(timeout=3, segments=1)
    assert media.ok and media.state == "healthy"
    assert media.ttfb_ms == 120 and media.bytes == youtube.CHUNK_SIZE

    monkeypatch.setattr(
        youtube, "_download_segment",
        lambda url, start, length, timeout: (_ for _ in ()).throw(TimeoutError("timed out")),
    )
    failed = youtube.check_media(timeout=3, segments=1)
    assert not failed.ok and failed.state == "failed" and failed.error_code == "timeout"

    # 3 фрагмента: первый успешен, второй сбой -> DEGRADED
    calls = {"n": 0}
    def partial(url, start, length, timeout):
        calls["n"] += 1
        if start == 0:
            return (1, 100, length, 0.4)
        raise TimeoutError("timed out")
    monkeypatch.setattr(youtube, "_download_segment", partial)
    degraded = youtube.check_media(timeout=3, segments=3, segment_size=50_000)
    assert degraded.state == "degraded" and degraded.segments_ok == 1


def test_youtube_http_403_410_429_5xx_classified() -> None:
    def herr(code: int) -> urllib.error.HTTPError:
        return urllib.error.HTTPError("https://x", code, "err", {}, None)

    assert youtube._classify_exc(herr(403))[1] == "http403"
    assert youtube._classify_exc(herr(410))[1] == "http410"
    assert youtube._classify_exc(herr(429))[1] == "http429"
    assert youtube._classify_exc(herr(503))[1] == "http5xx"
    class WinErr(ConnectionResetError):
        winerror = 10054
    assert youtube._classify_exc(WinErr())[1] == "reset"


def test_discord_api_ok_but_ws_failed_is_degraded(monkeypatch) -> None:
    from core import discord_diag

    monkeypatch.setattr(discord_diag, "check_api", lambda timeout=6.0: {
        "state": "healthy", "ms": 10, "detail": "wss://gateway", "error": ""})
    monkeypatch.setattr(discord_diag, "check_gateway_ws", lambda timeout=6.0: {
        "state": "failed", "ms": None, "detail": "", "error": "timeout"})
    monkeypatch.setattr(discord_diag, "check_cdn_image", lambda timeout=6.0: {
        "state": "healthy", "ms": 20, "detail": "100 байт", "error": ""})
    result = discord_diag.check_discord(timeout=2.0)
    assert result["state"] == "degraded"
    assert result["components"]["voice"]["state"] == "unknown"
    monkeypatch.setattr(discord_diag, "check_gateway_ws", lambda timeout=6.0: {
        "state": "healthy", "ms": 15, "detail": "HELLO op=10", "error": ""})
    healthy = discord_diag.check_discord(timeout=2.0)
    assert healthy["state"] == "healthy"
    assert healthy["components"]["voice"]["state"] == "unknown"


def test_quick_report_does_not_overwrite_full_video_result() -> None:
    ctrl = _fake_controller()
    full = _report([
        probes.ProbeResult("YouTube", "u", "youtube", True, True),
        probes.ProbeResult("YouTube Video Data", probes.VIDEO_DATA_TAG, "youtube", True, False,
                           state="failed", error="reset"),
    ])
    ctrl._ingest_report(full)
    before = ctrl._service_states()["youtube"]["components"]["YouTube Video Data"]["state"]
    assert before == "failed"
    quick = _report([probes.ProbeResult("YouTube", "u", "youtube", True, True)])
    ctrl._ingest_report(quick)
    after = ctrl._service_states()["youtube"]["components"]["YouTube Video Data"]["state"]
    assert after == "failed"  # быстрая проверка не затёрла полную


def test_telegram_web_and_mtproto_components_independent() -> None:
    ctrl = _fake_controller()
    report = _report([
        probes.ProbeResult("Telegram Web", "u", "telegram", False, True),
        probes.ProbeResult("Telegram t.me", "u", "telegram", False, True),
        probes.ProbeResult("Telegram API", "u", "telegram", False, True),
        probes.ProbeResult("Telegram MTProto", probes.MTPROTO_TAG, "telegram_mtproto", False,
                           False, error="timeout"),
    ])
    ctrl._ingest_report(report)
    state = ctrl._service_states()["telegram"]
    assert state["state"] == "degraded"


def test_rating_unknown_does_not_increase_score_and_history_is_capped() -> None:
    score, metrics, coverage = rating.compute_score(
        {"samples": [{"at": "2026-12-30T10:00:00", "ok": False}]},
        now=__import__("datetime").datetime(2026, 12, 30, 11, 0, 0),
    )
    assert score == 0 and coverage == 0.0
    entry: dict = {"samples": []}
    now = __import__("datetime").datetime(2026, 12, 30, 11, 0, 0)
    for i in range(rating.MAX_SAMPLES + 15):
        entry = rating.append_sample(
            entry,
            {"ok": True, "rate": 0.95, "avg_ms": 300, "video_ok": True,
             "discord_ok": True, "at": (now - __import__("datetime").timedelta(minutes=i)).isoformat()},
            now=now,
        )
    assert len(entry["samples"]) <= rating.MAX_SAMPLES
    assert entry["score"] > 800
    for label in ("24h", "7d", "30d"):
        assert label in entry["history"]


def test_config_recovers_from_backup_when_corrupted(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = Config(path)
    config.update_settings(custom_sites=["example.com"])
    config.update_settings(rutracker=True)  # сохраняет предыдущий валидный в .bak
    path.write_text("{ broken json", encoding="utf-8")
    recovered = Config(path)
    assert recovered.recovered_from_backup is True
    assert recovered.settings.custom_sites == ["example.com"] or recovered.settings.rutracker is True


def test_updater_rejects_zip_traversal(tmp_path: Path) -> None:
    import zipfile
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../../evil.txt", "x")
    with pytest.raises(updater.UpdaterError):
        updater.extract(bad, tmp_path / "out")
    assert not (tmp_path / "evil.txt").exists()


def test_activity_manual_and_fullscreen(monkeypatch) -> None:
    status = activity.detect(manual=True)
    assert status["protected"] and any("ручная" in r for r in status["reasons"])
    monkeypatch.setattr(activity.conflicts, "is_fullscreen", lambda: True)
    monkeypatch.setattr(activity, "_discord_microphone_active", lambda: False)
    auto = activity.detect(manual=False)
    assert auto["protected"] and any("полноэкран" in r for r in auto["reasons"])


def _health_ctrl() -> SimpleNamespace:
    from types import SimpleNamespace as NS

    from core.config import Settings

    logs: list[str] = []
    recovered: list[list[str]] = []
    ctrl = NS(
        _components={},
        config=NS(telegram_proxy="", settings=Settings()),
        _service_fail_counts={},
        _confirm_at=0.0,
        _log=lambda level, msg: logs.append(f"{level}:{msg}"),
        _publish_services=lambda report=None: None,
        _trigger_recovery=lambda services: recovered.append(list(services)),
        logs=logs,
        recovered=recovered,
        SERVICE_GROUPS=Controller.SERVICE_GROUPS,
        REQUIRED_COMPONENTS=Controller.REQUIRED_COMPONENTS,
    )
    ctrl._ingest_report = lambda report: Controller._ingest_report(ctrl, report)
    ctrl._service_states = lambda: Controller._service_states(ctrl)
    return ctrl


def test_watchdog_counters_confirm_and_isolate_services() -> None:
    ctrl = _health_ctrl()
    from core.controller import Controller as C

    def report(youtube_ok: bool, discord_ok: bool = True) -> probes.Report:
        return _report([
            probes.ProbeResult("Discord API", "u", "discord", True, discord_ok,
                               state="healthy" if discord_ok else "failed"),
            probes.ProbeResult("Discord Gateway", "u", "discord", True, True),
            probes.ProbeResult("Discord CDN", "u", "discord", False, True),
            probes.ProbeResult("YouTube", "u", "youtube", True, True),
            probes.ProbeResult("YouTube Images", "u", "youtube", True, True),
            probes.ProbeResult("YouTube Video CDN", probes.VIDEO_CDN_TAG, "youtube", True, True),
            probes.ProbeResult("YouTube Video Data", probes.VIDEO_DATA_TAG, "youtube", True,
                               youtube_ok, state="healthy" if youtube_ok else "failed"),
        ])

    # один временный таймаут не запускает переключение
    assert C._process_service_health(ctrl, report(youtube_ok=False)) == []
    assert ctrl._service_fail_counts.get("youtube") == 1
    assert ctrl._confirm_at > 0
    # сбой пропал на следующей проверке — счётчик сброшен
    C._process_service_health(ctrl, report(youtube_ok=True))
    assert ctrl._service_fail_counts.get("youtube") == 0
    assert ctrl.recovered == []
    # три подтверждённых сбоя YouTube при рабочем Discord запускают восстановление только YouTube
    for _ in range(3):
        C._process_service_health(ctrl, report(youtube_ok=False))
    assert ctrl.recovered == [["youtube"]]
    assert ctrl._service_states()["discord"]["state"] == "healthy"


def test_warp_route_diagnose_reports_parts(monkeypatch) -> None:
    from core import youtube_proxy

    monkeypatch.setattr(youtube_proxy, "_enabled", True)
    monkeypatch.setattr(youtube_proxy, "_pac_url", "http://127.0.0.1:1/proxy.pac")
    monkeypatch.setattr(youtube_proxy, "probe", lambda port=None, timeout=5.0: True)
    monkeypatch.setattr(youtube_proxy, "_pac_server_ok", lambda url, timeout: True)
    monkeypatch.setattr(youtube_proxy, "_policy_applied_browsers", lambda: ["Chrome"])
    monkeypatch.setattr(youtube_proxy, "_direct_youtube_ok", lambda timeout: False)
    diag = youtube_proxy.diagnose(timeout=1.0)
    assert diag["socks_ok"] and diag["pac_ok"] and diag["direct_ok"] is False
    assert diag["state"] == "healthy" and "WARP" in diag["route"]
