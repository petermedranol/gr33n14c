# Servicios de IA en la PC

[← README](../README.md)

## Servicios y detectores que corren en la PC

El directorio `ai/` concentra los servicios de visión por computadora, audio, mensajería, transmisión en vivo y transcodificación que corren en la PC con GPU para descargar a la Raspberry Pi (`ai/tray.py`, `ai/gateway.py`, `ai/transcoder.py`).

### Supervisión e interfaz local

- **Bandeja del sistema (`ai/tray.py`):** Aplicación de bandeja (*system tray*) que supervisa los 14 servicios registrados en `SERVICES`, los lanza sin ventana de consola (`CREATE_NO_WINDOW`) y revisa cada 20 s si alguno se detuvo para relanzarlo con pausas escalonadas de 10 s entre arranques (evitando picos simultáneos de VRAM). Los servicios detenidos manualmente se marcan con archivos bandera en `ai/.disabled/<script>.off` para que el watchdog no los levante.
- **Panel visual (`ai/panel.py`):** Ventana Tkinter ("Greeniac — Servicios") que se abre desde la bandeja. Actualiza cada 1.5 s el estado de cada servicio, permite iniciar, detener o reiniciar procesos y muestra las últimas 500 líneas del log seleccionado.
- **Control de instancia única (`ai/singleton.py`):** Evita procesos duplicados mediante un bloqueo exclusivo en archivo temporal en Windows (`greeniac_<puerto>.lock` vía `msvcrt.locking`) o enlace en puerto local en otras plataformas, además de redirigir `stdout` y `stderr` al log del servicio.

### Catálogo de servicios supervisados

Según `SERVICES` en `ai/tray.py` y los candados definidos en cada script:

| Servicio (etiqueta en bandeja) | Script | Log en `ai/` | Candado (`singleton`) | Función comprobable |
| --- | --- | --- | --- | --- |
| Detector personas (Garage) | `ai/detect.py` | `detector.log` | `47811` | Detecta personas con YOLO en GPU sobre la cámara `garage`, filtra falsos positivos de animales, guarda eventos en `EVENT_DIR`, envía eventos a la Pi y notifica por Telegram (`ai/detect.py`). |
| Detector personas (Patio) | `ai/detect_patiopapas.py` | `detector_patiopapas.log` | `47816` | Instancia de `ai/detect.py` con `DETECT_CAMERA=patiopapas` (`ai/detect_patiopapas.py`). |
| Detector personas (Pasillo) | `ai/detect_pasillo.py` | `detector_pasillo.log` | `47820` | Instancia de `ai/detect.py` con `DETECT_CAMERA=pasillo` (`ai/detect_pasillo.py`). |
| Detector personas (Cam 1) | `ai/detect_cam1.py` | `detector_cam1.log` | `47821` | Instancia de `ai/detect.py` con `DETECT_CAMERA=cam1` (`ai/detect_cam1.py`). |
| Detector personas (Cam 2) | `ai/detect_cam2.py` | `detector_cam2.log` | `47822` | Instancia de `ai/detect.py` con `DETECT_CAMERA=cam2` (`ai/detect_cam2.py`). |
| Ladridos (Garage) | `ai/bark.py` | `bark.log` | `47815` | Analiza audio RTSP (32 kHz mono) en GPU con PANNs (CNN14) para detectar ladridos y vidrio roto, fusiona ladridos con presencia reciente de personas vía `ai/state.json`, guarda clips WAV de 3 s y envía a la Pi/Telegram (`ai/bark.py`). |
| Ladridos (Patio) | `ai/bark_patiopapas.py` | `bark_patiopapas.log` | `47817` | Instancia de `ai/bark.py` con `BARK_CAMERA=patiopapas` (`ai/bark_patiopapas.py`). |
| Ladridos (Cam 1) | `ai/bark_cam1.py` | `bark_cam1.log` | `47823` | Instancia de `ai/bark.py` con `BARK_CAMERA=cam1` (`ai/bark_cam1.py`). |
| Ladridos (Cam 2) | `ai/bark_cam2.py` | `bark_cam2.log` | `47824` | Instancia de `ai/bark.py` con `BARK_CAMERA=cam2` (`ai/bark_cam2.py`). |
| Bot de Telegram | `ai/bot.py` | `bot.log` | `47812` | Bot interactivo por *long-polling* (guarda cursor en `ai/offset.txt`) restringido a `TELEGRAM_CHAT_ID`. Comandos: `/foto`, `/ultimo`, `/estado`, `/armar`, `/desarmar`, `/ladridos`, `/horario` y `/ayuda` (`ai/bot.py`). |
| Video en vivo (HLS) | `ai/gateway.py` | `gateway.log` | `47813` | Decodifica RTSP en CPU, re-codifica a H.264 con NVENC (`h264_nvenc`), genera segmentos HLS de 1 s en `ai/live/<cam>/` y los sirve por HTTP en `GATEWAY_PORT` (`8090` por defecto) con token opcional `X-Gateway-Token` (`ai/gateway.py`). |
| Conversión grabaciones | `ai/transcoder.py` | `transcoder.log` | `47814` | Sube grabaciones locales cerradas de `ai/rec/321/` a la Pi, descarga grabaciones H.265 cerradas desde la Pi vía `scp`, las convierte en paralelo a H.264 web (`h264_nvenc` + AAC 48k) en `ai/work/`, las sube a `<PI_CCTV_ROOT>/<cam>/web/` y limpia copias web huérfanas (`ai/transcoder.py`). |
| Cloud 321 (nevería) | `ai/xmeye_321.py` | `xmeye_321.log` | `47818` | Lanza `ai/xmeye/xmeye_cloud_to_rtsp.py` en modo `--protocol record` para la cámara `321`, conectándose vía `NetSdk.dll` y grabando segmentos MP4 de 10 min (`-c copy`) en `ai/rec/321/` para que `ai/transcoder.py` los suba a la Pi (`ai/xmeye_321.py`, `ai/xmeye/xmeye_cloud_to_rtsp.py`). |
| Voz (Pasillo) | `ai/voice.py` | `voice_pasillo.log` | `47825` | Detecta voz humana con PANNs en CPU, guarda audio, foto y texto en `events/voice/` y avisa por Telegram si `VOICE_ALERTS=1`. Transcribe con `ai/voice_transcribe.py` en un venv aparte (`%LOCALAPPDATA%\greeniac-voz`). |
| Latido a la Pi (watchdog) | `ai/heartbeat.py` | `heartbeat.log` | `47819` | Envía periódicamente un `POST` JSON a la Pi con la antigüedad (`mtime`) de los archivos de log configurados para detectar caídas de la PC o procesos congelados (`ai/heartbeat.py`). |

