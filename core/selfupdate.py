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


def fetch_latest(timeout: float = 12.0) -> ManagerRelease:
    request = urllib.request.Request(
        API_URL,
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with _opener().open(request, timeout=timeout) as response:
            data = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise SelfUpdateError(f"GitHub API: HTTP {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise SelfUpdateError(f"Не удалось проверить обновления: {exc}") from exc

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


def can_update() -> bool:
    return bool(getattr(sys, "frozen", False))


def download(
    release: ManagerRelease,
    destination: Path,
    log: Callable[[str, str], None] | None = None,
    timeout: float = 120.0,
) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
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
            if log:
                log("INFO", f"Менеджер: SHA-256 {actual}")
            if release.digest:
                expected = release.digest.lower()
                if expected.startswith("sha256:"):
                    expected = expected[7:]
                if actual != expected:
                    raise SelfUpdateError("SHA-256 exe не совпадает с GitHub")
            return destination
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if log:
                log("WARN", f"Не удалось скачать менеджер ({attempt}/2): {exc}")
            time.sleep(1.0)
    raise SelfUpdateError(f"Не удалось скачать обновление менеджера: {last_error}")


def launch_update(new_exe: Path, target_exe: Path) -> Path:
    """Запускает скрипт, который заменит exe после выхода приложения."""
    script = Path(new_exe).parent / "zm-selfupdate.ps1"
    script.write_text(
        "param([int]$WaitPid,[string]$NewExe,[string]$TargetExe,[string]$LogPath)\n"
        "try { Wait-Process -Id $WaitPid -Timeout 90 -ErrorAction SilentlyContinue } catch {}\n"
        "Start-Sleep -Milliseconds 900\n"
        "try {\n"
        "  Copy-Item -LiteralPath $NewExe -Destination $TargetExe -Force -ErrorAction Stop\n"
        "  Add-Content -LiteralPath $LogPath -Value ((Get-Date -Format o) + ' update copied') -Encoding utf8\n"
        "  Start-Process -FilePath $TargetExe\n"
        "} catch {\n"
        "  Add-Content -LiteralPath $LogPath -Value ((Get-Date -Format o) + ' UPDATE FAILED: ' + $_.Exception.Message) -Encoding utf8\n"
        "  Start-Process -FilePath $TargetExe -ErrorAction SilentlyContinue\n"
        "}\n"
        "Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue\n",
        encoding="utf-8",
    )
    log_path = Path(new_exe).parent / "selfupdate.log"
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
            "-NewExe",
            str(new_exe),
            "-TargetExe",
            str(target_exe),
            "-LogPath",
            str(log_path),
        ],
        creationflags=0x08000000,
        close_fds=True,
    )
    return script


def target_executable() -> Path:
    return Path(sys.executable).resolve()
