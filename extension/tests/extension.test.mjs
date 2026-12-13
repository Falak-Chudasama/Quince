import test from 'node:test';
import assert from 'node:assert/strict';
import esbuild from 'esbuild';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { installDomEnv } from './dom-shim.mjs';

const extRoot = path.resolve(import.meta.dirname, '..');
const tmpOut = fs.mkdtempSync(path.join(os.tmpdir(), 'quince-ext-test-'));

// Compile the real TypeScript source modules directly using esbuild with splitting=true
// so shared singletons (like contentState) share one module instance.
await esbuild.build({
  entryPoints: [
    path.join(extRoot, 'src/content/snapshot.ts'),
    path.join(extRoot, 'src/content/diff.ts'),
    path.join(extRoot, 'src/content/find.ts'),
    path.join(extRoot, 'src/content/redact.ts'),
    path.join(extRoot, 'src/content/state.ts'),
    path.join(extRoot, 'src/content/actions/type.ts'),
    path.join(extRoot, 'src/content/actions/click.ts'),
    path.join(extRoot, 'src/content/actions/scroll.ts'),
    path.join(extRoot, 'src/content/actions/key.ts'),
    path.join(extRoot, 'src/content/actions/select.ts'),
    path.join(extRoot, 'src/content/inspect.ts'),
    path.join(extRoot, 'src/background/risk.ts'),
    path.join(extRoot, 'src/background/router.ts'),
  ],
  outdir: tmpOut,
  outbase: path.join(extRoot, 'src'),
  bundle: true,
  splitting: true,
  format: 'esm',
  platform: 'neutral',
  target: 'es2022',
});

const importMod = (rel) => import(pathToFileURL(path.join(tmpOut, rel)).href);

const { generateSnapshot } = await importMod('content/snapshot.js');
const { captureState, computeStateChange } = await importMod('content/diff.js');
const { findInPage, readText } = await importMod('content/find.js');
const { isSensitiveField, sanitizeValue } = await importMod('content/redact.js');
const { contentState } = await importMod('content/state.js');
const { executeType } = await importMod('content/actions/type.js');
const { executeClick } = await importMod('content/actions/click.js');
const { executeScroll } = await importMod('content/actions/scroll.js');
const { executePressKey } = await importMod('content/actions/key.js');
const { executeSelectOption } = await importMod('content/actions/select.js');
const { inspectTargetForRisk } = await importMod('content/inspect.js');
const { evaluateRisk, createConfirmationToken, validateAndConsumeToken, buildOperationDigest } = await importMod('background/risk.js');
const { handleRequest } = await importMod('background/router.js');

test('1. Controlled input type(clear=true, submit=true) clears, dispatches Enter, and falls back to form.requestSubmit', async () => {
  const env = installDomEnv({ url: 'https://www.amazon.com/', title: 'Amazon' });
  contentState.resetRefs();

  const form = new env.FakeFormElement({ role: 'search' });
  const input = new env.FakeInputElement({ type: 'search', placeholder: 'Search Amazon', value: 'old query' });
  const submitBtn = new env.FakeHTMLElement('button', { type: 'submit' });
  submitBtn.textContent = 'Go';
  form.appendChild(input);
  form.appendChild(submitBtn);
  env.body.appendChild(form);

  const ref = contentState.getOrCreateRef(input);
  const events = [];
  input.addEventListener('input', () => events.push(`input:${input.value}`));
  input.addEventListener('change', () => events.push(`change:${input.value}`));
  input.addEventListener('keydown', (e) => events.push(`keydown:${e.key}:${e.keyCode}`));
  input.addEventListener('keypress', (e) => events.push(`keypress:${e.key}:${e.keyCode}`));
  input.addEventListener('keyup', (e) => events.push(`keyup:${e.key}:${e.keyCode}`));

  await executeType(ref, 'wireless headphones', true, true);

  assert.equal(input.value, 'wireless headphones');
  assert.ok(events.includes('input:'), 'Should clear controlled value cleanly first');
  assert.ok(events.includes('input:wireless headphones'));
  assert.ok(events.includes('change:wireless headphones'));
  assert.ok(events.includes('keydown:Enter:13'));
  assert.ok(events.includes('keypress:Enter:13'));
  assert.ok(events.includes('keyup:Enter:13'));
  assert.equal(form.requestSubmitCount, 1, 'Should fall back to form.requestSubmit after 400ms without DOM mutation');
  assert.equal(form.lastSubmitter, submitBtn);
});

