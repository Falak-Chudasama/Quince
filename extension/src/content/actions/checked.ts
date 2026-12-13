import { BridgeError } from '../../shared/errors.js';
import { contentState } from '../state.js';
import { ensureInViewport, isElementVisible } from '../visibility.js';

export function executeHover(ref: string): void {
  const el = contentState.getElement(ref);
  if (!el) {
    if (contentState.isStaleRef(ref)) {
      throw new BridgeError('stale_ref', `Element with ref ${ref} became stale`);
    }
    throw new BridgeError('not_found', `Element with ref ${ref} not found`);
  }
  if (!isElementVisible(el)) {
    throw new BridgeError('not_visible', `Element with ref ${ref} is not visible`);
  }

  ensureInViewport(el);
  const rect = el.getBoundingClientRect();
  const mouseInit: MouseEventInit = {
    bubbles: true,
    cancelable: true,
    view: window,
    clientX: rect.left + rect.width / 2,
    clientY: rect.top + rect.height / 2,
  };

  el.dispatchEvent(new MouseEvent('pointerover', mouseInit));
  el.dispatchEvent(new MouseEvent('pointerenter', mouseInit));
  el.dispatchEvent(new MouseEvent('mouseover', mouseInit));
  el.dispatchEvent(new MouseEvent('mouseenter', mouseInit));
}

export function executeSetChecked(ref: string, checked: boolean): void {
  const el = contentState.getElement(ref);
  if (!el || !(el instanceof HTMLInputElement) || (el.type !== 'checkbox' && el.type !== 'radio')) {
    if (contentState.isStaleRef(ref)) {
      throw new BridgeError('stale_ref', `Checkbox/radio with ref ${ref} became stale`);
    }
    throw new BridgeError('not_found', `Checkbox or radio element with ref ${ref} not found`);
  }
  if (!isElementVisible(el)) {
    throw new BridgeError('not_visible', `Checkbox or radio element with ref ${ref} is not visible`);
  }

  ensureInViewport(el);

  if (el.checked !== checked) {
    el.checked = checked;
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  }
}
