import { Injectable, signal } from '@angular/core';
import { environment } from '../../../environments/environment';

export interface Reading {
  id: string;
  label: string;
  icon?: string;
  value: number;
  unit: string;
  ts: string;
}

export interface Actuator {
  id: string;
  label: string;
  icon?: string;
  on: boolean;
}

interface ServerMessage {
  type: 'snapshot' | 'telemetry' | 'actuators' | 'pong';
  telemetry?: Reading[];
  actuators?: Actuator[];
}

/**
 * Realtime link to the backend over a single WebSocket (`/ws/telemetry`).
 *
 * - Auth is automatic: the session cookie rides along in the WS handshake.
 * - Reconnects on its own with exponential backoff.
 * - Exposes signals so components update with zero polling.
 * - Bidirectional: `toggleActuator()` sends a command; the new state comes back
 *   over the same socket (broadcast to every client).
 */
@Injectable({ providedIn: 'root' })
export class RealtimeService {
  readonly connected = signal<boolean>(false);
  readonly telemetry = signal<Record<string, Reading>>({});
  readonly actuators = signal<Record<string, Actuator>>({});

  private ws: WebSocket | null = null;
  private manualClose = false;
  private reconnectDelay = 1000;             // grows to a cap on each retry
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;

  /** Open the socket (idempotent). Call from a component's ngOnInit. */
  connect(): void {
    if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
      return;
    }
    this.manualClose = false;
    const base = environment.apiUrl || `${location.protocol}//${location.host}`;
    const url = base.replace(/^http/, 'ws') + '/ws/telemetry';

    const ws = new WebSocket(url);
    this.ws = ws;

    ws.onopen = () => {
      this.connected.set(true);
      this.reconnectDelay = 1000;  // reset backoff on a good connection
    };
    ws.onmessage = (ev) => this.onMessage(ev);
    ws.onerror = () => ws.close();  // onclose handles the reconnect
    ws.onclose = () => {
      this.connected.set(false);
      if (!this.manualClose) this.scheduleReconnect();
    };
  }

  /** Close for good (component teardown) — no reconnect. */
  disconnect(): void {
    this.manualClose = true;
    if (this.reconnectTimer) { clearTimeout(this.reconnectTimer); this.reconnectTimer = null; }
    this.ws?.close();
    this.ws = null;
  }

  /** Toggle an actuator (e.g. the pecera pump). State echoes back over the socket. */
  toggleActuator(id: string): void {
    this.send({ type: 'command', target: id, action: 'toggle' });
  }

  private send(payload: unknown): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
    }
  }

  private onMessage(ev: MessageEvent): void {
    let msg: ServerMessage;
    try { msg = JSON.parse(ev.data); } catch { return; }

    if (msg.telemetry) {
      const map: Record<string, Reading> = {};
      for (const r of msg.telemetry) map[r.id] = r;
      this.telemetry.set(map);
    }
    if (msg.actuators) {
      const map: Record<string, Actuator> = {};
      for (const a of msg.actuators) map[a.id] = a;
      this.actuators.set(map);
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer) return;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, this.reconnectDelay);
    this.reconnectDelay = Math.min(this.reconnectDelay * 2, 15000);  // backoff, cap 15s
  }
}