test('2. Viewport telemetry, semantic scroll(pages=0.8), container_ref scroll, and auto-scrollIntoView', () => {
  const env = installDomEnv({ url: 'https://example.com/list', title: 'Long List', innerHeight: 500, scrollHeight: 2000 });
  contentState.resetRefs();

  const heading = new env.FakeHTMLElement('h1');
  heading.textContent = 'Top Title';
  heading._rect = { left: 10, top: 20, right: 300, bottom: 60, width: 290, height: 40 };

  const sidebar = new env.FakeHTMLElement('div', { role: 'region', 'aria-label': 'Filters' });
  sidebar._style.overflowY = 'auto';
  sidebar.clientHeight = 250;
  sidebar.scrollHeight = 1000;
  sidebar._rect = { left: 10, top: 80, right: 200, bottom: 330, width: 190, height: 250 };

  const farButton = new env.FakeHTMLElement('button');
  farButton.textContent = 'Load More';
  farButton._rect = { left: 10, top: 1400, right: 150, bottom: 1440, width: 140, height: 40 };

  env.body.appendChild(heading);
  env.body.appendChild(sidebar);
  env.body.appendChild(farButton);

  // At top
  const snapTop = generateSnapshot();
  assert.match(snapTop.text, /\[VIEWPORT\] 0% AT TOP \| ~0\.0 above \| ~3\.0 below \| can_scroll: down/);
  assert.equal(snapTop.observation_meta.viewport.at_top, true);
  assert.equal(snapTop.observation_meta.viewport.at_bottom, false);
  const sidebarRef = snapTop.observation_meta.viewport.scrollable_containers[0].ref;

  // Semantic scroll down 0.8 pages (0.8 * 500 = 400px)
  executeScroll({ direction: 'down', pages: 0.8 });
  assert.equal(env.win.scrollY, 400);

  // Scroll inside container_ref
  executeScroll({ direction: 'down', pages: 0.8, container_ref: sidebarRef });
  assert.equal(sidebar.scrollTop, 200);

  // Scroll to bottom
  executeScroll({ direction: 'bottom' });
  const snapBottom = generateSnapshot();
  assert.match(snapBottom.text, /\[VIEWPORT\] 100% AT BOTTOM/);
  assert.deepEqual(snapBottom.observation_meta.viewport.can_scroll, ['up']);

  // Auto-scroll offscreen target into view on click
  env.win.scrollTo({ top: 0 });
  const farRef = contentState.getOrCreateRef(farButton);
  let clicked = false;
  farButton.addEventListener('click', () => { clicked = true; });
  executeClick(farRef);
  assert.ok(farButton.scrollIntoViewCalls.length >= 1);
  assert.equal(clicked, true);
});