*(Nota: la bandeja usa el candado `47810` en `ai/tray.py` y el panel visual usa el `47809` en `ai/panel.py`.)*

### Módulos compartidos y scripts bajo demanda

- **Estado compartido (`ai/state.py`):** Persiste de forma atómica `ai/state.json` con estado armado/desarmado, ventana horaria de alertas (soporta cruce de medianoche), estado/umbral de alertas de ladridos, último evento de `garage` y marcas `last_person_ts_<cam>` para la fusión audio+video.
- **Reconocimiento facial (`ai/faces.py`):** Módulo opcional y tolerante a fallos llamado desde `ai/detect.py`. Usa InsightFace (`buffalo_l`), recarga automáticamente la base local `.npz` cuando cambia su `mtime` y sincroniza periódicamente rostros conocidos desde la Pi (`GET` a `PI_FACES_URL`). Clasifica alertas en conocido, desconocido (con ráfaga de mensajes) o normal (`ai/detect.py`, `ai/faces.py`).
- **Enrolamiento local de rostros (`ai/enroll_faces.py`):** Procesa imágenes `.jpg`, `.jpeg` y `.png` organizadas en subcarpetas dentro de `FACE_DIR` (una subcarpeta por persona) y genera `FACE_DB` (`.npz`).
- **Backfill de embeddings (`ai/backfill_embeddings.py`):** Escanea fotos `person_<cam>_<ts>.jpg` en `EVENT_DIR` de los últimos `BACKFILL_DAYS` días, extrae embeddings de todos los rostros con `faces.embed_all()` y los envía a la Pi (`/events/embedding`).
- **Autoprueba de GPU/RTSP (`ai/selftest.py`):** Abre `RTSP_URL` y procesa 30 cuadros con YOLO en GPU sin requerir Telegram.
- **Obtención de `chat_id` (`ai/get_chat_id.py`):** Consulta `getUpdates` de Telegram para imprimir el `TELEGRAM_CHAT_ID` de los chats que hayan escrito al bot.

## Requisitos de IA

### Sistema operativo y hardware

- **Windows:** La supervisión y el conector en la nube dependen de utilidades específicas de Windows: `pythonw.exe`, `CREATE_NO_WINDOW` y `os.startfile` (`ai/tray.py`), `ctypes.windll.shell32` (`ai/panel.py`), bloqueo con `msvcrt.locking` (`ai/singleton.py`), `taskkill /F /T` para terminar árboles de `ffmpeg` (`ai/detect.py`, `ai/bark.py`, `ai/gateway.py`) y carga de `NetSdk.dll` con `ctypes.WinDLL` (`ai/xmeye/xmeye_cloud_to_rtsp.py`).
- **GPU NVIDIA con CUDA y NVENC:**
  - `ai/detect.py` y `ai/selftest.py` ejecutan YOLO explícitamente en CUDA (`model.to("cuda")`, `device=0`).
  - `ai/bark.py` carga PANNs (CNN14) en `device="cuda"`.
  - `ai/faces.py` intenta `CUDAExecutionProvider` con respaldo en `CPUExecutionProvider`.
  - `ai/gateway.py`, `ai/transcoder.py` y `ai/xmeye/xmeye_cloud_to_rtsp.py` (en modo `hls`) codifican video con `h264_nvenc`. La decodificación de H.265 corre en CPU porque el código documenta que `hevc_cuvid` falla en el equipo objetivo (`ai/gateway.py`, `ai/transcoder.py`).

