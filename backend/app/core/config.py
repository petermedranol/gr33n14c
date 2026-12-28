"""Central application configuration via environment variables.

Uses pydantic-settings to read a .env file and expose a ``settings`` singleton
that the rest of the code imports directly.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


# Cookie names and CSRF header used throughout the application
ACCESS_COOKIE = "access_token"
XSRF_COOKIE = "XSRF-TOKEN"
XSRF_HEADER = "x-xsrf-token"


class Settings(BaseSettings):
    """Required/optional environment variables for Greeniac."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # PostgreSQL connection string (must use the asyncpg driver)
    DATABASE_URL: str

    # Secret key for signing JWTs
    JWT_SECRET: str

    # JWT signing algorithm
    JWT_ALGORITHM: str = "HS256"

    # Access token lifetime in minutes
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 120

    # Enable the Secure flag on cookies (False in HTTP development)
    COOKIE_SECURE: bool = False

    # SameSite policy for cookies
    COOKIE_SAMESITE: str = "lax"

    # Allowed CORS origins, comma-separated
    CORS_ORIGINS: str = "http://localhost:4200"

    # Folder containing the compiled Angular frontend served by the backend
    # (Laravel-style "public" folder). Defaults to <backend-root>/public if empty.
    FRONTEND_DIST: str = ""

    # Directory where user avatar files are stored.
    # Defaults to <backend-root>/uploads/avatars if empty.
    AVATAR_DIR: str = ""

    # Base folder where CCTV recordings are stored (the mounted USB disk).
    CCTV_ROOT: str = "/mnt/cctv/greeniac/cctv"

    # RTSP URL of the Garage camera (used for live snapshots).
    GARAGE_RTSP_URL: str = ""

    # RTSP URL of the Patio Papás camera (local on the LAN via a WiFi repeater).
    # Main realmonitor URL: /live derives the sub-stream from it, snapshot uses it
    # directly. Recording uses the sub path (/h264/ch1/sub) set in cctv.env.
    PATIOPAPAS_RTSP_URL: str = ""

    # RTSP URL of the Pasillo camera (XM/Xiongmai, local LAN, H.265). The backend
    # only needs it to derive the sub-stream for the live/snapshot fallback and to
    # mark the camera as "local" in the watchdog; recording (main) is set in cctv.env.
    PASILLO_RTSP_URL: str = ""

    # RTSP URLs of the two Dahua DH-P5I-PV cameras (cam1=.108, cam2=.235; 720p H.265).
    # Temporary names (cam1/cam2) until their final zone is decided.
    CAM1_RTSP_URL: str = ""
    CAM2_RTSP_URL: str = ""

    # ONVIF service port of the Garage camera (XM/Xiongmai default 8899).
    # PTZ control (pan/tilt/zoom, presets, tour) talks ONVIF on this port.
    GARAGE_ONVIF_PORT: int = 8899

    # Rotation (degrees) applied to the Pecera CSI camera capture (rpicam-jpeg).
    # Only 0 or 180 are valid for rpicam --rotation; the camera is mounted upside
    # down, so default 180. For a mirror, use CAMERA_HFLIP/CAMERA_VFLIP instead.
    CAMERA_ROTATION: int = 180

    # Live HLS gateway on the PC (RTX 3060): it transcodes the 4K stream to 720p
    # HLS with NVENC and serves it on the LAN. The backend reverse-proxies it so
    # the browser gets a smooth live view without the Pi doing any video work.
    GARAGE_HLS_GATEWAY: str = ""      # e.g. http://192.168.1.109:8090
    GARAGE_HLS_TOKEN: str = ""        # shared secret sent to the gateway

    # Folder where AI detection events (photos + log) are stored.
    CCTV_EVENTS_DIR: str = "/mnt/cctv/greeniac/events"

    # Shared secret the PC detector uses to push events (X-Ingest-Token header).
    CCTV_INGEST_TOKEN: str = ""

    # --- Camera stream watchdog / infrastructure alerts (Telegram) ---
    # Bot token + chat id the watchdog uses to alert when a camera stops recording
    # (power cut / network loss at the site). Reuse the AI detectors' bot, or point
    # these to a dedicated alert bot/chat. Empty = alerts disabled (loop won't run).
    TELEGRAM_TOKEN: str = ""
    # One or more chat ids (comma/space separated) — e.g. you + the Nevería owners.
    # Each person must press Start on the bot once so Telegram lets it message them.
    TELEGRAM_CHAT_ID: str = ""
    # Which cameras the watchdog monitors (comma/space separated keys; empty = all).
    # Default: only the Nevería (321) — the remote site where a power cut matters
    # and nobody is around to notice. Local cams (garage, patiopapas) are skipped.
    CAMWATCH_CAMERAS: str = "321"
    # Alert when a camera's newest recording is older than this. Locally-recorded
    # cams (Pi pulls RTSP) write continuously → short threshold.
    CAMWATCH_STALE_SECONDS: int = 180
    # Cameras pushed from the PC in ~10-min batches (Nevería 321) need a longer
    # threshold so a normal batch gap is not mistaken for an outage.
    CAMWATCH_STALE_SECONDS_PUSHED: int = 1500
    # How often the watchdog checks, in seconds.
    CAMWATCH_INTERVAL: int = 30
    # Consecutive readings required before flipping up/down state (debounce).
    CAMWATCH_DEBOUNCE: int = 2
    # Re-remind every N seconds while a camera stays down (0 = alert only once).
    CAMWATCH_REMIND_SECONDS: int = 21600  # 6 h
    # State file for the watchdog (armed flag + Telegram poll offset for /armar etc).
    # Empty = <backend working dir>/camwatch_state.json.
    CAMWATCH_STATE_FILE: str = ""

    # --- PC dead man's switch (pc_watchdog) ---
    # Alert when no heartbeat has been received for this long (the PC is down/offline).
    PCWATCH_STALE_SECONDS: int = 600        # no heartbeat for this long → PC down alert (10 min)
    # How often the PC watchdog checks, in seconds.
    PCWATCH_INTERVAL: int = 60              # how often the pc watchdog checks
    # Consecutive readings required before flipping up/down state (debounce).
    PCWATCH_DEBOUNCE: int = 2               # consecutive readings before flipping state
    # Re-remind every N seconds while the PC stays down (0 = alert only once).
    PCWATCH_REMIND_SECONDS: int = 21600     # re-remind while still down (0 = once); 6 h
    # Space/comma separated detector keys whose log freshness is monitored.
    # Empty = no per-detector alerting (only PC-level heartbeat is checked).
    # Bot/chat for the house alerts (PC and detectors). Empty = same bot as the cameras.
    HOUSE_TELEGRAM_TOKEN: str = ""
    HOUSE_TELEGRAM_CHAT_ID: str = ""
    PCWATCH_DETECTORS: str = "garage patiopapas"   # detectors whose freshness is alerted on (empty = none)
    # Alert when a detector's log has not been written for this long (frozen process).
    PCWATCH_DETECTOR_STALE_SECONDS: int = 180      # a detector not analysing for this long → alert
    # State file for the PC heartbeat (last received timestamp + detector ages).
    # Empty = <backend working dir>/pc_heartbeat.json.
    PCWATCH_STATE_FILE: str = ""           # heartbeat state file; empty = <cwd>/pc_heartbeat.json

    @property
    def cors_origins_list(self) -> list[str]:
        """Return the list of CORS origins parsed from the comma-separated string."""
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]


# Singleton — imported directly by the rest of the code
settings = Settings()
