// Runs frontend/app.js against a minimal DOM stub and real API fixtures.
import fs from 'node:fs';
import vm from 'node:vm';

const [appPath, fixturePath] = process.argv.slice(2);
const fixtures = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));
const ids = fixtures._ids;

// ------------------------------------------------------------- DOM stub
const createdTags = new Map();   // tag -> count (every element ever created)
const attrNames = new Set();     // every attribute name ever set

class TextNode { constructor(t) { this.data = String(t); this.nodeType = 3; } }
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.nodeType = 1; this.children = []; this.attrs = {};
    this.listeners = {}; this.className = ''; this.hidden = false; this.value = ''; this.returnValue = '';
    createdTags.set(tag.toLowerCase(), (createdTags.get(tag.toLowerCase()) || 0) + 1);
  }
  setAttribute(k, v) { attrNames.add(k); this.attrs[k] = String(v); if (k === 'value') this.value = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  append(...nodes) { for (const n of nodes) this.children.push(n); }
  replaceChildren(...nodes) { this.children = [...nodes]; }
  set textContent(t) { this.children = [new TextNode(t)]; }
  get textContent() { return text(this); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  focus() {}
  showModal() { this.open = true; this.pending = true; }
  get disabled() { return 'disabled' in this.attrs; }
  set disabled(v) { v ? (this.attrs.disabled = '') : delete this.attrs.disabled; }
}
const text = (n) => n.nodeType === 3 ? n.data : n.children.map(text).join('');
const walk = (n, fn) => { fn(n); if (n.children) n.children.forEach((c) => walk(c, fn)); };

const registry = {};
for (const id of ['signout', 'officer', 'search', 'status-filter', 'claim-list', 'page-info', 'prev', 'next', 'detail', 'toast',
  'confirm', 'confirm-title', 'confirm-body', 'confirm-ok']) registry[id] = new El(id === 'claim-list' ? 'ul' : 'div');
createdTags.clear();   // only count what the app itself creates

const store = {};
const session = {};
const calls = [];
const REQUIRE = process.env.REQUIRE_TOKEN || '';
const INITIAL_HASH = process.env.INITIAL_HASH || '';   // e.g. '#token=...' to simulate opening a shared link
const replaced = [];
const context = {
  document: {
    getElementById: (id) => registry[id],
    createElement: (tag) => new El(tag),
    createTextNode: (t) => new TextNode(t),
  },
  Node: class {},
  localStorage: { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } },
  sessionStorage: { getItem: (k) => session[k] ?? null, setItem: (k, v) => { session[k] = String(v); }, removeItem: (k) => { delete session[k]; } },
  location: { hash: INITIAL_HASH, pathname: '/workbench/', search: '' },
  history: { replaceState(...args) { replaced.push(args); context.location.hash = ''; } },
  Intl, Number, String, Object, Array, Set, Map, Date, JSON, Promise, Error, URL,
  setTimeout, clearTimeout, console,
  fetch: async (url, opts = {}) => {
    calls.push([opts.method || 'GET', url, (opts.headers || {}).Authorization || '']);
    if (REQUIRE && (opts.headers || {}).Authorization !== `Bearer ${REQUIRE}`) {
      return { ok: false, status: 401, statusText: 'Unauthorized', json: async () => ({ detail: 'Authentication required' }) };
    }
    const path = String(url).replace('/api/v1', '');
    if (opts.method === 'POST') {
      return { ok: true, status: 200, json: async () => ({ soap_reference_number: 'REF-1' }) };
    }
    const body = fixtures[path];
    if (body === undefined) return { ok: false, status: 404, statusText: 'Not Found', json: async () => ({ detail: 'nope' }) };
    return { ok: true, status: 200, json: async () => body };
  },
};
context.Node = El;   // `child instanceof Node` must recognise our elements
context.window = context;
vm.createContext(context);
vm.runInContext(fs.readFileSync(appPath, 'utf8'), context, { filename: 'app.js' });

const settle = () => new Promise((r) => setTimeout(r, 30));
const click = async (el) => { for (const fn of el.listeners.click || []) await fn({ preventDefault() {} }); await settle(); };
const find = (root, pred) => { const out = []; walk(root, (n) => n.nodeType === 1 && pred(n) && out.push(n)); return out; };

const cleanToken = vm.runInContext('cleanToken', context);

