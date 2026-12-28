# Backend, despliegue y API

[← README](../README.md)

## Requisitos del backend

- **Hardware objetivo:** Raspberry Pi 4 (`backend/README.md`, `backend/app/routers/cctv.py`).
- **Python:** Python 3.13 (`backend/README.md`).
- **Base de datos:** PostgreSQL con conexión asíncrona mediante el controlador `asyncpg` (`backend/README.md`, `backend/app/core/config.py`, `backend/app/core/database.py`, `backend/.env.example`).
- **Frameworks y librerías Python comprobables en el código:**
  - `FastAPI` y servidor ASGI `uvicorn` (`backend/README.md`, `backend/app/main.py`).
  - `SQLAlchemy` 2.0 asíncrono (`asyncpg`) y `Alembic` para migraciones (`backend/README.md`, `backend/app/core/database.py`, `backend/alembic/env.py`).
  - `Pydantic` v2 y `pydantic-settings` para validación de esquemas y carga de `.env` (`backend/README.md`, `backend/app/core/config.py`, `backend/app/schemas/auth.py`).
  - `PyJWT` (`jwt`) y `pwdlib` (`PasswordHash.recommended()`, con Argon2 como algoritmo principal y soporte de verificación para hashes bcrypt) (`backend/app/core/security.py`).
  - `numpy` (similitud coseno de embeddings faciales) y `Pillow` (`PIL`, redimensionamiento de imágenes y miniaturas JPEG) (`backend/app/routers/cctv.py`).
- **Utilidades externas del sistema operativo:**
  - `rpicam-jpeg`: captura fotografías desde la cámara CSI conectada a la Raspberry Pi (`backend/app/routers/camera.py`, `backend/app/core/config.py`).
  - `ffmpeg`: captura instantáneas JPEG desde RTSP, genera transmisión en vivo H.264 del sub-stream y realiza transcodificación H.264 al vuelo para reproducciones cuando aún no existe copia web (`backend/app/routers/cctv.py`).
- **Almacenamiento CCTV (opcional según uso):** disco USB montado con los directorios configurados en `CCTV_ROOT` y `CCTV_EVENTS_DIR` (`backend/app/core/config.py`, `backend/app/routers/cctv.py`).

## Configuración del backend y despliegue

El backend carga las variables de entorno desde el archivo `.env` mediante `pydantic-settings` (ignorando variables desconocidas) en `backend/app/core/config.py`. La plantilla `backend/.env.example` incluye un subconjunto base y las variables `PCWATCH_*` comentadas; el listado completo definido en `backend/app/core/config.py` es el siguiente:

