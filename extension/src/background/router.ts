import { BridgeError } from '../shared/errors.js';
import { ensureInjected } from './inject.js';
import { log } from './logger.js';
import { waitForNetIdle } from './net-idle.js';
import {
  buildOperationDigest,
  createConfirmationToken,
  evaluateRisk,
  isActivationOrSubmitKey,
  isMutatingAction,
  validateAndConsumeToken,
} from './risk.js';
import { beginSession, endSession } from './session.js';
import { getSessionState } from './settings.js';
import {
  closeTab,
  isTabControlled,
  listTabs,
  navigateTab,
  openTab,
  switchTab,
  useCurrentTab,
} from './tabs.js';

type MethodHandler = (params: any) => Promise<any>;

const handlers: Record<string, MethodHandler> = {
  // Session
  'session.begin': async (params) => {
    await beginSession(params.session_id);
    return { ok: true };
  },
  'session.end': async (params) => {
    await endSession(params.session_id, params.outcome);
    return { ok: true };
  },
  'bridge.status': async () => {
    const s = await getSessionState();
    return {
      status: 'ok',
      active_session_id: s.activeSessionId,
      controlled_tabs: s.controlledTabIds,
      paused: s.paused,
    };
  },

  // Tabs
  'tabs.list': async () => {
    return await listTabs();
  },
  'tabs.open': async (params) => {
    return await openTab(params.url, params.active ?? true);
  },
  'tabs.switch': async (params) => {
    return await switchTab(params.tab_id);
  },
  'tabs.use_current': async () => {
    return await useCurrentTab();
  },
  'tabs.close': async (params) => {
    return await closeTab(params.tab_id);
  },
  'tabs.navigate': async (params) => {
    const startTime = Date.now();
    const preTab = await chrome.tabs.get(params.tab_id).catch(() => null);
    const preUrl = preTab?.url || '';
    const preTitle = preTab?.title || '';
    await navigateTab(params.tab_id, params.action, params.url);
    return await buildNavigationStateChange(params.tab_id, preUrl, preTitle, Date.now() - startTime);
  },

  // Page reads
  'page.snapshot': async (params) => {
    return await executeContentRead(params.tab_id, 'page.snapshot', params);
  },
  'page.find': async (params) => {
    return await executeContentRead(params.tab_id, 'page.find', params);
  },
  'page.read_text': async (params) => {
    return await executeContentRead(params.tab_id, 'page.read_text', params);
  },
  'page.screenshot': async (params) => {
    return await captureTabScreenshot(params.tab_id);
  },

  // Actions
  'act.click': async (params) => executeAction(params.tab_id, 'act.click', params),
  'act.type': async (params) => executeAction(params.tab_id, 'act.type', params),
  'act.press_key': async (params) => executeAction(params.tab_id, 'act.press_key', params),
  'act.scroll': async (params) => executeAction(params.tab_id, 'act.scroll', params),
  'act.select': async (params) => executeAction(params.tab_id, 'act.select', params),
  'act.set_checked': async (params) => executeAction(params.tab_id, 'act.set_checked', params),
  'act.hover': async (params) => executeAction(params.tab_id, 'act.hover', params),
  'act.fill_form': async (params) => executeAction(params.tab_id, 'act.fill_form', params),
  'act.wait': async (params) => executeAction(params.tab_id, 'act.wait', params),
};

async function executeContentRead(tabId: number, method: string, params: any): Promise<any> {
  const controlled = await isTabControlled(tabId);
  if (!controlled) {
    throw new BridgeError('tab_not_controlled', `Tab ${tabId} is not controlled by Quince`);
  }
  await ensureInjected(tabId);
  return await forwardToContent(tabId, method, params);
}

async function captureTabScreenshot(tabId: number): Promise<any> {
  const controlled = await isTabControlled(tabId);
  if (!controlled) {
    throw new BridgeError('tab_not_controlled', `Tab ${tabId} is not controlled by Quince`);
  }
  const s = await getSessionState();
  const tab = await chrome.tabs.get(tabId);
  if (!tab || !tab.windowId) {
    throw new BridgeError('tab_not_found', `Tab ${tabId} was not found.`);
  }
  if (!tab.active) {
    await chrome.tabs.update(tabId, { active: true });
    await chrome.windows.update(tab.windowId, { focused: true }).catch(() => {});
    await new Promise((r) => setTimeout(r, 100));
  }

  // Temporarily hide extension overlay so it isn't baked into the visual screenshot
  if (s.activeSessionId && !s.paused) {
    await new Promise<void>((resolve) => {
      chrome.tabs.sendMessage(tabId, { type: 'set_indicator', active: false }, { frameId: 0 }, () => {
        if (chrome.runtime.lastError) {}
        resolve();
      });
    });
  }
  let dataUrl = '';
  try {
    dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, {
      format: 'jpeg',
      quality: 70,
    });
  } finally {
    if (s.activeSessionId && !s.paused) {
      chrome.tabs.sendMessage(tabId, { type: 'set_indicator', active: true }, { frameId: 0 }, () => {
        if (chrome.runtime.lastError) {}
      });
    }
  }
  const prefix = 'data:image/jpeg;base64,';
  const dataBase64 = dataUrl.startsWith(prefix)
    ? dataUrl.slice(prefix.length)
    : dataUrl.split(',', 2)[1] || '';
  return {
    ok: true,
    mime_type: 'image/jpeg',
    data_base64: dataBase64,
    url: tab.url || '',
    title: tab.title || '',
  };
}

