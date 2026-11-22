import { Component, OnDestroy, OnInit, computed, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { LucideAngularModule } from 'lucide-angular';
import { RealtimeService } from '../../../../core/services/realtime.service';
import { HeaderService } from '../../../../core/services/header.service';

@Component({
  selector: 'app-sensors',
  standalone: true,
  imports: [CommonModule, LucideAngularModule],
  template: `
    <div class="sensors-page">
      <div class="sensors-head">
        <h3 class="sensors-title"><lucide-icon name="activity" [size]="18"></lucide-icon> Pecera · tiempo real</h3>
        <span class="conn" [class.on]="rt.connected()">
          <span class="dot"></span>{{ rt.connected() ? 'Conectado' : 'Reconectando…' }}
        </span>
      </div>

      <!-- Lecturas -->
      @if (readings().length === 0) {
        <p class="muted">Esperando datos del WebSocket…</p>
      } @else {
        <div class="cards">
          @for (r of readings(); track r.id) {
            <div class="card">
              <div class="card-ico"><lucide-icon [name]="r.icon || 'gauge'" [size]="20"></lucide-icon></div>
              <div class="card-body">
                <span class="card-label">{{ r.label }}</span>
                <span class="card-value">{{ r.value }}<small>{{ r.unit }}</small></span>
              </div>
            </div>
          }
        </div>
      }

      <!-- Actuadores (comando bidireccional por el mismo WS) -->
      @if (actuators().length > 0) {
        <h4 class="sensors-sub">Control</h4>
        <div class="actuators">
          @for (a of actuators(); track a.id) {
            <button class="act" [class.on]="a.on" (click)="rt.toggleActuator(a.id)" [disabled]="!rt.connected()">
              <lucide-icon [name]="a.icon || 'power'" [size]="18"></lucide-icon>
              <span>{{ a.label }}</span>
              <span class="act-state">{{ a.on ? 'ON' : 'OFF' }}</span>
            </button>
          }
        </div>
      }
    </div>
  `,
  styles: [`
    .sensors-page { max-width: 720px; }
    .sensors-head { display: flex; align-items: center; justify-content: space-between; gap: 1rem; margin-bottom: 1rem; }
    .sensors-title { display: inline-flex; align-items: center; gap: .5rem; margin: 0; font-size: 1.1rem; color: var(--g-accent); }
    .sensors-sub { margin: 1.5rem 0 .6rem; color: var(--g-muted); font-size: .9rem; font-weight: 600; }
    .conn { display: inline-flex; align-items: center; gap: .4rem; font-size: .8rem; color: var(--g-muted); }
    .conn .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--g-danger); box-shadow: 0 0 6px var(--g-danger); }
    .conn.on { color: var(--g-accent); }
    .conn.on .dot { background: var(--g-accent); box-shadow: 0 0 6px var(--g-accent); animation: pulse 2s ease-in-out infinite; }
    @keyframes pulse { 50% { opacity: .4; } }
    .muted { color: var(--g-muted); font-size: .9rem; }

    .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: .75rem; }
    .card { display: flex; align-items: center; gap: .8rem; background: var(--g-surface); border: 1px solid var(--g-surface-2); border-radius: 12px; padding: .9rem 1rem; }
    .card-ico { display: flex; align-items: center; justify-content: center; width: 40px; height: 40px; border-radius: 10px; background: color-mix(in srgb, var(--g-accent) 14%, transparent); color: var(--g-accent); flex: 0 0 auto; }
    .card-body { display: flex; flex-direction: column; min-width: 0; }
    .card-label { font-size: .78rem; color: var(--g-muted); }
    .card-value { font-size: 1.5rem; font-weight: 700; color: var(--g-text); font-variant-numeric: tabular-nums; line-height: 1.1; }
    .card-value small { font-size: .8rem; font-weight: 500; color: var(--g-muted); margin-left: .2rem; }

    .actuators { display: flex; flex-wrap: wrap; gap: .6rem; }
    .act { display: inline-flex; align-items: center; gap: .5rem; background: var(--g-surface-2); border: 1px solid var(--g-surface-2); color: var(--g-text); border-radius: 10px; padding: .55rem .9rem; cursor: pointer; font-size: .9rem; font-weight: 600; transition: background .15s, border-color .15s, color .15s; }
    .act:hover:not(:disabled) { border-color: var(--g-accent); }
    .act:disabled { opacity: .5; cursor: not-allowed; }
    .act.on { background: color-mix(in srgb, var(--g-accent) 18%, transparent); border-color: var(--g-accent); color: var(--g-accent); }
    .act-state { margin-left: .3rem; font-size: .72rem; padding: .1rem .45rem; border-radius: 999px; background: rgba(0,0,0,.25); }
    .act.on .act-state { background: var(--g-accent); color: #04140a; }
  `],
})
export class SensorsComponent implements OnInit, OnDestroy {
  rt = inject(RealtimeService);
  private header = inject(HeaderService);

  readings = computed(() => Object.values(this.rt.telemetry()));
  actuators = computed(() => Object.values(this.rt.actuators()));

  ngOnInit(): void {
    this.header.set({ title: 'Sensores', subtitle: 'Monitoreo en tiempo real · Pecera', icon: 'activity' });
    this.rt.connect();
  }

  ngOnDestroy(): void {
    this.rt.disconnect();
    this.header.clear();
  }
}