| Variable | Valor por defecto | Propósito | Referencia |
| --- | --- | --- | --- |
| `DATABASE_URL` | *(obligatoria)* | Cadena de conexión a PostgreSQL con el driver `asyncpg` (`postgresql+asyncpg://...`). | `backend/app/core/config.py`, `backend/.env.example`, `backend/alembic/env.py` |
| `JWT_SECRET` | *(obligatoria)* | Clave secreta para firmar y validar los tokens JWT. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/core/security.py` |
| `JWT_ALGORITHM` | `HS256` | Algoritmo criptográfico de firma JWT. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/core/security.py` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `120` | Vigencia en minutos del JWT de sesión cuando no se activa la opción `remember` (que usa 7 días). | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/auth.py` |
| `COOKIE_SECURE` | `false` | Fuerza el atributo `Secure` en las cookies `access_token` y `XSRF-TOKEN` (también se activa automáticamente con `X-Forwarded-Proto: https`). | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/auth.py` |
| `COOKIE_SAMESITE` | `lax` | Política `SameSite` aplicada a las cookies de sesión y CSRF. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/auth.py` |
| `CORS_ORIGINS` | `http://localhost:4200` | Lista separada por comas de orígenes permitidos para CORS HTTP y validación de `Origin` en WebSocket. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/main.py`, `backend/app/routers/realtime.py` |
| `FRONTEND_DIST` | `""` | Ruta al frontend Angular compilado que sirve el backend; si está vacía usa `<raíz-backend>/public`. | `backend/app/core/config.py`, `backend/app/main.py` |
| `AVATAR_DIR` | `""` | Directorio donde se guardan los avatares de usuario; si está vacío usa `<raíz-backend>/uploads/avatars`. | `backend/app/core/config.py`, `backend/app/routers/users.py` |
| `CCTV_ROOT` | `/mnt/cctv/greeniac/cctv` | Directorio base en el disco USB donde se almacenan las grabaciones MP4 por cámara y el índice `.r2_index.txt`. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `GARAGE_RTSP_URL` | `""` | URL RTSP de la cámara `garage`; se usa para vivo, snapshots y para obtener host/credenciales del control ONVIF PTZ. | `backend/app/core/config.py`, `backend/app/routers/cctv.py`, `backend/app/onvif_ptz.py` |
| `PATIOPAPAS_RTSP_URL` | `""` | URL RTSP principal en LAN de la cámara `patiopapas` (snapshots y derivación de sub-stream en vivo). | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `PASILLO_RTSP_URL` | `""` | URL RTSP en LAN de la cámara `pasillo` (sub-stream en vivo, snapshots y clasificación como cámara local en el watchdog). | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAM1_RTSP_URL` | `""` | URL RTSP de la cámara registrada con clave `cam1`. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAM2_RTSP_URL` | `""` | URL RTSP de la cámara registrada con clave `cam2`. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `GARAGE_ONVIF_PORT` | `8899` | Puerto del servicio ONVIF PTZ de la cámara `garage`. | `backend/app/core/config.py`, `backend/app/onvif_ptz.py` |
| `CAMERA_ROTATION` | `180` | Rotación en grados (`0` o `180`) pasada a `rpicam-jpeg` para la cámara CSI. | `backend/app/core/config.py`, `backend/app/routers/camera.py` |
| `GARAGE_HLS_GATEWAY` | `""` | URL base del gateway HLS en la PC de la LAN (por ejemplo `http://<IP_DE_LA_PC>:8090`) que el backend proxifica al navegador. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `GARAGE_HLS_TOKEN` | `""` | Secreto compartido enviado en el encabezado `X-Gateway-Token` al consultar el gateway HLS. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CCTV_EVENTS_DIR` | `/mnt/cctv/greeniac/events` | Directorio donde se guardan fotos de detección, miniaturas, eventos de audio/ladridos y `bark_config.json`. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CCTV_INGEST_TOKEN` | `""` | Secreto compartido validado en el encabezado `X-Ingest-Token` para ingesta desde la PC (eventos, embeddings, rostros conocidos, ladridos y latido). | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `TELEGRAM_TOKEN` | `""` | Token del bot de Telegram para alertas de watchdogs y recepción de comandos; si está vacío, deshabilita estos bucles. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `TELEGRAM_CHAT_ID` | `""` | Uno o más IDs de chat de Telegram (separados por coma o espacio) que reciben alertas y pueden operar el bot. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_CAMERAS` | `321` | Claves de cámaras a vigilar por el watchdog (separadas por coma o espacio; vacío = todas las registradas). | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_STALE_SECONDS` | `180` | Segundos máximos sin actualización del segmento más reciente para alertar en cámaras locales con RTSP. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_STALE_SECONDS_PUSHED` | `1500` | Segundos máximos sin nuevos segmentos para cámaras cuyas grabaciones llegan en lotes desde la PC (sin RTSP local, como `321`). | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_INTERVAL` | `30` | Intervalo en segundos entre ciclos de revisión del watchdog de cámaras. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_DEBOUNCE` | `2` | Lecturas consecutivas requeridas antes de cambiar el estado (caída/recuperada) en el watchdog de cámaras. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_REMIND_SECONDS` | `21600` | Segundos entre recordatorios mientras una cámara siga sin señal (`0` envía una sola alerta). | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `CAMWATCH_STATE_FILE` | `""` | Ruta del archivo JSON de estado del watchdog/bot (estado armado por chat y offset de Telegram); vacío usa `<directorio de trabajo>/camwatch_state.json`. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `HOUSE_TELEGRAM_TOKEN`, `HOUSE_TELEGRAM_CHAT_ID` | `""` | Bot y chat para los avisos de la PC y los detectores de la casa; vacíos usan el bot de las cámaras. | `backend/app/core/config.py`, `backend/app/routers/cctv.py` |
| `PCWATCH_STALE_SECONDS` | `600` | Segundos sin recibir latido de la PC antes de alertar que está caída. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |
| `PCWATCH_INTERVAL` | `60` | Intervalo en segundos entre revisiones del watchdog de la PC. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |
| `PCWATCH_DEBOUNCE` | `2` | Lecturas consecutivas necesarias para cambiar el estado de la PC o de cada detector. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |
| `PCWATCH_REMIND_SECONDS` | `21600` | Segundos entre recordatorios mientras la PC o un detector sigan caídos (`0` envía una sola alerta). | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |
| `PCWATCH_DETECTORS` | `garage patiopapas` | Claves de detectores (separadas por espacio o coma) cuya frescura de log se supervisa; vacío desactiva alertas por detector. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |
| `PCWATCH_DETECTOR_STALE_SECONDS` | `180` | Segundos máximos sin actualización del log de un detector antes de reportarlo congelado/caído. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |
| `PCWATCH_STATE_FILE` | `""` | Archivo JSON que persiste el último latido recibido de la PC; vacío usa `<directorio de trabajo>/pc_heartbeat.json`. | `backend/app/core/config.py`, `backend/.env.example`, `backend/app/routers/cctv.py` |

