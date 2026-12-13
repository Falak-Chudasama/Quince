import { SENSITIVE_WORDS_REGEX } from '../shared/constants.js';
import { getSessionState, getSettings } from './settings.js';
import { log } from './logger.js';

export const MUTATING_ACTIONS = new Set([
  'act.click',
  'act.type',
  'act.press_key',
  'act.set_checked',
  'act.select',
  'act.fill_form',
  'act.hover',
]);

const CONSEQUENCE_PATH_REGEX =
  /(?:^|[/_?&=-])(pay|payment|checkout|purchase|order|buy|confirm|delete|remove|erase|transfer|withdraw|unsubscribe|deactivate|close[-_]?account|submit[-_]?application|publish|grant|authorize)(?:$|[/_?&=.-])/i;

const SENSITIVE_FORM_CONTEXT_REGEX =
  /\b(password|passcode|pin|cvc|cvv|card\s*number|credit\s*card|debit\s*card|billing|payment|checkout|bank\s*account|iban|routing|otp|one[- ]time\s*code|secret|ssn)\b/i;

export interface RiskTargetInfo {
  name?: string;
  role?: string;
  tag?: string;
  host?: string;
  origin?: string;
  generation?: number;
  isSubmit?: boolean;
  willSubmitForm?: boolean;
  submitControlName?: string;
  hasSensitiveForm?: boolean;
  isSensitiveTarget?: boolean;
  formAction?: string;
  formMethod?: string;
  linkHref?: string;
  onclickSnippet?: string;
  contextHeading?: string;
  formFieldNames?: string[];
  fillCount?: number;
}

export interface TokenBindingContext {
  sessionId?: string | null;
  origin?: string;
  generation?: number;
  operationDigest?: string;
}

export interface RiskEvaluation {
  level: 'low' | 'high';
  reason?: string;
  name?: string;
  host?: string;
  action?: string;
  ref?: string;
}

interface StoredToken {
  token: string;
  tabId: number;
  ref: string;
  action: string;
  sessionId: string;
  origin: string;
  generation: number | null;
  operationDigest: string;
  expiresAt: number;
}

let tokenQueue: Promise<unknown> = Promise.resolve();

function withTokenLock<T>(fn: () => Promise<T>): Promise<T> {
  const next = tokenQueue.then(fn, fn);
  tokenQueue = next.catch(() => {});
  return next;
}

export function isMutatingAction(method: string): boolean {
  return MUTATING_ACTIONS.has(method);
}

export function isActivationOrSubmitKey(key: unknown): boolean {
  const normalized = String(key || '').trim().toLowerCase();
  if (!normalized) return false;
  const parts = normalized.split('+').map((p) => p.trim());
  const main = parts[parts.length - 1] || '';
  return main === 'enter' || main === 'return' || main === 'numpadenter' || main === 'space' || main === 'spacebar' || normalized === ' ';
}

export function hostMatchesList(host: string, patterns: string[]): boolean {
  const normalizedHost = (host || '').split(':')[0]!.toLowerCase().trim();
  if (!normalizedHost) return false;
  for (const raw of patterns || []) {
    const pattern = String(raw || '').split(':')[0]!.toLowerCase().trim();
    if (!pattern) continue;
    if (normalizedHost === pattern || normalizedHost.endsWith('.' + pattern)) {
      return true;
    }
  }
  return false;
}

function stableDigest(input: unknown): string {
  const raw = JSON.stringify(input) || '';
  // Deterministic non-empty 64-bit hex fingerprint (FNV-1a pair) for synchronous canonical binding
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw.charCodeAt(i);
    h1 ^= ch;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= ch + (i & 0xff);
    h2 = Math.imul(h2, 0x85ebca6b);
  }
  return (h1 >>> 0).toString(16).padStart(8, '0') + (h2 >>> 0).toString(16).padStart(8, '0');
}

export function buildOperationDigest(
  method: string,
  params: any,
  targetInfo?: RiskTargetInfo
): string {
  const submit = Boolean(params?.submit ?? params?.press_enter);
  const refs = Array.isArray(params?.refs) ? params.refs.map(String) : undefined;
  const textVal = typeof params?.text === 'string' ? params.text : undefined;
  const valuesDigest = Array.isArray(params?.values) ? stableDigest(params.values.map(String)) : undefined;
  return stableDigest({
    method,
    ref: String(params?.ref || ''),
    refs,
    click_type: String(params?.click_type || ''),
    submit,
    clear: params?.clear !== undefined ? Boolean(params.clear) : params?.clear_first !== undefined ? Boolean(params.clear_first) : undefined,
    textDigest: textVal !== undefined ? stableDigest(textVal) : undefined,
    valuesDigest,
    key: String(params?.key || '').trim().toLowerCase(),
    checked: params?.checked !== undefined ? Boolean(params.checked) : undefined,
    option: params?.option !== undefined ? String(params.option) : params?.value !== undefined ? String(params.value) : undefined,
    tag: targetInfo?.tag || '',
    role: targetInfo?.role || '',
    name: (targetInfo?.name || '').slice(0, 80),
    formAction: targetInfo?.formAction || '',
  });
}