### Dependencias de Python

El proyecto utiliza un entorno virtual en `ai/.venv` (referenciado en `ai/enroll_faces.py` como `.venv\Scripts\python.exe` y en `ai/bark.py` como el venv de `torch`+CUDA). Los paquetes externos importados por el código son:

- **Visión, audio y ML:** `torch` (con CUDA), `ultralytics` (`YOLO`), `opencv-python` (`cv2`), `numpy`, `panns_inference`, y opcionalmente `insightface` + `onnxruntime` (para reconocimiento facial en `ai/faces.py`).
- **Servicios, red e interfaz:** `python-dotenv` (`dotenv`), `requests`, `pystray`, `Pillow` (`PIL`), `psutil` y `tkinter` (incluido en Python para `ai/panel.py`).

### Binarios externos y archivos propietarios

- **`ffmpeg` con soporte `h264_nvenc`:** Requerido en el `PATH` (o configurado vía `FFMPEG` en `ai/gateway.py` y `ai/transcoder.py`) para decodificar RTSP, extraer audio, tomar capturas de respaldo en `ai/bot.py`, generar HLS y transcodificar grabaciones (`ai/detect.py`, `ai/bark.py`, `ai/bot.py`, `ai/gateway.py`, `ai/transcoder.py`).
- **Cliente OpenSSH (`ssh` y `scp`):** Usado de forma no interactiva por `ai/transcoder.py` contra el alias definido en `PI_SSH`.
- **Archivos de XMeye (solo para cámara nube `321`):** `NetSdk.dll`, `ffmpeg.exe` y `ai/xmeye/_credentials.py` dentro de `ai/xmeye/` (`ai/xmeye_321.py`, `ai/xmeye/xmeye_cloud_to_rtsp.py`).

## Configuración de ai

Los servicios leen su configuración desde `ai/.env` (plantilla en `ai/.env.example`), y el conector XMeye lee sus credenciales desde `ai/xmeye/_credentials.py` (plantilla en `ai/xmeye/_credentials.example.py`).

### Detector de personas (`ai/detect.py`, `ai/detect_*.py`, `ai/selftest.py`, `ai/.env.example`)

| Variable | Propósito |
| --- | --- |
| `DETECT_CAMERA` | Nombre de la cámara asignada a la instancia (defecto `garage`; fijado automáticamente por `ai/detect_patiopapas.py`, `ai/detect_pasillo.py`, `ai/detect_cam1.py` y `ai/detect_cam2.py`). |
| `RTSP_URL` | URL RTSP de la cámara `garage` (formato `rtsp://<USUARIO>:<CONTRASEÑA>@<IP_DE_LA_CAMARA>:554/...`). También la usa `ai/selftest.py`, `ai/bot.py` (respaldo de `/foto`) y `ai/bark.py` si `BARK_RTSP` no está definida. |
| `DETECT_RTSP_<CAM>` | URL RTSP para detectores distintos de `garage`, por ejemplo `DETECT_RTSP_PATIOPAPAS`, `DETECT_RTSP_PASILLO`, `DETECT_RTSP_CAM1` y `DETECT_RTSP_CAM2` (`ai/detect.py`, `ai/detect_*.py`). |
| `MODEL` | Archivo de modelo YOLO por defecto (`yolo11n.pt` en `ai/detect.py` y `ai/selftest.py`; `yolo11m.pt` en `ai/.env.example`). |
| `MODEL_<CAM>` | Override opcional de modelo YOLO para una cámara específica (`ai/detect.py`). |
| `CONF` | Umbral mínimo de confianza de detección YOLO (defecto `0.5`, `ai/detect.py`). |
| `COOLDOWN_SECONDS` | Segundos mínimos entre eventos/alertas consecutivos por cámara (defecto `60`, `ai/detect.py`). |
| `FPS` | Cuadros por segundo extraídos para análisis (defecto `3` en `ai/detect.py`; `5` en `ai/.env.example`). |
| `WIDTH` | Ancho de escalado para análisis; la altura se calcula a 16:9 (defecto `960` en `ai/detect.py`; `1280` en `ai/.env.example`). |
| `IMGSZ` | Tamaño de imagen para inferencia YOLO (defecto `640` en `ai/detect.py`; `1280` en `ai/.env.example`). |
| `CONFIRM_FRAMES` | Cuadros consecutivos con persona requeridos antes de confirmar detección (defecto `2` en `ai/detect.py`; `4` en `ai/.env.example`). |
| `FREEZE_TIMEOUT_SECONDS` | Segundos sin recibir cuadros antes de matar `ffmpeg` y reconectar (defecto `30`, `ai/detect.py`). |
| `ANIMAL_CLASSES` | Clases COCO de animales separadas por espacio usadas para suprimir falsos positivos de persona (defecto `15 16`, `ai/detect.py`). |
| `ANIMAL_SUPPRESS_IOU` | IoU mínimo entre caja de persona y animal para descartar el falso positivo cuando la confianza del animal es mayor o igual (defecto `0.5`, `ai/detect.py`). |
| `EVENT_DIR` | Carpeta local para vistas previas (`latest*.jpg`), fotos de eventos y subcarpeta `bark/` (defecto `ai/events`, `ai/detect.py`, `ai/bark.py`, `ai/bot.py`, `ai/backfill_embeddings.py`). |

