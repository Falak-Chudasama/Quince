import { ALARM_INTERVAL_MINUTES, PING_INTERVAL_MS } from '../shared/constants.js';
import { log } from './logger.js';

let pingTimer: any = null;
export const KEEPALIVE_ALARM_NAME = 'quince_reconnect';

export function ensureKeepAliveAlarm(): void {
  chrome.alarms.create(KEEPALIVE_ALARM_NAME, { periodInMinutes: ALARM_INTERVAL_MINUTES });
}

export function startKeepAlive(sendPing: () => void): void {
  stopKeepAlive();

  pingTimer = setInterval(() => {
    sendPing();
  }, PING_INTERVAL_MS);

  ensureKeepAliveAlarm();
  log('info', 'keepalive', 'Keepalive loop started');
}

export function stopKeepAlive(): void {
  if (pingTimer) {
    clearInterval(pingTimer);
    pingTimer = null;
  }
}
