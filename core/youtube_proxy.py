"""YouTube через Cloudflare WARP (warp-cli, режим proxy).

Только YouTube/Google-домены направляются в локальный SOCKS5 WARP через
PAC-файл и политику браузеров; остальной трафик идёт напрямую.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

CREATE_NO_WINDOW = 0x08000000
DEFAULT_PORT = 40000

# Домены, которые идут через WARP-прокси.
YOUTUBE_DOMAINS: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
    "youtube-nocookie.com",
    "youtubekids.com",
    "youtube.googleapis.com",
    "youtubei.googleapis.com",
    "youtubeembeddedplayer.googleapis.com",
    "youtube-ui.l.google.com",
    "wide-youtube.l.google.com",
    "yt-video-upload.l.google.com",
    "ytimg.l.google.com",
    "yt3.ggpht.com",
    "yt4.ggpht.com",
    "yt3.googleusercontent.com",
)

WARP_CLI_CANDIDATES: tuple[str, ...] = (
    r"C:\Program Files\Cloudflare\Cloudflare WARP\warp-cli.exe",
    r"C:\Program Files (x86)\Cloudflare\Cloudflare WARP\warp-cli.exe",
    r"C:\Program Files\Cloudflare\WARP\warp-cli.exe",
)

# Ключи политик Chromium-браузеров (тот же набор, что у Force TCP).
_POLICY_KEYS: dict[str, str] = {
    "Chrome": r"SOFTWARE\Policies\Google\Chrome",
    "Edge": r"SOFTWARE\Policies\Microsoft\Edge",
    "Brave": r"SOFTWARE\Policies\BraveSoftware\Brave",
    "Vivaldi": r"SOFTWARE\Policies\Vivaldi",
    "Opera": r"SOFTWARE\Policies\Opera Software\Opera",
    "Yandex": r"SOFTWARE\Policies\YandexBrowser",
}

_LOCK = threading.RLock()
_enabled = False
_port = DEFAULT_PORT
_pac_server: "PacServer | None" = None
_pac_url = ""
_previous_connected = False
_warp_touched = False

Log = Callable[[str, str], None] | None


class ProxyError(RuntimeError):
    pass


# --------------------------------------------------------------------- PAC


def build_pac(port: int = DEFAULT_PORT) -> str:
    """PAC: YouTube-домены → SOCKS5 WARP, остальное — DIRECT."""
    domains = ", ".join(f'"{domain}"' for domain in YOUTUBE_DOMAINS)
    return (
        "function FindProxyForURL(url, host) {\n"
        "  host = String(host || '').toLowerCase();\n"
        f"  var domains = [{domains}];\n"
        "  for (var i = 0; i < domains.length; i++) {\n"
        "    var d = domains[i];\n"
        "    if (host === d || dnsDomainIs(host, '.' + d)) {\n"
        f'      return "SOCKS5 127.0.0.1:{int(port)}";\n'
        "    }\n"
        "  }\n"
        '  return "DIRECT";\n'
        "}\n"
    )


def policy_value(pac_url: str) -> str:
    """JSON для политики ProxySettings (ProxyMode=pac_script)."""
    return json.dumps(
        {"ProxyMode": "pac_script", "ProxyPacUrl": pac_url},
        separators=(",", ":"),
    )


def _is_our_policy(value: str) -> bool:
    text = str(value or "")
    return (
        '"ProxyMode"' in text
        and "pac_script" in text
        and "ProxyPacUrl" in text
        and "127.0.0.1" in text
    )


# --------------------------------------------------------------- PAC server


class _PacHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path not in ("/proxy.pac", "/youtube.pac", "/pac"):
            self.send_response(404)
            self.end_headers()
            return
        body = str(getattr(self.server, "pac_text", "")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class PacServer:
    def __init__(self, pac_text: str) -> None:
        self.pac_text = pac_text
        self.httpd: http.server.ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""

    def start(self) -> str:
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PacHandler)
        self.httpd.daemon_threads = True
        self.httpd.pac_text = self.pac_text  # type: ignore[attr-defined]
        port = int(self.httpd.server_address[1])
        self.url = f"http://127.0.0.1:{port}/proxy.pac"
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, name="zm-pac-server", daemon=True
        )
        self.thread.start()
        return self.url

    def stop(self) -> None:
        httpd = self.httpd
        self.httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:  # noqa: BLE001
                pass
            try:
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------- WARP client


def find_warp_cli() -> Path | None:
    for candidate in WARP_CLI_CANDIDATES:
        path = Path(candidate)
        if path.is_file():
            return path
    found = shutil.which("warp-cli")
    return Path(found) if found else None


def is_installed() -> bool:
    return find_warp_cli() is not None


def _run_warp(args: list[str], timeout: float = 20.0) -> tuple[int, str]:
    cli = find_warp_cli()
    if cli is None:
        return 127, "warp-cli не найден"
    try:
        completed = subprocess.run(
            [str(cli), *args],
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        output = ((completed.stdout or b"") + (completed.stderr or b"")).decode(
            "utf-8", errors="replace"
        )
        return completed.returncode, output.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def _run_warp_tos(args: list[str], timeout: float = 20.0) -> tuple[int, str]:
    code, output = _run_warp(args, timeout=timeout)
    if code != 0 and "accept" in output.lower() and "terms" in output.lower():
        code, output = _run_warp(["--accept-tos", *args], timeout=timeout)
    return code, output


def warp_status_text() -> str:
    code, output = _run_warp(["status"])
    return output if code == 0 else f"{output}".strip()


def _status_connected(status: str) -> bool:
    lower = status.lower()
    return "connected" in lower and "disconnected" not in lower and "connecting" not in lower


def _status_problem(status: str) -> str:
    lower = status.lower()
    if "registration missing" in lower or "not registered" in lower:
        return "WARP не зарегистрирован. Запустите Cloudflare WARP один раз и подключитесь, затем повторите."
    if "unable to connect" in lower or "daemon" in lower or "service" in lower and "not" in lower:
        return "Служба WARP не запущена. Запустите клиент Cloudflare WARP."
    if "terms" in lower and "accept" in lower:
        return "Нужно принять условия Cloudflare WARP в официальном клиенте."
    return status.strip()[:200] or "WARP недоступен"


def _start_warp_service() -> None:
    try:
        subprocess.run(
            ["sc", "start", "warp-svc"],
            capture_output=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    time.sleep(2.0)


def _ensure_warp_running(log: Log = None) -> tuple[bool, str]:
    status = warp_status_text()
    problem = _status_problem(status)
    if "Служба WARP не запущена" in problem:
        _start_warp_service()
        status = warp_status_text()
        problem = _status_problem(status)
    if "не зарегистрирован" in problem or "условия" in problem:
        return False, problem
    if "Служба WARP не запущена" in problem or "недоступен" in problem:
        return False, problem
    return True, status


# --------------------------------------------------------------- SOCKS5 probe


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = b""
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            return b""
        buf += chunk
    return buf


def _socks5_connect(
    proxy_port: int, host: str, dest_port: int, timeout: float
) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        sock.sendall(b"\x05\x01\x00")
        if _recv_exact(sock, 2) != b"\x05\x00":
            raise OSError("SOCKS5: приветствие отклонено")
        host_bytes = host.encode("idna")
        sock.sendall(
            b"\x05\x01\x00\x03"
            + bytes([len(host_bytes)])
            + host_bytes
            + int(dest_port).to_bytes(2, "big")
        )
        head = _recv_exact(sock, 4)
        if len(head) < 4 or head[0] != 5 or head[1] != 0:
            raise OSError("SOCKS5: CONNECT отклонён")
        atyp = head[3]
        if atyp == 1:
            _recv_exact(sock, 4 + 2)
        elif atyp == 3:
            length = _recv_exact(sock, 1)
            if not length:
                raise OSError("SOCKS5: обрыв ответа")
            _recv_exact(sock, length[0] + 2)
        elif atyp == 4:
            _recv_exact(sock, 16 + 2)
        else:
            raise OSError("SOCKS5: неизвестный тип адреса")
        return sock
    except Exception:
        try:
            sock.close()
        except OSError:
            pass
        raise


def probe(port: int | None = None, timeout: float = 8.0) -> bool:
    """Проверяет, что через локальный SOCKS5 WARP открывается YouTube (TLS)."""
    target_port = int(port or _port or DEFAULT_PORT)
    try:
        sock = _socks5_connect(target_port, "www.youtube.com", 443, timeout)
    except Exception:  # noqa: BLE001
        return False
    try:
        context = ssl.create_default_context()
        with context.wrap_socket(sock, server_hostname="www.youtube.com") as tls:
            tls.sendall(
                b"HEAD /generate_204 HTTP/1.1\r\n"
                b"Host: www.youtube.com\r\nConnection: close\r\n\r\n"
            )
            data = tls.recv(64)
            return data.startswith(b"HTTP/")
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


# ----------------------------------------------------------- browser policies


def _backup_path() -> Path:
    from . import paths

    return paths.app_dir() / "youtube_proxy_policies.json"


def _state_path() -> Path:
    from . import paths

    return paths.app_dir() / "youtube_proxy_warp.json"


def _save_state() -> None:
    try:
        path = _state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"touched": True, "previous_connected": bool(_previous_connected)}
            ),
            encoding="utf-8",
        )
    except OSError:
        pass


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _clear_state() -> None:
    try:
        path = _state_path()
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _load_backup() -> dict[str, str]:
    path = _backup_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items() if isinstance(value, str)}


def _save_backup(data: dict[str, str]) -> None:
    path = _backup_path()
    try:
        if data:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        elif path.exists():
            path.unlink()
    except OSError:
        pass


def apply_browser_policies(pac_url: str, log: Log = None) -> list[str]:
    """Ставит ProxySettings (PAC) для установленных Chromium-браузеров."""
    try:
        import winreg
    except ImportError:
        return []
    from . import quic_block

    value = policy_value(pac_url)
    backup = _load_backup()
    applied: list[str] = []
    for name, key in _POLICY_KEYS.items():
        if not quic_block._installed(name):  # noqa: SLF001
            continue
        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE,
                key,
                0,
                winreg.KEY_READ | winreg.KEY_SET_VALUE,
            ) as handle:
                try:
                    existing, _kind = winreg.QueryValueEx(handle, "ProxySettings")
                except FileNotFoundError:
                    existing = None
                if existing and not _is_our_policy(existing):
                    backup.setdefault(key, existing)
                winreg.SetValueEx(handle, "ProxySettings", 0, winreg.REG_SZ, value)
                applied.append(name)
        except OSError as exc:
            if log:
                log("WARN", f"YouTube WARP: политика {name} не применена: {exc}")
    _save_backup(backup)
    return applied


def restore_browser_policies(log: Log = None) -> None:
    """Снимает наш PAC и возвращает прежние ProxySettings, если они были."""
    try:
        import winreg
    except ImportError:
        return
    backup = _load_backup()
    for key in _POLICY_KEYS.values():
        try:
            if key in backup:
                with winreg.CreateKeyEx(
                    winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_SET_VALUE
                ) as handle:
                    winreg.SetValueEx(
                        handle, "ProxySettings", 0, winreg.REG_SZ, backup[key]
                    )
                continue
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE
            ) as handle:
                try:
                    existing, _kind = winreg.QueryValueEx(handle, "ProxySettings")
                except FileNotFoundError:
                    continue
                if _is_our_policy(existing):
                    winreg.DeleteValue(handle, "ProxySettings")
        except FileNotFoundError:
            continue
        except OSError as exc:
            if log:
                log("DEBUG", f"YouTube WARP: не удалось снять политику: {exc}")
    _save_backup({})


def cleanup_stale(log: Log = None) -> None:
    """Убирает оставшиеся после сбоя политики PAC и режим proxy WARP."""
    restore_browser_policies(log)
    try:
        _warp_disable(log)
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------- enable/disable


def _warp_enable(port: int, log: Log = None) -> tuple[bool, str]:
    global _previous_connected, _warp_touched

    ok, status = _ensure_warp_running(log)
    if not ok:
        return False, status

    _previous_connected = _status_connected(status)

    code, output = _run_warp_tos(["mode", "proxy"])
    if code != 0:
        return False, f"warp-cli mode proxy: {output[:160] or 'ошибка'}"
    _warp_touched = True
    _save_state()

    code, output = _run_warp(["proxy", "port", str(int(port))])
    if code != 0 and log:
        log("DEBUG", f"YouTube WARP: не удалось задать порт {port}: {output[:120]}")

    code, output = _run_warp(["connect"])
    if code != 0:
        return False, f"warp-cli connect: {output[:160] or 'ошибка'}"

    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        status = warp_status_text()
        if _status_connected(status):
            break
        time.sleep(0.5)
    else:
        return False, "WARP не перешёл в состояние Connected"

    # Ждём, пока локальный SOCKS5 начнёт отвечать и пропустит YouTube.
    probe_deadline = time.monotonic() + 10.0
    while time.monotonic() < probe_deadline:
        if probe(port, timeout=5.0):
            return True, f"WARP подключён, SOCKS5 127.0.0.1:{int(port)}"
        time.sleep(0.5)
    return False, "WARP подключён, но локальный SOCKS5 не пропускает YouTube"


def _warp_disable(log: Log = None) -> None:
    global _warp_touched, _previous_connected
    if not _warp_touched:
        state = _load_state()
        if not state:
            return
        _previous_connected = bool(state.get("previous_connected"))
        _warp_touched = True
    _warp_touched = False
    _run_warp_tos(["mode", "warp"])
    if _previous_connected:
        _run_warp(["connect"])
    else:
        _run_warp(["disconnect"])
    _clear_state()


def _warp_proxy_port(port: int) -> int:
    return int(port or DEFAULT_PORT)


def activate(port: int = DEFAULT_PORT, log: Log = None) -> dict[str, Any]:
    """Включает WARP-прокси для YouTube: WARP → PAC → политики браузеров."""
    global _enabled, _port, _pac_server, _pac_url

    with _LOCK:
        if _enabled:
            return {
                "ok": True,
                "available": True,
                "enabled": True,
                "port": _port,
                "proxy_ok": True,
                "message": "Уже включено",
            }
        if not is_installed():
            return {
                "ok": False,
                "available": False,
                "enabled": False,
                "port": int(port),
                "proxy_ok": False,
                "message": "Cloudflare WARP не установлен",
            }

        # На случай прошлого сбоя: вернуть прежние политики перед установкой.
        restore_browser_policies(log)

        ok, message = _warp_enable(port, log)
        if not ok:
            _warp_disable(log)
            restore_browser_policies(log)
            return {
                "ok": False,
                "available": True,
                "enabled": False,
                "port": int(port),
                "proxy_ok": False,
                "message": message,
            }

        server = PacServer(build_pac(port))
        try:
            url = server.start()
            applied = apply_browser_policies(url, log)
        except Exception as exc:  # noqa: BLE001
            server.stop()
            _warp_disable(log)
            restore_browser_policies(log)
            return {
                "ok": False,
                "available": True,
                "enabled": False,
                "port": int(port),
                "proxy_ok": False,
                "message": f"Не удалось включить PAC/политику: {exc}",
            }

        _pac_server = server
        _pac_url = url
        _port = _warp_proxy_port(port)
        _enabled = True
        if log:
            log(
                "INFO",
                f"YouTube WARP: PAC {url}, браузеры: {', '.join(applied) or 'не найдены'}",
            )
        return {
            "ok": True,
            "available": True,
            "enabled": True,
            "port": _port,
            "proxy_ok": True,
            "message": "YouTube идёт через WARP. Перезапустите браузер, если он был открыт.",
        }


def deactivate(log: Log = None) -> None:
    """Выключает прокси: снимает политики, останавливает PAC, возвращает WARP."""
    global _enabled, _pac_server, _pac_url

    with _LOCK:
        server = _pac_server
        _pac_server = None
        _pac_url = ""
        if server is not None:
            server.stop()
        restore_browser_policies(log)
        _warp_disable(log)
        _enabled = False


def is_active() -> bool:
    return bool(_enabled)


def status() -> dict[str, Any]:
    with _LOCK:
        return {
            "available": is_installed(),
            "enabled": bool(_enabled),
            "port": int(_port),
            "proxy_ok": bool(_enabled),
            "pac_url": _pac_url,
            "message": "",
        }