### Telegram e ingesta hacia la Pi (`ai/.env.example`, `ai/detect.py`, `ai/bark.py`, `ai/bot.py`, `ai/get_chat_id.py`)

| Variable | Propósito |
| --- | --- |
| `TELEGRAM_TOKEN` | Token del bot de Telegram (`<TOKEN_TELEGRAM>`). |
| `TELEGRAM_CHAT_ID` | ID del chat propietario que recibe alertas y puede ejecutar comandos en `ai/bot.py`. |
| `PI_EVENTS_URL` | Endpoint HTTP en la Pi para ingesta de eventos de personas, por ejemplo `http://<IP_DE_LA_PI>:8000/api/cctv/events/ingest`. También sirve como base para derivar las URLs de rostros, embeddings y latido (`ai/faces.py`, `ai/backfill_embeddings.py`, `ai/heartbeat.py`). |
| `PI_INGEST_TOKEN` | Secreto compartido enviado en el encabezado `X-Ingest-Token` en llamadas hacia la Pi (`ai/detect.py`, `ai/bark.py`, `ai/faces.py`, `ai/backfill_embeddings.py`, `ai/heartbeat.py`). |

### Detector de ladridos y vidrio roto (`ai/bark.py`, `ai/bark_*.py`, `ai/.env.example`)

| Variable | Propósito |
| --- | --- |
| `BARK_CAMERA` | Cámara asignada al detector de audio (defecto `garage`; fijado por `ai/bark_patiopapas.py`, `ai/bark_cam1.py` y `ai/bark_cam2.py`). |
| `BARK_RTSP` | URL RTSP de audio para `garage` (si no se define, usa `RTSP_URL`; `ai/bark.py`). |
| `BARK_RTSP_<CAM>` | URL RTSP de audio para otras cámaras, por ejemplo `BARK_RTSP_PATIOPAPAS`, `BARK_RTSP_CAM1`, `BARK_RTSP_CAM2` (`ai/bark.py`, `ai/bark_*.py`). |
| `BARK_LOG_CONF` | Confianza mínima para registrar un ladrido y enviarlo a la Pi (defecto `0.15`, `ai/bark.py`). |
| `BARK_ALERT_CONF` | Puntaje medio mínimo del episodio para avisar por Telegram cuando no hay override en `ai/state.json` (defecto `0.65`; en producción `0.40`, `ai/bark.py`, `ai/bot.py`). |
| `BARK_ALERT_CAMERAS` | Cámaras cuyos ladridos avisan por Telegram (defecto `garage`, es decir Rasmus). Las demás solo registran (`ai/bark.py`). |
| `BARK_SUSTAIN_SECONDS` | Duración mínima del episodio de ladridos para avisar (defecto `30`, `ai/bark_rules.py`). |
| `BARK_EPISODE_GAP` | Silencio máximo en segundos dentro de un mismo episodio (defecto `20`). |
| `BARK_MIN_PEAK_DB` | Volumen medio mínimo en el micrófono, en dBFS; descarta perros lejanos (defecto `-10`). |
| `BARK_CONFIRM` | Ventanas consecutivas (~1 s) requeridas para confirmar un ladrido (defecto `2`, `ai/bark.py`). |
| `BARK_COOLDOWN` | Segundos mínimos entre ladridos registrados (defecto `10`, `ai/bark.py`). |
| `BARK_SHARED_COOLDOWN` | Segundos mínimos entre avisos de ladridos, compartido por todas las cámaras (defecto `1800`, `ai/bark.py`). |
| `FUSION_WINDOW_SECONDS` | Ventana en segundos desde la última detección de persona en la misma cámara para marcar el ladrido como alerta con persona (defecto `20`, `ai/bark.py`). |
| `BARK_FREEZE_TIMEOUT_SECONDS` | Segundos sin recibir ventanas de audio antes de reiniciar `ffmpeg` (defecto `45`, `ai/bark.py`). |
| `PI_BARK_URL` | Endpoint en la Pi para ingesta de eventos de audio, por ejemplo `http://<IP_DE_LA_PI>:8000/api/cctv/bark/ingest` (`ai/bark.py`, `ai/.env.example`). |
| `GLASS_ENABLED` | Habilita (`1`, defecto) o deshabilita (`0` o vacío) la detección paralela de vidrio roto (`ai/bark.py`). |
| `GLASS_LOG_CONF` | Confianza mínima para registrar un evento de vidrio roto (defecto `0.20`, `ai/bark.py`). |
| `GLASS_ALERT_CONF` | Confianza mínima para alertar vidrio roto por Telegram (defecto `0.50`, `ai/bark.py`). |
| `GLASS_CONFIRM` | Ventanas consecutivas para confirmar vidrio roto (defecto `1`, `ai/bark.py`). |
| `GLASS_COOLDOWN` | Segundos mínimos entre registros de vidrio roto (defecto `15`, `ai/bark.py`). |
| `GLASS_ALERT_COOLDOWN` | Segundos mínimos entre alertas de vidrio roto en Telegram (defecto `60`, `ai/bark.py`). |

