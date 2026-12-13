import { executeSetChecked, executeHover } from './actions/checked.js';
import { executeClick } from './actions/click.js';
import { executeFillForm } from './actions/form.js';
import { executePressKey } from './actions/key.js';
import { executeScroll } from './actions/scroll.js';
import { executeSelectOption } from './actions/select.js';
import { executeType } from './actions/type.js';
import { captureState, computeStateChange } from './diff.js';
import { findInPage, readText } from './find.js';
import { inspectTargetForRisk } from './inspect.js';
import { setOverlayActive } from './overlay.js';
import { getElementRole } from './roles.js';
import { generateSnapshot } from './snapshot.js';
import { contentState } from './state.js';
import { waitForDomQuiet } from './wait.js';

let lastScriptDialog: any = null;

// Listen to main-world dialog interceptor
window.addEventListener('__quince_script_dialog', (evt: any) => {
  lastScriptDialog = evt.detail;
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg.type === 'ping') {
    sendResponse({ type: 'pong' });
    return false;
  }

  if (msg.type === 'set_indicator') {
    setOverlayActive(Boolean(msg.active));
    sendResponse({ ok: true });
    return false;
  }

  if (msg.method === 'inspect_target') {
    try {
      const result = inspectTargetForRisk(msg.params || {});
      sendResponse({ result });
    } catch (err: any) {
      sendResponse({
        error: {
          code: err?.code || 'not_found',
          message: err?.message || 'Target element not found',
        },
      });
    }
    return false;
  }

  if (msg.type === 'method_call') {
    handleMethodCall(msg.method, msg.params)
      .then((res) => sendResponse({ result: res }))
      .catch((err) =>
        sendResponse({
          error: {
            code: err.code || 'execution_error',
            message: err.message || 'Error executing action',
            data: err.data || {},
          },
        })
      );
    return true; // Keep channel open for async response
  }
});

async function handleMethodCall(method: string, params: any): Promise<any> {
  // Reads
  if (method === 'page.snapshot') {
    return generateSnapshot(params);
  }
  if (method === 'page.find') {
    return findInPage(params.query, params.max_results);
  }
  if (method === 'page.read_text') {
    return readText(params.ref, params.max_chars);
  }

  if (method === 'act.finish_diff') {
    const pre = contentState.pendingPre || captureState();
    const actionMeta = contentState.pendingActionMeta || undefined;
    contentState.pendingPre = null;
    contentState.pendingActionMeta = null;

    const waitInfo = await waitForDomQuiet(200, 600);
    const post = captureState();
    const stateChange = computeStateChange(pre, post, waitInfo, actionMeta || undefined);
    if (lastScriptDialog) {
      stateChange.dialog = { script_dialog: lastScriptDialog };
      lastScriptDialog = null;
    }
    return { state_change: stateChange };
  }

  // Pre-action capture
  const pre = captureState();
  const targetEl = params.ref ? contentState.getElement(params.ref) : null;
  const targetRole = targetEl ? getElementRole(targetEl) : undefined;
  let containerScrolled = false;
  let containerScroll: { before: number; after: number; max: number; pct: number } | undefined;

  // Execute action
  switch (method) {
    case 'act.click':
      executeClick(params.ref, params.click_type);
      break;
    case 'act.type': {
      const clear = params.clear ?? params.clear_first ?? true;
      const submit = params.submit ?? params.press_enter ?? false;
      await executeType(params.ref, params.text, clear, submit);
      break;
    }
    case 'act.press_key':
      await executePressKey(params.key, params.ref);
      break;
    case 'act.scroll': {
      const containerRef = params.container_ref || (params.direction !== 'to_element' ? params.ref : undefined);
      const containerEl = containerRef ? contentState.getElement(containerRef) : null;
      const beforeContainerTop = containerEl ? containerEl.scrollTop : 0;
      const beforeContainerLeft = containerEl ? containerEl.scrollLeft : 0;
      executeScroll(params);
      if (containerEl) {
        const movedV = Math.abs(containerEl.scrollTop - beforeContainerTop) > 2;
        const movedH = Math.abs(containerEl.scrollLeft - beforeContainerLeft) > 2;
        if (movedV || movedH) {
          containerScrolled = true;
          const maxV = Math.max(0, (containerEl.scrollHeight || 0) - (containerEl.clientHeight || 0));
          const maxH = Math.max(0, (containerEl.scrollWidth || 0) - (containerEl.clientWidth || 0));
          const after = movedV ? containerEl.scrollTop : containerEl.scrollLeft;
          const max = movedV ? maxV : maxH;
          containerScroll = {
            before: movedV ? beforeContainerTop : beforeContainerLeft,
            after,
            max,
            pct: max > 0 ? Math.round((after / max) * 100) : 0,
          };
        }
      }
      break;
    }
    case 'act.select':
      executeSelectOption(params.ref, params.option);
      break;
    case 'act.set_checked':
      executeSetChecked(params.ref, params.checked);
      break;
    case 'act.hover':
      executeHover(params.ref);
      break;
    case 'act.fill_form':
      await executeFillForm(params.refs, params.values);
      break;
    case 'act.wait':
      await new Promise((r) => setTimeout(r, (params.seconds || 3) * 1000));
      break;
    case 'tabs.navigate':
      // Navigation initiated in background
      break;
    default:
      throw new Error(`Unknown action: ${method}`);
  }

  const actionMeta = {
    method,
    ref: params.ref,
    targetRole,
    containerScrolled,
    containerScroll,
    startTime: Date.now(),
  };

  if (params.defer_capture) {
    contentState.pendingPre = pre;
    contentState.pendingActionMeta = actionMeta;
    await waitForDomQuiet(100, 350);
    return { deferred: true, pre_url: pre.url, pre_title: pre.title };
  }

  // Post-action wait
  const quietMs = ['act.scroll', 'act.hover', 'act.press_key'].includes(method) ? 150 : 300;
  const waitInfo = await waitForDomQuiet(quietMs, 1500);

  // Post-action capture
  const post = captureState();
  const stateChange = computeStateChange(pre, post, waitInfo, actionMeta);

  if (lastScriptDialog) {
    stateChange.dialog = { script_dialog: lastScriptDialog };
    lastScriptDialog = null;
  }

  return { state_change: stateChange };
}