test('3. Modal hoisting, autocomplete role="listbox" DOM_UPDATED diff, and Escape dismissal', async () => {
  const env = installDomEnv({ url: 'https://shop.example.com/', title: 'Shop' });
  contentState.resetRefs();

  const searchInput = new env.FakeInputElement({ type: 'search', 'aria-label': 'Search' });
  const bgBtn = new env.FakeHTMLElement('button');
  bgBtn.textContent = 'Background Action';
  const modal = new env.FakeHTMLElement('div', { role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Cookie Consent' });
  const acceptBtn = new env.FakeHTMLElement('button');
  acceptBtn.textContent = 'Accept Cookies';
  modal.appendChild(acceptBtn);

  env.body.appendChild(searchInput);
  env.body.appendChild(bgBtn);
  env.body.appendChild(modal);

  // Escape closes modal
  modal.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      modal._style.display = 'none';
    }
  });

  const snapWithModal = generateSnapshot();
  assert.match(snapWithModal.text, /\[MODAL\] \[e\d+\] dialog "Cookie Consent" open — dismiss with Escape or close button/);
  const acceptLineIdx = snapWithModal.text.indexOf('Accept Cookies');
  const bgLineIdx = snapWithModal.text.indexOf('Background Action');
  assert.ok(acceptLineIdx < bgLineIdx, 'Modal interactive elements must be hoisted above background elements');

  // Dismiss modal with Escape
  const preEsc = captureState();
  const acceptRef = contentState.getOrCreateRef(acceptBtn);
  await executePressKey('Escape', acceptRef);
  const postEsc = captureState();
  const escDiff = computeStateChange(preEsc, postEsc, { settled: true, reason: 'quiet', elapsed_ms: 50 });
  assert.equal(escDiff.causal_outcome, 'DOM_UPDATED');

  // Autocomplete listbox appears
  const preAc = captureState();
  const listbox = new env.FakeHTMLElement('ul', { role: 'listbox', 'aria-label': 'Suggestions' });
  const opt1 = new env.FakeHTMLElement('li', { role: 'option' });
  opt1.textContent = 'headphones sony';
  listbox.appendChild(opt1);
  env.body.appendChild(listbox);
  const postAc = captureState();
  const acDiff = computeStateChange(preAc, postAc, { settled: true, reason: 'quiet', elapsed_ms: 60 });
  assert.equal(acDiff.causal_outcome, 'DOM_UPDATED');
  assert.equal(acDiff.autocomplete_appeared, true);
});

test('4. Directional findInPage reports in_viewport, above_viewport, and below_viewport counts', () => {
  const env = installDomEnv({ innerHeight: 500, scrollHeight: 2000 });
  contentState.resetRefs();
  env.win.scrollY = 500; // viewport covers [500, 1000]

  const above = new env.FakeHTMLElement('button');
  above.textContent = 'Deal Above';
  above._rect = { left: 10, top: 100, right: 120, bottom: 140, width: 110, height: 40 };

  const inside = new env.FakeHTMLElement('button');
  inside.textContent = 'Deal Inside';
  inside._rect = { left: 10, top: 600, right: 120, bottom: 640, width: 110, height: 40 };

  const below1 = new env.FakeHTMLElement('button');
  below1.textContent = 'Deal Below 1';
  below1._rect = { left: 10, top: 1200, right: 120, bottom: 1240, width: 110, height: 40 };

  const below2 = new env.FakeHTMLElement('button');
  below2.textContent = 'Deal Below 2';
  below2._rect = { left: 10, top: 1500, right: 120, bottom: 1540, width: 110, height: 40 };

  env.body.appendChild(above);
  env.body.appendChild(inside);
  env.body.appendChild(below1);
  env.body.appendChild(below2);

  const res = findInPage('Deal', 10);
  assert.deepEqual(res.counts, {
    total: 4,
    in_viewport: 1,
    above_viewport: 1,
    below_viewport: 2,
  });
  const positions = Object.fromEntries(res.results.map((r) => [r.name, r.position]));
  assert.equal(positions['Deal Above'], 'above');
  assert.equal(positions['Deal Inside'], 'in_viewport');
  assert.equal(positions['Deal Below 1'], 'below');
});

test('5. Sensitive data redaction blocks typing and redacts password, OTP, CVV, and card values', async () => {
  const env = installDomEnv();
  contentState.resetRefs();

  const pw = new env.FakeInputElement({ type: 'password', value: 'my-secret-pw' });
  const otp = new env.FakeInputElement({ type: 'text', autocomplete: 'one-time-code', value: '998877' });
  const cc = new env.FakeInputElement({ type: 'text', autocomplete: 'cc-number', value: '4111222233334444' });
  const cvv = new env.FakeInputElement({ type: 'text', name: 'card_cvv', value: '123' });
  const tok = new env.FakeInputElement({ type: 'text', name: 'api_token', value: 'sk-secret-tok-999' });

  env.body.appendChild(pw);
  env.body.appendChild(otp);
  env.body.appendChild(cc);
  env.body.appendChild(cvv);
  env.body.appendChild(tok);

  for (const el of [pw, otp, cc, cvv, tok]) {
    assert.equal(isSensitiveField(el), true);
    assert.equal(sanitizeValue(el, el.value), '[REDACTED]');
    const ref = contentState.getOrCreateRef(el);
    await assert.rejects(() => executeType(ref, '1234', true, false), /sensitive|password/i);
  }

  const snap = generateSnapshot();
  assert.equal(snap.text.includes('my-secret-pw'), false);
  assert.equal(snap.text.includes('998877'), false);
  assert.equal(snap.text.includes('4111222233334444'), false);
  assert.equal(snap.text.includes('123'), false);
  assert.equal(snap.text.includes('sk-secret-tok-999'), false);
});

