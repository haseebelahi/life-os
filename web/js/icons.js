// Inline stroke icons (inherit currentColor).

const svg = (body, cls = '') =>
  `<svg class="ic${cls ? ` ${cls}` : ''}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;

export const ICON = {
  chevronLeft: svg('<path d="M15 18l-6-6 6-6"/>'),
  chevronRight: svg('<path d="M9 18l6-6-6-6"/>'),
  chevronDown: svg('<path d="M6 9l6 6 6-6"/>', 'sec-chevron'),
  check: svg('<path d="M5 12.5l4.5 4.5L19 7"/>', 'check'),
};
