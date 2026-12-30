"""Единая модель состояния компонентов и агрегация индикаторов."""

from __future__ import annotations

from enum import Enum


class HealthState(str, Enum):
    HEALTHY = "healthy"       # подтверждённая работоспособность
    DEGRADED = "degraded"     # частичная работоспособность
    FAILED = "failed"         # подтверждённый сбой
    UNKNOWN = "unknown"       # недостаточно данных / проверка пропущена
    CHECKING = "checking"     # выполняется проверка


STATE_LABELS = {
    HealthState.HEALTHY: "работает",
    HealthState.DEGRADED: "работает частично",
    HealthState.FAILED: "недоступен",
    HealthState.UNKNOWN: "нет данных",
    HealthState.CHECKING: "проверка…",
}

# Порядок «тяжести» для агрегации.
_SEVERITY = {
    HealthState.UNKNOWN: 0,
    HealthState.CHECKING: 1,
    HealthState.HEALTHY: 2,
    HealthState.DEGRADED: 3,
    HealthState.FAILED: 4,
}


def combine(states: list[str | HealthState], required: set[str] | None = None) -> HealthState:
    """Агрегирует состояния компонентов.

    HEALTHY — все известные компоненты здоровы (и нет UNKNOWN среди required);
    DEGRADED — часть работает, часть сбоит/неизвестна;
    FAILED — все проверенные компоненты сбойные и нет ни одного HEALTHY;
    UNKNOWN — нет данных; CHECKING — идёт проверка и нет подтверждённых сбоев.
    """
    converted = [
        state if isinstance(state, HealthState) else HealthState(str(state))
        for state in states
    ]
    if not converted:
        return HealthState.UNKNOWN
    if HealthState.CHECKING in converted and not any(
        s in (HealthState.HEALTHY, HealthState.DEGRADED, HealthState.FAILED) for s in converted
    ):
        return HealthState.CHECKING
    known = [s for s in converted if s not in (HealthState.CHECKING,)]
    if not known:
        return HealthState.UNKNOWN
    healthy = [s for s in known if s == HealthState.HEALTHY]
    failed = [s for s in known if s == HealthState.FAILED]
    degraded = [s for s in known if s == HealthState.DEGRADED]
    unknown = [s for s in known if s == HealthState.UNKNOWN]
    if healthy and not failed and not degraded and not unknown:
        return HealthState.HEALTHY
    if not healthy and not degraded and failed and not unknown:
        return HealthState.FAILED
    if healthy or degraded:
        return HealthState.DEGRADED
    if failed and unknown:
        return HealthState.DEGRADED if unknown else HealthState.FAILED
    return HealthState.UNKNOWN


def worst(states: list[HealthState]) -> HealthState:
    if not states:
        return HealthState.UNKNOWN
    return max(states, key=lambda item: _SEVERITY.get(item, 0))
