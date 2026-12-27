# Greeniac (Gr33n14c)

> Documentación detallada: [backend, despliegue y API](docs/backend.md) · [servicios de IA en la PC](docs/ia-pc.md)

## Qué es

**Greeniac** es un sistema de monitoreo y control para casa e invernadero centrado en una Raspberry Pi (`backend/app/main.py`, `pcb/README.md`). Con base en los archivos revisados, el proyecto integra cuatro bloques principales:

- **Backend web y tiempo real en la Raspberry Pi:** API construida con FastAPI (`backend/app/main.py`, versión `0.2.0`) que gestiona autenticación, usuarios, menús, permisos, cámaras, CCTV y un canal WebSocket (`/ws/telemetry`) para lecturas de sensores y control de actuadores (`backend/app/main.py`, `frontend/src/app/core/services/realtime.service.ts`). Además sirve la aplicación web compilada en Angular como archivos estáticos (`backend/app/main.py`).
- **Videovigilancia (CCTV) e inteligencia artificial:** grabación continua de cámaras IP en segmentos alineados al reloj en un disco USB de la Raspberry Pi, poda por retención y respaldo fuera de sitio hacia Cloudflare R2 (`deploy/cctv.env.example`, `deploy/systemd/cctv-garage.service`, `deploy/systemd/cctv-prune.service`, `deploy/systemd/cctv-backup.service`), complementado con una PC Windows que ejecuta detección de personas (YOLO), reconocimiento facial (InsightFace), detección de ladridos/sonidos (PANNs), transcodificación de video en vivo por HLS y copias web H.264 de grabaciones (`ai/.env.example`, `ai/tray.py`, `frontend/src/app/features/dashboard/pages/camera/camera.component.ts`).
- **Panel web (SPA en Angular 21):** interfaz responsiva para ver el muro de cámaras en vivo, reproducir grabaciones con marcadores de eventos, controlar el PTZ de la cámara del garage, etiquetar rostros, calibrar detección de sonidos, monitorear sensores/actuadores en tiempo real y administrar usuarios, menús y permisos (`frontend/src/app/app.routes.ts`, `frontend/src/app/features/dashboard/pages/camera/camera.component.ts`, `frontend/src/app/features/dashboard/pages/sensors/sensors.component.ts`).
- **Placa controladora (PCB en KiCad):** diseño de hardware montable sobre el header de 40 pines de la Raspberry Pi junto con un ESP32 DevKitC y 8 relés para accionar cargas del invernadero (`pcb/DESIGN.md`, `pcb/README.md`).

## Arquitectura

El sistema divide la carga entre la **Raspberry Pi** (operación continua, servidor web/API, grabación CCTV y control físico) y una **PC con Windows** (inferencia de IA y transcodificación de video acelerada por GPU).

### Raspberry Pi

