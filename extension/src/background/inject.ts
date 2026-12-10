import { BLOCKED_SCHEMES } from '../shared/constants.js';
import { BridgeError } from '../shared/errors.js';
import { log } from './logger.js';
import { getSettings } from './settings.js';

function isRestrictedUrl(url: string, blockedHosts: string[]): string | null {
  const lower = (url || '').toLowerCase();
  if (!lower) return null;
  for (const scheme of BLOCKED_SCHEMES) {
    if (lower.startsWith(scheme) && !lower.startsWith('about:blank')) {
      return `Restricted browser page (${scheme})`;
    }
  }
  if (lower.startsWith('devtools://')) {
    return 'Restricted browser page (devtools://)';
  }
  try {
    const parsed = new URL(url);
    const host = parsed.hostname.toLowerCase();
    for (const b of blockedHosts) {
      const bl = b.toLowerCase();
      if (host === bl || host.endsWith('.' + bl)) {
        return `Restricted site (${host})`;
      }
    }
  } catch {
    // ignore malformed URL
  }
  return null;
}

export async function ensureInjected(tabId: number): Promise<void> {
  const tab = await chrome.tabs.get(tabId).catch(() => null);
  if (!tab) {
    throw new BridgeError('tab_not_found', `Tab ${tabId} does not exist`);
  }

  const settings = await getSettings();
  const restrictedReason = isRestrictedUrl(tab.url || '', settings.blockedHosts || []);
  if (restrictedReason) {
    throw new BridgeError('restricted_page', `Cannot control this page: ${restrictedReason}`);
  }

  // Test if content script is active in the main frame
  const pingOk = await new Promise<boolean>((resolve) => {
    chrome.tabs.sendMessage(tabId, { type: 'ping' }, { frameId: 0 }, (response) => {
      if (chrome.runtime.lastError || !response || response.type !== 'pong') {
        resolve(false);
      } else {
        resolve(true);
      }
    });
  });

  if (pingOk) {
    return;
  }

  // Not active (e.g. already-open tab before extension load/reload); inject main-world + content script
  log('info', 'inject', `Injecting content script into tab ${tabId}`);
  try {
    await chrome.scripting.executeScript({
      target: { tabId, allFrames: false },
      files: ['main-world.js'],
      world: 'MAIN',
    }).catch(() => {});

    try {
      await chrome.scripting.executeScript({
        target: { tabId, allFrames: true },
        files: ['content.js'],
      });
    } catch {
      // Fallback to top frame only if a cross-origin iframe rejects injection
      await chrome.scripting.executeScript({
        target: { tabId, allFrames: false },
        files: ['content.js'],
      });
    }
  } catch (err: any) {
    log('error', 'inject', `Failed to inject into tab ${tabId}: ${err.message}`);
    throw new BridgeError('restricted_page', `Cannot control this page: ${err.message}`);
  }

  // Wait briefly for content script listener initialization
  await new Promise((r) => setTimeout(r, 120));
}