## Puesta en marcha del backend

Pasos documentados en `backend/README.md` y respaldados por `backend/alembic/env.py`, `backend/alembic.ini` y `backend/app/main.py`:

1. **Crear el entorno virtual e instalar dependencias** (`backend/README.md`):

```bash
cd ~/Gr33n14c/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. **Configurar variables de entorno** (`backend/README.md`, `backend/.env.example`, `backend/app/core/config.py`):

```bash
cp .env.example .env
nano .env
```

Edita al menos `DATABASE_URL` y `JWT_SECRET` (además de las variables opcionales de cámaras, HLS, ingesta y Telegram definidas en `backend/app/core/config.py`). Para generar una clave JWT aleatoria (`backend/README.md`):

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

3. **Crear usuario y base de datos en PostgreSQL** (`backend/README.md`):

```sql
CREATE USER greeniac WITH PASSWORD '<CONTRASEÑA_DB>';
CREATE DATABASE greeniac OWNER greeniac;
```

4. **Aplicar las migraciones de Alembic ya versionadas en `backend/alembic/versions/`** (`backend/README.md`, `backend/alembic.ini`, `backend/alembic/env.py`, `backend/app/main.py`):

El backend no crea tablas al arrancar; el esquema lo administra Alembic tomando `DATABASE_URL` desde `settings` (`backend/app/main.py`, `backend/alembic/env.py`).

```bash
alembic upgrade head
```

5. **Sembrar datos iniciales** (`backend/README.md`):

```bash
python seed.py
```

Según `backend/README.md`, este paso crea el árbol de menú y la cuenta administradora inicial (`admin@greeniac.local`, con su contraseña inicial definida en `seed.py`).

6. **Iniciar el servidor** (`backend/README.md`, `backend/app/main.py`):

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

- API disponible en `http://<IP_DE_LA_PI>:8000` y documentación interactiva OpenAPI en `http://<IP_DE_LA_PI>:8000/docs` (`backend/README.md`).
- Durante el arranque (`lifespan` en `backend/app/main.py`), se intenta una conciliación inicial del índice de grabaciones CCTV y se inician en segundo plano cinco tareas: `realtime.broadcaster`, `cctv.reconcile_recordings`, `cctv.camera_watchdog`, `cctv.camera_alert_bot` y `cctv.pc_watchdog`.

