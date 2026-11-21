import {
  AfterViewInit,
  Component,
  ElementRef,
  Input,
  OnDestroy,
  ViewChild,
  signal,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import Hls from 'hls.js';
import { environment } from '../../../../../environments/environment';

/**
 * Self-contained live HLS tile for the camera wall.
 *
 * Each tile owns its own hls.js instance + watchdog, so the wall can show several
 * live feeds at once without the single-player logic in CameraComponent. Content
 * projected into the tile (badges, action icons) overlays the video.
 */
@Component({
  selector: 'app-hls-tile',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="tile-video-wrap">
      <video #video class="tile-video" muted playsinline autoplay></video>
      @if (loading()) {
        <div class="tile-spinner"><span class="spinner"></span>Conectando…</div>
      }
      @if (error()) {
        <div class="tile-error">{{ error() }}</div>
      }
      <ng-content></ng-content>
    </div>
  `,
  styles: [`
    :host { display: block; width: 100%; height: 100%; }
    .tile-video-wrap { position: relative; width: 100%; height: 100%; background: #000; }
    .tile-video { width: 100%; height: 100%; object-fit: cover; display: block; }
    .tile-spinner, .tile-error {
      position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
      gap: .5rem; color: var(--g-muted); font-size: .85rem; pointer-events: none;
      background: rgba(0,0,0,.25);
    }
    .tile-error { color: var(--g-danger); }
    .spinner {
      width: 22px; height: 22px; border: 3px solid var(--g-surface-2);
      border-top-color: var(--g-accent); border-radius: 50%; animation: spin .8s linear infinite;
    }
    @keyframes spin { to { transform: rotate(360deg); } }
  `],
})
export class HlsTileComponent implements AfterViewInit, OnDestroy {
  private api = environment.apiUrl;

  /** Camera id whose HLS stream this tile plays (garage / patiopapas). */
  @Input({ required: true }) cam!: string;

  loading = signal<boolean>(true);
  error = signal<string | null>(null);

  private hls: Hls | null = null;
  private video: HTMLVideoElement | null = null;
  private watchdog: ReturnType<typeof setInterval> | null = null;

  // Non-static query + attach in ngAfterViewInit so the @Input() cam is already
  // set (a static query resolves before inputs → cam would be undefined).
  @ViewChild('video') private videoEl?: ElementRef<HTMLVideoElement>;

  ngAfterViewInit(): void {
    const el = this.videoEl?.nativeElement;
    if (el && !this.video) {
      this.video = el;
      this.attach();
    }
  }

  private attach(): void {
    const video = this.video;
    if (!video || this.hls) return;
    const url = `${this.api}/api/cctv/${this.cam}/hls/stream.m3u8`;

    if (Hls.isSupported()) {
      const hls = new Hls({
        liveSyncDurationCount: 6,
        liveMaxLatencyDurationCount: 12,
        maxLiveSyncPlaybackRate: 1.2,
        maxBufferLength: 60,
        backBufferLength: 30,
      });
      this.hls = hls;
      hls.loadSource(url);
      hls.attachMedia(video);
      hls.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
      hls.on(Hls.Events.FRAG_BUFFERED, () => { this.loading.set(false); this.error.set(null); });
      hls.on(Hls.Events.ERROR, (_e, data) => {
        if (!data.fatal) return;
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR) hls.startLoad();
        else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) hls.recoverMediaError();
        else { this.error.set('Sin señal'); this.detach(); }
      });
      this.startWatchdog();
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;
      video.addEventListener('loadeddata', () => this.loading.set(false));
      video.play().catch(() => {});
      this.startWatchdog();
    } else {
      this.error.set('HLS no soportado');
    }
  }

  /** Keep playback glued to the live edge (same approach as the main player). */
  private startWatchdog(): void {
    let last = -1;
    this.watchdog = setInterval(() => {
      const v = this.video;
      if (!v) return;
      const sync = this.hls?.liveSyncPosition;
      const edge = sync != null && isFinite(sync)
        ? sync
        : (v.buffered.length ? v.buffered.end(v.buffered.length - 1) : null);
      if (edge != null && edge - v.currentTime > 15) { try { v.currentTime = edge; } catch { /* ignore */ } }
      if (!v.paused && v.currentTime === last && edge != null) { try { v.currentTime = edge; } catch { /* ignore */ } }
      if (v.paused) v.play().catch(() => {});
      last = v.currentTime;
    }, 3000);
  }

  private detach(): void {
    if (this.watchdog) { clearInterval(this.watchdog); this.watchdog = null; }
    if (this.hls) { this.hls.destroy(); this.hls = null; }
  }

  ngOnDestroy(): void {
    this.detach();
    this.video = null;
  }
}
