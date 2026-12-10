import { DEFAULT_BRIDGE_HOST, DEFAULT_BRIDGE_PORT } from '../shared/constants.js';
import { BridgeError } from '../shared/errors.js';
import { makeErrorResponse, makeHello, makePong, makeResponse } from '../shared/protocol.js';
import { BridgeMessage } from '../shared/types.js';
import { ensureKeepAliveAlarm, startKeepAlive, stopKeepAlive } from './keepalive.js';
import { log } from './logger.js';
import { handleRequest } from './router.js';
import { getSettings } from './settings.js';

const BRIDGE_HOSTS = Array.from(new Set(['127.0.0.5', DEFAULT_BRIDGE_HOST]));

class BridgeClient {
  private ws: WebSocket | null = null;
  private isConnected: boolean = false;
  private reconnectAttempts: number = 0;
  private hostIndex: number = 0;
  private reconnectTimer: any = null;
  private connectingSince: number = 0;
  private activeUrl: string = '';
  private lastError: string | null = null;

  async connect(): Promise<void> {
    ensureKeepAliveAlarm();

    if (this.ws) {
      if (this.ws.readyState === WebSocket.OPEN) {
        return;
      }
      if (this.ws.readyState === WebSocket.CONNECTING) {
        if (Date.now() - this.connectingSince < 6000) {
          return;
        }
        try {
          this.ws.close();
        } catch {}
        this.ws = null;
      }
    }

    const settings = await getSettings();
    const port = settings.bridgePort || DEFAULT_BRIDGE_PORT;
    const host = BRIDGE_HOSTS[this.hostIndex] || DEFAULT_BRIDGE_HOST;
    const url = `ws://${host}:${port}/`;
    this.activeUrl = url;
    this.connectingSince = Date.now();

    log('info', 'bridge', `Connecting to bridge at ${url}...`);

    try {
      this.ws = new WebSocket(url);
    } catch (err: any) {
      log('warn', 'bridge', `Failed to initialize WebSocket: ${err.message}`);
      this.lastError = err.message || 'init_failed';
      this.hostIndex = (this.hostIndex + 1) % BRIDGE_HOSTS.length;
      this.scheduleReconnect(this.hostIndex !== 0);
      return;
    }

    const socket = this.ws;

    socket.onopen = async () => {
      if (this.ws !== socket) return;
      log('info', 'bridge', `WebSocket open on ${url}. Sending hello...`);
      const s = await getSettings();
      this.send(makeHello(s.bridgeToken));
    };

    socket.onmessage = async (event) => {
      if (this.ws !== socket) return;
      let msg: BridgeMessage;
      try {
        msg = JSON.parse(event.data);
      } catch {
        log('error', 'bridge', 'Received invalid JSON from bridge');
        return;
      }

      await this.handleMessage(msg);
    };

    socket.onclose = (event) => {
      if (this.ws !== socket) return;
      this.ws = null;
      log('warn', 'bridge', `WebSocket closed on ${url} (code=${event.code}, reason=${event.reason})`);
      const wasConnected = this.isConnected;
      this.isConnected = false;
      stopKeepAlive();

      if (event.code === 4401) {
        this.lastError = event.reason || 'token_mismatch';
      } else if (event.code === 4426) {
        this.lastError = event.reason || 'upgrade_required';
      } else if (!wasConnected) {
        this.lastError = event.reason || 'unreachable';
      }

      if (!wasConnected && event.code !== 4401 && event.code !== 4426) {
        this.hostIndex = (this.hostIndex + 1) % BRIDGE_HOSTS.length;
        this.scheduleReconnect(this.hostIndex !== 0);
      } else {
        this.scheduleReconnect(false);
      }
    };

    socket.onerror = () => {
      if (this.ws !== socket) return;
      log('error', 'bridge', `WebSocket error encountered on ${url}`);
    };
  }

  private async handleMessage(msg: BridgeMessage): Promise<void> {
    if (msg.type === 'hello_ack') {
      log('info', 'bridge', `Handshake completed with bridge (${this.activeUrl})`);
      this.isConnected = true;
      this.reconnectAttempts = 0;
      this.lastError = null;
      startKeepAlive(() => this.send({ v: 1, type: 'ping', t: Date.now() }));
      return;
    }

    if (msg.type === 'ping') {
      this.send(makePong((msg as any).t));
      return;
    }

    if ((msg.type === 'request' || msg.type === 'req') && msg.id && msg.method) {
      try {
        const result = await handleRequest(msg.method, msg.params || {});
        this.send(makeResponse(msg.id, result));
      } catch (err: any) {
        log('warn', 'bridge', `Error handling ${msg.method}: ${err.message}`);
        if (err instanceof BridgeError) {
          this.send(makeErrorResponse(msg.id, err.code, err.message, { retryable: err.retryable, data: err.data }));
        } else {
          this.send(makeErrorResponse(msg.id, 'internal_error', err.message || 'Internal error'));
        }
      }
    }
  }

  send(msg: BridgeMessage): void {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
    }
  }

  private scheduleReconnect(immediateFallback = false): void {
    if (this.reconnectTimer) return;
    if (immediateFallback) {
      this.reconnectTimer = setTimeout(() => {
        this.reconnectTimer = null;
        void this.connect();
      }, 150);
      return;
    }

    this.reconnectAttempts++;
    const base = Math.min(1000 * Math.pow(2, this.reconnectAttempts - 1), 15000);
    const jitter = base * (0.8 + Math.random() * 0.4);

    log('info', 'bridge', `Scheduling reconnect in ${Math.round(jitter)}ms (attempt ${this.reconnectAttempts})`);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      void this.connect();
    }, jitter);
  }

  checkLiveness(): void {
    if (!this.isConnected || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
      void this.connect();
    } else {
      this.send({ v: 1, type: 'ping', t: Date.now() });
    }
  }

  getStatus() {
    return {
      connected: this.isConnected,
      reconnectAttempts: this.reconnectAttempts,
      url: this.activeUrl,
      lastError: this.lastError,
    };
  }
}

export const bridgeClient = new BridgeClient();