- **Backend FastAPI y SPA (`backend/app/main.py`):** expone los routers `auth`, `menu`, `camera`, `cctv`, `users`, `access` y `realtime` (`/ws/telemetry`) en el puerto `8000` (`ai/.env.example`, `frontend/proxy.conf.json`), además de servir el frontend Angular compilado.
- **Tareas en segundo plano (`backend/app/main.py`):** durante el ciclo de vida (`lifespan`) ejecuta el difusor de telemetría (`realtime.broadcaster`), el reconciliador de grabaciones entre el disco USB y la tabla `cctv_recordings` (`cctv.reconcile_recordings`), el vigilante de cámaras (`cctv.camera_watchdog`), el bot de alertas por Telegram con comandos `/armar`, `/desarmar` y `/estado` (`cctv.camera_alert_bot`) y el *watchdog* de la PC (`cctv.pc_watchdog`, *dead man's switch* que avisa si dejan de llegar latidos o de actualizarse los logs de detección).
- **Grabación y mantenimiento CCTV vía `systemd`:**
  - `deploy/systemd/cctv-garage.service` ejecuta `scripts/cctv_record.sh garage` para guardar segmentos (por defecto `SEGMENT_SECONDS=600`, 10 minutos) en `CCTV_ROOT` (`/mnt/cctv/greeniac/cctv`) una vez montado `mnt-cctv.mount` (`deploy/cctv.env.example`).
  - `deploy/systemd/cctv-prune.service` ejecuta `scripts/cctv_prune.sh` para borrar archivos antiguos hasta mantener libres al menos `MIN_FREE_GB=50` (`deploy/cctv.env.example`).
  - `deploy/systemd/cctv-backup.service` ejecuta `scripts/cctv_backup.sh` con `Nice=19` e `IOSchedulingClass=idle` para respaldar grabaciones en Cloudflare R2 sin saturar el disco USB exFAT ni congelar el panel (`deploy/systemd/cctv-backup.service`, `deploy/cctv.env.example`).
- **Cámara local y hardware:** entrega capturas JPEG de la cámara CSI del invernadero/Pecera (`rpicam`) en `/api/camera/photo` (`frontend/src/app/features/dashboard/pages/camera/camera.component.ts`), controla el PTZ por ONVIF (`backend/app/onvif_ptz.py`, `camera.component.ts`) y tiene prevista una PCB controladora de relés, todavía en diseño (`pcb/DESIGN.md`).

### PC (Windows)

> Los nombres internos no coinciden con las etiquetas visibles: `garage` se muestra como "Rasmus", `cam1` como "Patio Papás 2" y `cam2` como "Garage" (`ai/detect.py`).

- **Supervisor en bandeja del sistema (`ai/tray.py`):** corre como instancia única (`ai/singleton.py`), abre un panel de estado y logs (`ai/panel.py`) y supervisa todos los procesos hijos sin ventana (`pythonw.exe` con `CREATE_NO_WINDOW`). Si un servicio cae (y no fue deshabilitado manualmente en `ai/.disabled`), lo relanza de forma escalonada con pausas de 10 segundos para evitar picos de VRAM y errores CUDA OOM al cargar YOLO o PANNs (`ai/tray.py`).
- **Servicios supervisados (`ai/tray.py`, `ai/.env.example`):**
  - **Detección de personas y rostros:** `detect.py` (Garage), `detect_patiopapas.py` (Patio), `detect_pasillo.py` (Pasillo), `detect_cam1.py` (Cam 1) y `detect_cam2.py` (Cam 2). Usan YOLO (por ejemplo `yolo11m.pt`) e InsightFace (por ejemplo `buffalo_l`), envían eventos a `http://<IP_DE_LA_PI>:8000/api/cctv/events/ingest`, sincronizan rostros conocidos desde `/api/cctv/faces/db` y envían alertas por Telegram (`ai/.env.example`).
  - **Detección de ladridos/sonidos:** `bark.py`, `bark_patiopapas.py`, `bark_cam1.py` y `bark_cam2.py` analizan audio con PANNs y envían eventos a `http://<IP_DE_LA_PI>:8000/api/cctv/bark/ingest` (`ai/.env.example`, `ai/tray.py`, `camera.component.ts`).
  - **Video en vivo (HLS):** `gateway.py` escucha en el puerto `8090` (`GATEWAY_PORT`) y transcodifica los flujos RTSP de las cámaras IP (4K a 720p HLS con GPU/NVENC); la Raspberry Pi proxea este flujo hacia el navegador en `/api/cctv/<cam>/hls/stream.m3u8` (`ai/.env.example`, `ai/tray.py`, `camera.component.ts`).
  - **Conversión de grabaciones:** `transcoder.py` genera copias web H.264 (4K a 1080p) reproducibles en navegador a partir de las grabaciones originales H.265 (`ai/tray.py`, `ai/.env.example`, `camera.component.ts`).
  - **Servicios auxiliares:** bot interactivo de Telegram (`bot.py`), puente para cámara en la nube Nevería/321 (`xmeye_321.py`) y envío periódico de latidos hacia `http://<IP_DE_LA_PI>:8000/api/cctv/pc/heartbeat` (`heartbeat.py`, por defecto cada 60 s) (`ai/tray.py`, `ai/.env.example`).

```mermaid
flowchart LR
    subgraph CAM["Cámaras"]
        IPCAMS["Cámaras IP (RTSP :554 / ONVIF PTZ)"]
        CSI["Cámara local Pecera (CSI / rpicam)"]
        CLOUDCAM["Cámara Cloud 321 (Nevería)"]
    end

    subgraph PI["Raspberry Pi"]
        API["Backend FastAPI + SPA Angular (:8000)"]
        SYS["systemd: grabación, poda y respaldo"]
        USB["Disco USB CCTV (/mnt/cctv/...)"]
        PCB["PCB de relés (en diseño)"]
    end

    subgraph PC["PC Windows (supervisor ai/tray.py)"]
        DET["Detectores personas/rostros (detect*.py · YOLO + InsightFace)"]
        BARK["Detectores de sonido (bark*.py · PANNs)"]
        GW["Gateway HLS (gateway.py :8090)"]
        TR["Transcoder H.264 (transcoder.py)"]
        AUX["Bot, Cloud 321 y Latido (bot.py, xmeye_321.py, heartbeat.py)"]
    end

    subgraph EXT["Clientes y servicios externos"]
        WEB["Navegador (Frontend Angular)"]
        TG["Telegram"]
        R2["Cloudflare R2"]
    end

    IPCAMS -- "RTSP" --> SYS
    IPCAMS -- "RTSP" --> DET
    IPCAMS -- "RTSP audio" --> BARK
    IPCAMS -- "RTSP" --> GW
    API -- "ONVIF PTZ (garage)" --> IPCAMS
    CSI -- "JPEG /api/camera/photo" --> API
    CLOUDCAM --> AUX

    SYS -- "Segmentos H.265 (10 min)" --> USB
    API -- "Reconciliación y reproducción" --> USB
    SYS -- "cctv_backup.sh" --> R2
    API -. "previsto" .-> PCB

    DET -- "POST /api/cctv/events/ingest + sync /faces/db" --> API
    BARK -- "POST /api/cctv/bark/ingest" --> API
    AUX -- "POST /api/cctv/pc/heartbeat" --> API
    API -- "Proxy HLS /api/cctv/cam/hls/" --> GW
    TR -- "scp: copias web H.264" --> USB

    WEB -- "REST /api + WS /ws/telemetry + HLS" --> API
    API -- "Watchdogs y comandos" --> TG
    DET -- "Alertas" --> TG
    AUX -- "Bot interactivo" --> TG
```

## Estructura de carpetas

Carpetas principales versionadas:

```text
.
├── ai/                  # Servicios en la PC: detectores YOLO/InsightFace y PANNs, gateway HLS, transcoder, bot, heartbeat, panel y tray
│   └── xmeye/           # Puente cloud-a-RTSP y plantilla de credenciales (_credentials.example.py)
├── backend/             # API FastAPI, configuración, modelos, routers, esquemas, servicios y control ONVIF PTZ
│   ├── alembic/         # Migraciones de esquema de base de datos (Alembic)
│   ├── app/             # Código fuente de la aplicación FastAPI (main.py, core/, models/, routers/, schemas/, services/)
│   └── scripts/         # Utilidades de backend (import_cctv_jsonl.py)
├── deploy/              # Plantilla de entorno CCTV (cctv.env.example) y unidades systemd para la Raspberry Pi
│   └── systemd/         # cctv-garage.service, cctv-backup.service y cctv-prune.service
├── frontend/            # Aplicación web SPA en Angular 21 (configuración, proxy, entornos y código fuente)
│   └── src/app/         # core/ (modelos y servicios), features/ (auth y dashboard), guards/ y shared/ (componentes e interceptores)
├── pcb/                 # Documentación de diseño de la placa controladora (DESIGN.md, README.md) y scripts KiCad
│   └── scripts/         # kcli.ps1 (wrapper kicad-cli) y make_project.py (generador de proyecto con pcbnew)
├── scripts/             # Scripts shell de CCTV en la Raspberry Pi (cctv_record.sh, cctv_prune.sh, cctv_backup.sh)
└── hola_pi.py           # Script de verificación básica del entorno en la Raspberry Pi
```


## Frontend

### Requisitos

Según `frontend/package.json`, `frontend/angular.json` y `frontend/README.md`:

- **Angular:** `^21.2.0` (`@angular/cli` y `@angular/build` `^21.2.6`), con detección de cambios basada en zonas mediante `zone.js` `^0.16.3` (`frontend/src/app/app.config.ts`).
- **TypeScript:** `~5.9.2`.
- **Gestor de paquetes:** `npm` (`packageManager: "npm@10.9.3"` en `frontend/package.json` y `"packageManager": "npm"` en `frontend/angular.json`).
- **Dependencias principales:** `hls.js` (`^1.7.4`) para video en vivo HLS, `lucide-angular` (`^1.0.0`) para iconografía y `rxjs` (`~7.8.0`).
- **Pruebas unitarias:** Vitest (`^4.0.8`) y `jsdom` (`^28.0.0`).

### Puesta en marcha

1. Configurar en `frontend/proxy.conf.json` el destino del backend FastAPI para el prefijo `/api`, apuntando a `http://<IP_DE_LA_PI>:8000` (en el archivo viene configurado un destino sobre el puerto `8000` con `secure: false` y `changeOrigin: true`). Tanto `frontend/src/environments/environment.development.ts` como `frontend/src/environments/environment.ts` usan `apiUrl: ''` (rutas relativas).
2. Desde `frontend/`, iniciar el servidor de desarrollo (`frontend/package.json`, `frontend/README.md`, `frontend/angular.json`):

```bash
ng serve
# o mediante npm
npm start
```

El servidor de desarrollo se abre en `http://localhost:4200/` y en configuración `development` aplica automáticamente `proxy.conf.json` (`frontend/angular.json`, `frontend/README.md`).

Otros scripts disponibles en `frontend/package.json`:
- `npm run watch`: ejecuta `ng build --watch --configuration development`.
- `npm test` (o `ng test`): corre las pruebas unitarias con Vitest (`frontend/package.json`, `frontend/README.md`).

### Build

Para compilar la aplicación para producción desde `frontend/` (`frontend/package.json`, `frontend/angular.json`, `frontend/README.md`):

```bash
ng build
# o mediante npm
npm run build
```

- La configuración por defecto es `production`, con `outputHashing: "all"` y presupuestos de `1.5MB`/`2MB` para el bundle inicial y `32kB`/`48kB` por estilo de componente (`frontend/angular.json`).
- Los archivos generados se guardan en `dist/` (`frontend/README.md`; Angular 17+ produce `dist/<app>/browser/index.html`, formato soportado por `backend/app/main.py`).
- En producción el backend FastAPI sirve la SPA desde la ruta indicada en `FRONTEND_DIST` o desde `backend/public`, enviando `index.html` con `Cache-Control: no-cache, must-revalidate` y devolviendo `404` cuando falta un recurso con extensión (`backend/app/main.py`).

### Seguridad en cliente y navegación

- **Interceptores HTTP (`frontend/src/app/app.config.ts`):**
  - `authInterceptor`: agrega `withCredentials: true`, `X-Requested-With: XMLHttpRequest` y `Accept: application/json` a las peticiones bajo `/api` (`frontend/src/app/shared/interceptors/auth.interceptor.ts`).
  - `csrfInterceptor`: lee la cookie `XSRF-TOKEN` y añade el encabezado `X-XSRF-TOKEN` en métodos distintos de `GET`, `HEAD` y `OPTIONS`, excepto `/api/login` (`frontend/src/app/shared/interceptors/csrf.interceptor.ts`).
  - `sessionExpiredInterceptor`: ante códigos `401` o `419` (excluyendo `/api/login` y `/api/user`) limpia el estado de sesión y redirige a `/login` (`frontend/src/app/shared/interceptors/session-expired.interceptor.ts`).
- **Guards (`frontend/src/app/app.routes.ts`):** `loginGuard` redirige a `/app/home` si ya existe sesión; `authGuard` protege `/app`; `permissionGuard` valida la ruta solicitada contra el árbol de menús del usuario (`AuthService.hasRoute`) y redirige a `/app/home` si no está autorizada (`frontend/src/app/guards/permission.guard.ts`, `frontend/src/app/features/auth/services/auth.service.ts`).

### Pantallas

Rutas definidas en `frontend/src/app/app.routes.ts`:

| Ruta | Componente | Acceso | Funcionalidad comprobada |
| --- | --- | --- | --- |
| `/login` | `LoginComponent` | `loginGuard` | Inicio de sesión con correo, contraseña y opción de recordar (`POST /api/login`); al ingresar restaura la última ruta `/app/...` guardada en `localStorage` (`greeniac_user_settings`) o abre `/app/home` (`login.component.ts`, `user-settings.service.ts`). |
| `/app` (layout) | `ShellComponent` | `authGuard` | Marco principal con barra superior dinámica (`HeaderService`), barra lateral colapsable con submenús flotantes en escritorio y menú superpuesto en móvil (`< 1024px`, `SidebarService`), avatar (`UserAvatarComponent`) y cierre de sesión (`shell.component.ts`). |
| `/app/home` | `HomeComponent` | `authGuard` | Panel de control inicial accesible a cualquier usuario autenticado (`home.component.ts`, `auth.service.ts`). |
| `/app/camera` | `CameraComponent` | `authGuard` + `permissionGuard` | Módulo de cámaras con pestañas en la barra superior: **Muro** (mosaico en vivo con múltiples `HlsTileComponent`, refresco JPEG para Pecera, contadores del día, pantalla completa y modal por cámara), **Pecera** (refresco JPEG encadenado desde `/api/camera/photo`), vistas individuales de cámaras IP (`garage`, `patiopapas`, `pasillo`, `cam1`, `cam2` con HLS en vivo y `321`/Nevería solo grabaciones) con navegador por día, descarga H.265 y reproductor personalizado (`RecPlayerComponent`) con miniatura al pasar sobre la barra y marcadores de personas/ladridos; control **PTZ** por pasos, presets y rondas para `garage`; tabla paginada de **Eventos** con *lightbox*, salto al video y diálogo de etiquetado facial/manual; y tabla paginada de **Sonidos** con clips WAV, indicador de fusión con persona y control de umbral (`/api/cctv/bark/threshold`) (`camera.component.ts`, `hls-tile.component.ts`, `rec-player.component.ts`). |
| `/app/sensores` | `SensorsComponent` | `authGuard` | Telemetría en tiempo real de la Pecera conectada por WebSocket a `/ws/telemetry` (`RealtimeService`, reconexión con *backoff* exponencial hasta 15 s), tarjetas de lecturas y botones bidireccionales para encender/apagar actuadores (`sensors.component.ts`, `realtime.service.ts`). |
| `/app/users` | `UsersComponent` | `authGuard` + `permissionGuard` | Administración CRUD de cuentas de usuario (`/api/users`), estado activo y carga o eliminación de foto de perfil (`/api/users/<id>/photo`) (`users.component.ts`, `users.service.ts`). |
| `/app/menus` | `MenusComponent` | `authGuard` + `permissionGuard` | Administración CRUD del árbol de menús del sistema (padre, etiqueta, ícono, ruta, descripción, orden, acceso libre, niveles de acceso y estado activo en `/api/menus/manage` y `/api/menus`) (`menus.component.ts`, `menus.service.ts`). |
| `/app/accesses` | `AccessesComponent` | `authGuard` + `permissionGuard` | Asignación de permisos por usuario con buscador autocompletable (`UserAutocompleteComponent`), árbol jerárquico con selección en cascada, filtros de búsqueda y estado, aplicación de perfiles preestablecidos (`/api/access-presets`), clonación del perfil de otro usuario y guardado incremental (*delta* en `PUT /api/users/<id>/accesses`) (`accesses.component.ts`, `access.service.ts`). |

## PCB

El directorio `pcb/` documenta el diseño de la placa controladora de actuadores del invernadero (`pcb/DESIGN.md`, `pcb/README.md`).

### Diseño eléctrico y mecánico (`pcb/DESIGN.md`)

- **Formato:** placa personalizada de ~110×90 mm montada sobre la Raspberry Pi por el header hembra de 40 pines con separadores (crece respecto al formato HAT estándar de 65×56 mm de la plantilla inicial para alojar el ESP32 DevKitC y 8 relés).
- **Control redundante (OR por diodos):** cada canal de relé (R1 a R8) se excita a través de un driver **ULN2803A** (8 canales Darlington con diodos de rueda libre integrados). Cada entrada del ULN2803A recibe un OR con diodos `1N4148` (16 en total) desde un GPIO de la Raspberry Pi y un GPIO del ESP32, con resistencia *pull-down* de 10 kΩ a GND (estado por defecto OFF). El aislamiento hacia las cargas de potencia lo brindan los contactos de los 8 relés **SRD-05VDC-SL-C** (SPDT, bobina de 5 V) cableados a borneras de 3 posiciones de 5.08 mm (NO/COM/NC).
- **Alimentación:** la Raspberry Pi se alimenta por su propio USB-C; las bobinas de los relés (~8×70 mA) requieren una entrada externa de **5 V (2–3 A)** mediante *barrel jack* y bornera de 2 posiciones (sin tomar energía del pin 5 V de la Pi); el ESP32 DevKitC (en socket hembra 2×19 de 2.54 mm) se alimenta desde 5 V de la placa (pin VIN/5V con LDO interno a 3V3). Toda la placa comparte **GND común**.
- **Comunicación Pi ⇄ ESP32 y sensores analógicos:**
  - **UART:** Pi GPIO14/15 (pines físicos 8/10) ⇄ ESP32 RX0/TX0.
  - **I2C:** Pi GPIO2/3 (pines físicos 3/5) ⇄ ESP32 IO21/IO22.
  - **ADC del ESP32:** IO32, IO33, IO34, IO35, IO36 y IO39 a header/bornera (evitando los pines de *strapping* 0, 2, 12 y 15).

Mapeo propuesto de relés (`pcb/DESIGN.md`):

| Relé | GPIO Pi (BCM) | Pin físico Pi | GPIO ESP32 | Carga sugerida |
| --- | --- | --- | --- | --- |
| R1 | GPIO5 | 29 | IO4 | Bomba de riego |
| R2 | GPIO6 | 31 | IO5 | Electroválvula |
| R3 | GPIO13 | 33 | IO13 | Ventilación |
| R4 | GPIO16 | 36 | IO14 | Extractor |
| R5 | GPIO19 | 35 | IO16 | Calefacción |
| R6 | GPIO20 | 38 | IO17 | Luz crecimiento |
| R7 | GPIO21 | 40 | IO18 | Nebulizador |
| R8 | GPIO26 | 37 | IO19 | Auxiliar |

### Entorno KiCad, herramientas y estado (`pcb/README.md`, `pcb/DESIGN.md`, `pcb/scripts/make_project.py`)

- **Entorno documentado:** KiCad **10.0.8** en `C:\Program Files\KiCad\10.0\`, con `kicad-cli.exe` y Python integrado con `pcbnew` en `C:\Program Files\KiCad\10.0\bin\python.exe` (`pcb/README.md`).
- **Scripts en `pcb/scripts/`:**
  - `kcli.ps1`: *wrapper* de PowerShell para `kicad-cli` (por ejemplo, `.\scripts\kcli.ps1 version`, `.\scripts\kcli.ps1 pcb drc .\greeniac\greeniac.kicad_pcb` y exportación SVG con `.\scripts\kcli.ps1 pcb export svg --layers "F.Cu,Edge.Cuts" --output .\greeniac\preview.svg .\greeniac\greeniac.kicad_pcb`) (`pcb/README.md`).
  - `make_project.py`: genera una estructura mínima de proyecto KiCad 10 (`.kicad_pro`, `.kicad_sch` y `.kicad_pcb`) usando el módulo `pcbnew` integrado: `& "C:\Program Files\KiCad\10.0\bin\python.exe" .\scripts\make_project.py <dir> <nombre>` (`pcb/README.md`, `pcb/scripts/make_project.py`).
- **Estado del diseño:** la base en KiCad creada desde la plantilla oficial `RaspberryPi-HAT` y la integración con CLI/`pcbnew` están verificadas; quedan pendientes redimensionar el contorno a ~110×90 mm y reubicar header/barrenos, colocar el socket del DevKitC junto con el ULN2803A y los 8 relés, completar el esquemático y la *netlist*, rutear con DRC/ERC limpios y exportar Gerbers, BOM y posiciones para fabricación (`pcb/DESIGN.md`, `pcb/README.md`).

## Limitaciones conocidas

- La telemetría de sensores y los actuadores son **simulados**; todavía no leen ni controlan hardware real (`backend/app/services/sensors.py`).
- El umbral de ladridos de la web se guarda en la Pi (`bark_config.json`), pero `ai/bark.py` no lo lee: usa `ai/state.json` (comando `/ladridos` del bot) o `BARK_ALERT_CONF`.
- No hay `requirements.txt` para `ai/` ni unidades systemd versionadas para todas las cámaras.