test('6. Risk gate flags irreversible actions and enforces single-use confirmation tokens', async () => {
  const localStore = new Map();
  const sessionStore = new Map();
  const mockGet = (store) => async (keys) => {
    if (typeof keys === 'string') return { [keys]: store.get(keys) };
    if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, store.get(k)]));
    if (keys && typeof keys === 'object') {
      const out = { ...keys };
      for (const k of Object.keys(keys)) {
        if (store.has(k)) out[k] = store.get(k);
      }
      return out;
    }
    return Object.fromEntries(store.entries());
  };
  globalThis.chrome = {
    storage: {
      local: {
        get: mockGet(localStore),
        set: async (obj) => {
          for (const [k, v] of Object.entries(obj)) localStore.set(k, v);
        },
      },
      session: {
        get: mockGet(sessionStore),
        set: async (obj) => {
          for (const [k, v] of Object.entries(obj)) sessionStore.set(k, v);
        },
        remove: async (k) => { sessionStore.delete(k); },
      },
    },
  };

  const riskHigh = await evaluateRisk(1, 'e9', 'act.click', {
    name: 'Place Order',
    host: 'shop.example.com',
  });
  assert.equal(riskHigh.level, 'high');

  const riskLow = await evaluateRisk(1, 'e2', 'act.click', {
    name: 'Next Page',
    host: 'shop.example.com',
  });
  assert.equal(riskLow.level, 'low');

  const token = await createConfirmationToken(1, 'e9', 'act.click');
  assert.equal(await validateAndConsumeToken(token, 1, 'e8', 'act.click'), false, 'Mismatch must fail and consume');
  const token2 = await createConfirmationToken(1, 'e9', 'act.click');
  assert.equal(await validateAndConsumeToken(token2, 1, 'e9', 'act.click'), true);
  assert.equal(await validateAndConsumeToken(token2, 1, 'e9', 'act.click'), false, 'Replay must fail');
});

function installRouterChromeMock({
  tabId = 1,
  url = 'https://shop.example.com/checkout',
  title = 'Checkout',
  sessionId = 'sess_1',
  sensitiveHosts = [],
  onSendMessage,
} = {}) {
  const localStore = new Map([
    ['sensitiveHosts', sensitiveHosts],
    ['riskGateEnabled', true],
  ]);
  const sessionStore = new Map([
    ['controlledTabIds', [tabId]],
    ['paused', false],
    ['activeSessionId', sessionId],
  ]);
  const mockGet = (store) => async (keys) => {
    if (typeof keys === 'string') return { [keys]: store.get(keys) };
    if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, store.get(k)]));
    if (keys && typeof keys === 'object') {
      const out = { ...keys };
      for (const k of Object.keys(keys)) {
        if (store.has(k)) out[k] = store.get(k);
      }
      return out;
    }
    return Object.fromEntries(store.entries());
  };
  globalThis.chrome = {
    runtime: { lastError: null },
    storage: {
      local: {
        get: mockGet(localStore),
        set: async (obj) => {
          for (const [k, v] of Object.entries(obj)) localStore.set(k, v);
        },
      },
      session: {
        get: mockGet(sessionStore),
        set: async (obj) => {
          for (const [k, v] of Object.entries(obj)) sessionStore.set(k, v);
        },
        remove: async (k) => {
          sessionStore.delete(k);
        },
      },
    },
    tabs: {
      get: async (tid) => ({ id: tid, url, title, status: 'complete', active: true, windowId: 1 }),
      onUpdated: { addListener() {}, removeListener() {} },
      sendMessage: (tid, msg, optsOrCb, maybeCb) => {
        const cb = typeof optsOrCb === 'function' ? optsOrCb : maybeCb;
        Promise.resolve()
          .then(async () => {
            if (msg.type === 'ping') return { type: 'pong' };
            if (msg.method === 'inspect_target') {
              return { result: inspectTargetForRisk(msg.params || {}) };
            }
            if (onSendMessage) {
              return await onSendMessage(tid, msg);
            }
            return { result: { state_change: { causal_outcome: 'DOM_UPDATED' } } };
          })
          .then((res) => {
            globalThis.chrome.runtime.lastError = null;
            cb(res);
          })
          .catch((err) => {
            cb({ error: { code: err.code || 'execution_error', message: err.message || String(err) } });
          });
      },
    },
  };
  return { localStore, sessionStore };
}

