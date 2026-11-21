import {
  Component,
  ElementRef,
  Input,
  OnChanges,
  SimpleChanges,
  ViewChild,
  signal,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { LucideAngularModule } from 'lucide-angular';

export interface PlayerMarker {
  time: number;                 // seconds offset within the recording
  kind: 'person' | 'bark';      // marker color/meaning
}

/**
 * Reusable custom recordings player (YouTube-style): single <video> + custom
 * controls, hover-scrub thumbnails, detection/bark markers, fullscreen, and an
 * optional "seek to this second" (jump from an event/bark). Used by the main
 * recordings view and the per-camera modal.
 */
@Component({
  selector: 'app-rec-player',
  standalone: true,
  imports: [CommonModule, LucideAngularModule],
  template: `
    <div class="player" #playerEl>
      <video
        #recVideo
        class="video-player"
        autoplay
        muted
        [src]="src"
        (loadedmetadata)="onRecLoaded($event)"
        (timeupdate)="onRecState($event)"
        (play)="onRecState($event)"
        (playing)="onRecState($event)"
        (pause)="onRecState($event)"
        (click)="togglePlay()"
      ></video>

      <video #previewVideo class="preview-video" muted preload="metadata" [src]="src"
        (seeked)="onPreviewSeeked()"></video>

      <div class="player-controls">
        <button class="pc-btn" (click)="togglePlay()" [attr.aria-label]="recPlaying() ? 'Pausar' : 'Reproducir'">
          @if (recPlaying()) { <lucide-icon name="pause" [size]="18"></lucide-icon> }
          @else { <lucide-icon name="play" [size]="18"></lucide-icon> }
        </button>
        <span class="pc-time">{{ fmtClock(recCurrent()) }}</span>

        <div class="pc-seek" #seekEl (click)="onSeekClick($event)"
          (mousemove)="onSeekHover($event)" (mouseleave)="hidePreview()">
          <div class="pc-seek-fill" [style.width.%]="recProgressPct()"></div>
          @for (m of markers; track $index) {
            <span class="pc-marker" [class.bark]="m.kind === 'bark'" [style.left.%]="markerPct(m)"
              (click)="$event.stopPropagation(); seekSeconds(m.time)"
              [title]="m.kind === 'bark' ? 'Ladrido' : 'Persona'"></span>
          }
          <div class="seek-preview" [class.visible]="preview().show" [style.left.px]="preview().x">
            <canvas #previewCanvas width="160" height="90"></canvas>
            <span class="seek-preview-time">{{ fmtClock(preview().time) }}</span>
          </div>
        </div>

        <span class="pc-time">{{ fmtClock(recDuration()) }}</span>
        <button class="pc-btn" (click)="toggleMute()" [attr.aria-label]="recMuted() ? 'Activar sonido' : 'Silenciar'">
          @if (recMuted()) { <lucide-icon name="volume-x" [size]="18"></lucide-icon> }
          @else { <lucide-icon name="volume-2" [size]="18"></lucide-icon> }
        </button>
        <button class="pc-btn" (click)="toggleFullscreen()" aria-label="Pantalla completa">
          <lucide-icon name="maximize" [size]="18"></lucide-icon>
        </button>
      </div>
    </div>
  `,
  styleUrl: './rec-player.component.scss',
})
export class RecPlayerComponent implements OnChanges {
  @Input({ required: true }) src = '';
  @Input() markers: PlayerMarker[] = [];
  /** Jump to this second once the video is ready (from an event/bark). */
  @Input() seekTo: number | null = null;

  @ViewChild('recVideo')      private recVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('previewVideo')  private previewVideo?: ElementRef<HTMLVideoElement>;
  @ViewChild('previewCanvas') private previewCanvas?: ElementRef<HTMLCanvasElement>;
  @ViewChild('seekEl')        private seekEl?: ElementRef<HTMLElement>;
  @ViewChild('playerEl')      private playerEl?: ElementRef<HTMLElement>;

  recPlaying  = signal<boolean>(false);
  recMuted    = signal<boolean>(true);
  recCurrent  = signal<number>(0);
  recDuration = signal<number>(0);
  preview     = signal<{ show: boolean; x: number; time: number }>({ show: false, x: 0, time: 0 });

  private previewSeeking = false;
  private pendingSeek: number | null = null;
  private recEl: HTMLVideoElement | null = null;

  ngOnChanges(ch: SimpleChanges): void {
    if (ch['src']) {
      // New recording: reset state; queue the requested seek for when it loads.
      this.recCurrent.set(0);
      this.recDuration.set(0);
      this.recPlaying.set(false);
      this.pendingSeek = this.seekTo;
    } else if (ch['seekTo'] && this.seekTo != null) {
      // Same recording, new moment requested → seek now if already loaded.
      const v = this.recEl;
      if (v && v.readyState >= 1) {
        try { v.currentTime = Math.max(0, this.seekTo); v.play(); } catch { /* ignore */ }
      } else {
        this.pendingSeek = this.seekTo;
      }
    }
  }

  markerPct(m: PlayerMarker): number {
    const d = this.recDuration();
    return d ? Math.max(0, Math.min(100, (m.time / d) * 100)) : 0;
  }

  onRecLoaded(ev: Event): void {
    const v = ev.target as HTMLVideoElement;
    this.recEl = v;
    this.recDuration.set(v.duration || 0);
    this.recPlaying.set(!v.paused);
    if (this.pendingSeek != null) {
      const sec = this.pendingSeek;
      this.pendingSeek = null;
      try { v.currentTime = Math.max(0, sec); v.play(); } catch { /* ignore */ }
    }
  }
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
  fmtClock(sec: number): string {
    sec = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${s.toString().padStart(2, '0')}`;
  }
}
