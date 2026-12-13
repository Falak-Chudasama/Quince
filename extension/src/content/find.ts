import { BridgeError } from '../shared/errors.js';
import { getAccessibleName } from './accname.js';
import { getElementRole } from './roles.js';
import { contentState } from './state.js';
import { getViewportPosition, isElementVisible } from './visibility.js';

interface FindResult {
  ref: string;
  role: string;
  name: string;
  position: 'in_viewport' | 'above' | 'below';
  score: number;
}

export function findInPage(
  query: string,
  maxResults: number = 5
): {
  results: Array<{ ref: string; role: string; name: string; position: 'in_viewport' | 'above' | 'below' }>;
  counts: { total: number; in_viewport: number; above_viewport: number; below_viewport: number };
} {
  const q = query.trim().toLowerCase();
  if (!q) {
    return {
      results: [],
      counts: { total: 0, in_viewport: 0, above_viewport: 0, below_viewport: 0 },
    };
  }

  const matches: FindResult[] = [];
  let inViewportCount = 0;
  let aboveCount = 0;
  let belowCount = 0;

  const interactiveOrLeafRoles = new Set(['button', 'link', 'menuitem', 'heading', 'textbox', 'searchbox', 'combobox', 'option', 'checkbox', 'radio', 'tab']);

  function walk(root: Element | DocumentFragment) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT, {
      acceptNode(node) {
        const el = node as Element;
        if (el.hasAttribute('data-quince-overlay') || !isElementVisible(el)) {
          return NodeFilter.FILTER_REJECT;
        }
        const tag = el.tagName.toLowerCase();
        if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'template') {
          return NodeFilter.FILTER_REJECT;
        }
        return NodeFilter.FILTER_ACCEPT;
      },
    });

    let el = walker.nextNode() as Element | null;
    while (el) {
      if (el.shadowRoot) {
        walk(el.shadowRoot);
      }

      const role = getElementRole(el);
      const name = getAccessibleName(el);
      const text = (el.textContent || '').trim().toLowerCase();
      const inputVal =
        el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
          ? el.type === 'password'
            ? ''
            : (el.value || '').trim().toLowerCase()
          : '';
      const nameLower = name.toLowerCase();
      const childCount = el.children?.length ?? 0;

      let score = 0;
      if (nameLower === q) {
        score = 100;
      } else if (nameLower.startsWith(q)) {
        score = 80;
      } else if (nameLower.includes(q) || (inputVal && inputVal.includes(q))) {
        score = 60;
      } else if (text.includes(q) && (interactiveOrLeafRoles.has(role) || childCount <= 2)) {
        score = 30;
      }

      if (score > 0) {
        const ref = contentState.getOrCreateRef(el);
        const position = getViewportPosition(el);
        if (position === 'in_viewport') inViewportCount++;
        else if (position === 'above') aboveCount++;
        else belowCount++;

        matches.push({ ref, role, name: name || (el.textContent || '').trim().slice(0, 60), position, score });
      }

      el = walker.nextNode() as Element | null;
    }
  }

  const root = document.body || document.documentElement;
  if (root) walk(root);

  matches.sort((a, b) => b.score - a.score);
  return {
    results: matches.slice(0, maxResults).map(({ ref, role, name, position }) => ({ ref, role, name, position })),
    counts: {
      total: matches.length,
      in_viewport: inViewportCount,
      above_viewport: aboveCount,
      below_viewport: belowCount,
    },
  };
}

function collectVisibleText(node: any, out: string[]): void {
  if (!node) return;
  if (node.nodeType === 3) {
    const val = String(node.nodeValue || '').trim();
    if (val) out.push(val);
    return;
  }
  if (node.nodeType === 1 || typeof node.tagName === 'string') {
    const tag = String(node.tagName).toLowerCase();
    if (
      tag === 'script' ||
      tag === 'style' ||
      tag === 'noscript' ||
      tag === 'template' ||
      node.hasAttribute?.('data-quince-overlay') ||
      node.getAttribute?.('aria-hidden') === 'true' ||
      !isElementVisible(node)
    ) {
      return;
    }
    if (node.shadowRoot) {
      collectVisibleText(node.shadowRoot, out);
    }
    const children = Array.from((node.childNodes || node._children || []) as Iterable<any>);
    if (children.length === 0 && typeof node.textContent === 'string') {
      const leafTxt = node.textContent.trim();
      if (leafTxt) out.push(leafTxt);
      return;
    }
    if (typeof node._textContent === 'string' && node._textContent.trim()) {
      out.push(node._textContent.trim());
    }
    for (const c of children) {
      collectVisibleText(c, out);
    }
    return;
  }
  const children = Array.from((node.childNodes || node._children || []) as Iterable<any>);
  for (const c of children) {
    collectVisibleText(c, out);
  }
}

export function readText(ref?: string, maxChars: number = 4000): { text: string } {
  let targetNode: Element = document.body || document.documentElement;
  if (ref) {
    const el = contentState.getElement(ref);
    if (!el) {
      if (contentState.isStaleRef(ref)) {
        throw new BridgeError('stale_ref', `Element ref ${ref} became stale before reading`);
      }
      throw new BridgeError('not_found', `Element with ref ${ref} not found on page`);
    }
    targetNode = el;
  }

  const parts: string[] = [];
  collectVisibleText(targetNode, parts);
  const raw = parts.join(' ').replace(/\s+/g, ' ').trim();
  return {
    text: raw.slice(0, maxChars),
  };
}
