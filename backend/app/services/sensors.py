"""Sensor hub — hardware abstraction for Greeniac telemetry + actuators.

For now it returns MOCK readings (a gentle random walk) so the realtime pipeline
works end-to-end today. To go live, replace the body of ``read()`` /
``set_actuator()`` with real hardware access (DS18B20 water temperature, a
level/flow sensor, the KiCad relay HAT) — the WebSocket layer never changes.

A single module-level ``hub`` instance is shared by the app.
"""

from __future__ import annotations

import random
import time


class SensorHub:
    """Holds the latest sensor values + actuator states (mock implementation)."""

    def __init__(self) -> None:
        # Mock state for the Pecera (fish tank).
        self._water_temp = 25.0   # °C
        self._level = 72.0        # %
        self._flow = 0.0          # L/min (follows the pump)
        self.actuators: dict[str, bool] = {"pecera_pump": False}

    @staticmethod
    def _walk(value: float, step: float, lo: float, hi: float) -> float:
        """Nudge a value by a small random step, clamped to [lo, hi]."""
        return max(lo, min(hi, value + random.uniform(-step, step)))

    def read(self) -> list[dict]:
        """Return the current telemetry. MOCK — swap for real sensor reads."""
        self._water_temp = self._walk(self._water_temp, 0.15, 22.0, 28.0)
        self._level = self._walk(self._level, 0.6, 40.0, 100.0)
        # Flow eases toward ~2.2 L/min when the pump is on, toward 0 when off.
        target = 2.2 if self.actuators["pecera_pump"] else 0.0
        self._flow = max(0.0, self._flow + (target - self._flow) * 0.4 + random.uniform(-0.05, 0.05))
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        return [
            {"id": "pecera_water_temp", "label": "Temp. agua", "icon": "thermometer",
             "value": round(self._water_temp, 1), "unit": "°C", "ts": ts},
            {"id": "pecera_level", "label": "Nivel", "icon": "droplets",
             "value": round(self._level), "unit": "%", "ts": ts},
            {"id": "pecera_flow", "label": "Flujo", "icon": "gauge",
             "value": round(self._flow, 2), "unit": "L/min", "ts": ts},
        ]

    def actuator_state(self) -> list[dict]:
        return [
            {"id": "pecera_pump", "label": "Bomba (Pecera)", "icon": "power",
             "on": self.actuators["pecera_pump"]},
        ]

    def set_actuator(self, name: str, on: bool) -> bool:
        """Set an actuator; returns True if it exists. MOCK — drive the relay here."""
        if name in self.actuators:
            self.actuators[name] = bool(on)
            return True
        return False


# App-wide singleton.
hub = SensorHub()
