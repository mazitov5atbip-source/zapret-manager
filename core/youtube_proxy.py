"""YouTube через встроенный открытый клиент usque (Cloudflare WARP, SOCKS5).

Только YouTube/Google-домены направляются в локальный SOCKS5 usque через
PAC-файл и политику браузеров; остальной трафик идёт напрямую.
usque (MIT) лежит в assets/warp/usque.exe и при первом включении
регистрирует бесплатный WARP-профиль.
"""

from __future__ import annotations

import http.server
import json
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

CREATE_NO_WINDOW = 0x08000000
DEFAULT_PORT = 40000
REGISTER_RETRY_SECONDS = 300.0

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
_proc: subprocess.Popen[bytes] | None = None
_socks_handle: Any = None
_transport = ""
_register_failed_at = 0.0
_register_error = ""

Log = Callable[[str, str], None] | None


class ProxyError(RuntimeError):
    pass


# --------------------------------------------------------------------- PAC


def build_pac(port: int = DEFAULT_PORT) -> str:
    """PAC: YouTube-домены → SOCKS5, остальное — DIRECT."""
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


# ------------------------------------------------------------- usque client


def find_usque() -> Path | None:
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / "assets" / "warp" / "usque.exe")
    from . import paths

    candidates.append(paths.app_dir() / "assets" / "warp" / "usque.exe")
    candidates.append(paths.data_dir() / "tools" / "usque" / "usque.exe")
    found = shutil.which("usque")
    if found:
        candidates.append(Path(found))
    return next((path for path in candidates if path.is_file()), None)


def is_installed() -> bool:
    return find_usque() is not None


def _config_path() -> Path:
    from . import paths

    return paths.data_dir() / "warp" / "usque-config.json"


def _state_path() -> Path:
    from . import paths

    return paths.data_dir() / "youtube_proxy_state.json"


def _usque_log_path() -> Path:
    from . import paths

    return paths.logs_dir() / "usque.log"


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        path = _state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def _clear_state() -> None:
    try:
        path = _state_path()
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _run_usque(args: list[str], timeout: float = 90.0) -> tuple[int, str]:
    exe = find_usque()
    if exe is None:
        return 127, "usque.exe не найден"
    try:
        completed = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
        )
        output = ((completed.stdout or b"") + (completed.stderr or b"")).decode(
            "utf-8", errors="replace"
        )
        return completed.returncode, output.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


def ensure_registered(log: Log = None) -> tuple[bool, str]:
    """Регистрирует бесплатный WARP-профиль usque (один раз)."""
    global _register_failed_at, _register_error

    config = _config_path()
    if config.is_file() and config.stat().st_size > 100:
        return True, "профиль WARP уже зарегистрирован"

    now = time.monotonic()
    if _register_failed_at and now - _register_failed_at < REGISTER_RETRY_SECONDS:
        return False, _register_error or "регистрация WARP не удалась ранее"

    if log:
        log("INFO", "usque: регистрация бесплатного профиля Cloudflare WARP…")
    try:
        config.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    code, output = _run_usque(
        ["-c", str(config), "register", "-a", "-n", "zapret-manager"],
        timeout=90.0,
    )
    if config.is_file() and config.stat().st_size > 100:
        _register_failed_at = 0.0
        _register_error = ""
        if log:
            log("INFO", "usque: WARP-профиль зарегистрирован")
        return True, "профиль WARP зарегистрирован"

    lower = output.lower()
    if "rate" in lower or "429" in lower or "too many" in lower:
        message = "Cloudflare ограничил регистрацию WARP (rate limit) — повторите позже"
    elif (
        "timeout" in lower
        or "deadline" in lower
        or "no such host" in lower
        or "connection" in lower
        or "network" in lower
    ):
        message = "нет связи с Cloudflare WARP для регистрации — проверьте интернет"
    else:
        tail = output.splitlines()[-1][:160] if output else f"код {code}"
        message = f"не удалось зарегистрировать WARP: {tail}"
    _register_failed_at = time.monotonic()
    _register_error = message
    return False, message


