"""Управление процессом bin/winws.exe (запуск, остановка, диагностика)."""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .strategies import Strategy

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

SERVICE_STOPPED = 1
SERVICE_RUNNING = 4

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


@dataclass
class ProcessInfo:
    pid: int
    name: str


class _SERVICE_STATUS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
    ]


def service_state(name: str) -> int | None:
    """Состояние службы Windows без разбора локализованного текста sc.exe."""
    advapi32 = ctypes.windll.advapi32
    advapi32.OpenSCManagerW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    ]
    advapi32.OpenSCManagerW.restype = wintypes.HANDLE
    advapi32.OpenServiceW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, wintypes.DWORD]
    advapi32.OpenServiceW.restype = wintypes.HANDLE
    advapi32.QueryServiceStatus.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_SERVICE_STATUS),
    ]
    advapi32.QueryServiceStatus.restype = wintypes.BOOL
    advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]

    manager = advapi32.OpenSCManagerW(None, None, 0x0001)  # SC_MANAGER_CONNECT
    if not manager:
        return None
    try:
        service = advapi32.OpenServiceW(manager, name, 0x0004)  # QUERY_STATUS
        if not service:
            return None
        try:
            status = _SERVICE_STATUS()
            if not advapi32.QueryServiceStatus(service, ctypes.byref(status)):
                return None
            return int(status.dwCurrentState)
        finally:
            advapi32.CloseServiceHandle(service)
    finally:
        advapi32.CloseServiceHandle(manager)


