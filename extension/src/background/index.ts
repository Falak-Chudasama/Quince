import { bridgeClient } from './bridge.js';
import { ensureKeepAliveAlarm, KEEPALIVE_ALARM_NAME } from './keepalive.js';
import { log } from './logger.js';
import { setupNetIdleTracking } from './net-idle.js';
import { abortSession, setPaused } from './session.js';

log('info', 'sw', 'Quince background service worker starting up...');

setupNetIdleTracking();
ensureKeepAliveAlarm();

// Register keepalive alarm listener at top-level so MV3 wakeups always trigger liveness check
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === KEEPALIVE_ALARM_NAME) {
    bridgeClient.checkLiveness();
  }
});

chrome.runtime.onInstalled.addListener(() => {
  ensureKeepAliveAlarm();
  void bridgeClient.connect();
});

chrome.runtime.onStartup.addListener(() => {
  ensureKeepAliveAlarm();
  void bridgeClient.connect();
});

// Popup, overlay, & internal status/control handlers
chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === 'get_status') {
    sendResponse(bridgeClient.getStatus());
    return false;
  }
  if (msg?.type === 'reconnect_bridge') {
    void bridgeClient.connect();
    sendResponse({ ok: true });
    return false;
  }
  if (msg?.type === 'abort') {
    log('warn', 'sw', 'Abort triggered from page overlay control');
    void abortSession('overlay_abort').then(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg?.type === 'set_paused') {
    void setPaused(Boolean(msg.paused)).then(() => sendResponse({ ok: true }));
    return true;
  }
});

// Listen for emergency stop command
chrome.commands.onCommand.addListener(async (command) => {
  if (command === 'emergency-stop') {
    log('warn', 'sw', 'Emergency stop command triggered by hotkey Alt+Shift+Q');
    await abortSession('emergency_stop');
  }
});

// React to setting changes
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'local' && (changes.bridgePort || changes.bridgeToken)) {
    log('info', 'sw', 'Bridge settings updated; reconnecting...');
    void bridgeClient.connect();
  }
});

// Handle initial connection
void bridgeClient.connect();