### Detector de voz (`ai/voice.py`, `ai/voice_transcribe.py`)

| Variable | Propósito |
| --- | --- |
| `VOICE_CAMERA` | Cámara que se escucha (defecto `pasillo`). |
| `VOICE_ALERTS` | `1` avisa por Telegram; `0` (defecto) solo registra. |
| `VOICE_CONF` | Puntaje mínimo de voz por ventana (defecto `0.35`). |
| `VOICE_MIN_DB` | Volumen mínimo en dBFS (defecto `-55`). |
| `VOICE_SHORT_MIN_DB` | Volumen que debe alcanzar un sonido breve para avisar (defecto `-38`); las burbujas de la pecera rondan `-42`. Lo que no llega se guarda sin aviso. |
| `VOICE_CLEAR_RUN` | Ventanas seguidas que cuentan como voz sostenida; avisa aunque sea débil (defecto `3`). |
| `VOICE_CONNECT_GRACE` | Segundos sin avisar tras conectar con la cámara, que anuncia su WiFi en voz alta (defecto `20`). |
| `VOICE_ALERT_COOLDOWN` | Segundos mínimos entre avisos (defecto `60`). |
| `VOICE_CLEAR_COOLDOWN` | Lo mismo para una voz sostenida (defecto `30`). |
| `VOICE_MODEL` | Modelo de Whisper (defecto `small`). |

### Reconocimiento facial y backfill (`ai/faces.py`, `ai/detect.py`, `ai/enroll_faces.py`, `ai/backfill_embeddings.py`, `ai/.env.example`)

| Variable | Propósito |
| --- | --- |
| `FACE_REC_ENABLED` | Habilita (`1`, defecto) o deshabilita (`0`, `false` o vacío) el reconocimiento facial en `ai/detect.py`. |
| `FACE_REC_CAMERAS` | Cámaras separadas por espacio donde se ejecuta reconocimiento facial (defecto `garage patiopapas`, `ai/detect.py`). |
| `FACE_MODEL` | Modelo de InsightFace a cargar (defecto `buffalo_l`, `ai/faces.py`). |
| `FACE_DB` | Ruta del archivo `.npz` con embeddings enrolados localmente (defecto `ai/faces_db.npz`, `ai/faces.py`, `ai/enroll_faces.py`). |
| `FACE_DIR` | Carpeta con subcarpetas por persona para enrolamiento (defecto `ai/faces`, `ai/faces.py`, `ai/enroll_faces.py`). |
| `FACE_SIM_THRESHOLD` | Similitud coseno mínima `[0.0–1.0]` para considerar conocido un rostro (defecto `0.40`, `ai/faces.py`). |
| `FACE_MIN_SIZE` | Lado mínimo en píxeles de la caja del rostro para intentar reconocerlo (defecto `50`, `ai/faces.py`). |
| `FACE_DET_SIZE` | Tamaño cuadrado de entrada de detección para InsightFace (defecto `640`, `ai/faces.py`). |
| `UNKNOWN_ALERT_BURST` | Total de mensajes enviados a Telegram ante un desconocido (primero foto y el resto texto; defecto `5`, `ai/detect.py`). |
| `UNKNOWN_ALERT_GAP_SECONDS` | Pausa en segundos entre mensajes de texto adicionales de la ráfaga de desconocido (defecto `1.5`, `ai/detect.py`). |
| `PI_FACES_URL` | Endpoint en la Pi para descargar rostros conocidos; si se omite, se deriva de `PI_EVENTS_URL` cambiando `/events/ingest` por `/faces/db` (`ai/faces.py`). |
| `FACES_DB_REFRESH_SECONDS` | Intervalo en segundos para refrescar la base de rostros desde la Pi (`0` la deshabilita; defecto `120`, `ai/faces.py`). |
| `BACKFILL_DAYS` | Días hacia atrás que procesa `ai/backfill_embeddings.py` al escanear `EVENT_DIR` (defecto `30`). |

