from __future__ import annotations

import copy
import ctypes
import json
import logging
import math
import os
import signal
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence


LOGGER = logging.getLogger(__name__)
PROJECT_PATH = Path(__file__).resolve().with_name("SensorCore.csproj")


def _assign_process_to_kill_on_close_job(
    process: subprocess.Popen[str],
) -> int:
    """Keep the sensor core and its descendants in a kill-on-close job."""
    from ctypes import wintypes

    class BasicLimitInformation(ctypes.Structure):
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

    class IoCounters(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_ulonglong),
            ("WriteOperationCount", ctypes.c_ulonglong),
            ("OtherOperationCount", ctypes.c_ulonglong),
            ("ReadTransferCount", ctypes.c_ulonglong),
            ("WriteTransferCount", ctypes.c_ulonglong),
            ("OtherTransferCount", ctypes.c_ulonglong),
        ]

    class ExtendedLimitInformation(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BasicLimitInformation),
            ("IoInfo", IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (
        wintypes.HANDLE,
        wintypes.HANDLE,
    )
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "Could not create sensor-core job")

    limits = ExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = 0x2000
    try:
        configured = kernel32.SetInformationJobObject(
            job,
            9,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        )
        if not configured:
            raise OSError(
                ctypes.get_last_error(),
                "Could not configure sensor-core job",
            )
        assigned = kernel32.AssignProcessToJobObject(
            job,
            wintypes.HANDLE(process._handle),
        )
        if not assigned:
            raise OSError(
                ctypes.get_last_error(),
                "Could not supervise sensor-core process tree",
            )
    except OSError:
        kernel32.CloseHandle(job)
        raise

    return int(job)


def _close_windows_job(job_handle: int) -> None:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    if not kernel32.CloseHandle(wintypes.HANDLE(job_handle)):
        raise OSError(ctypes.get_last_error(), "Could not close sensor-core job")


def _dotnet_executable() -> str:
    candidates: list[Path] = []
    for variable in ("DOTNET_HOST_PATH", "DOTNET_ROOT", "DOTNET_ROOT_X64"):
        value = os.environ.get(variable)
        if value:
            path = Path(value)
            candidates.append(path if path.is_file() else path / "dotnet.exe")

    if os.name == "nt":
        candidates.append(Path(r"C:\dotnet_local\dotnet.exe"))
    path_dotnet = shutil.which("dotnet")
    if path_dotnet:
        candidates.append(Path(path_dotnet))

    for candidate in candidates:
        sdk_directory = candidate.parent / "sdk"
        if candidate.is_file() and sdk_directory.is_dir():
            if any(path.is_dir() for path in sdk_directory.iterdir()):
                return str(candidate)
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return "dotnet"


@dataclass
class _SensorHistory:
    current: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    total: float = 0.0
    samples: int = 0

    def add(self, value: Any) -> None:
        self.current = _finite_number(value)
        if self.current is None:
            return

        self.minimum = self.current if self.minimum is None else min(self.minimum, self.current)
        self.maximum = self.current if self.maximum is None else max(self.maximum, self.current)
        self.total += self.current
        self.samples += 1

    @property
    def average(self) -> float | None:
        return self.total / self.samples if self.samples else None