## Despliegue en la Raspberry Pi

Lo comprobable en el código sobre la operación en la Raspberry Pi es lo siguiente:

- **Entrega del frontend compilado (SPA):** el backend está preparado para servir directamente la compilación estática de Angular desde `FRONTEND_DIST` o, en su defecto, `<raíz-backend>/public`, aceptando `index.html` en esa carpeta o en un subdirectorio inmediato (como `browser/index.html` de Angular 17+) (`backend/app/main.py`, `backend/app/core/config.py`). El archivo `index.html` se entrega con `Cache-Control: no-cache, must-revalidate` para evitar assets cacheados tras un despliegue, y las rutas con extensión inexistentes responden `404` en lugar de caer al `index.html` (`backend/app/main.py`).
- **Operación detrás de proxy inverso o Cloudflare Tunnel:**
  - La protección contra fuerza bruta en el login lee el encabezado `X-Forwarded-For` (tomando la primera IP) para identificar al cliente real detrás de un proxy como nginx (`backend/app/routers/auth.py`).
  - Las cookies de sesión (`access_token` y `XSRF-TOKEN`) marcan `Secure` automáticamente cuando `COOKIE_SECURE=true` o cuando llega `X-Forwarded-Proto: https` (por ejemplo, a través de Cloudflare Tunnel) (`backend/app/routers/auth.py`).
  - Los recursos multimedia CCTV incluyen políticas explícitas para evitar fugas en caché de CDN o congelamiento de listas HLS: `Cache-Control: no-store, private` en grabaciones y streams, `private, max-age=31536000, immutable` en imágenes de eventos/ladridos y `CDN-Cache-Control: no-store` / `Cloudflare-CDN-Cache-Control: no-store` en el proxy HLS (`backend/app/routers/cctv.py`).
  - La variable `CORS_ORIGINS` debe incluir los orígenes válidos del cliente tanto para CORS HTTP como para la validación de `Origin` en `/ws/telemetry` (`backend/app/main.py`, `backend/app/routers/realtime.py`).
- **Grabaciones CCTV y conciliación con disco USB:**
  - Los servicios grabadores (`cctv-<camera>`, referenciados en comentarios de `backend/app/routers/cctv.py`) escriben segmentos MP4 directamente en `<CCTV_ROOT>/<camara>/`.
  - La tarea `reconcile_recordings` escanea cada 60 segundos (`RECONCILE_INTERVAL`) los directorios por cámara para mantener sincronizada la tabla `cctv_recordings` con archivos nuevos, eliminaciones por retención, copias reproducibles en `web/<nombre>` y el índice `.r2_index.txt` generado por el respaldo a R2 (`cctv_backup.sh`, referenciado en `backend/app/routers/cctv.py`).
  - Si `CCTV_ROOT` no está montado o es ilegible al arrancar o durante un ciclo, el arranque no se bloquea y el reconciliador omite la cámara sin borrar sus filas en la base de datos (`backend/app/main.py`, `backend/app/routers/cctv.py`).
- **Colaboración con una PC en la LAN:**
  - El backend puede proxificar video HLS 720p generado en la PC mediante `GARAGE_HLS_GATEWAY` y `GARAGE_HLS_TOKEN`, evitando transcodificación pesada en la Pi (`backend/app/core/config.py`, `backend/app/routers/cctv.py`).
  - Los detectores de la PC autentican con `X-Ingest-Token` (`CCTV_INGEST_TOKEN`) para enviar eventos de detección, embeddings, audio/capturas de ladridos y latidos periódicos, así como para descargar la base de rostros conocidos (`backend/app/routers/cctv.py`).