test('7. Risk gate blocks act.press_key Enter without ref inside sensitive/payment form, but allows innocent search Enter', async () => {
  const env = installDomEnv({ url: 'https://shop.example.com/checkout', title: 'Checkout' });
  contentState.resetRefs();

  // Checkout form where focused element is an ordinary coupon input, but submit button is "Pay Now"
  const form = new env.FakeFormElement({ action: '/checkout/submit', method: 'post' });
  const couponInput = new env.FakeInputElement({ type: 'text', name: 'coupon', placeholder: 'Promo code' });
  const payBtn = new env.FakeHTMLElement('button', { type: 'submit' });
  payBtn.textContent = 'Pay Now';
  form.appendChild(couponInput);
  form.appendChild(payBtn);
  env.body.appendChild(form);
  couponInput.focus();

  installRouterChromeMock({ url: 'https://shop.example.com/checkout' });

  await assert.rejects(
    () => handleRequest('act.press_key', { tab_id: 1, key: 'Enter' }),
    (err) => err?.code === 'confirmation_required'
  );

  // Innocent search form on homepage should NOT trigger confirmation
  const searchEnv = installDomEnv({ url: 'https://www.amazon.com/', title: 'Amazon' });
  contentState.resetRefs();
  const searchForm = new searchEnv.FakeFormElement({ role: 'search', action: '/s' });
  const searchInput = new searchEnv.FakeInputElement({ type: 'search', placeholder: 'Search Amazon' });
  const goBtn = new searchEnv.FakeHTMLElement('button', { type: 'submit' });
  goBtn.textContent = 'Go';
  searchForm.appendChild(searchInput);
  searchForm.appendChild(goBtn);
  searchEnv.body.appendChild(searchForm);
  searchInput.focus();

  installRouterChromeMock({ url: 'https://www.amazon.com/' });
  const res = await handleRequest('act.press_key', { tab_id: 1, key: 'Enter' });
  assert.ok(res.state_change);
});

test('8. Risk gate catches type(submit=true) on form with sensitive submit, plus role="button" Delete Account', async () => {
  const env = installDomEnv({ url: 'https://shop.example.com/cart', title: 'Cart' });
  contentState.resetRefs();

  const form = new env.FakeFormElement();
  const noteInput = new env.FakeInputElement({ type: 'text', placeholder: 'Delivery note' });
  const orderBtn = new env.FakeHTMLElement('button', { type: 'submit' });
  orderBtn.textContent = 'Place Order';
  const roleDeleteDiv = new env.FakeHTMLElement('div', { role: 'button' });
  roleDeleteDiv.textContent = 'Delete Account';
  form.appendChild(noteInput);
  form.appendChild(orderBtn);
  env.body.appendChild(form);
  env.body.appendChild(roleDeleteDiv);

  const noteRef = contentState.getOrCreateRef(noteInput);
  const delRef = contentState.getOrCreateRef(roleDeleteDiv);
  installRouterChromeMock({ url: 'https://shop.example.com/cart' });

  await assert.rejects(
    () => handleRequest('act.type', { tab_id: 1, ref: noteRef, text: 'Leave at door', submit: true }),
    (err) => err?.code === 'confirmation_required' && err?.data?.action?.name === 'Place Order'
  );

  await assert.rejects(
    () => handleRequest('act.click', { tab_id: 1, ref: delRef }),
    (err) => err?.code === 'confirmation_required' && err?.data?.action?.name === 'Delete Account'
  );
});

