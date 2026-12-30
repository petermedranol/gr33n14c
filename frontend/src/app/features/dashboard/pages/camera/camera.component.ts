import {
  AfterViewInit,
  Component,
  ElementRef,
  HostListener,
  OnDestroy,
  OnInit,
  TemplateRef,
  ViewChild,
  computed,
  signal,
  inject,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { LucideAngularModule } from 'lucide-angular';
import { HttpClient } from '@angular/common/http';
import Hls from 'hls.js';
import { environment } from '../../../../../environments/environment';
import { HeaderService } from '../../../../core/services/header.service';
import { UserSettingsService } from '../../../../core/services/user-settings.service';
import { HlsTileComponent } from './hls-tile.component';
import { RecPlayerComponent, PlayerMarker } from './rec-player.component';

// ─── API shapes ─────────────────────────────────────────────────────────────

interface CctvCamera {
  id: string;
  name: string;
}

interface Recording {
  name: string;
  date: string;
  start: string;      // ISO datetime  e.g. "2026-11-17T09:43:00"
  size: number;       // bytes
  backed_up: boolean; // already uploaded to Cloudflare R2
  web_ready: boolean; // PC has converted a browser-playable H.264 copy
}

interface DetectionEvent {
  id: number;
  camera: string;
  ts: string;
  count: number;
  file: string;
  start: string;       // ISO datetime
  web_ready?: boolean; // the segment holding it has a browser-playable copy
  has_clip?: boolean;  // a recording still covers this moment (false = clip gone)
  person_name?: string | null;
}

interface BarkEvent {
  camera: string;      // which camera logged it (garage / patiopapas)
  ts: string;
  score: number;       // 0..1 bark intensity from PANNs
  person: number;      // 1 if a person was on camera (fusion)
  file: string;        // wav clip name
  img: string;         // snapshot name ('' if none)
  start: string;       // ISO datetime
  web_ready?: boolean; // the segment holding it has a browser-playable copy
  has_clip?: boolean;  // a recording still covers this moment (false = clip gone)
  kind?: string;       // sound type: 'bark' (dog) or 'glass' (broken glass)
}

// A single detected face inside a detection event, as shown/edited in the label dialog.
interface LabelFace {
  face_idx: number;
  bbox: number[];                                   // [x1,y1,x2,y2] in the full 1280x720 image, or [] for old events
  person_name: string | null;
  suggestion: { name: string; score: number } | null;
  input: string;                                    // the name being typed/picked for this face
  saving: boolean;
  saved: boolean;
}

// ─── Camera selector type ────────────────────────────────────────────────────

type CameraId = 'muro' | 'greenhouse' | 'garage' | 'patiopapas' | 'pasillo' | 'cam1' | 'cam2' | '321' | 'eventos' | 'ladridos';

// Tiles shown on the live wall ("Muro"). kind drives how each is rendered:
//   hls  → live HLS tile (app-hls-tile)   jpeg → greenhouse JPEG refresh
//   soon → placeholder (Nevería/321 is cloud recordings-only, no live yet)
interface WallTile {
  id: CameraId; label: string; icon: string;
  kind: 'hls' | 'jpeg' | 'soon';
  hasDetect: boolean;  // has a person/bark detector → show "today" badges
  hasRec: boolean;     // has stored recordings → show the "grabaciones" action
}

// IP cameras share the same UI (recordings + detection events + live).
// PTZ and bark detection are Garage-only.
const IP_CAMERAS: CameraId[] = ['garage', 'patiopapas', 'pasillo', 'cam1', 'cam2', '321'];
// Cameras with a working live feed. 321 (Nevería) is a cloud cam whose stream only
// passes through (can't be decoded for live), so it's recordings-only.
const LIVE_CAMERAS: CameraId[] = ['garage', 'patiopapas', 'pasillo', 'cam1', 'cam2'];

interface CameraTab {
  id: CameraId;
  label: string;
  icon: string;
}

@Component({
  selector: 'app-camera',
  standalone: true,
  imports: [CommonModule, FormsModule, LucideAngularModule, HlsTileComponent, RecPlayerComponent],
  templateUrl: './camera.component.html',
  styleUrl: './camera.component.scss',
})
export class CameraComponent implements OnInit, AfterViewInit, OnDestroy {
  private http = inject(HttpClient);
  private header = inject(HeaderService);
  private settings = inject(UserSettingsService);
  private api = environment.apiUrl;

  // Tabs are rendered into the shell top bar via this template.
  @ViewChild('headerActions') headerActionsTpl!: TemplateRef<unknown>;

  // ─── Camera tabs ──────────────────────────────────────────────────────────
  tabs: CameraTab[] = [
    { id: 'muro',       label: 'Muro',        icon: 'layout-dashboard' },
    { id: 'greenhouse', label: 'Pecera',      icon: 'leaf' },
    { id: 'garage',     label: 'Rasmus',      icon: 'warehouse' },
    { id: 'patiopapas', label: 'Patio Papás', icon: 'house' },
    { id: 'pasillo',    label: 'Pasillo',     icon: 'route' },
    { id: 'cam1',       label: 'Patio Papás 2',       icon: 'camera' },
    { id: 'cam2',       label: 'Garage',       icon: 'camera' },
    { id: '321',        label: 'Nevería',     icon: 'cloud' },
    { id: 'eventos',    label: 'Eventos',     icon: 'images' },
    { id: 'ladridos',   label: 'Sonidos',    icon: 'audio-lines' },
  ];

  // The live wall tiles (Muro). Garage + Patio Papás + Pasillo + Cam 1/2 are live
  // HLS; Invernadero (Pecera) is the Pi's JPEG refresh. Nevería (321) stays in the
  // tabs for recordings but is not on the Muro.
  wallTiles: WallTile[] = [
    { id: 'garage',     label: 'Rasmus',      icon: 'warehouse', kind: 'hls',  hasDetect: true,  hasRec: true },
    { id: 'patiopapas', label: 'Patio Papás', icon: 'house',     kind: 'hls',  hasDetect: true,  hasRec: true },
    { id: 'pasillo',    label: 'Pasillo',     icon: 'route',     kind: 'hls',  hasDetect: true,  hasRec: true },
    { id: 'cam1',       label: 'Patio Papás 2',       icon: 'camera',    kind: 'hls',  hasDetect: true,  hasRec: true },
    { id: 'cam2',       label: 'Garage',       icon: 'camera',    kind: 'hls',  hasDetect: true,  hasRec: true },
    { id: 'greenhouse', label: 'Pecera',      icon: 'leaf',      kind: 'jpeg', hasDetect: false, hasRec: false },
  ];

  activeCamera = signal<CameraId>('muro');

  // ─── Live feed ────────────────────────────────────────────────────────────
  // Greenhouse (CSI) is a fast local JPEG refresh; Garage (IP) is an HLS stream
  // produced by the PC (GPU/NVENC) and proxied by the backend — smooth 720p that
  // survives hiccups and passes cleanly through Cloudflare.
  imgSrc         = signal<string>(`${this.api}/api/camera/photo`);
  garageLoading  = signal<boolean>(true);  // spinner until the live video starts
  imgError       = signal<string | null>(null);

  private intervalId: ReturnType<typeof setInterval> | null = null;

  // Garage live <video> element (conditionally rendered) + its hls.js player.
  private hls: Hls | null = null;
  @ViewChild('garageVideo') set garageVideo(ref: ElementRef<HTMLVideoElement> | undefined) {
    if (ref && this.hasLive(this.activeCamera()) && !this.selectedRecording()) {
      this.attachHls(ref.nativeElement);
    } else {
      this.detachHls();
    }
  }

  /** Is this an IP camera (garage/patiopapas/321) — i.e. the recordings+events UI? */
  isIpCam(id: string): boolean {
    return (IP_CAMERAS as string[]).includes(id);
  }

  /** Does this camera have a working live feed? (321/Nevería is recordings-only.) */
  hasLive(id: string): boolean {
    return (LIVE_CAMERAS as string[]).includes(id);
  }

  // ─── Recordings panel (Garage only) ───────────────────────────────────────
  availableDays    = signal<string[]>([]);
  selectedDay      = signal<string>('');
  recordings       = signal<Recording[]>([]);
  selectedRecording = signal<Recording | null>(null);
  videoError       = signal<boolean>(false);
  recordingsError  = signal<string | null>(null);
  daysError        = signal<string | null>(null);

  // ─── Events gallery ────────────────────────────────────────────────────────
  events      = signal<DetectionEvent[]>([]);
  eventsError = signal<string | null>(null);
  // Map of recording filename → detection events that fall inside its 10-min window.
  private recEventsMap = signal<Record<string, DetectionEvent[]>>({});

  // ─── Label dialog (etiquetar quién es cada persona del evento) ─────────────
  // A detection can hold several faces; we show each one (its crop, its suggestion
  // and its own name input) so they can be labeled independently.
  labelEvent   = signal<DetectionEvent | null>(null);
  labelFaces   = signal<LabelFace[]>([]);
  labelPeople  = signal<string[]>([]);
  labelLoading = signal<boolean>(false);
  labelError   = signal<string | null>(null);
  // Manual labeling fallback: used when no face was detected (person facing away /
  // too dark). We label the whole event by free text instead of per-face.
  labelManualName   = signal<string>('');
  labelManualSaving = signal<boolean>(false);

  // Lightbox (full-screen image preview).
  lightboxImg = signal<string | null>(null);

  // ─── Lifecycle ────────────────────────────────────────────────────────────

  ngOnInit(): void {
    // Restore the last active tab so a refresh keeps you where you were.
    this.activate(this.settings.get<CameraId>('cameraTab', 'muro'));
  }

  ngAfterViewInit(): void {
    // Publish the tabs into the shell top bar (deferred to avoid CD conflict).
    Promise.resolve().then(() => this.header.setActions(this.headerActionsTpl));
  }

  ngOnDestroy(): void {
    this.clearInterval();
    this.detachHls();
    this.header.clear();
  }

  // ─── Tab switching ────────────────────────────────────────────────────────

  selectCamera(id: CameraId): void {
    if (this.activeCamera() === id) return;
    this.settings.set('cameraTab', id);  // remember across refresh
    this.activate(id);
  }

  /** Switch to a tab and run its setup (shared by clicks and restore-on-load). */
  private activate(id: CameraId): void {
    this.clearInterval();
    this.detachHls();  // stop any running Garage live by default
    this.activeCamera.set(id);
    // On mobile the tabs are hidden in a menu, so the top bar says which one is open.
    this.header.set({
      title: 'Cámaras en vivo',
      subtitle: this.tabs.find(tab => tab.id === id)?.label,
      icon: 'camera',
    });
    this.imgError.set(null);

    if (id === 'muro') {
      // Live wall: the per-tile HLS players self-manage; we just load events/barks
      // (for the per-camera "today" badges) and the greenhouse JPEG for its tile.
      this.loadEvents();
      this.loadBarkEvents();
      this.startGreenhouse();
    } else if (this.isIpCam(id)) {
      // The HLS player attaches once the <video> renders (see garageVideo setter).
      this.selectedRecording.set(null);  // don't carry a recording across cameras
      this.videoError.set(false);
      this.garageLoading.set(this.hasLive(id));  // spinner only while a live feed loads
      this.loadDays();
      this.loadEvents();          // to flag which recordings had a detection
      this.loadBarkEvents();      // bark markers on the seek bar (both IP cameras)
      if (id === 'garage') {
        this.loadPresets();       // PTZ presets + patrol status (Garage-only)
      }
    } else if (id === 'eventos') {
      this.loadEvents();
    } else if (id === 'ladridos') {
      this.loadBarkEvents();
      this.loadBarkThreshold();
    } else {
      this.startGreenhouse();
    }
  }

  // ─── Greenhouse JPEG refresh ───────────────────────────────────────────────

  private greenhouseActive = false;

  private startGreenhouse(): void {
    this.greenhouseActive = true;
    this.imgSrc.set(`${this.api}/api/camera/photo?t=${Date.now()}`);
    // The next frame is requested from onImgLoad/onImgError (chained), never on a
    // fixed interval — each rpicam capture is ~1s, so a fast interval piles up
    // requests and locks the camera ("in use by another process").
  }

  /** Request the next greenhouse frame, but only after the current one settled. */
  private scheduleGreenhouseFrame(delay: number): void {
    if (!this.greenhouseActive) return;
    this.intervalId = setTimeout(() => {
      if (this.greenhouseActive) {
        this.imgSrc.set(`${this.api}/api/camera/photo?t=${Date.now()}`);
      }
    }, delay);
  }

  private clearInterval(): void {
    this.greenhouseActive = false;
    if (this.intervalId !== null) {
      clearTimeout(this.intervalId);
      this.intervalId = null;
    }
  }

  // ─── Live feed load/error events ───────────────────────────────────────────

  onImgLoad(): void {
    this.imgError.set(null);
    this.scheduleGreenhouseFrame(250);   // next frame shortly after this one loaded
  }

  onImgError(): void {
    this.imgError.set('No se pudo cargar la imagen de la cámara.');
    this.scheduleGreenhouseFrame(1500);  // back off, but keep trying
  }

  /** Spinner off once the live video starts playing. */
  onLivePlaying(): void {
    this.garageLoading.set(false);
    this.imgError.set(null);
  }

  // ─── Garage live via HLS (produced by the PC gateway) ───────────────────────

  private liveVideo: HTMLVideoElement | null = null;
  private liveWatchdog: ReturnType<typeof setInterval> | null = null;

  /** Attach an hls.js player to the live <video> and keep it glued to the live edge.
   *  A watchdog nudges playback forward if it stalls or drifts behind — otherwise a
   *  standard HLS <video> can freeze on one frame ("the seconds stop advancing"). */
  private attachHls(video: HTMLVideoElement): void {
    if (this.hls) return;  // already attached to this element
    this.liveVideo = video;
    const url = `${this.api}/api/cctv/${this.activeCamera()}/hls/stream.m3u8`;

    if (Hls.isSupported()) {
      const hls = new Hls({
        // Sit further behind the live edge and buffer more so a flaky source (e.g.
        // Patio Papás over the WiFi repeater) can hiccup without the view freezing.
        // Trade-off: ~6 s of latency, fine for monitoring.
        liveSyncDurationCount: 6,        // target ~6s behind the live edge (6 segments buffered)
        liveMaxLatencyDurationCount: 12, // only jump forward if we fall 12s behind
        maxLiveSyncPlaybackRate: 1.2,    // gentle catch-up (less visible speed-up)
        maxBufferLength: 60,
        backBufferLength: 30,
      });
      this.hls = hls;
      hls.loadSource(url);
      hls.attachMedia(video);
      hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
      hls.on(Hls.Events.FRAG_BUFFERED, () => this.onLivePlaying());
      hls.on(Hls.Events.ERROR, (_evt, data) => {
        if (!data.fatal) return;
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
          hls.startLoad();
        } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
          hls.recoverMediaError();
        } else {
          this.detachHls();
        }
      });
      this.startLiveWatchdog();
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      // Safari / iOS play HLS natively.
      video.src = url;
      video.addEventListener('loadeddata', () => this.onLivePlaying());
      video.play().catch(() => {});
      this.startLiveWatchdog();
    } else {
      this.imgError.set('Este navegador no soporta el video en vivo (HLS).');
    }
  }

  /** Every 3s: if playback stalled or drifted behind, snap to the live edge and
   *  resume. This is what guarantees it stays truly live without a manual refresh. */
  private startLiveWatchdog(): void {
    this.stopLiveWatchdog();
    let lastTime = -1;
    this.liveWatchdog = setInterval(() => {
      const v = this.liveVideo;
      if (!v) return;
      const liveEdge = this.liveEdgePosition(v);
      // Snap forward only if we've drifted WAY behind (beyond the ~6s buffer we keep
      // on purpose); otherwise let the buffer absorb hiccups instead of jumping.
      if (liveEdge != null && liveEdge - v.currentTime > 15) {
        try { v.currentTime = liveEdge; } catch { /* ignore */ }
      }
      // If currentTime hasn't moved since last check, it's stalled → nudge + resume.
      if (!v.paused && v.currentTime === lastTime && liveEdge != null) {
        try { v.currentTime = liveEdge; } catch { /* ignore */ }
      }
      if (v.paused) v.play().catch(() => {});
      lastTime = v.currentTime;
    }, 3000);
  }

  private stopLiveWatchdog(): void {
    if (this.liveWatchdog) {
      clearInterval(this.liveWatchdog);
      this.liveWatchdog = null;
    }
  }

  /** Position (seconds) of the live edge: hls.js's liveSyncPosition, else end of buffer. */
  private liveEdgePosition(v: HTMLVideoElement): number | null {
    const sync = this.hls?.liveSyncPosition;
    if (sync != null && isFinite(sync)) return sync;
    if (v.buffered.length > 0) return v.buffered.end(v.buffered.length - 1);
    return null;
  }

  private detachHls(): void {
    this.stopLiveWatchdog();
    if (this.hls) {
      this.hls.destroy();
      this.hls = null;
    }
    this.liveVideo = null;
  }

  // ─── PTZ control (Garage) ──────────────────────────────────────────────────
  ptzPresets      = signal<{ token: string; name: string }[]>([]);
  tourActive      = signal<boolean>(false);
  ptzError        = signal<string | null>(null);
  showPresetInput = signal<boolean>(false);
  presetName      = signal<string>('');
  // Step size (ms per arrow click) — adjustable via slider, persisted across refresh.
  ptzStepMs       = signal<number>(this.settings.get<number>('ptzStepMs', 300));

  private ptzUrl(path: string): string {
    return `${this.api}/api/cctv/garage/ptz/${path}`;
  }

  onStepSizeChange(ev: Event): void {
    const ms = Number((ev.target as HTMLInputElement).value);
    this.ptzStepMs.set(ms);
    this.settings.set('ptzStepMs', ms);
  }

  loadPresets(): void {
    this.http.get<{ presets: { token: string; name: string }[]; tour_active: boolean }>(
      this.ptzUrl('presets')
    ).subscribe({
      next: (r) => {
        this.ptzPresets.set(r.presets ?? []);
        this.tourActive.set(!!r.tour_active);
        this.ptzError.set(null);
      },
      error: () => this.ptzError.set('No se pudo contactar la cámara (PTZ).'),
    });
  }

  /** Nudge one step (one tap). Step size = slider (ms pulse). The live view lags a
   *  few seconds, so discrete steps are far easier to aim than hold-to-move. */
  ptzStep(pan: number, tilt: number, zoom: number): void {
    const duration = this.ptzStepMs() / 1000;
    this.http.post(this.ptzUrl('step'), { pan, tilt, zoom, duration }).subscribe({
      next: () => this.ptzError.set(null),
      error: () => this.ptzError.set('La cámara no aceptó el movimiento.'),
    });
  }

  gotoPreset(token: string): void {
    this.http.post(this.ptzUrl(`goto/${encodeURIComponent(token)}`), {}).subscribe({
      error: () => this.ptzError.set('No se pudo ir al preset.'),
    });
  }

  startSavePreset(): void {
    this.presetName.set('');
    this.showPresetInput.set(true);
  }

  cancelSavePreset(): void {
    this.showPresetInput.set(false);
    this.presetName.set('');
  }

  confirmSavePreset(): void {
    const name = this.presetName().trim();
    if (!name) return;
    this.http.post(this.ptzUrl('preset'), { name }).subscribe({
      next: () => {
        this.showPresetInput.set(false);
        this.presetName.set('');
        this.loadPresets();
      },
      error: () => this.ptzError.set('No se pudo guardar el preset.'),
    });
  }

  deletePreset(token: string, ev: Event): void {
    ev.stopPropagation();
    this.http.delete(this.ptzUrl(`preset/${encodeURIComponent(token)}`)).subscribe({
      next: () => this.loadPresets(),
      error: () => this.ptzError.set('No se pudo borrar el preset.'),
    });
  }

  toggleTour(): void {
    const action = this.tourActive() ? 'stop' : 'start';
    this.http.post<{ tour_active: boolean }>(this.ptzUrl('tour'), { action, dwell: 10 }).subscribe({
      next: (r) => this.tourActive.set(!!r.tour_active),
      error: () => this.ptzError.set('No se pudo cambiar la ronda.'),
    });
  }

  // ─── Recordings ──────────────────────────────────────────────────────────

  private loadDays(): void {
    this.daysError.set(null);
    this.http.get<string[]>(`${this.api}/api/cctv/${this.activeCamera()}/days`).subscribe({
      next: (days) => {
        this.availableDays.set(days);
        if (days.length > 0) {
          // Default to the newest day (today) on a normal open. Only honor the
          // saved day when jumping to a specific moment (from an event/bark), so
          // the list doesn't stick on a previous day after midnight rolls over.
          const savedDay = this.settings.get<string>('cameraDay', '');
          const day = (this.pendingSeekStart() && days.includes(savedDay)) ? savedDay : days[0];
          this.selectedDay.set(day);
          this.loadRecordings(day);
        }
      },
      error: () => {
        this.daysError.set('No se pudieron cargar las fechas de grabaciones.');
      },
    });
  }

  onDayChange(event: Event): void {
    const day = (event.target as HTMLSelectElement).value;
    this.settings.set('cameraDay', day);  // remember across refresh
    this.selectedDay.set(day);
    this.loadRecordings(day);
    this.selectedRecording.set(null);
    this.videoError.set(false);
  }

  private loadRecordings(date: string): void {
    this.recordingsError.set(null);
    this.recordings.set([]);
    this.http
      .get<Recording[]>(`${this.api}/api/cctv/${this.activeCamera()}/recordings?date=${date}`)
      .subscribe({
        next: (recs) => {
          // Sort by start time ascending
          const sorted = [...recs].sort((a, b) =>
            a.start.localeCompare(b.start)
          );
          this.recordings.set(sorted);
          this.computeRecEvents();
          // If we arrived here from an event, pick the segment that contains it
          // and queue the seek (applied when the video's metadata loads).
          const pend = this.pendingSeekStart();
          if (pend) {
            this.pendingSeekStart.set(null);
            const t = new Date(pend).getTime();
            const rec = sorted.find((r) => {
              const s = new Date(r.start).getTime();
              return t >= s && t < s + 10 * 60 * 1000;
            });
            if (rec) {
              this.pendingSeekSec = (t - new Date(rec.start).getTime()) / 1000;
              this.selectRecording(rec);
            }
          }
        },
        error: () => {
          this.recordingsError.set('No se pudieron cargar las grabaciones.');
        },
      });
  }

  selectRecording(rec: Recording): void {
    this.selectedRecording.set(rec);
    this.videoError.set(false);
  }

  closeRecording(): void {
    this.selectedRecording.set(null);
    this.videoError.set(false);
  }

  onVideoError(): void {
    this.videoError.set(true);
  }

  /** H.264 transcode for in-browser playback (Chrome). */
  playSrc(name: string): string {
    return `${this.api}/api/cctv/${this.activeCamera()}/play/${name}`;
  }

  /** Original H.265 file for download (view in VLC, full quality). */
  downloadSrc(name: string): string {
    return `${this.api}/api/cctv/${this.activeCamera()}/file/${name}`;
  }

  // ─── Reproductor de grabación (estilo YouTube) ──────────────────────────────
  @ViewChild('recVideo')      recVideo?: ElementRef<HTMLVideoElement>;
  @ViewChild('previewVideo')  previewVideo?: ElementRef<HTMLVideoElement>;
  @ViewChild('previewCanvas') previewCanvas?: ElementRef<HTMLCanvasElement>;
  @ViewChild('seekEl')        seekEl?: ElementRef<HTMLElement>;
  @ViewChild('playerEl')      playerEl?: ElementRef<HTMLElement>;

  recPlaying  = signal<boolean>(false);
  recMuted    = signal<boolean>(true);   // starts muted (autoplay policy); unmute to hear
  recCurrent  = signal<number>(0);
  recDuration = signal<number>(0);
  preview     = signal<{ show: boolean; x: number; time: number }>({ show: false, x: 0, time: 0 });
  private previewSeeking = false;
  // When jumping from a gallery: the moment (ISO) to open, and the second to seek to
  // once the segment's video has loaded.
  pendingSeekStart = signal<string | null>(null);
  private pendingSeekSec: number | null = null;

  private recEl: HTMLVideoElement | null = null;

  onRecLoaded(ev: Event): void {
    const v = ev.target as HTMLVideoElement;
    this.recEl = v;
    this.recDuration.set(v.duration || 0);
    this.recPlaying.set(!v.paused);
    // Jumped here from an event → seek to that moment once metadata is ready.
    if (this.pendingSeekSec != null) {
      const sec = this.pendingSeekSec;
      this.pendingSeekSec = null;
      try { v.currentTime = Math.max(0, sec); v.play(); } catch { /* ignore */ }
    }
  }
  /** Fires on timeupdate/play/playing/pause — read the real state straight from the
   *  element so the play/pause button never gets out of sync. */
  onRecState(ev: Event): void {
    const v = ev.target as HTMLVideoElement;
    this.recEl = v;
    this.recCurrent.set(v.currentTime || 0);
    this.recPlaying.set(!v.paused);
  }
  recProgressPct(): number {
    const d = this.recDuration();
    return d ? (this.recCurrent() / d) * 100 : 0;
  }
  togglePlay(): void {
    const v = this.recEl;
    if (!v) return;
    if (v.paused) v.play(); else v.pause();
    this.recPlaying.set(!v.paused);
  }
  seekSeconds(sec: number): void {
    const v = this.recEl;
    const d = this.recDuration();
    if (v && d) v.currentTime = Math.max(0, Math.min(d, sec));
  }
  onSeekClick(ev: MouseEvent): void {
    const bar = this.seekEl?.nativeElement;
    if (!bar) return;
    const r = bar.getBoundingClientRect();
    this.seekSeconds(((ev.clientX - r.left) / r.width) * this.recDuration());
  }
  /** Hover the seek bar → move the preview tooltip and seek the hidden video. */
  onSeekHover(ev: MouseEvent): void {
    const bar = this.seekEl?.nativeElement;
    const pv = this.previewVideo?.nativeElement;
    const d = this.recDuration();
    if (!bar || !d) return;
    const r = bar.getBoundingClientRect();
    const frac = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
    this.preview.set({ show: true, x: ev.clientX - r.left, time: frac * d });
    if (pv && !this.previewSeeking) {
      this.previewSeeking = true;
      try { pv.currentTime = frac * d; } catch { this.previewSeeking = false; }
    }
  }
  onPreviewSeeked(): void {
    const pv = this.previewVideo?.nativeElement;
    const cv = this.previewCanvas?.nativeElement;
    if (pv && cv) {
      const ctx = cv.getContext('2d');
      if (ctx) { try { ctx.drawImage(pv, 0, 0, cv.width, cv.height); } catch { /* frame not ready */ } }
    }
    this.previewSeeking = false;
  }
  hidePreview(): void {
    this.preview.set({ show: false, x: 0, time: 0 });
  }
  toggleMute(): void {
    const v = this.recEl;
    if (!v) return;
    v.muted = !v.muted;
    this.recMuted.set(v.muted);
  }
  toggleFullscreen(): void {
    const el = this.playerEl?.nativeElement;
    if (!document.fullscreenElement) el?.requestFullscreen?.();
    else document.exitFullscreen?.();
  }
  /** Jump the player to a detection's moment and play. */
  goToDetection(ev: DetectionEvent): void {
    const rec = this.selectedRecording();
    const v = this.recEl;
    if (!rec || !v) return;
    const off = (new Date(ev.start).getTime() - new Date(rec.start).getTime()) / 1000;
    v.currentTime = Math.max(0, off);
    v.play();
    this.recPlaying.set(true);
  }
  /** Detection positions on the seek bar (percent along the segment + seconds). */
  detectionMarkers(): { file: string; pct: number; time: number }[] {
    const rec = this.selectedRecording();
    const d = this.recDuration();
    if (!rec || !d) return [];
    const start = new Date(rec.start).getTime();
    return this.eventsOf(rec.name).map((ev) => {
      const off = (new Date(ev.start).getTime() - start) / 1000;
      return { file: ev.file, pct: Math.max(0, Math.min(100, (off / d) * 100)), time: off };
    });
  }

  /** Bark events that fall inside a recording's 10-min window. */
  barksOf(recName: string): BarkEvent[] {
    const rec = this.recordings().find((r) => r.name === recName);
    if (!rec) return [];
    const cam = this.activeCamera();
    const s = new Date(rec.start).getTime();
    return this.barkEvents().filter((b) => {
      if (b.camera !== cam) return false;  // only this camera's barks
      const t = new Date(b.start).getTime();
      return t >= s && t < s + 10 * 60 * 1000;
    });
  }

  /** Bark positions on the seek bar (own color), % along the segment + seconds. */
  barkMarkers(): { ts: string; pct: number; time: number }[] {
    const rec = this.selectedRecording();
    const d = this.recDuration();
    if (!rec || !d) return [];
    const start = new Date(rec.start).getTime();
    return this.barksOf(rec.name).map((b) => {
      const off = (new Date(b.start).getTime() - start) / 1000;
      return { ts: b.ts, pct: Math.max(0, Math.min(100, (off / d) * 100)), time: off };
    });
  }

  /** Seek the current video to a bark's moment. */
  seekToBark(b: BarkEvent): void {
    const rec = this.selectedRecording();
    if (!rec) return;
    this.seekSeconds((new Date(b.start).getTime() - new Date(rec.start).getTime()) / 1000);
  }
  fmtClock(sec: number): string {
    sec = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${s.toString().padStart(2, '0')}`;
  }

  /** A recording older than the web-copy window (7 days) won't get a browser copy,
   *  so it's download-only (4K). Used to show "archivada" instead of "procesando". */
  isArchived(startISO: string): boolean {
    return Date.now() - new Date(startISO).getTime() > 7.5 * 24 * 60 * 60 * 1000;
  }

  /** Jump to a moment in the Garage recordings: switch tab, load its day, find the
   *  segment and seek to the second. Shared by person events and bark events. */
  private jumpToMoment(startISO: string, cam: CameraId = 'garage'): void {
    if (!this.isIpCam(cam)) {
      this.selectCamera(cam);  // greenhouse: live only, no recordings
      return;
    }
    const day = startISO.slice(0, 10);  // YYYY-MM-DD
    this.settings.set('cameraTab', cam);
    this.settings.set('cameraDay', day);
    this.pendingSeekStart.set(startISO);
    this.clearInterval();
    this.detachHls();
    this.activeCamera.set(cam);
    this.imgError.set(null);
    this.selectedRecording.set(null);
    this.garageLoading.set(true);
    this.loadEvents();
    if (cam === 'garage') {
      this.loadPresets();
      this.loadBarkEvents();
    }
    this.loadDays();  // restores `day` → loadRecordings → applies the pending seek
  }

  openEventInVideo(ev: DetectionEvent): void {
    this.jumpToMoment(ev.start, (ev.camera as CameraId) || 'garage');
  }

  openBarkInVideo(b: BarkEvent): void {
    this.jumpToMoment(b.start, (b.camera as CameraId) || 'garage');
  }

  // ─── Events gallery ────────────────────────────────────────────────────────

  loadEvents(): void {
    this.eventsError.set(null);
    this.http
      .get<DetectionEvent[]>(`${this.api}/api/cctv/events?limit=300`)
      .subscribe({
        next: (ev) => {
          this.events.set(ev);
          this.computeRecEvents();
        },
        error: () => this.eventsError.set('No se pudieron cargar los eventos.'),
      });
  }

  /** Open the multi-face label dialog: fetch each detected face of the event with its
   *  crop bbox + suggestion, and the known people for the one-tap chips/datalist. */
  openLabelDialog(ev: DetectionEvent): void {
    this.labelEvent.set(ev);
    this.labelFaces.set([]);
    this.labelPeople.set([]);
    this.labelManualName.set('');
    this.labelManualSaving.set(false);
    this.labelError.set(null);
    this.labelLoading.set(true);
    this.http
      .get<{
        faces: { face_idx: number; bbox: number[]; person_name: string | null; suggestion: { name: string; score: number } | null }[];
        people: string[];
      }>(`${this.api}/api/cctv/events/${ev.id}/faces`)
      .subscribe({
        next: (res) => {
          this.labelPeople.set(res.people ?? []);
          this.labelFaces.set(
            (res.faces ?? []).map((f) => ({
              face_idx: f.face_idx,
              bbox: f.bbox ?? [],
              person_name: f.person_name ?? null,
              suggestion: f.suggestion ?? null,
              input: f.person_name || f.suggestion?.name || '',
              saving: false,
              saved: false,
            }))
          );
          // No face detected → prefill the manual input with any existing name so
          // the user can edit it instead of retyping.
          if (this.labelFaces().length === 0) {
            this.labelManualName.set(ev.person_name || '');
          }
          this.labelLoading.set(false);
        },
        error: () => {
          // Keep the dialog open so the user sees the error; the list stays empty.
          this.labelError.set('No se pudieron cargar las caras del evento.');
          this.labelLoading.set(false);
        },
      });
  }

  /** Save the name typed/picked for a single face, then refresh the event's summary
   *  badge (names joined by ", ") and the known-people list. */
  saveFaceLabel(face: LabelFace): void {
    const ev = this.labelEvent();
    const name = face.input.trim();
    if (!ev || !name || face.saving) return;
    this.labelError.set(null);
    this.patchFace(face.face_idx, { saving: true, saved: false });
    this.http
      .post<{ ok: boolean; name: string; summary: string }>(
        `${this.api}/api/cctv/events/${ev.id}/faces/${face.face_idx}/label`,
        { name }
      )
      .subscribe({
        next: (res) => {
          this.patchFace(face.face_idx, { person_name: res.name, input: res.name, saving: false, saved: true });
          // The event badge in the table shows the whole-event summary.
          this.events.update((list) =>
            list.map((e) => (e.id === ev.id ? { ...e, person_name: res.summary } : e))
          );
          // Remember a brand-new name for future chips/datalist.
          if (!this.labelPeople().includes(res.name)) {
            this.labelPeople.update((p) => [...p, res.name]);
          }
        },
        error: () => {
          this.patchFace(face.face_idx, { saving: false });
          this.labelError.set('No se pudo guardar la etiqueta. Intenta de nuevo.');
        },
      });
  }

  /** Remove the label (and enrollment) of a single already-labeled face, then
   *  refresh the event's summary badge in the table. */
  removeFaceLabel(face: LabelFace): void {
    const ev = this.labelEvent();
    if (!ev || !face.person_name || face.saving) return;
    this.labelError.set(null);
    this.patchFace(face.face_idx, { saving: true, saved: false });
    this.http
      .delete<{ ok: boolean; summary: string }>(
        `${this.api}/api/cctv/events/${ev.id}/faces/${face.face_idx}/label`
      )
      .subscribe({
        next: (res) => {
          this.patchFace(face.face_idx, { person_name: null, input: '', saving: false, saved: false });
          // The event badge in the table shows the whole-event summary.
          this.events.update((list) =>
            list.map((e) => (e.id === ev.id ? { ...e, person_name: res.summary || null } : e))
          );
        },
        error: () => {
          this.patchFace(face.face_idx, { saving: false });
          this.labelError.set('No se pudo quitar la etiqueta. Intenta de nuevo.');
        },
      });
  }

  /** Immutably update one face row in the labelFaces signal. */
  private patchFace(faceIdx: number, patch: Partial<LabelFace>): void {
    this.labelFaces.update((faces) =>
      faces.map((f) => (f.face_idx === faceIdx ? { ...f, ...patch } : f))
    );
  }

  /** Select a known person with one tap for a specific face (no auto-save). */
  pickPerson(face: LabelFace, name: string): void {
    this.patchFace(face.face_idx, { input: name });
  }

  /** Bind a face's typed name back into the signal (from the input / datalist). */
  setFaceInput(face: LabelFace, value: string): void {
    this.patchFace(face.face_idx, { input: value });
  }

  /** Inline style that shows just this face's crop from the full event image. The
   *  bbox is in the 1280x720 source; we size the box to the crop and scale the
   *  background so the whole frame maps into it (background-size as a % of the box). */
  faceCropStyle(face: LabelFace): Record<string, string> {
    const ev = this.labelEvent();
    const [x1, y1, x2, y2] = face.bbox;
    const IMG_W = 1280, IMG_H = 720;
    const w = x2 - x1, h = y2 - y1;
    if (!ev || face.bbox.length < 4 || w <= 0 || h <= 0) return {};
    // The square crop box renders the full image scaled so `w`→100% width and
    // `h`→100% height, then shifted so the face's top-left sits at the box origin.
    const bgW = (IMG_W / w) * 100;
    const bgH = (IMG_H / h) * 100;
    // background-position % places the point (posX% of image) at (posX% of box).
    const posX = w < IMG_W ? (x1 / (IMG_W - w)) * 100 : 0;
    const posY = h < IMG_H ? (y1 / (IMG_H - h)) * 100 : 0;
    return {
      'background-image': `url('${this.eventImg(ev.file)}')`,
      'background-size': `${bgW}% ${bgH}%`,
      'background-position': `${posX}% ${posY}%`,
      'background-repeat': 'no-repeat',
    };
  }

  /** Append a known person to the manual free-text field (comma-separated, no dupes). */
  addManualName(name: string): void {
    const parts = this.labelManualName()
      .split(',')
      .map((p) => p.trim())
      .filter((p) => p.length > 0);
    if (!parts.some((p) => p.toLowerCase() === name.toLowerCase())) {
      parts.push(name);
    }
    this.labelManualName.set(parts.join(', '));
  }

  /** Save a free-text label for the whole event when no face was detected. */
  saveManualLabel(): void {
    const ev = this.labelEvent();
    const name = this.labelManualName().trim();
    if (!ev || !name || this.labelManualSaving()) return;
    this.labelError.set(null);
    this.labelManualSaving.set(true);
    this.http
      .post<{ ok: boolean; name: string }>(`${this.api}/api/cctv/events/${ev.id}/label`, { name })
      .subscribe({
        next: (res) => {
          // Update the table badge for this event.
          this.events.update((list) =>
            list.map((e) => (e.id === ev.id ? { ...e, person_name: res.name } : e))
          );
          this.labelManualSaving.set(false);
          this.closeLabelDialog();
        },
        error: () => {
          this.labelManualSaving.set(false);
          this.labelError.set('No se pudo guardar la etiqueta. Intenta de nuevo.');
        },
      });
  }

  /** Remove the event-level (manual) label when no face was detected. */
  removeManualLabel(): void {
    const ev = this.labelEvent();
    if (!ev || !ev.person_name || this.labelManualSaving()) return;
    this.labelError.set(null);
    this.labelManualSaving.set(true);
    this.http
      .delete<{ ok: boolean }>(`${this.api}/api/cctv/events/${ev.id}/label`)
      .subscribe({
        next: () => {
          // Clear the table badge for this event.
          this.events.update((list) =>
            list.map((e) => (e.id === ev.id ? { ...e, person_name: null } : e))
          );
          this.labelManualName.set('');
          this.labelManualSaving.set(false);
          this.closeLabelDialog();
        },
        error: () => {
          this.labelManualSaving.set(false);
          this.labelError.set('No se pudo quitar la etiqueta. Intenta de nuevo.');
        },
      });
  }

  closeLabelDialog(): void {
    this.labelEvent.set(null);
  }

  /** Correlate each recording segment with the detection events inside it. */
  private computeRecEvents(): void {
    const cam = this.activeCamera();
    // Only this camera's detections — otherwise a Garage detection would show up on
    // the Patio recording that happens to cover the same minute (and vice versa).
    const evs = this.events().filter((e) => e.camera === cam);
    const map: Record<string, DetectionEvent[]> = {};
    for (const rec of this.recordings()) {
      const start = new Date(rec.start).getTime();
      const end = start + 10 * 60 * 1000; // 10-min segment window
      map[rec.name] = evs.filter((e) => {
        const t = new Date(e.start).getTime();
        return t >= start && t < end;
      });
    }
    this.recEventsMap.set(map);
  }

  /** Detection events that fall inside a given recording. */
  eventsOf(name: string): DetectionEvent[] {
    return this.recEventsMap()[name] ?? [];
  }

  /** Number of person detections on the selected day (for the summary chip). */
  get dayEventsCount(): number {
    const d = this.selectedDay();
    const cam = this.activeCamera();
    return this.events().filter((e) => e.camera === cam && e.start.startsWith(d)).length;
  }

  /** Number of the day's recordings already backed up to R2. */
  get dayBackedCount(): number {
    return this.recordings().filter((r) => r.backed_up).length;
  }

  /** Human label for a camera id (e.g. 'patiopapas' → 'Patio Papás'). */
  camLabel(id: string): string {
    return this.tabs.find((t) => t.id === id)?.label ?? id;
  }

  eventImg(file: string): string {
    return `${this.api}/api/cctv/events/img/${file}`;
  }

  /** Small cached thumbnail for gallery/list previews (full image on click). */
  eventThumb(file: string): string {
    return `${this.api}/api/cctv/events/img/${file}?thumb=1`;
  }

  // ─── Datatables (búsqueda, filtros y paginación) ─────────────────────────────
  // Eventos y Ladridos comparten la misma tabla: buscador de texto, filtro por
  // cámara, por fecha y por estado del video, con paginado (5 por página, los más
  // recientes al inicio — el backend ya los devuelve ordenados así).
  readonly pageSize = 5;

  /** Disponibilidad del video de un momento:
   *  - ready: hay copia navegable → se puede ver.
   *  - none: ya no existe grabación que lo cubra (borrada/purgada) → nunca llegará.
   *  - archived: la grabación existe pero es vieja (+7d sin copia web) → solo 4K.
   *  - processing: la grabación existe y la copia web aún se está generando. */
  videoStatus(startISO: string, webReady?: boolean, hasClip?: boolean): 'ready' | 'none' | 'archived' | 'processing' {
    if (webReady) return 'ready';
    if (hasClip === false) return 'none';
    if (this.isArchived(startISO)) return 'archived';
    return 'processing';
  }

  /** Etiqueta de un rango de páginas: "6–10 de 76". */
  pageLabel(page: number, total: number): string {
    if (total === 0) return '0 de 0';
    const from = (page - 1) * this.pageSize + 1;
    const to = Math.min(page * this.pageSize, total);
    return `${from}–${to} de ${total}`;
  }

  // ── Eventos ──
  evSearch = signal('');
  evCam    = signal('');   // '' = todas
  evDate   = signal('');   // '' = todas
  evStatus = signal('');   // '' | ready | archived | processing
  evPerson = signal('');   // '' = todas | '__none__' = sin etiquetar | nombre
  evPage   = signal(1);

  evCamOptions  = computed(() => Array.from(new Set(this.events().map((e) => e.camera))));
  evDateOptions = computed(() => Array.from(new Set(this.events().map((e) => e.start.slice(0, 10)))));
  evPeopleOptions = computed(() => {
    const names = new Set<string>();
    for (const e of this.events()) {
      for (const n of (e.person_name || '').split(', ')) {
        const name = n.trim();
        if (name) names.add(name);
      }
    }
    return Array.from(names).sort((a, b) => a.localeCompare(b));
  });

  evFiltered = computed(() => {
    const term = this.evSearch().toLowerCase().trim();
    const cam = this.evCam(), date = this.evDate(), status = this.evStatus(), person = this.evPerson();
    return this.events().filter((e) => {
      if (cam && e.camera !== cam) return false;
      if (date && !e.start.startsWith(date)) return false;
      if (status && this.videoStatus(e.start, e.web_ready, e.has_clip) !== status) return false;
      if (person === '__none__') {
        if (e.person_name) return false;
      } else if (person) {
        if (!(e.person_name || '').split(', ').includes(person)) return false;
      }
      if (term) {
        const hay = `${this.camLabel(e.camera)} ${this.formatDateTime(e.start)} ${e.count}`.toLowerCase();
        if (!hay.includes(term)) return false;
      }
      return true;
    });
  });
  evTotalPages = computed(() => Math.max(1, Math.ceil(this.evFiltered().length / this.pageSize)));
  evPageItems  = computed(() => {
    const page = Math.min(this.evPage(), this.evTotalPages());
    return this.evFiltered().slice((page - 1) * this.pageSize, page * this.pageSize);
  });

  setEvSearch(v: string): void { this.evSearch.set(v); this.evPage.set(1); }
  setEvCam(v: string):    void { this.evCam.set(v);    this.evPage.set(1); }
  setEvDate(v: string):   void { this.evDate.set(v);   this.evPage.set(1); }
  setEvStatus(v: string): void { this.evStatus.set(v); this.evPage.set(1); }
  setEvPerson(v: string): void { this.evPerson.set(v); this.evPage.set(1); }
  evPrev(): void { this.evPage.set(Math.max(1, this.evPage() - 1)); }
  evNext(): void { this.evPage.set(Math.min(this.evTotalPages(), this.evPage() + 1)); }

  // ── Ladridos ──
  bkSearch = signal('');
  bkCam    = signal('');   // '' = todas
  bkDate   = signal('');   // '' = todas
  bkStatus = signal('');   // '' | ready | archived | processing
  bkType   = signal('');   // '' | persona | ambiente
  bkPage   = signal(1);

  bkCamOptions  = computed(() => Array.from(new Set(this.barkEvents().map((b) => b.camera))));
  bkDateOptions = computed(() => Array.from(new Set(this.barkEvents().map((b) => b.start.slice(0, 10)))));

  bkFiltered = computed(() => {
    const term = this.bkSearch().toLowerCase().trim();
    const cam = this.bkCam(), date = this.bkDate(), status = this.bkStatus(), type = this.bkType();
    return this.barkEvents().filter((b) => {
      if (cam && b.camera !== cam) return false;
      if (date && !b.start.startsWith(date)) return false;
      if (status && this.videoStatus(b.start, b.web_ready, b.has_clip) !== status) return false;
      if (type === 'persona' && !b.person) return false;
      if (type === 'ambiente' && b.person) return false;
      if (term) {
        const hay = `${this.camLabel(b.camera)} ${this.formatDateTime(b.start)} ${b.score} ${b.person ? 'persona' : 'ambiente'}`.toLowerCase();
        if (!hay.includes(term)) return false;
      }
      return true;
    });
  });
  bkTotalPages = computed(() => Math.max(1, Math.ceil(this.bkFiltered().length / this.pageSize)));
  bkPageItems  = computed(() => {
    const page = Math.min(this.bkPage(), this.bkTotalPages());
    return this.bkFiltered().slice((page - 1) * this.pageSize, page * this.pageSize);
  });

  setBkSearch(v: string): void { this.bkSearch.set(v); this.bkPage.set(1); }
  setBkCam(v: string):    void { this.bkCam.set(v);    this.bkPage.set(1); }
  setBkDate(v: string):   void { this.bkDate.set(v);   this.bkPage.set(1); }
  setBkStatus(v: string): void { this.bkStatus.set(v); this.bkPage.set(1); }
  setBkType(v: string):   void { this.bkType.set(v);   this.bkPage.set(1); }
  bkPrev(): void { this.bkPage.set(Math.max(1, this.bkPage() - 1)); }
  bkNext(): void { this.bkPage.set(Math.min(this.bkTotalPages(), this.bkPage() + 1)); }

  // ─── Ladridos (bark detection — calibración) ────────────────────────────────
  barkEvents    = signal<BarkEvent[]>([]);
  barkThreshold = signal<number>(0.3);
  barkError     = signal<string | null>(null);

  loadBarkEvents(): void {
    this.barkError.set(null);
    this.http.get<BarkEvent[]>(`${this.api}/api/cctv/bark/events?limit=300`).subscribe({
      next: (ev) => this.barkEvents.set(ev),
      error: () => this.barkError.set('No se pudieron cargar los ladridos.'),
    });
  }

  loadBarkThreshold(): void {
    this.http.get<{ threshold: number }>(`${this.api}/api/cctv/bark/threshold`).subscribe({
      next: (r) => this.barkThreshold.set(r.threshold ?? 0.3),
      error: () => {},
    });
  }

  onBarkThresholdChange(ev: Event): void {
    const v = Number((ev.target as HTMLInputElement).value);
    this.barkThreshold.set(v);
    this.http.post(`${this.api}/api/cctv/bark/threshold`, { threshold: v }).subscribe({ error: () => {} });
  }

  barkClip(file: string): string {
    return `${this.api}/api/cctv/bark/clip/${file}`;
  }
  barkImg(img: string): string {
    return `${this.api}/api/cctv/bark/img/${img}`;
  }
  /** How many logged barks would fire an alert at the current threshold. */
  get barkAboveCount(): number {
    const t = this.barkThreshold();
    return this.barkEvents().filter((b) => b.score >= t).length;
  }

  openLightbox(url: string): void {
    this.lightboxImg.set(url);
  }

  closeLightbox(): void {
    this.lightboxImg.set(null);
  }

  @HostListener('document:keydown.escape')
  onEscape(): void {
    if (this.lightboxImg()) {
      this.closeLightbox();
    } else if (this.labelEvent()) {
      this.closeLabelDialog();
    } else if (this.modalCam()) {
      this.closeCamModal();
    }
  }

  // ─── Muro (live wall) — per-camera "today" badges ───────────────────────────
  private todayISO(): string {
    const d = new Date();
    const p = (n: number) => n.toString().padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  }

  /** Person detections logged today for a camera (wall badge). */
  personCountToday(cam: string): number {
    const t = this.todayISO();
    return this.events().filter((e) => e.camera === cam && e.start.startsWith(t)).length;
  }
  /** Barks logged today for a camera (wall badge). */
  barkCountToday(cam: string): number {
    const t = this.todayISO();
    return this.barkEvents().filter((b) => b.camera === cam && b.start.startsWith(t)).length;
  }

  // ─── Muro: pantalla completa (toggle) ──────────────────────────────────────
  @ViewChild('wallEl') wallEl?: ElementRef<HTMLElement>;
  wallFullscreen = signal<boolean>(false);

  toggleWallFullscreen(): void {
    const el = this.wallEl?.nativeElement;
    if (!el) return;
    if (!document.fullscreenElement) el.requestFullscreen?.();
    else document.exitFullscreen?.();
  }

  @HostListener('document:fullscreenchange')
  onFullscreenChange(): void {
    this.wallFullscreen.set(document.fullscreenElement === this.wallEl?.nativeElement);
  }

  // ─── Modal por cámara (selector de día → grabaciones / eventos / sonidos) ────
  modalCam        = signal<string | null>(null);
  modalDay        = signal<string>('');
  modalDays       = signal<string[]>([]);
  modalView       = signal<'recordings' | 'events' | 'barks'>('recordings');
  modalRecordings = signal<Recording[]>([]);
  modalSelected   = signal<Recording | null>(null);
  modalLoading    = signal<boolean>(false);
  modalError      = signal<string | null>(null);

  openCamModal(cam: string, view: 'recordings' | 'events' | 'barks' = 'recordings'): void {
    this.modalCam.set(cam);
    this.modalView.set(view);
    this.modalSelected.set(null);
    this.loadModalDays(cam);
  }
  closeCamModal(): void {
    this.modalCam.set(null);
    this.modalSelected.set(null);
  }
  setModalView(v: 'recordings' | 'events' | 'barks'): void {
    this.modalView.set(v);
    this.modalSelected.set(null);
  }

  private loadModalDays(cam: string): void {
    this.modalError.set(null);
    this.modalLoading.set(true);
    this.http.get<string[]>(`${this.api}/api/cctv/${cam}/days`).subscribe({
      next: (days) => {
        this.modalDays.set(days);
        const t = this.todayISO();
        const day = days.includes(t) ? t : (days[0] ?? '');
        this.modalDay.set(day);
        if (day) this.loadModalRecordings(cam, day);
        else this.modalLoading.set(false);
      },
      error: () => { this.modalError.set('No se pudieron cargar las fechas.'); this.modalLoading.set(false); },
    });
  }
  onModalDayChange(ev: Event): void {
    const day = (ev.target as HTMLSelectElement).value;
    this.modalDay.set(day);
    this.modalSelected.set(null);
    const cam = this.modalCam();
    if (cam) this.loadModalRecordings(cam, day);
  }
  private loadModalRecordings(cam: string, day: string): void {
    this.modalLoading.set(true);
    this.modalRecordings.set([]);
    this.http.get<Recording[]>(`${this.api}/api/cctv/${cam}/recordings?date=${day}`).subscribe({
      next: (recs) => {
        this.modalRecordings.set([...recs].sort((a, b) => a.start.localeCompare(b.start)));
        this.modalLoading.set(false);
      },
      error: () => { this.modalError.set('No se pudieron cargar las grabaciones.'); this.modalLoading.set(false); },
    });
  }
  selectModalRec(rec: Recording): void { this.modalSeekSec.set(null); this.modalSelected.set(rec); }

  /** Events / barks for the modal's camera+day (filtered from loaded lists). */
  modalEventsList = computed(() => {
    const cam = this.modalCam(), day = this.modalDay();
    if (!cam) return [];
    return this.events().filter((e) => e.camera === cam && e.start.startsWith(day));
  });
  modalBarksList = computed(() => {
    const cam = this.modalCam(), day = this.modalDay();
    if (!cam) return [];
    return this.barkEvents().filter((b) => b.camera === cam && b.start.startsWith(day));
  });

  /** Camera-scoped media URLs for the modal (the global ones use activeCamera()). */
  modalPlaySrc(name: string): string { return `${this.api}/api/cctv/${this.modalCam()}/play/${name}`; }
  modalDownloadSrc(name: string): string { return `${this.api}/api/cctv/${this.modalCam()}/file/${name}`; }

  // Second to seek to in the modal player (set when jumping from an event/bark).
  modalSeekSec = signal<number | null>(null);

  /** From an event/bark: open the recording segment that contains it, at that second. */
  openModalMomentVideo(startISO: string): void {
    const t = new Date(startISO).getTime();
    const rec = this.modalRecordings().find((r) => {
      const s = new Date(r.start).getTime();
      return t >= s && t < s + 10 * 60 * 1000;  // 10-min segment window
    });
    if (!rec) return;
    this.modalSeekSec.set(Math.max(0, (t - new Date(rec.start).getTime()) / 1000));
    this.modalView.set('recordings');
    this.modalSelected.set(rec);
  }

  /** Person/bark markers inside the modal's selected recording (for the player). */
  modalPlayerMarkers = computed<PlayerMarker[]>(() => {
    const rec = this.modalSelected();
    if (!rec) return [];
    const start = new Date(rec.start).getTime();
    const within = (iso: string) => {
      const off = (new Date(iso).getTime() - start) / 1000;
      return off >= 0 && off < 11 * 60;
    };
    const evs: PlayerMarker[] = this.modalEventsList()
      .filter((e) => within(e.start))
      .map((e) => ({ time: (new Date(e.start).getTime() - start) / 1000, kind: 'person' }));
    const bks: PlayerMarker[] = this.modalBarksList()
      .filter((b) => within(b.start))
      .map((b) => ({ time: (new Date(b.start).getTime() - start) / 1000, kind: 'bark' }));
    return [...evs, ...bks];
  });

  formatDateTime(iso: string): string {
    // "2026-11-17T20:24:51" → "17/11 20:24:51"
    try {
      const [d, t] = iso.split('T');
      const [, mo, da] = d.split('-');
      return `${da}/${mo} ${t}`;
    } catch {
      return iso;
    }
  }

  // ─── Formatting helpers ───────────────────────────────────────────────────

  formatTime(isoDatetime: string): string {
    // "2026-11-17T09:43:00" → "09:43:00"
    try {
      return isoDatetime.substring(11, 19);
    } catch {
      return isoDatetime;
    }
  }

  formatSizeMB(bytes: number): string {
    return (bytes / 1_048_576).toFixed(1);
  }
}