class HardwareBridge:
    """Runs the C# sensor core and maintains per-sensor statistics."""

    def __init__(
        self,
        command: Sequence[str] | None = None,
        *,
        project_path: Path | str = PROJECT_PATH,
        shutdown_timeout: float = 5.0,
    ) -> None:
        self._command = list(command) if command is not None else [
            _dotnet_executable(),
            "run",
            "--project",
            str(Path(project_path).resolve()),
            "--configuration",
            "Release",
            "--no-launch-profile",
        ]
        if not self._command:
            raise ValueError("command must contain an executable")
        if shutdown_timeout <= 0:
            raise ValueError("shutdown_timeout must be positive")

        self._working_directory = Path(project_path).resolve().parent
        self._shutdown_timeout = shutdown_timeout
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._process: subprocess.Popen[str] | None = None
        self._job_handle: int | None = None
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._latest_tree: dict[str, Any] | None = None
        self._history: dict[tuple[str, str, str, int], _SensorHistory] = {}
        self._error: str | None = None

    def start(self) -> HardwareBridge:
        """Start the core process and its stdout/stderr reader threads."""
        with self._lock:
            if self._process is not None:
                raise RuntimeError("HardwareBridge has already been started")
            self._stop_event.clear()

            try:
                options: dict[str, Any] = {}
                if os.name == "nt":
                    options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
                process = subprocess.Popen(
                    self._command,
                    cwd=str(self._working_directory),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    **options,
                )
            except OSError as exception:
                self._error = f"Could not start sensor core: {exception}"
                raise RuntimeError(self._error) from exception

            if os.name == "nt":
                try:
                    self._job_handle = _assign_process_to_kill_on_close_job(process)
                except OSError as exception:
                    process.kill()
                    process.wait()
                    if process.stdout is not None:
                        process.stdout.close()
                    if process.stderr is not None:
                        process.stderr.close()
                    self._error = f"Could not supervise sensor core: {exception}"
                    raise RuntimeError(self._error) from exception

            self._process = process
            self._reader_thread = threading.Thread(
                target=self._read_stdout,
                name="hardware-bridge-stdout",
                daemon=True,
            )
            self._stderr_thread = threading.Thread(
                target=self._read_stderr,
                name="hardware-bridge-stderr",
                daemon=True,
            )
            self._reader_thread.start()
            self._stderr_thread.start()
        return self

    def get_latest_sensors_tree(self) -> dict[str, Any] | None:
        """Return a detached copy of the most recent snapshot, if available."""
        with self._lock:
            return copy.deepcopy(self._latest_tree)

    @property
    def error(self) -> str | None:
        """Return the most recently reported process or stream error."""
        with self._lock:
            return self._error

    def close(self) -> None:
        """Stop the core and wait for both reader threads to finish."""
        self._stop_event.set()
        process = self._process
        if process is not None:
            if process.poll() is None:
                try:
                    if os.name == "nt":
                        process.send_signal(signal.CTRL_BREAK_EVENT)
                    else:
                        process.terminate()
                except OSError:
                    if process.poll() is None:
                        process.terminate()
                try:
                    process.wait(timeout=self._shutdown_timeout)
                except subprocess.TimeoutExpired:
                    if self._job_handle is None:
                        process.kill()
                        process.wait()

        if self._job_handle is not None:
            job_handle = self._job_handle
            self._job_handle = None
            _close_windows_job(job_handle)
            if process is not None and process.poll() is None:
                process.wait()

        if process is not None:
            for thread in (self._reader_thread, self._stderr_thread):
                if thread is not None and thread is not threading.current_thread():
                    thread.join(timeout=self._shutdown_timeout)
                    if thread.is_alive():
                        LOGGER.warning("Timed out waiting for %s to stop", thread.name)

    def __enter__(self) -> HardwareBridge:
        return self.start()

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _read_stdout(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return

        try:
            for line in process.stdout:
                if self._stop_event.is_set():
                    break
                try:
                    snapshot = json.loads(line)
                    if not isinstance(snapshot, dict):
                        raise ValueError("snapshot must be a JSON object")
                    self._update_snapshot(snapshot)
                except (json.JSONDecodeError, ValueError, TypeError) as exception:
                    LOGGER.warning("Ignoring invalid sensor JSON line: %s", exception)
        finally:
            process.stdout.close()
            return_code = process.wait()
            if return_code and not self._stop_event.is_set():
                with self._lock:
                    self._error = f"Sensor core exited with code {return_code}"
                LOGGER.error(self._error)

    def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return

        try:
            for line in process.stderr:
                message = line.rstrip()
                if message:
                    LOGGER.warning("Sensor core: %s", message)
        finally:
            process.stderr.close()

    def _update_snapshot(self, snapshot: dict[str, Any]) -> None:
        hardware = snapshot.get("Hardware", [])
        if not isinstance(hardware, list):
            raise ValueError("snapshot Hardware must be a list")

        updated_tree = copy.deepcopy(snapshot)
        with self._lock:
            updated_tree["SensorsData"] = {}
            self._update_hardware_tree(
                updated_tree.get("Hardware", []),
                parent_path="",
                flat_sensors=updated_tree["SensorsData"],
            )
            self._latest_tree = updated_tree

    def reset_statistics(self) -> None:
        """Start a new Min/Max/Average session without discarding current values."""
        with self._lock:
            self._history.clear()
            if self._latest_tree is None:
                return

            hardware = self._latest_tree.get("Hardware", [])
            if isinstance(hardware, list):
                self._clear_hardware_statistics(hardware)

            flat_sensors = self._latest_tree.get("SensorsData", {})
            if isinstance(flat_sensors, dict):
                for sensor in flat_sensors.values():
                    if isinstance(sensor, dict):
                        self._clear_sensor_statistics(sensor)

    @classmethod
    def _clear_hardware_statistics(cls, hardware_nodes: list[Any]) -> None:
        for hardware in hardware_nodes:
            if not isinstance(hardware, dict):
                continue
            sensors = hardware.get("Sensors", [])
            if isinstance(sensors, list):
                for sensor in sensors:
                    if isinstance(sensor, dict):
                        cls._clear_sensor_statistics(sensor)
            children = hardware.get("SubHardware", [])
            if isinstance(children, list):
                cls._clear_hardware_statistics(children)

    @staticmethod
    def _clear_sensor_statistics(sensor: dict[str, Any]) -> None:
        for key in ("Min", "Max", "Minimum", "Maximum", "Average"):
            sensor[key] = None

    def _update_hardware_tree(
        self,
        hardware_nodes: list[Any],
        *,
        parent_path: str,
        flat_sensors: dict[str, Any],
    ) -> None:
        for hardware in hardware_nodes:
            if not isinstance(hardware, dict):
                continue

            identifier = hardware.get("Identifier")
            name = str(hardware.get("Name", ""))
            hardware_path = str(identifier) if identifier else f"{parent_path}/{name}"
            occurrences: dict[tuple[str, str], int] = {}

            sensors = hardware.get("Sensors", [])
            if isinstance(sensors, list):
                for sensor in sensors:
                    if not isinstance(sensor, dict):
                        continue

                    sensor_name = str(sensor.get("Name", ""))
                    sensor_type = str(sensor.get("Type", ""))
                    identity = (sensor_type, sensor_name)
                    occurrence = occurrences.get(identity, 0)
                    occurrences[identity] = occurrence + 1
                    key = (hardware_path, sensor_type, sensor_name, occurrence)

                    history = self._history.setdefault(key, _SensorHistory())
                    history.add(sensor.get("Value"))
                    sensor["Current"] = history.current
                    sensor["Min"] = history.minimum
                    sensor["Max"] = history.maximum
                    sensor["Minimum"] = history.minimum
                    sensor["Maximum"] = history.maximum
                    sensor["Average"] = history.average

                    flat_sensors["|".join((*key[:3], str(occurrence)))] = {
                        "Hardware": name,
                        "Name": sensor_name,
                        "Type": sensor_type,
                        "Current": history.current,
                        "Min": history.minimum,
                        "Max": history.maximum,
                        "Minimum": history.minimum,
                        "Maximum": history.maximum,
                        "Average": history.average,
                        "Samples": history.samples,
                    }

            children = hardware.get("SubHardware", [])
            if isinstance(children, list):
                self._update_hardware_tree(
                    children,
                    parent_path=hardware_path,
                    flat_sensors=flat_sensors,
                )


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _format_value(value: Any) -> str:
    return f"{value:.2f}" if isinstance(value, (int, float)) else "N/A"


def _display_table(sensors: dict[str, Any]) -> None:
    columns = ("Имя", "Тип", "Current", "Min", "Max", "Avg")
    rows = [
        (
            f"{sensor['Hardware']} / {sensor['Name']}",
            sensor["Type"],
            _format_value(sensor["Current"]),
            _format_value(sensor["Minimum"]),
            _format_value(sensor["Maximum"]),
            _format_value(sensor["Average"]),
        )
        for sensor in sensors.values()
    ]
    widths = [
        max([len(columns[index]), *(len(row[index]) for row in rows)])
        for index in range(len(columns))
    ]
    print("\033[2J\033[H", end="")
    print(" | ".join(column.ljust(widths[index]) for index, column in enumerate(columns)))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(value.ljust(widths[index]) for index, value in enumerate(row)))
    if not rows:
        print("Ожидание данных датчиков...")


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    try:
        with HardwareBridge() as bridge:
            while True:
                snapshot = bridge.get_latest_sensors_tree()
                if snapshot is None:
                    _display_table({})
                else:
                    _display_table(snapshot["SensorsData"])
                time.sleep(1)
    except KeyboardInterrupt:
        LOGGER.info("Stopping hardware bridge")


if __name__ == "__main__":
    main()