test('9. Centralized gate covers select, fill_form, hover, and strict host matching rejects empty/substring matches', async () => {
  const env = installDomEnv({ url: 'https://notbank.com/profile', title: 'Profile' });
  contentState.resetRefs();

  const sel = new env.FakeHTMLElement('select', { 'aria-label': 'Close Account Action' });
  const form = new env.FakeFormElement();
  const pw = new env.FakeInputElement({ type: 'password', name: 'password' });
  const addr = new env.FakeInputElement({ type: 'text', name: 'address' });
  form.appendChild(pw);
  form.appendChild(addr);
  env.body.appendChild(sel);
  env.body.appendChild(form);

  const selRef = contentState.getOrCreateRef(sel);
  const addrRef = contentState.getOrCreateRef(addr);

  // Empty string or unrelated substring must NOT trigger sensitive_host on notbank.com
  const { localStore } = installRouterChromeMock({
    url: 'https://notbank.com/profile',
    sensitiveHosts: ['', '  ', 'bank.com'],
  });

  // select with sensitive accessible label triggers confirmation_required
  await assert.rejects(
    () => handleRequest('act.select', { tab_id: 1, ref: selRef, option: 'confirm' }),
    (err) => err?.code === 'confirmation_required'
  );

  // fill_form inside form with password input triggers confirmation_required
  await assert.rejects(
    () => handleRequest('act.fill_form', { tab_id: 1, refs: [addrRef], values: ['123 Main'] }),
    (err) => err?.code === 'confirmation_required'
  );

  // Hover on ordinary host with ['', 'bank.com'] should NOT false-positive on notbank.com
  const safeHover = await handleRequest('act.hover', { tab_id: 1, ref: addrRef });
  assert.ok(safeHover.state_change);

  // Exact/subdomain match on bank.com DOES trigger gate even for hover
  const env2 = installDomEnv({ url: 'https://app.bank.com/home', title: 'Bank' });
  contentState.resetRefs();
  const infoBtn = new env2.FakeHTMLElement('button');
  infoBtn.textContent = 'View';
  env2.body.appendChild(infoBtn);
  const infoRef = contentState.getOrCreateRef(infoBtn);
  installRouterChromeMock({
    url: 'https://app.bank.com/home',
    sensitiveHosts: ['', 'bank.com'],
  });
  await assert.rejects(
    () => handleRequest('act.hover', { tab_id: 1, ref: infoRef }),
    (err) => err?.code === 'confirmation_required' && err?.data?.action?.reason === 'sensitive_host'
  );
  assert.ok(localStore);
});

test('10. Confirmation tokens are bound to session/origin/generation/operation and safe under concurrent consumption', async () => {
  const env = installDomEnv({ url: 'https://shop.example.com/pay', title: 'Pay' });
  contentState.resetRefs();

  const btn = new env.FakeHTMLElement('button');
  btn.textContent = 'Confirm Order';
  env.body.appendChild(btn);
  const btnRef = contentState.getOrCreateRef(btn);

  installRouterChromeMock({ url: 'https://shop.example.com/pay', sessionId: 'sess_A' });

  let pendingToken = '';
  try {
    await handleRequest('act.click', { tab_id: 1, ref: btnRef, click_type: 'single' });
    assert.fail('Expected confirmation_required');
  } catch (err) {
    assert.equal(err.code, 'confirmation_required');
    pendingToken = err.data.pending_token;
  }

  // Tampered operation parameter (right-click instead of single click) must fail & consume token
  await assert.rejects(
    () => handleRequest('act.click', { tab_id: 1, ref: btnRef, click_type: 'right', confirm_token: pendingToken }),
    (err) => err?.code === 'confirmation_required'
  );

  // Issue fresh token and check session / generation / concurrent race
  const targetInfo = inspectTargetForRisk({ ref: btnRef, method: 'act.click' });
  const digest = buildOperationDigest('act.click', { tab_id: 1, ref: btnRef, click_type: 'single' }, targetInfo);
  const tokA = await createConfirmationToken(1, btnRef, 'act.click', {
    sessionId: 'sess_A',
    origin: targetInfo.origin,
    generation: targetInfo.generation,
    operationDigest: digest,
  });

  // Wrong session must fail and consume
  assert.equal(
    await validateAndConsumeToken(tokA, 1, btnRef, 'act.click', {
      sessionId: 'sess_B',
      origin: targetInfo.origin,
      generation: targetInfo.generation,
      operationDigest: digest,
    }),
    false
  );

  // Concurrent double-use race: at most ONE call can succeed
  const tokConcurrent = await createConfirmationToken(1, btnRef, 'act.click', {
    sessionId: 'sess_A',
    origin: targetInfo.origin,
    generation: targetInfo.generation,
    operationDigest: digest,
  });
  const [r1, r2] = await Promise.all([
    validateAndConsumeToken(tokConcurrent, 1, btnRef, 'act.click', {
      sessionId: 'sess_A',
      origin: targetInfo.origin,
      generation: targetInfo.generation,
      operationDigest: digest,
    }),
    validateAndConsumeToken(tokConcurrent, 1, btnRef, 'act.click', {
      sessionId: 'sess_A',
      origin: targetInfo.origin,
      generation: targetInfo.generation,
      operationDigest: digest,
    }),
  ]);
  assert.deepEqual([r1, r2].sort(), [false, true]);
});