- **Alertas y bot de Telegram en segundo plano:**
  - Al definir `TELEGRAM_TOKEN` y `TELEGRAM_CHAT_ID`, se activan `camera_watchdog` (vigila la antigüedad del último `.mp4` por cámara), `pc_watchdog` (vigila el latido de la PC y la frescura de logs de cada detector) y `camera_alert_bot` (long-polling de comandos `estado`, `armar`, `desarmar` y `ayuda`, con armado independiente por chat autorizado) (`backend/app/routers/cctv.py`).
  - El estado se guarda en disco (`CAMWATCH_STATE_FILE` / `camwatch_state.json` y `PCWATCH_STATE_FILE` / `pc_heartbeat.json`) para sobrevivir reinicios del backend (`backend/app/routers/cctv.py`).

## API

### Autenticación (`backend/app/routers/auth.py`)

| Método | Ruta | Resumen |
| --- | --- | --- |
| `POST` | `/api/login` | Autentica al usuario (con bloqueo temporal por IP ante intentos fallidos), devuelve usuario y menús, y establece las cookies `access_token` (httpOnly) y `XSRF-TOKEN`. |
| `POST` | `/api/logout` | Cierra la sesión y elimina las cookies `access_token` y `XSRF-TOKEN` (requiere sesión y CSRF). |
| `GET` | `/api/user` | Devuelve el usuario autenticado, su árbol de menús y refresca la cookie `XSRF-TOKEN`. |

### Menús (`backend/app/routers/menu.py`)

| Método | Ruta | Resumen |
| --- | --- | --- |
| `GET` | `/api/menus` | Devuelve el árbol de menús visible para el usuario autenticado. |
| `GET` | `/api/menus/manage` | Lista plana de todos los menús para administración (requiere acceso a `/app/menus`). |
| `POST` | `/api/menus` | Crea un elemento de menú (requiere acceso a `/app/menus` y CSRF). |
| `PUT` | `/api/menus/{menu_id}` | Actualiza un elemento de menú existente (requiere acceso a `/app/menus` y CSRF). |
| `DELETE` | `/api/menus/{menu_id}` | Elimina un elemento de menú sin submenús y borra sus permisos asociados (requiere acceso a `/app/menus` y CSRF). |

### Cámara CSI y utilidades (`backend/app/routers/camera.py`)

| Método | Ruta | Resumen |
| --- | --- | --- |
| `GET` | `/api/camera/photo` | Captura y devuelve una imagen JPEG en vivo con `rpicam-jpeg` (`Cache-Control: no-store`). |
| `GET` | `/api/health` | Verificación de estado del servicio (`{"status": "ok", "service": "greeniac"}`). |
| `GET` | `/api/hello` | Endpoint de prueba con parámetro de consulta opcional `name`. |

### CCTV — consulta, reproducción, PTZ y eventos (`backend/app/routers/cctv.py`, `router`)

Todos los endpoints de este router requieren sesión autenticada (`get_current_user`).