### Gateway de video en vivo HLS (`ai/gateway.py`, `ai/.env.example`)

| Variable | Propósito |
| --- | --- |
| `FFMPEG` | Ruta o binario de `ffmpeg` (defecto `ffmpeg`; usado en `ai/gateway.py` y `ai/transcoder.py`). |
| `GATEWAY_PORT` | Puerto HTTP en el que sirve HLS en todas las interfaces de red (defecto `8090`, `ai/gateway.py`). |
| `GATEWAY_TOKEN` | Secreto opcional exigido en el encabezado `X-Gateway-Token` (`ai/gateway.py`). |
| `GATEWAY_RTSP` | URL RTSP de la cámara `garage` para HLS (`ai/gateway.py`). |
| `GATEWAY_WIDTH` | Ancho de salida por defecto en píxeles (defecto `1280`, `ai/gateway.py`). |
| `GATEWAY_BITRATE` | Bitrate de video por defecto (defecto `2500k`, `ai/gateway.py`). |
| `GATEWAY_CAMERAS` | Lista separada por comas de cámaras adicionales transcodificadas por el gateway (ejemplo `patiopapas` en `ai/.env.example`). |
| `GATEWAY_RTSP_<CAM>` | URL RTSP de cada cámara listada en `GATEWAY_CAMERAS` (`ai/gateway.py`). |
| `GATEWAY_WIDTH_<CAM>` | Override opcional de ancho para una cámara adicional (`ai/gateway.py`). |
| `GATEWAY_BITRATE_<CAM>` | Override opcional de bitrate para una cámara adicional (`ai/gateway.py`). |
| `GATEWAY_SERVE_CAMERAS` | Lista separada por comas de cámaras en modo *serve-only* (el gateway sirve los archivos HLS escritos por otro proceso en `ai/live/<cam>/`; `ai/gateway.py`). |

### Transcodificador de grabaciones (`ai/transcoder.py`, `ai/.env.example`)

| Variable | Propósito |
| --- | --- |
| `PI_SSH` | Alias SSH configurado para conectarse a la Pi mediante `ssh`/`scp` (defecto `gr33n`, `ai/transcoder.py`). |
| `PI_CCTV_ROOT` | Directorio raíz de grabaciones en la Pi (defecto `/mnt/cctv/greeniac/cctv`, `ai/transcoder.py`). |
| `TRANSCODE_CAMERAS` | Cámaras separadas por espacio a transcodificar (defecto `garage patiopapas 321`, `ai/transcoder.py`). |
| `WEB_WIDTH` | Ancho máximo en píxeles de las copias web H.264 sin reescalar hacia arriba (defecto `1280`, `ai/transcoder.py`). |
| `WEB_BITRATE` | Bitrate por defecto para copias web (defecto `1500k`, `ai/transcoder.py`). |
| `WEB_BITRATE_<CAM>` | Override opcional de bitrate web por cámara, por ejemplo `WEB_BITRATE_PATIOPAPAS` (`ai/transcoder.py`, `ai/.env.example`). |
| `WEB_WORKERS` | Número de segmentos convertidos en paralelo (defecto `3`, `ai/transcoder.py`). |
| `WEB_RETENTION_DAYS` | Antigüedad máxima en días de grabaciones a convertir (defecto `7`, alineado con la retención web de `scripts/cctv_backup.sh`; `ai/transcoder.py`). |

### Latido / Watchdog (`ai/heartbeat.py`, `ai/.env.example`)

| Variable | Propósito |
| --- | --- |
| `PI_HEARTBEAT_URL` | Endpoint HTTP del latido en la Pi; si se deja vacío, se deriva de `PI_EVENTS_URL` cambiando `/events/ingest` por `/pc/heartbeat` (`ai/heartbeat.py`). |
| `HEARTBEAT_INTERVAL` | Intervalo en segundos entre envíos de latido (defecto `60`, `ai/heartbeat.py`). |
| `HEARTBEAT_LOGS` | Archivos de log (relativos a `ai/`, separados por espacio o coma) que se vigilan; a la Pi se reporta la mayor antigüedad entre el log y la última imagen de la cámara (defecto: los cinco detectores, `ai/heartbeat.py`). |

### Salud de la PC (`ai/pc_health.py`)

No es un servicio de la bandeja: lo ejecuta la tarea programada de Windows **Greeniac Salud PC** (cada hora en punto y 2 minutos después de iniciar sesión) con `ai/.venv/Scripts/pythonw.exe`. La tarea no se crea sola; en una PC nueva hay que registrarla en el Programador de tareas.