test('11. Confirmed high-risk action timeout without navigation reports non-recoverable execution_uncertain', async () => {
  const env = installDomEnv({ url: 'https://shop.example.com/pay', title: 'Pay' });
  contentState.resetRefs();

  const btn = new env.FakeHTMLElement('button');
  btn.textContent = 'Pay Now';
  env.body.appendChild(btn);
  const btnRef = contentState.getOrCreateRef(btn);

  installRouterChromeMock({
    url: 'https://shop.example.com/pay',
    sessionId: 'sess_uncertain',
    onSendMessage: async (_tid, msg) => {
      if (msg.method === 'act.click') {
        const err = new Error('Timed out');
        err.code = 'content_script_timeout';
        throw err;
      }
      return { result: {} };
    },
  });

  let tok = '';
  try {
    await handleRequest('act.click', { tab_id: 1, ref: btnRef });
  } catch (err) {
    tok = err.data.pending_token;
  }

  await assert.rejects(
    () => handleRequest('act.click', { tab_id: 1, ref: btnRef, confirm_token: tok }),
    (err) => err?.code === 'execution_uncertain' && err?.data?.recoverable === false
  );
});

test('12. Stale detached element throws stale_ref instead of acting on detached node', () => {
  const env = installDomEnv();
  contentState.resetRefs();

  const btn = new env.FakeHTMLElement('button');
  btn.textContent = 'Temporary Button';
  env.body.appendChild(btn);
  const snap = generateSnapshot();
  const ref = snap.text.match(/\[(e\d+)\]/)?.[1];
  assert.ok(ref);

  env.body.removeChild(btn);
  assert.equal(btn.isConnected, false);
  assert.equal(contentState.isStaleRef(ref), true);
  assert.throws(
    () => executeClick(ref),
    (err) => err?.code === 'stale_ref'
  );
});

test('13. Shadow DOM click, snapshot, diff, and findInPage work across shadow boundary', () => {
  const env = installDomEnv({ url: 'https://app.example.com/', title: 'App' });
  contentState.resetRefs();

  const host = new env.FakeHTMLElement('custom-widget');
  host._rect = { left: 10, top: 10, right: 200, bottom: 80, width: 190, height: 70 };
  const shadow = host.attachShadow({ mode: 'open' });
  const shadowBtn = new env.FakeHTMLElement('button');
  shadowBtn.textContent = 'Shadow Submit';
  shadowBtn._rect = { left: 20, top: 20, right: 160, bottom: 60, width: 140, height: 40 };
  shadow.appendChild(shadowBtn);
  env.body.appendChild(host);

  // Override elementFromPoint to simulate browser retargeting to shadow host
  const origEfp = env.doc.elementFromPoint;
  env.doc.elementFromPoint = () => host;

  const snap = generateSnapshot();
  assert.match(snap.text, /Shadow Submit/);
  const shadowRef = contentState.getOrCreateRef(shadowBtn);

  let clicked = false;
  shadowBtn.addEventListener('click', () => { clicked = true; });
  executeClick(shadowRef);
  assert.equal(clicked, true);
  env.doc.elementFromPoint = origEfp;

  // diff detects DOM changes inside Shadow DOM
  const pre = captureState();
  const shadowBadgeBtn = new env.FakeHTMLElement('button');
  shadowBadgeBtn.textContent = 'Dynamic Shadow Item';
  shadow.appendChild(shadowBadgeBtn);
  const post = captureState();
  const diff = computeStateChange(pre, post, { settled: true, reason: 'quiet', elapsed_ms: 40 });
  assert.equal(diff.causal_outcome, 'DOM_UPDATED');

  // findInPage locates Shadow DOM element
  const found = findInPage('Dynamic Shadow Item', 5);
  assert.ok(found.results.length >= 1);
  assert.equal(found.results[0].name, 'Dynamic Shadow Item');
});