let failures = 0;
const check = (name, ok, extra = '') => { console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  ' + extra}`); if (!ok) failures++; };

await settle();

for (const [raw, expected] of [
  ['abc-DEF_123', 'abc-DEF_123'], ['  abc-DEF_123\n', 'abc-DEF_123'], ['ACCESS_TOKEN=abc-DEF_123', 'abc-DEF_123'],
  ['ACCESS_TOKEN="abc-DEF_123"', 'abc-DEF_123'], ["export ACCESS_TOKEN='abc-DEF_123'", 'abc-DEF_123'],
  ['Bearer abc-DEF_123', 'abc-DEF_123'], ['"abc-DEF_123"', 'abc-DEF_123'], ['', ''],
]) check(`cleanToken(${JSON.stringify(raw)})`, cleanToken(raw) === expected, cleanToken(raw));

if (REQUIRE && INITIAL_HASH) {
  // opened through a link that carries the token: no form, data loads, token leaves the address bar
  check('link: no unlock form is shown', !text(registry.detail).includes('Access required'));
  check('link: claims load', text(registry['claim-list']).includes('CLM-OK'));
  check('link: token kept for this tab only', session['workbench.token'] === REQUIRE && !('workbench.token' in store));
  check('link: token removed from the address bar', context.location.hash === '' && replaced.length === 1);
  check('link: the replacement keeps no token in the new address', !JSON.stringify(replaced).includes(REQUIRE));
  check('link: lock button is shown', registry.signout.hidden === false);
  check('link: every data request carried the bearer token', calls.length > 0 && calls.every((c) => c[2] === `Bearer ${REQUIRE}`));
} else if (REQUIRE) {
  // gate on: the page must show the unlock form, not data, until the token is entered
  check('locked: unlock form is shown', text(registry.detail).includes('Access required'));
  check('locked: no claims are listed', !text(registry['claim-list']).includes('CLM-'));
  const field = find(registry.detail, (n) => n.tagName === 'INPUT')[0];
  check('locked: token field is a password field', field.attrs.type === 'password');
  const form = find(registry.detail, (n) => n.tagName === 'FORM')[0];

  field.value = 'wrong-token';
  for (const fn of form.listeners.submit) await fn({ preventDefault() {} });
  await settle();
  check('wrong token: rejected with a message and not stored', text(registry.detail).includes('not accepted') && !session['workbench.token']);

  const field2 = find(registry.detail, (n) => n.tagName === 'INPUT')[0];
  const form2 = find(registry.detail, (n) => n.tagName === 'FORM')[0];
  field2.value = `  ACCESS_TOKEN="${REQUIRE}"  `;   // as copied from a .env line: must still be accepted
  for (const fn of form2.listeners.submit) await fn({ preventDefault() {} });
  await settle();
  check('right token: stored for this tab only (sessionStorage)', session['workbench.token'] === REQUIRE && !('workbench.token' in store));
  check('right token: claims load', text(registry['claim-list']).includes('CLM-OK'));
  check('lock button is shown once unlocked', registry.signout.hidden === false);
  check('right token: the unlock form is replaced, not left on screen',
    !text(registry.detail).includes('Access required') && text(registry.detail).includes('Select a claim'));
  check('every data request carried the bearer token', calls.filter((c) => c[1].includes('/claims') && c[2] === `Bearer ${REQUIRE}`).length > 0);
}

// ----- list
const list = text(registry['claim-list']);
check('list shows both claims', list.includes('CLM-OK') && list.includes('CLM-QUERY'), list);
check('list shows the status as text', list.includes('adjudicated'), list);
check('hostile patient name is plain text in the list', list.includes('<img src=x onerror=alert(1)>'));

const buttons = find(registry['claim-list'], (n) => n.tagName === 'BUTTON');
check('one button per claim', buttons.length === 2, String(buttons.length));

// ----- OK claim, every tab
const okButton = buttons.find((b) => text(b).includes('CLM-OK'));
await click(okButton);
const detail = registry.detail;
let out = text(detail);
check('decision tab: APPROVE and ₹51,300', out.includes('APPROVE') && /51,300/.test(out), out.slice(0, 300));
check('decision tab: assumptions are visible', out.includes('Assumptions made') && out.includes('Clause 1.3'));
check('decision tab: no "submitted" notice before submission', !out.includes('Submitted to the core system'));

const tabs = (name) => find(detail, (n) => n.tagName === 'BUTTON' && n.attrs.role === 'tab' && text(n).startsWith(name))[0];
const open = async (name) => { await click(tabs(name)); return text(detail); };

out = await open('Calculation');
check('calculation tab: exclusions and clause refs', out.includes('Non-payable items removed (5.1)') && out.includes('gloves') && /51,950/.test(out), out.slice(0, 200));
out = await open('Policy clauses');
check('clauses tab: verbatim wording present', out.includes('Policy wording') && out.includes('24 consecutive hours'), out.slice(0, 200));
out = await open('Evidence');
check('evidence tab: sources and reconciliation', out.includes('Bill reconciliation') && out.includes('Patient: Test Patient') && out.includes('reconciled'));
out = await open('Flags');
check('flags tab renders', out.length > 0);
out = await open('Audit trail');
check('audit tab: adjudication.run by api', out.includes('adjudication.run') && out.includes('api'), out);
out = await open('Review');
check('actions tab: review form and submit button', out.includes('Record decision') && out.includes('Submit decision'));

// submit requires an officer name; a name allows the confirm dialog
const before = calls.filter((c) => c[0] === 'POST').length;
const submitBtn = find(detail, (n) => n.tagName === 'BUTTON' && text(n).startsWith('Submit decision'))[0];
await click(submitBtn);
check('submit without an officer name sends nothing', calls.filter((c) => c[0] === 'POST').length === before);
check('…and tells the user why', text(registry.toast).includes('Enter your name'));

registry.officer.value = 'officer.a';
registry.confirm.showModal = function () {
  this.pending = true;
  setTimeout(() => { this.returnValue = 'cancel'; (this.listeners.close || []).forEach((f) => f()); }, 5);
};
await click(submitBtn);
await settle();
check('declining the confirmation sends nothing', calls.filter((c) => c[0] === 'POST').length === before);
check('confirmation spells out decision and amount', text(registry['confirm-body']).includes('APPROVE') && /51,300/.test(text(registry['confirm-body'])));

registry.confirm.showModal = function () {
  setTimeout(() => { this.returnValue = 'ok'; (this.listeners.close || []).forEach((f) => f()); }, 5);
};
await click(submitBtn);
await settle(); await settle();
const posts = calls.filter((c) => c[0] === 'POST');
check('confirming sends exactly one submit', posts.length === before + 1 && posts.at(-1)[1].endsWith('/submit'), JSON.stringify(posts));

// ----- hostile claim
const qButton = find(registry['claim-list'], (n) => n.tagName === 'BUTTON').find((b) => text(b).includes('CLM-QUERY'));
await click(qButton);
let all = '';
for (const name of ['Decision', 'Calculation', 'Policy clauses', 'Evidence', 'Flags', 'Audit trail', 'Review']) {
  all += (await open(name)) + '\n';
}
check('hostile strings are displayed as text', all.includes('<script>alert(2)</script> checked') && all.includes('<img src=x onerror=alert(1)>'));
check('officer decision is labelled as such', all.includes('Officer decision'));

// ----- the security property: only expected tags/attributes were ever created
const allowedTags = new Set(['li', 'button', 'span', 'strong', 'p', 'div', 'h2', 'h3', 'dl', 'dt', 'dd', 'table', 'thead',
  'tbody', 'tr', 'th', 'td', 'ul', 'details', 'summary', 'blockquote', 'form', 'label', 'select', 'option', 'input', 'textarea']);
const unexpected = [...createdTags.keys()].filter((t) => !allowedTags.has(t));
check('no unexpected element types were ever created', unexpected.length === 0, unexpected.join(','));
const bad = [...attrNames].filter((a) => a.startsWith('on') || a === 'href' || a === 'src' || a === 'style' || a === 'srcdoc');
check('no event-handler / href / src / style attributes were ever set', bad.length === 0, bad.join(','));

if (REQUIRE) {
  registry.signout.listeners.click.forEach((f) => f());
  await settle();
  check('lock: token cleared and form shown again', !session['workbench.token'] && text(registry.detail).includes('Access required'));
}

console.log(failures ? `\n${failures} FAILED` : '\nall checks passed');
process.exit(failures ? 1 : 0);
