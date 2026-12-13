const TEXT_FALLBACK_ROLES = new Set([
  'button',
  'link',
  'menuitem',
  'menuitemcheckbox',
  'menuitemradio',
  'tab',
  'checkbox',
  'switch',
  'radio',
  'option',
  'submit',
]);

function getQueryRoot(el: Element): Document | ShadowRoot {
  if (typeof el.getRootNode === 'function') {
    const root = el.getRootNode();
    if (root && typeof (root as Document | ShadowRoot).querySelector === 'function') {
      return root as Document | ShadowRoot;
    }
  }
  return document;
}

function getByIdInScope(el: Element, id: string): Element | null {
  const root = getQueryRoot(el);
  if (typeof (root as Document).getElementById === 'function') {
    const hit = (root as Document).getElementById(id);
    if (hit) return hit;
  }
  if (root !== document && typeof root.querySelector === 'function') {
    try {
      const hit = root.querySelector(`#${CSS.escape(id)}`);
      if (hit) return hit;
    } catch {}
  }
  return document.getElementById(id);
}

export function getAccessibleName(el: Element, maxLen: number = 60): string {
  // 1. aria-labelledby
  const labelledBy = el.getAttribute('aria-labelledby');
  if (labelledBy) {
    const parts = labelledBy
      .split(/\s+/)
      .map((id) => getByIdInScope(el, id)?.textContent?.trim() || '')
      .filter(Boolean);
    if (parts.length > 0) {
      return sanitizeName(parts.join(' '), maxLen);
    }
  }

  // 2. aria-label
  const ariaLabel = el.getAttribute('aria-label');
  if (ariaLabel && ariaLabel.trim()) {
    return sanitizeName(ariaLabel, maxLen);
  }

  // 3. Native labels for form elements
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement) {
    if (el.id) {
      const root = getQueryRoot(el);
      const label =
        root.querySelector(`label[for="${CSS.escape(el.id)}"]`) ||
        document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (label && label.textContent?.trim()) {
        return sanitizeName(label.textContent, maxLen);
      }
    }
    const parentLabel = el.closest('label');
    if (parentLabel && parentLabel.textContent?.trim()) {
      return sanitizeName(parentLabel.textContent, maxLen);
    }
    if (el instanceof HTMLInputElement && (el.type === 'submit' || el.type === 'button') && el.value) {
      return sanitizeName(el.value, maxLen);
    }
    if ((el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) && el.placeholder) {
      return sanitizeName(el.placeholder, maxLen);
    }
  }

  // 4. Alt text on images
  if (el instanceof HTMLImageElement && el.alt) {
    return sanitizeName(el.alt, maxLen);
  }

  // 5. Title attribute
  const title = el.getAttribute('title');
  if (title && title.trim()) {
    return sanitizeName(title, maxLen);
  }

  // 6. Direct text content for buttons, links, headings, and interactive ARIA roles
  const tag = el.tagName.toLowerCase();
  const role = (el.getAttribute('role') || '').toLowerCase();
  if (tag === 'button' || tag === 'a' || /^h[1-6]$/.test(tag) || TEXT_FALLBACK_ROLES.has(role)) {
    const text = el.textContent || '';
    if (text.trim()) {
      return sanitizeName(text, maxLen);
    }
  }

  return '';
}

function sanitizeName(name: string, maxLen: number = 60): string {
  // Strip control characters and normalize whitespace before bounding
  const clean = name
    .replace(/[\x00-\x1f\x7f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  return clean.slice(0, maxLen);
}