export async function evaluateRisk(
  tabId: number,
  ref: string,
  action: string,
  targetInfo: RiskTargetInfo,
  params: any = {}
): Promise<RiskEvaluation> {
  const settings = await getSettings();
  if (!settings.riskGateEnabled) {
    return { level: 'low' };
  }

  const name = (targetInfo.name || '').trim();
  const host = (targetInfo.host || '').trim();
  const submitCtrlName = (targetInfo.submitControlName || '').trim();
  const effectiveLabel = name || submitCtrlName || targetInfo.contextHeading || '';

  // 1. Sensitive host list (strict exact/subdomain matching; empty strings ignored)
  if (hostMatchesList(host, settings.sensitiveHosts)) {
    log('info', 'risk', `Triggered by sensitive host: ${host}`);
    return {
      level: 'high',
      reason: 'sensitive_host',
      name: effectiveLabel,
      host,
      action,
      ref,
    };
  }

  // 2. Directly targeting a sensitive credential/payment field
  if (targetInfo.isSensitiveTarget) {
    log('info', 'risk', `Triggered by sensitive field target: "${effectiveLabel}"`);
    return {
      level: 'high',
      reason: 'sensitive_target_field',
      name: effectiveLabel,
      host,
      action,
      ref,
    };
  }

  // 3. Sensitive words in element accessible name
  // Ordinary navigation links (role === 'link' without submit semantics) should not prompt on broad catalog words
  // like "buy", "order", "apply", "remove", "share", "accept", unless they carry explicit severe/account/checkout phrases
  // or a consequence URL target (checked cleanly by Rule 6).
  const isPureNavLink = targetInfo.role === 'link' && !targetInfo.isSubmit && !targetInfo.willSubmitForm;
  const severeLinkWordRegex = /\b(pay now|place order|confirm order|buy now|purchase|checkout|delete|erase|deactivate|close account|sign out|log out|logout|transfer|withdraw|unsubscribe|authorize)\b/i;
  if (
    SENSITIVE_WORDS_REGEX.test(name) &&
    (!isPureNavLink || severeLinkWordRegex.test(name))
  ) {
    log('info', 'risk', `Triggered by keyword in target: "${name}"`);
    return {
      level: 'high',
      reason: `name_match:${name.slice(0, 30)}`,
      name,
      host,
      action,
      ref,
    };
  }

  // 4. Form submission consequences (explicit submit control, Enter key, Space on submit/control, type(..., submit=true))
  const isEnterKey = action === 'act.press_key' && isActivationOrSubmitKey(params?.key);
  const isSubmitAction =
    Boolean(targetInfo.isSubmit) ||
    Boolean(targetInfo.willSubmitForm) ||
    (action === 'act.type' && Boolean(params?.submit ?? params?.press_enter)) ||
    isEnterKey;

  if (isSubmitAction && targetInfo.hasSensitiveForm) {
    log('info', 'risk', 'Triggered by submission on sensitive form');
    return {
      level: 'high',
      reason: 'sensitive_form',
      name: effectiveLabel,
      host,
      action,
      ref,
    };
  }

  if (isSubmitAction && submitCtrlName && SENSITIVE_WORDS_REGEX.test(submitCtrlName)) {
    log('info', 'risk', `Triggered by form submit control consequence: "${submitCtrlName}"`);
    return {
      level: 'high',
      reason: `form_submit_match:${submitCtrlName.slice(0, 30)}`,
      name: submitCtrlName,
      host,
      action,
      ref,
    };
  }

  // 5. Multi-field fill_form consequence check
  if (action === 'act.fill_form') {
    if (targetInfo.hasSensitiveForm || (targetInfo.formFieldNames || []).some((n) => SENSITIVE_FORM_CONTEXT_REGEX.test(n))) {
      log('info', 'risk', 'Triggered by multi-field fill on sensitive form');
      return {
        level: 'high',
        reason: 'sensitive_multi_field_form',
        name: effectiveLabel || `fill_form(${targetInfo.fillCount || 0} fields)`,
        host,
        action,
        ref,
      };
    }
    if (submitCtrlName && SENSITIVE_WORDS_REGEX.test(submitCtrlName)) {
      log('info', 'risk', `Triggered by fill_form tied to sensitive submit: "${submitCtrlName}"`);
      return {
        level: 'high',
        reason: `form_submit_match:${submitCtrlName.slice(0, 30)}`,
        name: submitCtrlName,
        host,
        action,
        ref,
      };
    }
  }

  // 6. Action consequence targets: form action URL, link href, or inline onclick handler
  if (action !== 'act.hover') {
    const consequenceTargets = [targetInfo.formAction, targetInfo.linkHref, targetInfo.onclickSnippet]
      .filter(Boolean)
      .join(' ');
    if (
      (isSubmitAction || action === 'act.click') &&
      consequenceTargets &&
      CONSEQUENCE_PATH_REGEX.test(consequenceTargets)
    ) {
      log('info', 'risk', `Triggered by target consequence attribute on "${effectiveLabel}"`);
      return {
        level: 'high',
        reason: 'consequence_target',
        name: effectiveLabel || consequenceTargets.slice(0, 40),
        host,
        action,
        ref,
      };
    }

    if (
      (isSubmitAction || action === 'act.set_checked' || action === 'act.select') &&
      targetInfo.contextHeading &&
      SENSITIVE_WORDS_REGEX.test(targetInfo.contextHeading) &&
      targetInfo.hasSensitiveForm
    ) {
      log('info', 'risk', `Triggered by sensitive heading context: "${targetInfo.contextHeading}"`);
      return {
        level: 'high',
        reason: 'sensitive_context',
        name: effectiveLabel,
        host,
        action,
        ref,
      };
    }
  }

  return { level: 'low' };
}

