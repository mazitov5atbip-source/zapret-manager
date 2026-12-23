"""Самообновление Zapret Manager через GitHub Releases."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import flowseal_fetch
from .version import APP_VERSION

OWNER = "mazitov5atbip-source"
REPO = "zapret-manager"
API_URL = f"https://api.github.com/repos/{OWNER}/{REPO}/releases/latest"
USER_AGENT = f"ZapretManager/{APP_VERSION}"


class SelfUpdateError(RuntimeError):
    pass


@dataclass(frozen=True)
class ManagerRelease:
    tag: str
    page_url: str
    asset_url: str
    size: int = 0
    digest: str = ""


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _release_from_api(data: dict) -> ManagerRelease:
    tag = str(data.get("tag_name") or "").strip()
    asset_url = ""
    size = 0
    digest = ""
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        if name.lower() == "zapretmanager.exe":
            asset_url = str(asset.get("browser_download_url") or "")
            size = int(asset.get("size") or 0)
            digest = str(asset.get("digest") or "")
            break
    if not tag or not asset_url:
        raise SelfUpdateError("В последнем релизе нет ZapretManager.exe")
    return ManagerRelease(
        tag=tag,
        page_url=str(data.get("html_url") or ""),
        asset_url=asset_url,
        size=size,
        digest=digest,
    )


def fetch_latest(timeout: float = 12.0) -> ManagerRelease:
    request = urllib.request.Request(
        API_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            raise SelfUpdateError(f"GitHub API: HTTP {exc.code}") from exc
        data = None
    except Exception:  # noqa: BLE001
        data = None
    if data is None:
        # Прямой GitHub API недоступен/лимит — пробуем через локальный WARP.
        try:
            raw, _how = flowseal_fetch.fetch_bytes(
                API_URL,
                timeout=timeout,
                max_bytes=2 * 1024 * 1024,
                accept="application/vnd.github+json",
                label="GitHub API (менеджер)",
            )
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise SelfUpdateError(f"Не удалось проверить обновления: {exc}") from exc
    return _release_from_api(data)


def can_update() -> bool:
    return bool(getattr(sys, "frozen", False))


def _expected_sha256(release: ManagerRelease) -> str:
    expected = release.digest.strip().lower()
    if expected.startswith("sha256:"):
        expected = expected[7:]
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        raise SelfUpdateError(
            "В релизе GitHub нет корректного SHA-256 для ZapretManager.exe — "
            "обновление отклонено"
        )
    return expected


def _validate_exe(
    destination: Path,
    release: ManagerRelease,
    log: Callable[[str, str], None] | None = None,
) -> None:
    size = destination.stat().st_size
    if size < 1_000_000:
        raise SelfUpdateError("скачанный exe слишком мал")
    with destination.open("rb") as handle:
        if handle.read(2) != b"MZ":
            raise SelfUpdateError("скачанный файл не является exe")
    digest = hashlib.sha256()
    with destination.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    expected = _expected_sha256(release)
    if log:
        log("INFO", f"Менеджер: SHA-256 {actual}")
    if actual != expected:
        raise SelfUpdateError("SHA-256 exe не совпадает с GitHub")
    if log:
        log("INFO", "Менеджер: SHA-256 совпадает с релизом GitHub")


def download(
    release: ManagerRelease,
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    timeout: float = 120.0,
) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    _expected_sha256(release)  # без SHA-256 в релизе обновление не качаем
    last_error: Exception | None = None
    for attempt in (1, 2):
        request = urllib.request.Request(
            release.asset_url, headers={"User-Agent": USER_AGENT}
        )
        try:
            with _opener().open(request, timeout=timeout) as response, destination.open(
                "wb"
            ) as handle:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
            _validate_exe(destination, release, log)
            return destination
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if log:
                log("WARN", f"Не удалось скачать менеджер ({attempt}/2): {exc}")
            time.sleep(1.0)
    # Прямой GitHub недоступен — пробуем через локальный WARP (usque).
    try:
        if log:
            log("INFO", "Скачивание менеджера через локальный WARP (usque)…")
            log("INFO", f"Менеджер: {release.asset_url}")
        flowseal_fetch.download_via_warp(
            release.asset_url, destination, timeout=max(30.0, min(timeout, 180.0))
        )
        _validate_exe(destination, release, log)
        return destination
    except Exception as exc:  # noqa: BLE001
        last_error = exc
        if log:
            log("WARN", f"Не удалось скачать менеджер через WARP: {exc}")
    raise SelfUpdateError(f"Не удалось скачать обновление менеджера: {last_error}")


def _clean_environment() -> dict[str, str]:
    """Убирает служебные переменные PyInstaller, иначе новый exe считает себя
    дочерним процессом старого и падает с ошибкой security validation."""
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("_PYI_") and key != "_MEIPASS2"
    }


def launch_update(new_exe: Path, target_exe: Path) -> Path:
    """Запускает скрипт, который заменит exe после выхода приложения."""
    script = Path(new_exe).parent / "zm-selfupdate.ps1"
    script.write_text(
        "param([int]$WaitPid,[int]$ParentPid,[string]$NewExe,[string]$TargetExe,[string]$LogPath)\n"
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        "function Write-Log([string]$Text) {\n"
        "  Add-Content -LiteralPath $LogPath -Value ((Get-Date -Format o) + ' ' + $Text) -Encoding utf8\n"
        "}\n"
        "try { Wait-Process -Id $WaitPid -Timeout 120 -ErrorAction SilentlyContinue } catch {}\n"
        "if ($ParentPid -gt 0 -and $ParentPid -ne $WaitPid) {\n"
        "  try { Wait-Process -Id $ParentPid -Timeout 60 -ErrorAction SilentlyContinue } catch {}\n"
        "}\n"
        "for ($i = 0; $i -lt 60; $i++) {\n"
        "  try {\n"
        "    $stream = [System.IO.File]::Open($TargetExe, 'Open', 'ReadWrite', 'None')\n"
        "    $stream.Close()\n"
        "    break\n"
        "  } catch { Start-Sleep -Milliseconds 500 }\n"
        "}\n"
        "Get-ChildItem Env: | Where-Object { $_.Name -like '_PYI_*' -or $_.Name -eq '_MEIPASS2' } | ForEach-Object {\n"
        "  Remove-Item -LiteralPath ('Env:' + $_.Name) -ErrorAction SilentlyContinue\n"
        "}\n"
        "$copied = $false\n"
        "$oldExe = Join-Path (Split-Path -Parent $TargetExe) 'ZapretManager.old.exe'\n"
        "if (Test-Path -LiteralPath $TargetExe) {\n"
        "  Copy-Item -LiteralPath $TargetExe -Destination $oldExe -Force -ErrorAction SilentlyContinue\n"
        "}\n"
        "for ($i = 0; $i -lt 30; $i++) {\n"
        "  try {\n"
        "    Copy-Item -LiteralPath $NewExe -Destination $TargetExe -Force -ErrorAction Stop\n"
        "    $copied = $true\n"
        "    break\n"
        "  } catch { Start-Sleep -Milliseconds 500 }\n"
        "}\n"
        "if ($copied) {\n"
        "  Write-Log 'update copied'\n"
        "} else {\n"
        "  Write-Log 'UPDATE FAILED: target file is still locked'\n"
        "}\n"
        "$env:PYINSTALLER_RESET_ENVIRONMENT = '1'\n"
        "$newProcess = Start-Process -FilePath $TargetExe -PassThru\n"
        "Start-Sleep -Seconds 6\n"
        "if ($copied -and $newProcess -and $newProcess.HasExited) {\n"
        "  Write-Log 'new exe exited early: rolling back'\n"
        "  if (Test-Path -LiteralPath $oldExe) {\n"
        "    Copy-Item -LiteralPath $oldExe -Destination $TargetExe -Force -ErrorAction SilentlyContinue\n"
        "    Start-Process -FilePath $TargetExe\n"
        "  }\n"
        "}\n"
        "Start-Sleep -Seconds 2\n"
        "Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue\n",
        encoding="utf-8",
    )
    log_path = Path(new_exe).parent / "selfupdate.log"
    environment = _clean_environment()
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script),
            "-WaitPid",
            str(os.getpid()),
            "-ParentPid",
            str(os.getppid()),
            "-NewExe",
            str(new_exe),
            "-TargetExe",
            str(target_exe),
            "-LogPath",
            str(log_path),
        ],
        creationflags=0x08000000,
        close_fds=True,
        env=environment,
    )
    return script


def target_executable() -> Path:
    return Path(sys.executable).resolve()