| Método | Ruta | Resumen |
| --- | --- | --- |
| `GET` | `/api/cctv/cameras` | Lista las cámaras configuradas (`garage`, `patiopapas`, `pasillo`, `cam1`, `cam2`, `321`). |
| `GET` | `/api/cctv/{camera}/days` | Lista fechas (`YYYY-MM-DD`) con grabaciones indexadas para la cámara. |
| `GET` | `/api/cctv/{camera}/recordings` | Lista segmentos grabados para una fecha (`?date=YYYY-MM-DD`). |
| `GET` | `/api/cctv/{camera}/file/{name}` | Descarga el segmento MP4 original (soporta `Range`). |
| `GET` | `/api/cctv/{camera}/play/{name}` | Sirve reproducción H.264 (`web/<name>` si existe; en caso contrario transcodifica con `ffmpeg` al vuelo). |
| `GET` | `/api/cctv/{camera}/live` | Transcodifica y transmite en vivo el sub-stream RTSP como MP4 fragmentado H.264. |
| `GET` | `/api/cctv/{camera}/hls/{filename}` | Proxy autenticado de `stream.m3u8` y segmentos `seg_NNNNN.ts` desde `GARAGE_HLS_GATEWAY`. |
| `GET` | `/api/cctv/{camera}/snapshot` | Captura y devuelve un cuadro JPEG en vivo desde el sub-stream RTSP. |
| `POST` | `/api/cctv/{camera}/ptz/move` | Inicia movimiento continuo PTZ vía ONVIF (solo cámara `garage`). |
| `POST` | `/api/cctv/{camera}/ptz/stop` | Detiene todo movimiento PTZ (solo cámara `garage`). |
| `POST` | `/api/cctv/{camera}/ptz/step` | Realiza un paso discreto PTZ con parada automática (solo cámara `garage`). |
| `GET` | `/api/cctv/{camera}/ptz/presets` | Lista presets PTZ guardados y el estado del patrullaje (solo cámara `garage`). |
| `POST` | `/api/cctv/{camera}/ptz/goto/{token}` | Mueve la cámara a un preset PTZ guardado (solo cámara `garage`). |
| `POST` | `/api/cctv/{camera}/ptz/preset` | Guarda la posición actual como preset PTZ (solo cámara `garage`). |
| `DELETE` | `/api/cctv/{camera}/ptz/preset/{token}` | Elimina un preset PTZ guardado (solo cámara `garage`). |
| `POST` | `/api/cctv/{camera}/ptz/tour` | Inicia o detiene el patrullaje de presets gestionado por el backend (solo cámara `garage`). |
| `GET` | `/api/cctv/events` | Lista los eventos recientes de detección de personas (`?limit=100`, rango 1–500). |
| `GET` | `/api/cctv/events/{event_id}/suggest` | Sugiere una persona mediante similitud coseno contra `cctv_known_faces` y lista nombres conocidos. |
| `POST` | `/api/cctv/events/{event_id}/label` | Asigna un nombre al evento y registra/actualiza su embedding si está disponible. |
| `DELETE` | `/api/cctv/events/{event_id}/label` | Elimina la etiqueta a nivel evento y limpia enrolamientos que ya no estén en uso. |
| `GET` | `/api/cctv/events/{event_id}/faces` | Lista los rostros detectados del evento con bounding box, etiqueta actual y sugerencia. |
| `POST` | `/api/cctv/events/{event_id}/faces/{face_idx}/label` | Etiqueta un rostro específico del evento, lo registra como rostro conocido y actualiza el resumen del evento. |
| `DELETE` | `/api/cctv/events/{event_id}/faces/{face_idx}/label` | Quita la etiqueta de un rostro específico y recalcula el resumen del evento. |
| `GET` | `/api/cctv/events/img/{name}` | Sirve la imagen JPEG de un evento de detección (`?thumb=true` para miniatura). |
| `GET` | `/api/cctv/bark/events` | Lista eventos recientes de detección de audio/ladridos (`?limit=200`, rango 1–1000). |
| `GET` | `/api/cctv/bark/clip/{name}` | Sirve el archivo de audio WAV de un evento de ladrido. |
| `GET` | `/api/cctv/bark/img/{name}` | Sirve la imagen JPEG de un evento de ladrido (`?thumb=true` para miniatura). |
| `GET` | `/api/cctv/bark/threshold` | Obtiene el umbral configurado para alertas de ladridos (por defecto `0.3`). |
| `POST` | `/api/cctv/bark/threshold` | Actualiza el umbral de alertas de ladridos (`0.05` a `0.95`) en `bark_config.json`. |

### CCTV — ingesta y sincronización con la PC (`backend/app/routers/cctv.py`, `ingest_router`)

Todos los endpoints de este router se autentican mediante el encabezado `X-Ingest-Token` (sin cookie de sesión).

