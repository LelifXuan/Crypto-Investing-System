export function element(tag, {text, className, ...attributes} = {}, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  for (const [name, value] of Object.entries(attributes)) {
    if (value !== null && value !== undefined && value !== false) node.setAttribute(name, value === true ? '' : String(value));
  }
  for (const child of children.flat()) if (child) node.append(child);
  return node;
}

export function button(text, action, extra = {}) {
  return element('button', {type:'button', className:'secondary', text, 'data-strategy-action':action, ...extra});
}

export function utc(value) {
  const date = new Date(value);
  if (!value || !Number.isFinite(date.getTime())) return '时间待核验';
  return date.toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC');
}

export function exact(value) {
  return value === null || value === undefined ? '尚未计算' : String(value);
}

export function pair(label, value) {
  return element('div', {className:'research-strategy-value'}, element('dt', {text:label}),
    element('dd', {text:exact(value)}));
}