class WinwsError(RuntimeError):
    def __init__(self, message: str, tail: str = "") -> None:
        super().__init__(message)
        self.tail = tail


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def list_processes() -> list[ProcessInfo]:
    """Список процессов через Toolhelp API (без psutil и без окон консоли)."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        return []

    entries: list[ProcessInfo] = []
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return []
        while True:
            entries.append(ProcessInfo(pid=int(entry.th32ProcessID), name=entry.szExeFile))
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snapshot)
    return entries


def winws_pids() -> list[int]:
    return [
        item.pid
        for item in list_processes()
        if item.name.lower() in ("winws.exe", "winws", "winws2.exe", "winws2")
    ]


def _run_hidden(command: list[str], timeout: float = 15.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        output = (completed.stdout or b"") + (completed.stderr or b"")
        text = output.decode("cp866", errors="replace")
        return completed.returncode, text
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)


class WinwsManager:
    """Все операции с winws.exe сериализованы внутренним lock."""

    def __init__(self, root: Path, logs_dir: Path, log: Callable[[str, str], None]) -> None:
        self.root = root
        self.logs_dir = logs_dir
        self._log = log
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_file = None
        self._current: Strategy | None = None
        self._log_path: Path | None = None
        self._service_checked = False
        self._closed = False
        self._job = None
        self._pid_file = logs_dir / "winws.pid"

    # ------------------------------------------------------------------ paths
    @property
    def last_log_path(self) -> Path | None:
        return self._log_path

    @property
    def exe(self) -> Path:
        for name in ("winws.exe", "winws2.exe"):
            candidate = self.root / "bin" / name
            if candidate.is_file():
                return candidate
        return self.root / "bin" / "winws.exe"

    @property
    def bin_dir(self) -> Path:
        return self.root / "bin"

    @property
    def current(self) -> Strategy | None:
        return self._current

    @property
    def pid(self) -> int | None:
        proc = self._proc
        return proc.pid if proc and proc.poll() is None else None

    # --------------------------------------------------------------- helpers
    def _ensure_user_lists(self) -> None:
        """Повторяет :load_user_lists из service.bat — winws не стартует без файлов."""
        lists = self.root / "lists"
        try:
            lists.mkdir(parents=True, exist_ok=True)
            defaults = {
                "ipset-exclude-user.txt": "203.0.113.113/32\n",
                "list-general-user.txt": "# Never leave this file empty\ndomain.example.abc\n",
                "list-exclude-user.txt": "domain.example.abc\n",
            }
            for name, content in defaults.items():
                path = lists / name
                if not path.exists():
                    path.write_text(content, encoding="utf-8", newline="\n")
                    self._log("INFO", f"Создан отсутствующий список: {name}")
        except OSError as exc:
            self._log("WARN", f"Не удалось подготовить папку lists: {exc}")

    def stop_conflicting_service(self) -> None:
        """Останавливает Windows-службу zapret, если она установлена и запущена."""
        if self._service_checked:
            return
        self._service_checked = True
        state = service_state("zapret")
        if state is None:
            return
        if state != SERVICE_RUNNING:
            return
        self._log("WARN", "Обнаружена служба zapret — останавливаю, чтобы избежать конфликта WinDivert")
        _run_hidden(["sc", "stop", "zapret"], timeout=25)
        for _ in range(40):
            time.sleep(0.25)
            if service_state("zapret") in (None, SERVICE_STOPPED):
                self._log("INFO", "Служба zapret остановлена")
                return
        self._log("WARN", "Служба zapret всё ещё в состоянии RUNNING")

    def reset_service_check(self) -> None:
        self._service_checked = False

    # ------------------------------------------------------------- lifecycle
    def _recorded_pid(self) -> int | None:
        try:
            text = self._pid_file.read_text(encoding="utf-8", errors="replace").strip()
            pid = int(text)
            return pid if pid > 0 else None
        except (OSError, ValueError):
            return None

    def _write_pid_file(self, pid: int) -> None:
        try:
            self._pid_file.parent.mkdir(parents=True, exist_ok=True)
            self._pid_file.write_text(str(int(pid)), encoding="utf-8")
        except OSError:
            pass

    def _clear_pid_file(self) -> None:
        try:
            self._pid_file.unlink(missing_ok=True)
        except OSError:
            pass

    def _kill_pid(self, pid: int, label: str) -> bool:
        if pid <= 0 or pid == os.getpid():
            return False
        try:
            completed = subprocess.run(
                ["taskkill", "/F", "/PID", str(pid), "/T"],
                capture_output=True,
                timeout=10,
                creationflags=CREATE_NO_WINDOW,
            )
            return completed.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def kill_all(self, reason: str = "") -> bool:
        """Завершает только собственные процессы winws (по Popen PID и pid-файлу).

        Не убивает посторонние одноимённые процессы (другой менеджер/служба).
        """
        with self._lock:
            self._terminate_own()
            orphan = self._recorded_pid()
            if orphan is not None:
                processes = {item.pid: item.name.lower() for item in list_processes()}
                name = processes.get(orphan, "")
                if name in ("winws.exe", "winws2.exe"):
                    suffix = f" ({reason})" if reason else ""
                    self._log("INFO", f"Завершаю свой winws.exe PID {orphan}{suffix}")
                    self._kill_pid(orphan, "winws")
                self._clear_pid_file()
            return True

    def _terminate_own(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        self._proc = None
        self._current = None
        self._clear_pid_file()
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    def stop(self) -> None:
        with self._lock:
            self.kill_all("остановка")

    def close(self) -> None:
        """Запрещает новые запуски и завершает только собственный winws.exe."""
        with self._lock:
            self._closed = True
            self._terminate_own()
            self._close_job()
            self.kill_all("закрытие приложения")

    def is_running(self) -> bool:
        proc = self._proc
        return proc is not None and proc.poll() is None

    def any_running(self) -> bool:
        return bool(winws_pids())

    # ------------------------------------------------------------------- job
    def _ensure_job(self):
        if self._job:
            return self._job
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            kernel32.CloseHandle(job)
            return None
        self._job = job
        return job

    def _assign_job(self, process: subprocess.Popen[bytes]) -> None:
        job = self._ensure_job()
        if not job:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        if not kernel32.AssignProcessToJobObject(
            job, wintypes.HANDLE(int(process._handle))
        ):
            self._log(
                "DEBUG",
                "Job Object: winws.exe не привязан "
                f"(код {ctypes.get_last_error()}); при падении приложения процесс может остаться",
            )

    def _close_job(self) -> None:
        if not self._job:
            return
        try:
            ctypes.windll.kernel32.CloseHandle(self._job)
        except Exception:  # noqa: BLE001
            pass
        self._job = None

    # ------------------------------------------------------------------ start
    def start(self, strategy: Strategy) -> None:
        with self._lock:
            if self._closed:
                raise WinwsError("Приложение завершается — запуск winws.exe отменён")
            executable = self.bin_dir / strategy.exe_name
            if not executable.is_file():
                executable = self.exe
            if not executable.is_file():
                raise WinwsError(f"Не найден {executable}")
            if not self.bin_dir.is_dir():
                raise WinwsError(f"Не найдена папка {self.bin_dir}")

            self.kill_all("перед запуском")
            self._ensure_user_lists()
            self.stop_conflicting_service()

            timestamp = time.strftime("%Y%m%d-%H%M%S")
            safe_name = "".join(
                ch if ch.isalnum() or ch in "-_" else "_" for ch in strategy.name
            )[:40]
            self._log_path = self.logs_dir / f"winws-{timestamp}-{safe_name}.log"

            try:
                self._log_file = open(self._log_path, "ab", buffering=0)  # noqa: SIM115
            except OSError as exc:
                raise WinwsError(f"Не удалось открыть лог winws: {exc}") from exc

            command = [str(executable), *strategy.args]
            self._log("INFO", f"Запуск стратегии «{strategy.name}»: {executable}")
            self._log("DEBUG", "Команда: " + subprocess.list2cmdline(command))
            try:
                self._proc = subprocess.Popen(
                    command,
                    cwd=str(self.bin_dir),
                    stdin=subprocess.DEVNULL,
                    stdout=self._log_file,
                    stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                    close_fds=True,
                )
            except OSError as exc:
                self._close_log()
                raise WinwsError(f"Не удалось запустить winws.exe: {exc}") from exc

            self._current = strategy
            self._write_pid_file(self._proc.pid)
            self._assign_job(self._proc)
            self._log(
                "DEBUG",
                f"winws.exe PID {self._proc.pid}, лог: {self._log_path.name}",
            )

    def _close_log(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    # --------------------------------------------------------------- process
    def poll(self) -> int | None:
        proc = self._proc
        return proc.poll() if proc else None

    def tail(self, max_lines: int = 14) -> str:
        """Последние строки лога текущего запуска winws."""
        if not self._log_path or not self._log_path.is_file():
            return ""
        try:
            with open(self._log_path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 8192))
                data = fh.read()
        except OSError:
            return ""
        text = data.decode("utf-8", errors="replace").replace("\x00", "")
        # winws иногда пишет в cp866
        if "\ufffd" in text:
            text = data.decode("cp866", errors="replace").replace("\x00", "")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return "\n".join(lines[-max_lines:])