| Método | Ruta | Resumen |
| --- | --- | --- |
| `POST` | `/api/cctv/events/ingest` | Recibe una foto de detección de personas, genera imagen 720p + miniatura y registra el evento y sus rostros (`faces`) en la base de datos. |
| `POST` | `/api/cctv/events/embedding` | Completa o reemplaza el embedding principal y los rostros (`faces`) de un evento existente por `(camera, ts)`. |
| `GET` | `/api/cctv/faces/db` | Exporta todos los embeddings de `cctv_known_faces` en base64 para el detector de la PC. |
| `POST` | `/api/cctv/bark/ingest` | Recibe un evento de audio/ladrido (clip WAV, imagen opcional, puntaje y tipo) y lo indexa en la base de datos. |
| `POST` | `/api/cctv/pc/heartbeat` | Recibe el latido de la PC y las antigüedades de logs por detector para `pc_watchdog`. |

### Usuarios (`backend/app/routers/users.py`)

Los endpoints de administración requieren sesión autenticada y acceso al menú `/app/users` (más CSRF en operaciones mutantes); `GET /api/users/{user_id}/photo` solo requiere sesión autenticada.

| Método | Ruta | Resumen |
| --- | --- | --- |
| `GET` | `/api/users` | Lista todos los usuarios ordenados por ID. |
| `POST` | `/api/users` | Crea un usuario validando correo único y contraseña de al menos 6 caracteres (hasheada). |
| `PUT` | `/api/users/{user_id}` | Actualiza correo, nombre, estado y opcionalmente la contraseña de un usuario. |
| `DELETE` | `/api/users/{user_id}` | Elimina un usuario y sus permisos de menú (impide eliminar la propia cuenta). |
| `POST` | `/api/users/{user_id}/photo` | Sube o reemplaza el avatar del usuario (redimensionado a 512 px + miniatura de 150 px). |
| `GET` | `/api/users/{user_id}/photo` | Devuelve el avatar almacenado del usuario. |
| `DELETE` | `/api/users/{user_id}/photo` | Elimina el avatar y su miniatura de forma idempotente. |

### Accesos y permisos (`backend/app/routers/access.py`)

Todos los endpoints requieren sesión autenticada y acceso al menú `/app/accesses`.

| Método | Ruta | Resumen |
| --- | --- | --- |
| `GET` | `/api/users/search` | Autocompletado de usuarios por nombre o correo (`?query=...`, máximo 10 resultados). |
| `GET` | `/api/menus/hierarchy` | Devuelve el árbol de menús activos con nivel de profundidad para la pantalla de accesos. |
| `GET` | `/api/access-levels` | Lista los niveles de acceso activos ordenados por prioridad. |
| `GET` | `/api/users/{user_id}/accesses` | Devuelve los permisos de menú activos de un usuario. |
| `PUT` | `/api/users/{user_id}/accesses` | Aplica cambios delta (`add`, `update`, `delete` con borrado lógico) sobre los permisos de un usuario (requiere CSRF). |
| `GET` | `/api/access-presets` | Lista los presets de acceso activos con sus combinaciones de menú y nivel. |

### Tiempo real (`backend/app/routers/realtime.py`)

| Método | Ruta | Resumen |
| --- | --- | --- |
| `WS` | `/ws/telemetry` | WebSocket autenticado con la cookie JWT `access_token` y validación de `Origin` contra `CORS_ORIGINS`; envía snapshot inicial, telemetría periódica cada 2 s y acepta comandos `command` (`on`/`off`/`toggle` sobre actuadores) y `ping`/`pong`. |

### Frontend estático (`backend/app/main.py`)

| Método | Ruta | Resumen |
| --- | --- | --- |
| `GET` | `/{full_path:path}` | Registrado condicionalmente si existe el build del frontend (`include_in_schema=False`); sirve archivos estáticos o `index.html` para rutas SPA. |
