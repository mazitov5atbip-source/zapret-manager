"""Накопительная оценка качества стратегий (24 часа / 7 / 30 дней).

Веса: 30% стабильность за 24 ч, 25% видео YouTube, 20% Discord,
10% отсутствие обрывов, 10% стабильность задержки, 5% средняя задержка.
Неизвестные показатели исключаются из расчёта с нормализацией весов.
Оценка масштабируется в 0..1000 (совместимо с прежним полем score).
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any

WEIGHTS = {
    "stability_24h": 0.30,
    "youtube_video": 0.25,
    "discord": 0.20,
    "disconnects": 0.10,
    "latency_stability": 0.10,
    "avg_latency": 0.05,
}
MAX_SAMPLES = 500
KEEP_DAYS = 30


def _parse(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _samples_after(samples: list[dict[str, Any]], cutoff: datetime) -> list[dict[str, Any]]:
    result = []
    for sample in samples:
        at = _parse(sample.get("at"))
        if at is not None and at >= cutoff:
            result.append(sample)
    return result


def prune_samples(entry: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now()
    cutoff = now - timedelta(days=KEEP_DAYS)
    samples = [
        sample
        for sample in (entry.get("samples") or [])
        if isinstance(sample, dict)
        and (_parse(sample.get("at")) or now) >= cutoff
    ]
    samples.sort(key=lambda item: str(item.get("at") or ""))
    return samples[-MAX_SAMPLES:]


def append_sample(entry: dict[str, Any], sample: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """Добавляет результат проверки к записи стратегии и пересчитывает score."""
    now = now or datetime.now()
    result = dict(entry)
    samples = prune_samples(result, now)
    record = dict(sample)
    record.setdefault("at", now.isoformat(timespec="seconds"))
    samples.append(record)
    result["samples"] = prune_samples({"samples": samples}, now)
    result["history"] = window_summary(result["samples"], now)
    score, breakdown, coverage = compute_score(result, now)
    result["score"] = score
    result["score_breakdown"] = breakdown
    result["score_coverage"] = coverage
    result["network"] = str(sample.get("network") or result.get("network") or "")
    return result


def window_summary(samples: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now()
    summary: dict[str, Any] = {}
    for label, days in (("24h", 1), ("7d", 7), ("30d", 30)):
        items = _samples_after(samples, now - timedelta(days=days))
        known = [s for s in items if isinstance(s.get("rate"), (int, float))]
        ok_items = [s for s in items if s.get("ok")]
        disconnect_count = sum(1 for s in items if s.get("disconnect"))
        summary[label] = {
            "checks": len(items),
            "successes": len(ok_items),
            "disconnects": disconnect_count,
            "rate": round(sum(float(s["rate"]) for s in known) / len(known), 4) if known else None,
        }
    return summary


def compute_score(
    entry: dict[str, Any], now: datetime | None = None
) -> tuple[int, dict[str, float | None], float]:
    """Возвращает (score 0..1000, компоненты 0..1 или None, доля известных весов)."""
    now = now or datetime.now()
    samples = prune_samples(entry, now)
    recent = _samples_after(samples, now - timedelta(hours=24))
    metrics: dict[str, float | None] = {key: None for key in WEIGHTS}

    rates = [float(s["rate"]) for s in recent if isinstance(s.get("rate"), (int, float))]
    if rates:
        metrics["stability_24h"] = _clamp(sum(rates) / len(rates))

    video = [bool(s.get("video_ok")) for s in samples if s.get("video_ok") is not None]
    if video:
        metrics["youtube_video"] = _clamp(sum(video) / len(video))

    discord = [bool(s.get("discord_ok")) for s in samples if s.get("discord_ok") is not None]
    if discord:
        metrics["discord"] = _clamp(sum(discord) / len(discord))

    if recent:
        connections = sum(1 for s in recent if s.get("ok"))
        disconnects = sum(1 for s in recent if s.get("disconnect"))
        if connections + disconnects > 0:
            metrics["disconnects"] = _clamp(connections / (connections + disconnects))

    latencies = [
        float(s["avg_ms"]) for s in samples if isinstance(s.get("avg_ms"), (int, float))
    ]
    if latencies:
        mean = sum(latencies) / len(latencies)
        if len(latencies) >= 2:
            variance = sum((value - mean) ** 2 for value in latencies) / len(latencies)
            std = math.sqrt(variance)
            metrics["latency_stability"] = _clamp(1.0 - std / max(mean, 1.0))
        else:
            metrics["latency_stability"] = 0.7
        metrics["avg_latency"] = _clamp(1.0 - (mean - 150.0) / 1500.0)

    # Fallback для старых записей без истории: используем legacy-поля.
    if not samples and isinstance(entry.get("success_rate"), (int, float)):
        metrics["stability_24h"] = _clamp(float(entry["success_rate"]))
        if isinstance(entry.get("avg_ms"), (int, float)):
            metrics["avg_latency"] = _clamp(1.0 - (float(entry["avg_ms"]) - 150.0) / 1500.0)

    weighted = 0.0
    total_weight = 0.0
    for key, weight in WEIGHTS.items():
        value = metrics.get(key)
        if value is None:
            continue
        weighted += weight * _clamp(value)
        total_weight += weight
    if total_weight <= 0:
        return 0, metrics, 0.0
    score = int(round(1000 * weighted / total_weight))
    return score, metrics, round(total_weight, 2)


def record_disconnect(entry: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    return append_sample(entry, {"ok": False, "disconnect": True, "rate": 0.0}, now)