function generateCryptoToken(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === 'function') {
    return 'tok_' + c.randomUUID().replace(/-/g, '');
  }
  if (c && typeof c.getRandomValues === 'function') {
    const bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    return 'tok_' + Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  throw new Error('Secure crypto API unavailable for confirmation token generation');
}

async function pruneExpiredTokensUnlocked(): Promise<void> {
  const all = await chrome.storage.session.get(null);
  const now = Date.now();
  const expiredKeys: string[] = [];
  for (const [key, val] of Object.entries(all || {})) {
    if (key.startsWith('confirm_') && val && typeof (val as StoredToken).expiresAt === 'number') {
      if (now > (val as StoredToken).expiresAt) {
        expiredKeys.push(key);
      }
    }
  }
  for (const k of expiredKeys) {
    await chrome.storage.session.remove(k);
  }
}

export async function invalidateSessionTokens(sessionId?: string): Promise<void> {
  await withTokenLock(async () => {
    const all = await chrome.storage.session.get(null);
    for (const [key, val] of Object.entries(all || {})) {
      if (!key.startsWith('confirm_')) continue;
      if (!sessionId || (val as StoredToken | undefined)?.sessionId === sessionId) {
        await chrome.storage.session.remove(key);
      }
    }
  });
}

export async function createConfirmationToken(
  tabId: number,
  ref: string,
  action: string,
  binding?: TokenBindingContext
): Promise<string> {
  return await withTokenLock(async () => {
    await pruneExpiredTokensUnlocked();
    const session = await getSessionState().catch(() => ({ activeSessionId: null }));
    const effectiveSessionId = binding?.sessionId ?? session.activeSessionId ?? '';
    const token = generateCryptoToken();
    const stored: StoredToken = {
      token,
      tabId,
      ref,
      action,
      sessionId: effectiveSessionId,
      origin: binding?.origin || '',
      generation: typeof binding?.generation === 'number' ? binding.generation : null,
      operationDigest: binding?.operationDigest || '',
      expiresAt: Date.now() + 60_000, // 60 s — aligned with RTSI await_user confirmation timeout
    };

    const key = `confirm_${token}`;
    await chrome.storage.session.set({ [key]: stored });
    return token;
  });
}

export async function validateAndConsumeToken(
  token: string,
  tabId: number,
  ref: string,
  action: string,
  binding?: TokenBindingContext
): Promise<boolean> {
  if (typeof token !== 'string' || !token.trim()) return false;
  return await withTokenLock(async () => {
    const key = `confirm_${token}`;
    const res = await chrome.storage.session.get(key);
    const stored: StoredToken | undefined = res[key];

    if (!stored) return false;
    // Always delete token on consumption attempt (strictly single-use even on failure)
    await chrome.storage.session.remove(key);

    if (Date.now() > stored.expiresAt) {
      log('warn', 'risk', 'Confirmation token expired');
      return false;
    }

    if (stored.tabId !== tabId || stored.ref !== ref || stored.action !== action) {
      log('warn', 'risk', 'Confirmation token target/action mismatch');
      return false;
    }

    const session = await getSessionState().catch(() => ({ activeSessionId: null }));
    const effectiveSessionId = binding?.sessionId ?? session.activeSessionId ?? '';
    if (stored.sessionId !== effectiveSessionId) {
      log('warn', 'risk', 'Confirmation token session mismatch');
      return false;
    }

    if (stored.origin && binding?.origin !== stored.origin) {
      log('warn', 'risk', 'Confirmation token origin mismatch');
      return false;
    }

    if (
      stored.generation !== null &&
      typeof binding?.generation === 'number' &&
      binding.generation !== stored.generation
    ) {
      log('warn', 'risk', 'Confirmation token page generation mismatch');
      return false;
    }

    if (stored.operationDigest && binding?.operationDigest !== stored.operationDigest) {
      log('warn', 'risk', 'Confirmation token operation parameter mismatch');
      return false;
    }

    return true;
  });
}
