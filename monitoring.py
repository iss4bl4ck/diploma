from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterator


CATEGORY_ORDER = ("CPU", "GPU", "RAM", "Storage", "Motherboard", "Network", "Other")


@dataclass(frozen=True)
class SensorReading:
    category: str
    hardware: str
    hardware_id: str
    name: str
    sensor_type: str
    current: float | None
    minimum: float | None
    maximum: float | None
    average: float | None
    index: int


@dataclass(frozen=True)
class Diagnostic:
    severity: str
    component: str
    finding: str
    recommendation: str


def hardware_category(hardware: dict[str, Any]) -> str:
    hardware_type = str(hardware.get("Type", "")).casefold()
    name = str(hardware.get("Name", "")).casefold()

    if "cpu" in hardware_type or "processor" in name:
        return "CPU"
    if "gpu" in hardware_type or "graphics" in name or "video" in name:
        return "GPU"
    if "memory" in hardware_type or "ram" in name:
        return "RAM"
    if "storage" in hardware_type or "disk" in name or "nvme" in name:
        return "Storage"
    if "motherboard" in hardware_type or "mainboard" in name:
        return "Motherboard"
    if "network" in hardware_type:
        return "Network"
    return "Other"


def iter_hardware(
    hardware_nodes: list[Any],
    parent_path: str = "",
) -> Iterator[tuple[dict[str, Any], str]]:
    for index, hardware in enumerate(hardware_nodes):
        if not isinstance(hardware, dict):
            continue
        name = str(hardware.get("Name", "Unknown hardware"))
        path = str(hardware.get("Identifier") or f"{parent_path}/{index}:{name}")
        yield hardware, path
        children = hardware.get("SubHardware", [])
        if isinstance(children, list):
            yield from iter_hardware(children, path)


def collect_sensor_readings(snapshot: dict[str, Any]) -> list[SensorReading]:
    readings: list[SensorReading] = []
    hardware_nodes = snapshot.get("Hardware", [])
    if not isinstance(hardware_nodes, list):
        return readings

    for hardware, hardware_id in iter_hardware(hardware_nodes):
        category = hardware_category(hardware)
        name = str(hardware.get("Name", "Unknown hardware"))
        sensors = hardware.get("Sensors", [])
        if not isinstance(sensors, list):
            continue

        for index, sensor in enumerate(sensors):
            if not isinstance(sensor, dict):
                continue
            readings.append(
                SensorReading(
                    category=category,
                    hardware=name,
                    hardware_id=hardware_id,
                    name=str(sensor.get("Name", "Unknown sensor")),
                    sensor_type=str(sensor.get("Type", "")),
                    current=number(sensor.get("Current", sensor.get("Value"))),
                    minimum=number(sensor.get("Minimum", sensor.get("Min"))),
                    maximum=number(sensor.get("Maximum", sensor.get("Max"))),
                    average=number(sensor.get("Average")),
                    index=index,
                )
            )
    return readings


