"""Cam 1 person detector — same engine as detect.py, different camera.

Runs a SECOND detector instance so Cam 1 gets its OWN person alerts (Telegram
says "Cam 1", events are tagged ``cam1``) instead of sharing the Garage's.
The tray supervises this as a distinct service (its script name differs from
detect.py). Reads DETECT_RTSP_CAM1 from .env; uses its own singleton port and
log (detector_cam1.log).

The env var must be set BEFORE importing detect, which reads it at import time.
"""

import os

os.environ["DETECT_CAMERA"] = "cam1"

import detect  # noqa: E402 — intentional: DETECT_CAMERA must be set first


if __name__ == "__main__":
    detect.main()