- Avisa por Telegram (`TELEGRAM_TOKEN` y `TELEGRAM_CHAT_ID`) de reinicios inesperados y errores WHEA del registro System.
- Envía un resumen diario a las 7:00, o en cuanto la PC esté encendida después de esa hora: último reinicio, temperaturas de GPU y SSD, uso y disco. No incluye la temperatura del CPU, que requiere administrador.
- Guarda su estado y su log en `%LOCALAPPDATA%\greeniac-salud`.
- Para probarlo sin enviar nada: `python pc_health.py --dry-run --resumen`.

### Credenciales XMeye (`ai/xmeye/_credentials.py`, plantilla `ai/xmeye/_credentials.example.py`)

| Variable | Propósito |
| --- | --- |
| `CAMERAS` | Diccionario `{ "<nombre>": {"cloud_id": "<CLOUD_ID>", "user": "<USUARIO>", "password": "<CONTRASEÑA>"} }` consultado cuando se usa `--camera <nombre>` (como `321` en `ai/xmeye_321.py`). |
| `CLOUD_ID`, `DEVICE_USER`, `DEVICE_PASS` | Credenciales planas por defecto cuando `ai/xmeye/xmeye_cloud_to_rtsp.py` se ejecuta sin `--camera`. |

## Puesta en marcha de ai

1. **Crear `ai/.env`:** Copia `ai/.env.example` a `ai/.env` y completa las URLs RTSP de tus cámaras, los tokens de Telegram y los endpoints/tokens hacia `<IP_DE_LA_PI>` (`ai/.env.example`).
2. **Configurar cámara nube XMeye (si aplica):** Copia `ai/xmeye/_credentials.example.py` a `ai/xmeye/_credentials.py` y agrega la entrada correspondiente (por ejemplo `321`) en `CAMERAS` (`ai/xmeye/_credentials.example.py`, `ai/xmeye_321.py`).
3. **Obtener `TELEGRAM_CHAT_ID` (primera vez):** Con `TELEGRAM_TOKEN` ya en `ai/.env`, envía cualquier mensaje a tu bot desde Telegram y ejecuta desde `ai/` (`ai/get_chat_id.py`):
   ```powershell
   python get_chat_id.py
   ```
   Copia el valor impreso en `TELEGRAM_CHAT_ID` dentro de `ai/.env`.
4. **Probar GPU y acceso RTSP:** Ejecuta `ai/selftest.py` con el Python del entorno virtual para verificar que YOLO corre en `cuda` y procesa 30 cuadros desde `RTSP_URL` (`ai/selftest.py`).
5. **Enrolar rostros conocidos (opcional):** Crea una subcarpeta por persona dentro de `ai/faces/` (por ejemplo `ai/faces/<NOMBRE_PERSONA>/`) con 3 a 5 fotos `.jpg`/`.jpeg`/`.png` y ejecuta desde `ai/` (`ai/enroll_faces.py`):
   ```powershell
   .venv\Scripts\python.exe enroll_faces.py
   ```
   Si `ai/detect.py` ya está corriendo, recargará `faces_db.npz` automáticamente al cambiar su fecha de modificación (`ai/faces.py`, `ai/enroll_faces.py`). Para poblar embeddings de eventos previos en la Pi, ejecuta `python backfill_embeddings.py` desde `ai/` (`ai/backfill_embeddings.py`).
6. **Iniciar la supervisión completa:** Ejecuta `ai/tray.py` con `pythonw.exe` del entorno virtual (el supervisor reutiliza `sys.executable` para lanzar los 14 servicios sin ventanas de consola; `ai/tray.py`). Desde el ícono de bandeja puedes abrir el panel visual (`ai/panel.py`) para monitorear estados, revisar logs o controlar cada servicio individualmente.
7. **Ejecución individual (opcional para pruebas):** También es posible arrancar scripts aislados desde `ai/`, por ejemplo `python detect.py` (`ai/detect.py`) o `python heartbeat.py` (`ai/heartbeat.py`). Su salida se escribe en el archivo `.log` correspondiente dentro de `ai/` (`ai/singleton.py`).

## Solución de problemas

