import unittest
from typing import Any

from monitoring import _memory_usage_percent, analyze_sensors, collect_sensor_readings


def memory_snapshot(*devices: dict[str, Any]) -> dict[str, Any]:
    return {"Hardware": list(devices)}


def memory_device(
    name: str,
    identifier: str,
    *sensors: dict[str, Any],
) -> dict[str, Any]:
    return {
        "Name": name,
        "Type": "Memory",
        "Identifier": identifier,
        "Sensors": list(sensors),
    }


class PhysicalMemoryDiagnosticsTests(unittest.TestCase):
    def test_virtual_memory_does_not_override_physical_memory_load(self) -> None:
        snapshot = memory_snapshot(
            memory_device(
                "Virtual Memory",
                "/ram/virtual",
                {"Name": "Memory", "Type": "Load", "Current": 95.0},
            ),
            memory_device(
                "Total Memory",
                "/ram/physical",
                {"Name": "Memory", "Type": "Load", "Current": 75.0},
            ),
        )

        diagnostics = analyze_sensors(snapshot)
        memory = next(item for item in diagnostics if item.component == "Memory")

        self.assertIn("75.0%", memory.finding)
        self.assertEqual("OK", memory.severity)

    def test_used_and_available_values_are_paired_per_device(self) -> None:
        readings = collect_sensor_readings(
            memory_snapshot(
                memory_device(
                    "Total Memory",
                    "/ram/physical",
                    {"Name": "Memory Used", "Type": "Data", "Current": 12.0},
                    {"Name": "Memory Available", "Type": "Data", "Current": 4.0},
                ),
                memory_device(
                    "Virtual Memory",
                    "/ram/virtual",
                    {"Name": "Memory Used", "Type": "Data", "Current": 95.0},
                    {"Name": "Memory Available", "Type": "Data", "Current": 5.0},
                ),
            )
        )

        self.assertEqual(75.0, _memory_usage_percent(readings))

    def test_virtual_memory_alone_is_reported_as_unavailable(self) -> None:
        readings = collect_sensor_readings(
            memory_snapshot(
                memory_device(
                    "Virtual Memory",
                    "/ram/virtual",
                    {"Name": "Memory", "Type": "Load", "Current": 95.0},
                )
            )
        )

        self.assertIsNone(_memory_usage_percent(readings))

    def test_used_and_available_values_from_different_devices_are_not_combined(
        self,
    ) -> None:
        readings = collect_sensor_readings(
            memory_snapshot(
                memory_device(
                    "Physical Memory",
                    "/ram/used",
                    {"Name": "Memory Used", "Type": "Data", "Current": 12.0},
                ),
                memory_device(
                    "Memory Controller",
                    "/ram/available",
                    {"Name": "Memory Available", "Type": "Data", "Current": 4.0},
                ),
            )
        )

        self.assertIsNone(_memory_usage_percent(readings))

    def test_missing_temperature_and_storage_are_not_reported_as_healthy(self) -> None:
        diagnostics = analyze_sensors(
            {
                "Hardware": [
                    {
                        "Name": "Test CPU",
                        "Type": "Cpu",
                        "Sensors": [
                            {
                                "Name": "CPU Package",
                                "Type": "Temperature",
                                "Current": None,
                            }
                        ],
                    }
                ]
            }
        )

        self.assertTrue(
            any(
                item.severity == "INFO" and item.component == "CPU"
                for item in diagnostics
            )
        )
        self.assertTrue(
            any(
                item.severity == "INFO" and item.component == "Storage"
                for item in diagnostics
            )
        )
        self.assertFalse(any(item.component == "System" for item in diagnostics))


if __name__ == "__main__":
    unittest.main()