async function waitForTabComplete(tabId: number, maxMs: number = 3000): Promise<void> {
  try {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === 'complete') return;
  } catch {
    return;
  }

  await new Promise<void>((resolve) => {
    const listener = (tid: number, changeInfo: chrome.tabs.TabChangeInfo) => {
      if (tid === tabId && changeInfo.status === 'complete') {
        chrome.tabs.onUpdated.removeListener(listener);
        clearTimeout(timer);
        resolve();
      }
    };
    const timer = setTimeout(() => {
      chrome.tabs.onUpdated.removeListener(listener);
      resolve();
    }, maxMs);
    chrome.tabs.onUpdated.addListener(listener);
  });
}

function isMutatingSettleAction(method: string, params: any): boolean {
  if (method === 'act.click' || method === 'act.select' || method === 'act.set_checked' || method === 'act.fill_form') {
    return true;
  }
  if (method === 'act.type' && Boolean(params?.submit ?? params?.press_enter)) return true;
  if (method === 'act.press_key' && isActivationOrSubmitKey(params?.key)) return true;
  return false;
}

async function buildNavigationStateChange(
  tabId: number,
  preUrl: string,
  preTitle: string,
  elapsedMs: number
): Promise<any> {
  await waitForTabComplete(tabId, 3000);
  await waitForNetIdle(tabId, 250, 1000);
  try {
    await ensureInjected(tabId);
  } catch {}
  const newTab = await chrome.tabs.get(tabId).catch(() => null);
  const afterUrl = newTab?.url || preUrl;
  const afterTitle = newTab?.title || '';
  const navigated = afterUrl !== preUrl;

  return {
    state_change: {
      effect: navigated ? 'navigated' : 'dom_changed',
      causal_outcome: navigated ? 'NAVIGATED' : 'DOM_UPDATED',
      summary_line: navigated
        ? `OUTCOME: NAVIGATED | Navigated to ${afterTitle || afterUrl}`
        : 'OUTCOME: DOM_UPDATED | Page reloaded',
      before: { url: preUrl, title: preTitle },
      after: { url: afterUrl, title: afterTitle },
      navigated,
      navigation_kind: 'full',
      dom: { added: [], removed: [], changed: [] },
      messages: [],
      no_visible_change: false,
      wait: { settled: true, reason: 'navigation_complete', elapsed_ms: elapsedMs },
    },
  };
}

