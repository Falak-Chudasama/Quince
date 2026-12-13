import { BridgeError } from '../shared/errors.js';
import { getAccessibleName } from './accname.js';
import { isSensitiveField } from './redact.js';
import { getElementRole } from './roles.js';
import { getDeepActiveElement } from './snapshot.js';
import { contentState } from './state.js';

export interface InspectedTarget {
  name: string;
  role: string;
  tag: string;
  host: string;
  origin: string;
  generation: number;
  isSubmit: boolean;
  willSubmitForm: boolean;
  submitControlName: string;
  hasSensitiveForm: boolean;
  isSensitiveTarget: boolean;
  formAction: string;
  formMethod: string;
  linkHref: string;
  onclickSnippet: string;
  contextHeading: string;
  formFieldNames: string[];
  fillCount: number;
}

const SENSITIVE_CONTAINER_HINT_REGEX =
  /\b(password|passcode|pin|cvc|cvv|card|credit|debit|billing|payment|checkout|bank|iban|routing|otp|one[- ]time|secret|token|ssn)\b/i;

function isActivationKey(key: unknown): boolean {
  const normalized = String(key || '').trim().toLowerCase();
  if (!normalized) return false;
  const parts = normalized.split('+').map((p) => p.trim());
  const main = parts[parts.length - 1] || '';
  return main === 'enter' || main === 'return' || main === 'numpadenter' || main === 'space' || main === 'spacebar' || normalized === ' ';
}

function getQueryRoot(el: Element): Document | ShadowRoot {
  if (typeof el.getRootNode === 'function') {
    const root = el.getRootNode();
    if (root && typeof (root as Document | ShadowRoot).querySelector === 'function') {
      return root as Document | ShadowRoot;
    }
  }
  return document;
}

function resolveAssociatedForm(el: Element): HTMLFormElement | null {
  const formAttr = el.getAttribute('form');
  if (formAttr) {
    const root = getQueryRoot(el);
    const byId =
      typeof (root as Document).getElementById === 'function'
        ? (root as Document).getElementById(formAttr)
        : document.getElementById(formAttr);
    if (byId && byId.tagName.toLowerCase() === 'form') {
      return byId as HTMLFormElement;
    }
  }
  const closest = el.closest('form');
  return closest ? (closest as HTMLFormElement) : null;
}

function isSubmitControlElement(el: Element, form: HTMLFormElement | null): boolean {
  const tag = el.tagName.toLowerCase();
  const typeAttr = (el.getAttribute('type') || '').toLowerCase();
  if (tag === 'input') {
    return typeAttr === 'submit' || typeAttr === 'image';
  }
  if (tag === 'button') {
    if (typeAttr === 'submit') return true;
    // Un-typed <button> inside <form> defaults to type="submit" in HTML
    if (!typeAttr && Boolean(form)) return true;
    return false;
  }
  const role = (el.getAttribute('role') || '').toLowerCase();
  if (role === 'button' && Boolean(form) && typeAttr !== 'button' && typeAttr !== 'reset') {
    return /\b(submit|save|send|pay|buy|order|confirm|checkout|place|continue|apply|delete|post|publish)\b/i.test(
      getAccessibleName(el, 120)
    );
  }
  return false;
}

function findSubmitControlName(form: HTMLFormElement | null, targetEl: Element): string {
  if (!form) return '';
  if (isSubmitControlElement(targetEl, form)) {
    return getAccessibleName(targetEl, 160);
  }
  const submitCandidates = Array.from(
    form.querySelectorAll(
      'button[type="submit"], input[type="submit"], input[type="image"], button:not([type]), [role="button"]'
    )
  );
  for (const cand of submitCandidates) {
    if ((cand as HTMLButtonElement).disabled) continue;
    const typeAttr = (cand.getAttribute('type') || '').toLowerCase();
    if (typeAttr === 'button' || typeAttr === 'reset') continue;
    const label = getAccessibleName(cand, 160);
    if (label) return label;
  }
  return '';
}

function findContextHeading(el: Element): string {
  const dialog = el.closest('[role="dialog"], dialog, fieldset');
  if (dialog) {
    const aria = dialog.getAttribute('aria-label');
    if (aria && aria.trim()) return aria.trim().slice(0, 120);
    const heading = dialog.querySelector('h1, h2, h3, h4, legend');
    if (heading?.textContent?.trim()) return heading.textContent.trim().slice(0, 120);
  }
  return '';
}