def _pid_is_usque(pid: int) -> bool:
    try:
        listed = subprocess.run(
            ["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        text = (listed.stdout or b"").decode("utf-8", errors="replace").lower()
        return "usque.exe" in text
    except (OSError, subprocess.TimeoutExpired):
        return False


def _kill_pid(pid: int) -> None:
    if not _pid_is_usque(pid):
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/PID", str(int(pid)), "/T"],
            capture_output=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _stop_orphan() -> None:
    state = _load_state()
    pid = state.get("pid")
    if isinstance(pid, int) and pid > 0:
        _kill_pid(pid)
    _clear_state()


def _start_socks(port: int, http2: bool, log: Log = None) -> subprocess.Popen[bytes]:
    global _proc, _socks_handle

    exe = find_usque()
    if exe is None:
        raise ProxyError("usque.exe не найден")
    config = _config_path()
    log_path = _usque_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if log_path.is_file() and log_path.stat().st_size > 2 * 1024 * 1024:
            log_path.unlink()
    except OSError:
        pass
    handle = open(log_path, "ab")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    handle.write(
        f"\n--- {stamp} usque socks {'http2' if http2 else 'quic'} port {port} ---\n".encode(
            "utf-8"
        )
    )
    handle.flush()
    args = [str(exe), "-c", str(config), "socks", "-b", "127.0.0.1", "-p", str(port)]
    if http2:
        args.append("--http2")
    proc = subprocess.Popen(
        args,
        stdout=handle,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        creationflags=CREATE_NO_WINDOW,
    )
    _proc = proc
    _socks_handle = handle
    _save_state(
        {
            "pid": proc.pid,
            "port": int(port),
            "transport": "http2" if http2 else "quic",
        }
    )
    return proc


def _stop_socks() -> None:
    global _proc, _socks_handle

    proc = _proc
    _proc = None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:  # noqa: BLE001
                pass
    handle = _socks_handle
    _socks_handle = None
    if handle is not None:
        try:
            handle.close()
        except OSError:
            pass
    _clear_state()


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
    """Проверяет, что через локальный SOCKS5 открывается YouTube (TLS)."""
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
            path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
            )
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
                winreg.HKEY_LOCAL_MACHINE,
                key,
                0,
                winreg.KEY_READ | winreg.KEY_SET_VALUE,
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
    """Убирает оставшиеся после сбоя политики PAC и процесс usque."""
    restore_browser_policies(log)
    try:
        if _proc is not None and _proc.poll() is None:
            _stop_socks()
        else:
            _stop_orphan()
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------- enable/disable


def _wait_ready(proc: subprocess.Popen[bytes], port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        if probe(port, timeout=4.0):
            return True
        time.sleep(0.5)
    return False


def activate(port: int = DEFAULT_PORT, log: Log = None) -> dict[str, Any]:
    """Включает WARP-прокси для YouTube: usque → PAC → политики браузеров."""
    global _enabled, _port, _pac_server, _pac_url, _transport

    with _LOCK:
        port = int(port or DEFAULT_PORT)
        if _enabled:
            return {
                "ok": True,
                "available": True,
                "enabled": True,
                "port": _port,
                "proxy_ok": True,
                "message": "Уже включено",
            }
        if find_usque() is None:
            return {
                "ok": False,
                "available": False,
                "enabled": False,
                "port": port,
                "proxy_ok": False,
                "message": "Встроенный WARP-клиент usque не найден",
            }

        # На случай прошлого сбоя: вернуть прежние политики и убрать хвосты.
        restore_browser_policies(log)
        if _proc is not None and _proc.poll() is None:
            _stop_socks()
        else:
            _stop_orphan()

        ok_reg, reg_message = ensure_registered(log)
        if not ok_reg:
            return {
                "ok": False,
                "available": True,
                "enabled": False,
                "port": port,
                "proxy_ok": False,
                "message": reg_message,
            }

        if log:
            log("INFO", f"usque: запуск WARP SOCKS5 на 127.0.0.1:{port}…")
        last_error = ""
        for http2 in (False, True):
            label = "HTTP/2" if http2 else "QUIC"
            try:
                proc = _start_socks(port, http2, log)
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                continue
            if _wait_ready(proc, port, timeout=18.0):
                _transport = "http2" if http2 else "quic"
                if log:
                    log(
                        "INFO",
                        f"usque: туннель WARP поднят ({label}), SOCKS5 127.0.0.1:{port}",
                    )
                break
            code = proc.poll()
            _stop_socks()
            last_error = f"{label}: туннель WARP не поднялся" + (
                f" (код {code})" if code is not None else ""
            )
            if log:
                if http2:
                    log("WARN", f"usque: {last_error}")
                else:
                    log("WARN", f"usque: {last_error} — пробую HTTP/2")
        else:
            restore_browser_policies(log)
            return {
                "ok": False,
                "available": True,
                "enabled": False,
                "port": port,
                "proxy_ok": False,
                "message": last_error or "usque не смог подключиться к WARP",
            }

        server = PacServer(build_pac(port))
        try:
            url = server.start()
            applied = apply_browser_policies(url, log)
        except Exception as exc:  # noqa: BLE001
            server.stop()
            _stop_socks()
            _transport = ""
            restore_browser_policies(log)
            return {
                "ok": False,
                "available": True,
                "enabled": False,
                "port": port,
                "proxy_ok": False,
                "message": f"Не удалось включить PAC/политику: {exc}",
            }

        _pac_server = server
        _pac_url = url
        _port = port
        _enabled = True
        if log:
            log(
                "INFO",
                f"YouTube WARP (usque, {_transport.upper()}): PAC {url}, "
                f"браузеры: {', '.join(applied) or 'не найдены'}",
            )
        return {
            "ok": True,
            "available": True,
            "enabled": True,
            "port": _port,
            "proxy_ok": True,
            "message": (
                f"YouTube идёт через WARP ({_transport.upper()}). "
                "Перезапустите браузер, если он был открыт."
            ),
        }


def deactivate(log: Log = None) -> None:
    """Выключает прокси: снимает политики, останавливает PAC и usque."""
    global _enabled, _pac_server, _pac_url, _transport

    with _LOCK:
        server = _pac_server
        _pac_server = None
        _pac_url = ""
        if server is not None:
            server.stop()
        restore_browser_policies(log)
        _stop_socks()
        _transport = ""
        _enabled = False


def _policy_applied_browsers() -> list[str]:
    try:
        import winreg
    except ImportError:
        return []
    from . import quic_block

    result: list[str] = []
    for name, key in _POLICY_KEYS.items():
        if not quic_block._installed(name):
            continue
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ) as handle:
                value, _kind = winreg.QueryValueEx(handle, "ProxySettings")
            if _is_our_policy(value):
                result.append(name)
        except (FileNotFoundError, OSError):
            continue
    return result


def _direct_youtube_ok(timeout: float) -> bool:
    import urllib.request

    request = urllib.request.Request(
        "https://www.youtube.com/generate_204",
        headers={"User-Agent": "Mozilla/5.0 ZapretManager"},
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(getattr(response, "status", 200)) < 500
    except Exception:  # noqa: BLE001
        return False


def _pac_server_ok(url: str, timeout: float) -> bool:
    if not url:
        return False
    import urllib.request

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as response:
            body = response.read(2048).decode("utf-8", errors="replace")
        return response.status == 200 and "FindProxyForURL" in body
    except Exception:  # noqa: BLE001
        return False


def diagnose(timeout: float = 5.0) -> dict[str, Any]:
    """Раздельная диагностика маршрутов: direct, SOCKS5, PAC, политика браузеров."""
    global _proc
    from . import health

    port = int(_port or DEFAULT_PORT)
    socks_ok = bool(probe(port, timeout=timeout))
    pac_ok = _pac_server_ok(_pac_url, timeout) if _enabled else False
    browsers = _policy_applied_browsers()
    usque_running = bool(_proc is not None and _proc.poll() is None)
    direct_ok = _direct_youtube_ok(timeout)
    if _enabled and socks_ok and pac_ok and browsers:
        route = "WARP (usque SOCKS5 + PAC)"
        state = health.HealthState.HEALTHY.value
    elif _enabled:
        route = "WARP настроен частично (проверьте usque/PAC/политику)"
        state = health.HealthState.DEGRADED.value
    else:
        route = "напрямую (WARP выключен)"
        state = health.HealthState.HEALTHY.value if direct_ok else health.HealthState.FAILED.value
    return {
        "state": state,
        "route": route,
        "direct_ok": direct_ok,
        "socks_ok": socks_ok,
        "pac_ok": pac_ok,
        "policy_applied": browsers,
        "usque_running": usque_running,
        "enabled": bool(_enabled),
        "port": port,
        "pac_url": _pac_url,
        "at": datetime.now().isoformat(timespec="seconds"),
    }


def is_active() -> bool:
    return bool(_enabled)


def status() -> dict[str, Any]:
    with _LOCK:
        return {
            "available": find_usque() is not None,
            "enabled": bool(_enabled),
            "port": int(_port),
            "proxy_ok": bool(_enabled),
            "pac_url": _pac_url,
            "transport": _transport,
            "message": "",
        }