async function executeAction(tabId: number, method: string, params: any): Promise<any> {
  const s = await getSessionState();
  if (s.paused) {
    throw new BridgeError('paused_by_user', 'Quince is currently paused by the user.');
  }

  const controlled = await isTabControlled(tabId);
  if (!controlled) {
    throw new BridgeError('tab_not_controlled', `Tab ${tabId} is not controlled by Quince`);
  }

  await ensureInjected(tabId);

  if (method === 'act.fill_form') {
    if (!Array.isArray(params?.refs) || !Array.isArray(params?.values) || params.refs.length !== params.values.length) {
      throw new BridgeError('invalid_argument', 'refs and values must be arrays of identical length');
    }
  }

  let confirmedHighRisk = false;
  const preTab = await chrome.tabs.get(tabId).catch(() => null);
  const preUrl = preTab?.url || '';
  const preTitle = preTab?.title || '';
  let trustedHost = '';
  let trustedOrigin = '';
  if (preUrl) {
    try {
      const parsed = new URL(preUrl);
      trustedHost = parsed.host || '';
      trustedOrigin = parsed.origin || '';
    } catch {}
  }

  // Centralized Risk Gate evaluation for all mutating/submitting operations
  if (isMutatingAction(method)) {
    const primaryRef =
      typeof params?.ref === 'string' && params.ref.trim()
        ? params.ref.trim()
        : Array.isArray(params?.refs) && params.refs.length > 0
          ? String(params.refs[0])
          : undefined;
    const targetKey =
      typeof params?.ref === 'string' && params.ref.trim()
        ? params.ref.trim()
        : Array.isArray(params?.refs) && params.refs.length > 0
          ? `fill:${params.refs.join(',')}`
          : 'active_element';

    const targetInfo = await forwardToContent(tabId, 'inspect_target', {
      ref: params?.ref,
      refs: params?.refs,
      method,
      key: params?.key,
      submit: params?.submit,
      press_enter: params?.press_enter,
      _routeRef: primaryRef,
    });
    const authoritativeInfo = {
      ...targetInfo,
      host: trustedHost || targetInfo?.host || '',
      origin: trustedOrigin || targetInfo?.origin || '',
    };

    const risk = await evaluateRisk(tabId, targetKey, method, authoritativeInfo, params);
    if (risk.level === 'high') {
      const binding = {
        sessionId: s.activeSessionId || '',
        origin: authoritativeInfo.origin || '',
        generation: typeof authoritativeInfo?.generation === 'number' ? authoritativeInfo.generation : undefined,
        operationDigest: buildOperationDigest(method, params, authoritativeInfo),
      };
      const confirmToken = params?.confirm_token;
      const valid = await validateAndConsumeToken(confirmToken, tabId, targetKey, method, binding);
      if (!valid) {
        const pendingToken = await createConfirmationToken(tabId, targetKey, method, binding);
        throw new BridgeError('confirmation_required', 'Action requires user confirmation', {
          data: {
            action: {
              level: 'high',
              reason: risk.reason,
              ref: targetKey,
              name: risk.name,
              host: risk.host,
              tool: method,
            },
            pending_token: pendingToken,
          },
        });
      }
      confirmedHighRisk = true;
    }
  }

  const shouldSettle = isMutatingSettleAction(method, params);
  const startTime = Date.now();

  let res: any;
  try {
    res = await forwardToContent(tabId, method, shouldSettle ? { ...params, defer_capture: true } : params);
  } catch (err: any) {
    // If action triggered immediate full-page unload before response returned, inspect post-navigation state
    if (shouldSettle && (err?.code === 'content_script_error' || err?.code === 'content_script_timeout')) {
      const navState = await buildNavigationStateChange(tabId, preUrl, preTitle, Date.now() - startTime);
      if (confirmedHighRisk && !navState?.state_change?.navigated) {
        throw new BridgeError(
          'execution_uncertain',
          'Confirmed high-risk action timed out or lost page context without clear navigation; refresh and verify state before taking further action.',
          { data: { recoverable: false, uncertain_execution: true, after_url: navState?.state_change?.after?.url || preUrl } }
        );
      }
      return navState;
    }
    throw err;
  }

  if (res?.deferred) {
    await waitForNetIdle(tabId, 250, 1200);
    try {
      return await forwardToContent(tabId, 'act.finish_diff', {});
    } catch (err: any) {
      if (err?.code === 'content_script_error' || err?.code === 'content_script_timeout') {
        const navState = await buildNavigationStateChange(
          tabId,
          res.pre_url || preUrl,
          res.pre_title || preTitle,
          Date.now() - startTime
        );
        if (confirmedHighRisk && !navState?.state_change?.navigated) {
          throw new BridgeError(
            'execution_uncertain',
            'Confirmed high-risk action lost page context before confirmation of outcome; verify state before retrying.',
            { data: { recoverable: false, uncertain_execution: true, after_url: navState?.state_change?.after?.url || preUrl } }
          );
        }
        return navState;
      }
      throw err;
    }
  }

  return res;
}

function forwardToContent(tabId: number, method: string, params: any): Promise<any> {
  return new Promise((resolve, reject) => {
    const refCandidate =
      typeof params?.ref === 'string' && params.ref
        ? params.ref
        : typeof params?._routeRef === 'string' && params._routeRef
          ? params._routeRef
          : Array.isArray(params?.refs) && params.refs.length > 0
            ? String(params.refs[0])
            : '';
    const subframeMatch = /^f(\d+)\./.exec(refCandidate);
    const options = subframeMatch ? { frameId: Number(subframeMatch[1]) } : { frameId: 0 };
    const cb = (response: any) => {
      if (chrome.runtime.lastError) {
        reject(new BridgeError('content_script_error', chrome.runtime.lastError.message));
        return;
      }
      if (!response) {
        reject(new BridgeError('content_script_timeout', 'No response from content script'));
        return;
      }
      if (response.error) {
        reject(new BridgeError(response.error.code, response.error.message, { data: response.error.data }));
      } else {
        resolve(response.result);
      }
    };
    if (options) {
      chrome.tabs.sendMessage(tabId, { type: 'method_call', method, params }, options, cb);
    } else {
      chrome.tabs.sendMessage(tabId, { type: 'method_call', method, params }, cb);
    }
  });
}

export async function handleRequest(method: string, params: any): Promise<any> {
  const handler = handlers[method];
  if (!handler) {
    throw new BridgeError('unknown_method', `Unknown bridge method: ${method}`);
  }
  return await handler(params);
}