- **El script sale de inmediato con "Ya hay otra instancia corriendo":** `ai/singleton.py` bloquea ejecuciones duplicadas mediante archivos `greeniac_<puerto>.lock` en el directorio temporal de Windows. Verifica en la bandeja (`ai/tray.py`) o en el panel (`ai/panel.py`) si el servicio ya está activo y reinícialo desde ahí.
- **La bandeja no vuelve a arrancar un servicio detenido:** Detener un servicio desde la bandeja o el panel crea un archivo bandera en `ai/.disabled/<script>.off` (`ai/tray.py`). Inícialo o reinícialo desde el menú de bandeja/panel para remover esa marca.
- **Stream congelado o detector que deja de registrar actividad:**
  - `ai/detect.py` reinicia `ffmpeg` (matando el árbol completo con `taskkill /F /T` en Windows) tras `FREEZE_TIMEOUT_SECONDS` (defecto 30 s) sin cuadros; `ai/bark.py` hace lo propio tras `BARK_FREEZE_TIMEOUT_SECONDS` (defecto 45 s).
  - `ai/gateway.py` reinicia `ffmpeg` si no crea `stream.m3u8` en 25 s al arrancar o si el playlist lleva más de 30 s sin actualizarse.
  - `ai/heartbeat.py` reporta la antigüedad (`mtime`) de los logs configurados en `HEARTBEAT_LOGS` (y `99999.0` si el archivo no existe) para que la Pi detecte procesos congelados. Revisa `detector*.log`, `bark*.log`, `gateway.log` y `heartbeat.log`.
- **Errores CUDA *out of memory* (OOM):** `ai/tray.py` espera 10 s entre lanzamientos para evitar picos de VRAM al cargar varios modelos, y `ai/detect.py` invoca `torch.cuda.empty_cache()` ante un OOM. Si el problema persiste con varias cámaras activas, detén detectores que no necesites desde el panel, usa un `MODEL` más ligero (o `MODEL_<CAM>`) o reduce `IMGSZ` (`ai/detect.py`, `ai/tray.py`).
- **Errores de transcodificación o video en vivo con `ffmpeg`:** `ai/gateway.py` y `ai/transcoder.py` decodifican en CPU y codifican en GPU con `h264_nvenc` (evitando `hevc_cuvid` por fallas documentadas). Verifica en `gateway.log` y `transcoder.log` que el binario configurado en `FFMPEG` sea accesible y soporte `h264_nvenc`.
- **Falsos positivos de personas causados por mascotas:** `ai/detect.py` suprime cajas de persona traslapadas con clases de `ANIMAL_CLASSES` (defecto `15 16`) cuando `IoU >= ANIMAL_SUPPRESS_IOU` (`0.5`) y la confianza del animal es mayor o igual a la de persona. Ajusta `ANIMAL_SUPPRESS_IOU`, `CONF` o `CONFIRM_FRAMES` en `ai/.env` si continúan falsas alertas.
- **El reconocimiento facial no identifica rostros o siempre manda alerta normal:**
  - Verifica en `detector*.log` que `insightface` haya cargado sin error, que `FACE_REC_ENABLED` no sea `0`/`false` y que la cámara esté en `FACE_REC_CAMERAS` (`ai/detect.py`, `ai/faces.py`).
  - Si tanto `faces_db.npz` como la base de la Pi (`PI_FACES_URL`) están vacías, `faces.identify()` omite la clasificación y el detector envía alertas normales (`ai/faces.py`).
  - Rostros menores a `FACE_MIN_SIZE` px (defecto `50`) se descartan; para falsos desconocidos, revisa `FACE_SIM_THRESHOLD` (defecto `0.40`) y enrola más fotos con `ai/enroll_faces.py`.
- **`get_chat_id.py` no muestra ningún chat:** Envía primero cualquier mensaje al bot en Telegram y vuelve a ejecutar `python get_chat_id.py` (`ai/get_chat_id.py`).
- **`/foto` en Telegram falla ("¿cámara ocupada?"):** `ai/bot.py` reutiliza `events/latest.jpg` si tiene menos de 10 s; si `ai/detect.py` no está corriendo, abre `RTSP_URL` directamente con `ffmpeg`, lo que puede fallar si la cámara no admite conexiones adicionales (`ai/bot.py`).
- **`transcoder.py` no convierte ni sincroniza grabaciones:** Comprueba el acceso no interactivo con `ssh`/`scp` al alias `PI_SSH`, que exista `PI_CCTV_ROOT` en la Pi (con `/mnt/cctv` montado, según `scripts/cctv_record.sh`) y que los archivos estén dentro de la ventana `WEB_RETENTION_DAYS` (`ai/transcoder.py`). Revisa `transcoder.log`.
- **Fallas en la cámara nube XMeye (`321`):**
  - `ai/xmeye/xmeye_cloud_to_rtsp.py` reintenta el login hasta 20 veces (cada 6 s); el error puede deberse a otra sesión abierta contra el mismo CloudID (como VMS u otra instancia). Si el flujo se detiene por 60 s sin cuadros, intenta reconectar automáticamente. En uso manual admite `--skip-p2p` para forzar relay en redes con NAT simétrico.
  - `ai/xmeye_321.py` graba localmente en `ai/rec/321/` con `-c copy` porque el *framing* HEVC en la nube de esa cámara impide decodificarla en vivo; los segmentos cerrados los sube `ai/transcoder.py` a la Pi (y en la Pi `scripts/cctv_backup.sh` los respalda a R2). Revisa `xmeye_321.log` y `ai/xmeye/_credentials.py`.