function inspectFormContext(form: HTMLFormElement | null, fallbackEl: Element): {
  hasSensitiveForm: boolean;
  fieldNames: string[];
} {
  const scope = form || fallbackEl.closest('[role="dialog"], dialog') || null;
  if (!scope) {
    return { hasSensitiveForm: false, fieldNames: [] };
  }
  let hasSensitiveForm = false;
  const fieldNames: string[] = [];
  const controls = Array.from(scope.querySelectorAll('input, textarea, select'));
  for (const ctrl of controls) {
    const fieldName = [
      ctrl.getAttribute('name') || '',
      ctrl.id || '',
      ctrl.getAttribute('placeholder') || '',
      getAccessibleName(ctrl, 120),
    ]
      .filter(Boolean)
      .join(' ')
      .trim();
    if (fieldName) fieldNames.push(fieldName);
    if (isSensitiveField(ctrl) || SENSITIVE_CONTAINER_HINT_REGEX.test(fieldName)) {
      hasSensitiveForm = true;
    }
  }
  return { hasSensitiveForm, fieldNames };
}

function resolveTargetElements(params: any): {
  primaryEl: Element;
  extraEls: Element[];
} {
  if (Array.isArray(params?.refs) && params.refs.length > 0) {
    const resolved: Element[] = [];
    for (const ref of params.refs) {
      const el = contentState.getElement(String(ref));
      if (!el) {
        throw new BridgeError('not_found', `Ref ${ref} not found`);
      }
      resolved.push(el);
    }
    return { primaryEl: resolved[0]!, extraEls: resolved.slice(1) };
  }

  if (typeof params?.ref === 'string' && params.ref.trim()) {
    const el = contentState.getElement(params.ref.trim());
    if (!el) {
      throw new BridgeError('not_found', `Ref ${params.ref} not found`);
    }
    return { primaryEl: el, extraEls: [] };
  }

  // Fallback for active-element actions (e.g., act.press_key without explicit ref)
  const active = getDeepActiveElement() || document.body || document.documentElement;
  if (!active) {
    throw new BridgeError('not_found', 'No active target element on page');
  }
  return { primaryEl: active, extraEls: [] };
}

export function inspectTargetForRisk(params: any = {}): InspectedTarget {
  const { primaryEl, extraEls } = resolveTargetElements(params);
  const allEls = [primaryEl, ...extraEls];
  const method = String(params?.method || '');
  const submitParam = Boolean(params?.submit ?? params?.press_enter);
  const isKeyActivation = method === 'act.press_key' && isActivationKey(params?.key);

  const form = resolveAssociatedForm(primaryEl);
  const formCtx = inspectFormContext(form, primaryEl);

  let isSensitiveTarget = false;
  const collectedNames: string[] = [];
  for (const el of allEls) {
    if (isSensitiveField(el)) {
      isSensitiveTarget = true;
    }
    const label = getAccessibleName(el, 240);
    if (label) collectedNames.push(label);
    const hint = [el.getAttribute('name') || '', el.id || '', el.getAttribute('placeholder') || ''].join(' ').trim();
    if (hint && SENSITIVE_CONTAINER_HINT_REGEX.test(hint)) {
      isSensitiveTarget = true;
    }
  }

  const primaryName = collectedNames[0] || '';
  const combinedName = collectedNames.slice(0, 5).join(' | ');
  const isSubmit = isSubmitControlElement(primaryEl, form);
  const submitControlName = findSubmitControlName(form, primaryEl);
  const willSubmitForm =
    isSubmit ||
    (Boolean(form) && submitParam) ||
    (Boolean(form) && isKeyActivation) ||
    (isKeyActivation && isSubmit);

  return {
    name: method === 'act.fill_form' ? combinedName || primaryName : primaryName,
    role: getElementRole(primaryEl),
    tag: primaryEl.tagName.toLowerCase(),
    host: window.location?.host || '',
    origin: window.location?.origin || '',
    generation: contentState.generation,
    isSubmit,
    willSubmitForm,
    submitControlName,
    hasSensitiveForm: formCtx.hasSensitiveForm || isSensitiveTarget,
    isSensitiveTarget,
    formAction: form?.getAttribute('action') || '',
    formMethod: (form?.getAttribute('method') || '').toLowerCase(),
    linkHref: primaryEl.getAttribute('href') || '',
    onclickSnippet: (primaryEl.getAttribute('onclick') || '').slice(0, 160),
    contextHeading: findContextHeading(primaryEl),
    formFieldNames: formCtx.fieldNames.slice(0, 20),
    fillCount: allEls.length,
  };
}