test('14. Nested container scroll reports non-zero container pct and readText skips hidden scripts/styles', () => {
  const env = installDomEnv({ url: 'https://shop.example.com/list', title: 'List', innerHeight: 500, scrollHeight: 500 });
  contentState.resetRefs();

  const pre = captureState();
  const post = captureState();
  const sc = computeStateChange(
    pre,
    post,
    { settled: true, reason: 'quiet', elapsed_ms: 30 },
    {
      method: 'act.scroll',
      ref: 'e1',
      containerScrolled: true,
      containerScroll: { before: 0, after: 500, max: 1000, pct: 50 },
    }
  );
  assert.equal(sc.causal_outcome, 'SCROLLED');
  assert.match(sc.summary_line, /Scrolled container to 50%/);
  assert.equal(sc.scroll.pct, 50);

  // readText omits <script>, <style>, and aria-hidden elements
  const visibleP = new env.FakeHTMLElement('p');
  visibleP.textContent = 'Visible Product Price $299';
  const scriptEl = new env.FakeHTMLElement('script');
  scriptEl.textContent = 'window.__secret = 1;';
  const ariaHidden = new env.FakeHTMLElement('span', { 'aria-hidden': 'true' });
  ariaHidden.textContent = 'Screen reader hidden noise';
  env.body.appendChild(visibleP);
  env.body.appendChild(scriptEl);
  env.body.appendChild(ariaHidden);

  const txt = readText(undefined, 2000).text;
  assert.match(txt, /Visible Product Price \$299/);
  assert.equal(txt.includes('window.__secret'), false);
  assert.equal(txt.includes('Screen reader hidden noise'), false);
});

test('15. Pure catalog/filter navigation links avoid false confirmation while severe links & checkout URLs still gate', async () => {
  installDomEnv({ url: 'https://www.amazon.com/s?k=rtx+5090', title: 'Amazon' });
  installRouterChromeMock({ url: 'https://www.amazon.com/s?k=rtx+5090', sensitiveHosts: [] });

  // Broad catalog link words on pure nav links must stay low risk
  const navBuyOptions = await evaluateRisk(1, 'e12', 'act.click', {
    name: 'See Buying Options - RTX 5090',
    role: 'link',
    host: 'www.amazon.com',
    linkHref: '/dp/B0999',
  });
  assert.equal(navBuyOptions.level, 'low');

  const filterApplyLink = await evaluateRisk(1, 'e13', 'act.click', {
    name: 'Order within 2 hours',
    role: 'link',
    host: 'www.amazon.com',
    linkHref: '/s?k=rtx+5090',
  });
  assert.equal(filterApplyLink.level, 'low');

  // Severe phrases or checkout URLs on links/buttons must still trigger high risk
  const checkoutLink = await evaluateRisk(1, 'e14', 'act.click', {
    name: 'Proceed now',
    role: 'link',
    host: 'www.amazon.com',
    linkHref: '/gp/buy/checkout',
  });
  assert.equal(checkoutLink.level, 'high');

  const buyButton = await evaluateRisk(1, 'e15', 'act.click', {
    name: 'Buy Now',
    role: 'button',
    host: 'www.amazon.com',
  });
  assert.equal(buyButton.level, 'high');
});