def analyze_sensors(
    snapshot: dict[str, Any],
    *,
    temperature_alert_c: float = 85.0,
) -> list[Diagnostic]:
    if not math.isfinite(temperature_alert_c) or temperature_alert_c <= 0:
        raise ValueError("temperature_alert_c must be a positive finite number")

    readings = collect_sensor_readings(snapshot)
    diagnostics: list[Diagnostic] = []

    for reading in readings:
        if reading.sensor_type.casefold() == "temperature" and reading.current is not None:
            if reading.current > temperature_alert_c:
                component = f"{reading.hardware} — {reading.name}"
                diagnostics.append(
                    Diagnostic(
                        "CRITICAL",
                        component,
                        f"Temperature is {reading.current:.1f} °C "
                        f"(> {temperature_alert_c:g} °C).",
                        "Reduce system load and check cooler operation, airflow, dust buildup, "
                        "and thermal paste. Sustained heat can cause throttling.",
                    )
                )

    cpu_temperatures = [
        reading
        for reading in readings
        if reading.category == "CPU"
        and reading.sensor_type.casefold() == "temperature"
    ]
    if not any(reading.current is not None for reading in cpu_temperatures):
        diagnostics.append(
            Diagnostic(
                "INFO",
                "CPU",
                "No live CPU temperature value is available.",
                "The driver exposes no current CPU temperature; do not treat this as a "
                "passed temperature check.",
            )
        )

    memory_percent = _memory_usage_percent(readings)
    if memory_percent is None:
        diagnostics.append(
            Diagnostic(
                "INFO",
                "Memory",
                "No memory utilization reading is available.",
                "Memory load telemetry depends on the hardware driver; verify that the "
                "memory sensor is exposed by LibreHardwareMonitor.",
            )
        )
    elif memory_percent >= 95:
        diagnostics.append(
            Diagnostic(
                "CRITICAL",
                "Memory",
                f"Memory utilization is {memory_percent:.1f}%.",
                "Close memory-intensive applications or increase available RAM; sustained "
                "pressure can cause paging and system slowdowns.",
            )
        )
    elif memory_percent >= 85:
        diagnostics.append(
            Diagnostic(
                "WARNING",
                "Memory",
                f"Memory utilization is high at {memory_percent:.1f}%.",
                "Review active applications and memory usage before starting additional "
                "workloads.",
            )
        )
    else:
        diagnostics.append(
            Diagnostic(
                "OK",
                "Memory",
                f"Memory utilization is {memory_percent:.1f}%, within the configured range.",
                "No memory pressure detected.",
            )
        )

    storage_readings = [reading for reading in readings if reading.category == "Storage"]
    storage_temperatures = [
        reading for reading in storage_readings
        if reading.sensor_type.casefold() == "temperature" and reading.current is not None
    ]
    for reading in storage_temperatures:
        if reading.current is not None and reading.current >= 70:
            diagnostics.append(
                Diagnostic(
                    "CRITICAL",
                    f"Disk — {reading.hardware}",
                    f"{reading.name} is {reading.current:.1f} °C.",
                    "Check drive airflow and cooling; back up important data if the drive "
                    "continues overheating.",
                )
            )
        elif reading.current is not None and reading.current >= 60:
            diagnostics.append(
                Diagnostic(
                    "WARNING",
                    f"Disk — {reading.hardware}",
                    f"{reading.name} is warm at {reading.current:.1f} °C.",
                    "Improve airflow around the drive and monitor its temperature under load.",
                )
            )

    for reading in storage_readings:
        sensor_name = reading.name.casefold()
        if reading.current is None:
            continue
        is_remaining_life = any(
            term in sensor_name for term in ("remaining life", "life remaining")
        )
        is_health = "health" in sensor_name and "wear" not in sensor_name
        is_wear = "wear" in sensor_name
        if is_remaining_life or is_health:
            if reading.current < 10:
                diagnostics.append(
                    Diagnostic(
                        "CRITICAL",
                        f"Disk — {reading.hardware}",
                        f"{reading.name} is critically low ({reading.current:.1f}%).",
                        "Back up the drive immediately and plan for replacement.",
                    )
                )
            elif reading.current < 20:
                diagnostics.append(
                    Diagnostic(
                        "WARNING",
                        f"Disk — {reading.hardware}",
                        f"{reading.name} is low ({reading.current:.1f}%).",
                        "Back up important data and check the drive's SMART status.",
                    )
                )
        elif is_wear and reading.current >= 80:
            diagnostics.append(
                Diagnostic(
                    "WARNING",
                    f"Disk — {reading.hardware}",
                    f"{reading.name} has reached {reading.current:.1f}%.",
                    "Check the sensor's scale and SMART report, then plan a backup if wear "
                    "continues to increase.",
                )
            )

    if not storage_readings:
        diagnostics.append(
            Diagnostic(
                "INFO",
                "Storage",
                "No storage sensor readings are available.",
                "SMART and temperature readings depend on the drive, controller, and "
                "permissions available to LibreHardwareMonitor.",
            )
        )
    elif not any(reading.current is not None for reading in storage_readings):
        diagnostics.append(
            Diagnostic(
                "INFO",
                "Storage",
                "Storage sensors are present, but no live values are available.",
                "Check whether the drive controller exposes SMART and temperature "
                "telemetry to LibreHardwareMonitor.",
            )
        )

    return diagnostics


def _memory_usage_percent(readings: list[SensorReading]) -> float | None:
    physical_memory = [
        reading
        for reading in readings
        if reading.category == "RAM"
        and "virtual" not in reading.hardware.casefold()
        and reading.current is not None
    ]
    load_readings = [
        reading
        for reading in physical_memory
        if reading.sensor_type.casefold() == "load"
        and "total memory" in reading.hardware.casefold()
    ]
    if load_readings:
        return load_readings[0].current

    hardware_ids = dict.fromkeys(reading.hardware_id for reading in physical_memory)
    for hardware_id in hardware_ids:
        device_readings = [
            reading for reading in physical_memory if reading.hardware_id == hardware_id
        ]
        used = next(
            (
                reading.current
                for reading in device_readings
                if "used" in reading.name.casefold()
            ),
            None,
        )
        available = next(
            (
                reading.current
                for reading in device_readings
                if "available" in reading.name.casefold()
            ),
            None,
        )
        if used is not None and available is not None and used >= 0 and available >= 0:
            total = used + available
            if total > 0:
                return used / total * 100

    other_loads = [
        reading.current
        for reading in physical_memory
        if reading.sensor_type.casefold() == "load"
    ]
    return other_loads[0] if other_loads else None


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def format_reading(value: float | None, sensor_type: str) -> str:
    if value is None:
        return "—"
    unit = {
        "temperature": " °C",
        "load": "%",
        "control": "%",
        "voltage": " V",
        "current": " A",
        "power": " W",
        "clock": " MHz",
        "frequency": " Hz",
        "fan": " RPM",
        "throughput": " B/s",
    }.get(sensor_type.casefold(), "")
    return f"{value:,.2f}{unit}"
