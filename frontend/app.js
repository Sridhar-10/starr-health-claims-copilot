/* Claims Officer Workbench.
 *
 * Every value that comes from the server is inserted as a text node
 * (never as HTML), so document text, names or snippets cannot inject markup.
 * The API is protected by one shared access token (kept for this tab only).
 * The officer name is self-declared and is only recorded in the audit trail.
 */
'use strict';

const API = '/api/v1';
const TOKEN_KEY = 'workbench.token';   // sessionStorage: kept for this tab only
const PAGE_SIZE = 25;

const state = {
  claims: [], total: 0, skip: 0,
  search: '', status: '',
  selectedId: null,
  tab: 'decision',
  detail: null,
  busy: false,
};

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------ DOM helper */

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') el.className = value;
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? '' : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function replaceChildren(parent, ...nodes) {
  parent.replaceChildren(...nodes.flat(Infinity).filter(Boolean));
}

/* ------------------------------------------------------------- formatting */

const inr = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2 });

function money(value) {
  if (value === null || value === undefined || value === '') return '—';
  const n = Number(value);
  return Number.isFinite(n) ? inr.format(n) : String(value);
}

function when(value) {
  if (!value) return '—';
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? String(value) : d.toLocaleString();
}

function label(value) {
  return String(value ?? '').replaceAll('_', ' ');
}

const STATUS_CLASS = {
  adjudicated: 'b-ok', submitted: 'b-info', review_required: 'b-warn',
  processing: 'b-info', received: 'b-muted', failed: 'b-bad',
};
const DECISION_CLASS = { APPROVE: 'b-ok', PARTIAL: 'b-warn', REJECT: 'b-bad', QUERY: 'b-info' };
const SEVERITY_CLASS = { high: 'b-bad', medium: 'b-warn', low: 'b-muted' };
const RULE_CLASS = {
  applied: 'b-warn', passed: 'b-ok', failed: 'b-bad', needs_review: 'b-info',
  not_applicable: 'b-muted', not_evaluated: 'b-muted', informational: 'b-muted',
};

const badge = (text, cls) => h('span', { class: `badge ${cls || 'b-muted'}` }, label(text));

/* -------------------------------------------------------------------- API */

/* People paste the token with decoration (``ACCESS_TOKEN=abc``, quotes, ``Bearer abc``): keep only the token. */
function cleanToken(raw) {
  const unquote = (v) => v.replace(/^['"]+|['"]+$/g, '');
  let value = unquote(String(raw || '').trim());
  value = value.replace(/^(?:export\s+)?ACCESS_TOKEN\s*=\s*/i, '').replace(/^Bearer\s+/i, '');
  return unquote(value.trim()).trim();
}

/* A link ending in ``#token=...`` unlocks this tab.  The part after ``#`` is never sent to a server;
 * it is removed from the address bar (and the history entry) straight away. */
function takeTokenFromLink() {
  const match = location.hash.match(/^#token=([^&]+)$/);
  if (!match) return;
  let value = '';
  try { value = cleanToken(decodeURIComponent(match[1])); } catch (error) { value = ''; }
  if (value) sessionStorage.setItem(TOKEN_KEY, value);
  history.replaceState(null, '', location.pathname + location.search);
}

function token() {
  return sessionStorage.getItem(TOKEN_KEY) || '';
}

async function api(path, options = {}) {
  const headers = { Accept: 'application/json' };
  if (options.body) headers['Content-Type'] = 'application/json';
  if (token()) headers.Authorization = `Bearer ${token()}`;

  let response;
  try {
    response = await fetch(API + path, { ...options, headers });
  } catch (error) {
    throw new Error('Cannot reach the server.');
  }

  if (response.status === 401) {
    const hadToken = Boolean(token());
    sessionStorage.removeItem(TOKEN_KEY);
    showLogin(hadToken ? 'That token was not accepted.' : '');
    const error = new Error('Authentication required');
    error.status = 401;
    throw error;
  }

  if (!response.ok) {
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const body = await response.json();
      if (typeof body.detail === 'string') detail = body.detail;
      else if (body.detail) detail = JSON.stringify(body.detail);
    } catch (_) { /* keep the status text */ }
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

let toastTimer = null;
function toast(message, isError = false) {
  const el = $('toast');
  el.textContent = message;
  el.className = isError ? 'toast error' : 'toast';
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, isError ? 9000 : 4000);
}

function officer() {
  return $('officer').value.trim();
}

function requireOfficer() {
  if (officer()) return true;
  toast('Enter your name in the Officer box first: it is recorded in the audit trail.', true);
  $('officer').focus();
  return false;
}

/* ------------------------------------------------------------------ login */

function showPlaceholder() {
  replaceChildren($('detail'), h('p', { class: 'empty' }, 'Select a claim to see its decision, evidence and audit trail.'));
}

function showLogin(message) {
  const input = h('input', { id: 'token-input', type: 'password', autocomplete: 'current-password', required: true });
  const form = h('form', {
    class: 'review',
    onsubmit: (event) => {
      event.preventDefault();
      sessionStorage.setItem(TOKEN_KEY, cleanToken(input.value));
      showPlaceholder();   // otherwise the form stays on screen when there is no claim to open
      boot();
    },
  },
  h('label', {}, 'Access token', input),
  message ? h('p', { class: 'notice bad' }, message) : null,
  h('div', {}, h('button', { type: 'submit', class: 'primary' }, 'Unlock')));

  state.claims = [];
  state.total = 0;
  replaceChildren($('claim-list'));
  replaceChildren($('detail'), card('Access required', h('p', {}, 'This workbench is protected. Enter the access token you were given.'), form));
  $('signout').hidden = true;
}

/* ------------------------------------------------------------ claim list */

async function loadClaims() {
  try {
    const data = await api(`/claims?skip=${state.skip}&limit=${PAGE_SIZE}`);
    state.claims = data.items;
    state.total = data.total;
  } catch (error) {
    if (error.status === 401) return;   // the unlock form is already showing
    toast(error.message, true);
    state.claims = [];
  }
  renderList();
}

function visibleClaims() {
  const query = state.search.toLowerCase();
  return state.claims.filter((claim) => {
    if (state.status && claim.status !== state.status) return false;
    if (!query) return true;
    return [claim.claim_number, claim.policy_number, claim.patient_name]
      .some((value) => (value || '').toLowerCase().includes(query));
  });
}

function renderList() {
  const items = visibleClaims().map((claim) => h('li', {},
    h('button', {
      type: 'button',
      'aria-current': claim.id === state.selectedId ? 'true' : null,
      onclick: () => select(claim.id),
    },
    h('span', { class: 'row' }, h('strong', {}, claim.claim_number), badge(claim.status, STATUS_CLASS[claim.status])),
    h('span', { class: 'sub' }, claim.patient_name || 'Patient not yet extracted'),
    h('span', { class: 'sub' }, `Policy ${claim.policy_number}`))));

  replaceChildren($('claim-list'), items.length ? items : h('li', {}, h('p', { class: 'empty' }, 'No claims match.')));

  const first = state.total ? state.skip + 1 : 0;
  const last = Math.min(state.skip + PAGE_SIZE, state.total);
  $('page-info').textContent = `${first}–${last} of ${state.total}`;
  $('prev').disabled = state.skip === 0;
  $('next').disabled = state.skip + PAGE_SIZE >= state.total;
}

/* ----------------------------------------------------------- claim detail */

function select(id) {
  state.selectedId = id;
  state.tab = 'decision';
  history.replaceState(null, '', `#/claims/${id}`);
  renderList();
  loadDetail();
}

async function loadDetail() {
  const id = state.selectedId;
  if (!id) return;

  const main = $('detail');
  replaceChildren(main, h('p', { class: 'empty' }, 'Loading…'));

  try {
    const optional = (promise) => promise.catch((error) => {
      if (error.status === 404) return null;
      throw error;
    });
    const [claim, adjudication, evidence, flags, audit] = await Promise.all([
      api(`/claims/${id}`),
      optional(api(`/claims/${id}/adjudication`)),
      api(`/claims/${id}/evidence`),
      api(`/claims/${id}/fraud-flags`),
      api(`/claims/${id}/audit-log`),
    ]);
    if (id !== state.selectedId) return;   // user moved on
    state.detail = { claim, adjudication, evidence, flags, audit };
  } catch (error) {
    if (error.status === 401) return;
    replaceChildren(main, h('p', { class: 'notice bad' }, `Could not load the claim: ${error.message}`));
    return;
  }
  renderDetail();
}

function renderDetail() {
  const { claim, adjudication } = state.detail;
  const submitted = Boolean(adjudication && adjudication.soap_status) || claim.status === 'submitted';

  const tabs = [
    ['decision', 'Decision'], ['calculation', 'Calculation'], ['rules', 'Policy clauses'],
    ['evidence', 'Evidence'], ['flags', `Flags (${state.detail.flags.length})`],
    ['audit', 'Audit trail'], ['actions', 'Review & submit'],
  ];

  const header = h('div', { class: 'head' },
    h('div', {},
      h('h2', {}, `Claim ${claim.claim_number} `, badge(claim.status, STATUS_CLASS[claim.status])),
      h('div', { class: 'meta' },
        `Policy ${claim.policy_number} · ${claim.patient_name || 'patient not yet extracted'}`,
        claim.hospital_name ? ` · ${claim.hospital_name}` : '')),
    h('div', { class: 'actions' },
      h('button', { type: 'button', class: 'primary', disabled: state.busy || submitted || claim.status === 'processing', onclick: runAdjudication },
        adjudication ? 'Re-run adjudication' : 'Run adjudication'),
      h('button', { type: 'button', onclick: loadDetail }, 'Refresh')));

  const nav = h('div', { class: 'tabs', role: 'tablist' },
    tabs.map(([key, text]) => h('button', {
      type: 'button', role: 'tab', 'aria-selected': key === state.tab ? 'true' : 'false',
      onclick: () => { state.tab = key; renderDetail(); },
    }, text)));

  const views = {
    decision: viewDecision, calculation: viewCalculation, rules: viewRules,
    evidence: viewEvidence, flags: viewFlags, audit: viewAudit, actions: viewActions,
  };
  replaceChildren($('detail'), header, nav, views[state.tab]());
}

function needAdjudication() {
  return h('p', { class: 'notice info' }, 'This claim has not been adjudicated yet. Use “Run adjudication”.');
}

/* ---- building blocks */

function card(title, ...children) {
  return h('div', { class: 'card' }, title ? h('h3', {}, title) : null, ...children);
}

function table(headers, rows, numericColumns = []) {
  const head = headers.map((text, index) => h('th', { class: numericColumns.includes(index) ? 'num' : null }, text));
  return h('div', { class: 'table-wrap' },
    h('table', {}, h('thead', {}, h('tr', {}, head)), h('tbody', {}, rows)));
}

const td = (value, cls) => h('td', { class: cls || null }, value);

function stat(name, value) {
  return h('div', { class: 'stat' }, h('div', { class: 'label' }, name), h('div', { class: 'value' }, value));
}

function kv(rows) {
  const present = rows.filter(([, value]) => value !== null && value !== undefined && value !== '');
  return h('dl', { class: 'kv' }, present.map(([key, value]) => [h('dt', {}, key), h('dd', {}, value)]));
}

function sourceLine(evidence) {
  const where = evidence.filename || evidence.document_id || 'document';
  return h('div', { class: 'snippet' }, `${where}: “${evidence.snippet}”`);
}

function issueList(items) {
  return h('ul', { class: 'plain' }, items.map((item) => h('li', {},
    badge(item.severity, SEVERITY_CLASS[item.severity]), ' ',
    item.clause ? h('strong', {}, `Clause ${item.clause}: `) : null,
    item.message,
    (item.evidence || []).filter((e) => e.snippet).map(sourceLine))));
}

/* ---- decision */

function viewDecision() {
  const { adjudication: a, claim } = state.detail;
  if (!a) return needAdjudication();

  const reasons = a.review_reasons || [];
  const assumptions = a.assumptions || [];
  const network = claim.network_declared === null || claim.network_declared === undefined
    ? 'not stated' : (claim.network_declared ? 'yes' : 'no');

  const summary = card(null,
    h('div', { class: 'grid' },
      stat('Decision', badge(a.decision, DECISION_CLASS[a.decision])),
      stat(a.decision === 'QUERY' ? 'Indicative payable' : 'Payable', money(a.payable_amount)),
      stat('Billed', money(a.billed_amount)),
      stat('Source', a.source === 'officer' ? 'Officer decision' : 'Engine')),
    a.decision === 'QUERY'
      ? h('p', { class: 'notice' }, 'QUERY: an officer must resolve the points below. The amount is what would be paid if they were cleared; it is not an authorisation to pay.')
      : null,
    a.soap_status
      ? h('p', { class: 'notice info' }, `Submitted to the core system: ${a.soap_status}, reference ${a.soap_reference_number || '—'}, request ${a.soap_request_id}, ${when(a.soap_submitted_at)}.`)
      : null,
    h('p', {}, a.explanation),
    h('p', { class: 'snippet' }, `Engine ${a.engine_version || '—'} · recorded ${when(a.created_at)}`));

  const why = reasons.length ? card('Why this needs review', issueList(reasons)) : null;

  const assumed = assumptions.length
    ? card('Assumptions made',
      h('p', { class: 'snippet' }, 'Recorded because the documents or the wording left the point open. Check each one.'),
      h('ul', { class: 'plain' }, assumptions.map((text) => h('li', {}, text))))
    : null;

  const record = card('Claim record',
    kv([
      ['Patient', claim.patient_name], ['Age', claim.patient_age], ['Diagnosis', claim.diagnosis],
      ['Hospital', claim.hospital_name],
      ['Admission', claim.admission_date ? when(claim.admission_date) : null],
      ['Discharge', claim.discharge_date ? when(claim.discharge_date) : null],
      ['Network declared', network],
    ]),
    h('p', { class: 'snippet' }, 'Network status is shown for information; the policy wording attaches no payout rule to it.'));

  return h('div', {}, summary, why, assumed, record);
}

/* ---- calculation */

function viewCalculation() {
  const { adjudication: a } = state.detail;
  if (!a) return needAdjudication();
  const c = a.calculation;
  if (!c || !c.gross_bill) return h('p', { class: 'notice info' }, 'No calculation was produced for this decision.');

  const cap = c.sum_insured_cap;
  const summary = card('From the bill to the payable amount', kv([
    ['Bill (sum of line items)', money(c.gross_bill)],
    ['Printed bill total', money(c.printed_total)],
    ['Non-payable items removed (5.1)', money(c.excluded_total)],
    ['Admissible after exclusions', money(c.admissible_after_exclusions)],
    ['After room-rent adjustment (4.1/4.2)', money(c.after_room_adjustments)],
    ['After sub-limits (4.3)', money(c.after_sub_limits)],
    ['Co-payment (6.1)', c.copayment ? `${c.copayment.percentage}% = ${money(c.copayment.amount)}` : null],
    ['Before sum-insured ceiling', money(c.payable_before_sum_insured_cap)],
    ['Sum-insured ceiling (1.3)', cap && cap.sum_insured ? `${money(cap.remaining)} remaining (${cap.balance_basis})` : null],
    ['Payable', money(a.payable_amount)],
    ['Rounding', c.rounding],
  ]));

  const room = c.room_rent;
  const reductions = c.proportionate_reductions || [];
  const roomCard = room ? card('Room rent (4.1 / 4.2)',
    kv([
      ['Room', room.room_label ? `${room.room_label} (${room.room_class || 'class unknown'})` : null],
      ['Billed', room.daily_rate ? `${money(room.daily_rate)} × ${room.days} day(s)` : null],
      ['Daily limit', room.daily_limit ? `${money(room.daily_limit)} — ${room.limit_basis}` : null],
      ['Limit applied', room.applied ? `yes, ratio ${room.ratio}` : 'no, the room is within the limit'],
    ]),
    reductions.length
      ? table(['Item', 'Billed', 'Payable', 'Reduction'],
        reductions.map((r) => h('tr', {}, td(label(r.item)), td(money(r.billed), 'num'), td(money(r.payable), 'num'), td(money(r.reduction), 'num'))),
        [1, 2, 3])
      : null) : null;

  const excluded = c.excluded_items || [];
  const excludedCard = excluded.length ? card('Non-payable items (clause 5.1)',
    table(['Item', 'Amount', 'Source line'],
      excluded.map((e) => h('tr', {}, td(e.item), td(money(e.amount), 'num'),
        td(e.evidence ? `${e.evidence.filename}: “${e.evidence.snippet}”` : '', 'snippet'))),
      [1])) : null;

  const steps = card('Step by step',
    table(['Clause', 'Step', 'Effect'],
      (c.steps || []).map((s) => h('tr', {}, td(s.clause || ''), td(s.description), td(money(s.amount), 'num'))),
      [2]));

  return h('div', {}, summary, roomCard, excludedCard, steps);
}

/* ---- policy clauses */

function viewRules() {
  const { adjudication: a } = state.detail;
  if (!a) return needAdjudication();

  const rows = (a.rules_applied || []).map((r) => h('tr', {},
    td(r.clause), td(r.title), td(badge(r.status, RULE_CLASS[r.status])),
    td([r.detail, r.clause_text
      ? h('details', {}, h('summary', {}, 'Policy wording'), h('blockquote', {}, r.clause_text))
      : null])));

  return card('Clauses considered, with the policy wording', table(['Clause', 'Rule', 'Outcome', 'Detail'], rows));
}

/* ---- evidence */

function fieldRows(fields) {
  return Object.entries(fields || {}).flatMap(([field, observations]) => {
    const distinct = new Set(observations.filter((o) => o.valid).map((o) => String(o.value)));
    const conflict = distinct.size > 1;
    return observations.map((o, index) => h('tr', { class: !o.valid ? 'invalid' : (conflict ? 'conflict' : null) },
      td(index === 0 ? label(field) : ''),
      td(o.valid ? String(o.value) : `unreadable: “${o.raw}”`),
      td(o.filename),
      td(o.snippet || '', 'snippet')));
  });
}

function viewEvidence() {
  const { evidence } = state.detail;
  const bill = evidence.bill && evidence.bill.parsed;
  const issues = evidence.issues || [];

  const checks = issues.length
    ? card('Checks on the documents', issueList(issues))
    : h('p', { class: 'notice info' }, 'No inconsistencies found across the documents.');

  const documents = card('Documents', table(['File', 'Recognised as', 'OCR confidence', 'Notes'],
    (evidence.documents || []).map((d) => h('tr', {},
      td(d.filename), td(label(d.document_type)),
      td(d.ocr_confidence === null || d.ocr_confidence === undefined ? '—' : `${Number(d.ocr_confidence).toFixed(1)}%`, 'num'),
      td(d.duplicate_of ? 'Same file as another upload' : '')))));

  const fields = card('Extracted fields and where they came from',
    h('p', { class: 'snippet' }, 'A red marker on the left means documents disagree on the value. Red text means the value could not be read and was not guessed.'),
    table(['Field', 'Value', 'Document', 'Source text'], fieldRows(evidence.fields)));

  const reconciliation = bill ? card(`Bill reconciliation — ${label(bill.reconciliation_status)}`,
    table(['Line', 'Category', 'Amount', 'Source text'],
      bill.lines.map((l) => h('tr', { class: l.category ? null : 'invalid' },
        td(l.label), td(l.category ? label(l.category) : 'not recognised'),
        td(money(l.amount), 'num'), td(l.evidence, 'snippet'))),
      [2]),
    kv([
      ['Sum of lines', money(bill.subtotal)],
      ['Printed total', money(bill.total)],
      ['Difference', bill.difference === null ? null : money(bill.difference)],
    ])) : null;

  return h('div', {}, checks, documents, fields, reconciliation);
}

/* ---- flags */

function viewFlags() {
  const { flags } = state.detail;
  if (!flags.length) return h('p', { class: 'notice info' }, 'No flags raised for this claim.');

  const rows = flags.map((f) => h('tr', {},
    td(badge(f.severity, SEVERITY_CLASS[f.severity])),
    td(label(f.flag_type)),
    td([f.description, ((f.evidence && f.evidence.sources) || []).filter((s) => s.filename)
      .map((s) => h('div', { class: 'snippet' }, s.filename))])));

  return card('Fraud and quality signals', table(['Severity', 'Signal', 'Detail'], rows));
}

/* ---- audit */

function viewAudit() {
  const { audit } = state.detail;
  if (!audit.length) return h('p', { class: 'notice info' }, 'Nothing recorded yet.');

  const rows = audit.map((e) => h('tr', {},
    td(when(e.created_at)), td(e.actor), td(e.action), td(changeText(e), 'snippet'), td(e.reason || '')));

  return card('Audit trail (newest first)', table(['When', 'Who', 'Action', 'Change', 'Reason'], rows));
}

function changeText(entry) {
  const compact = (value) => (value ? Object.entries(value).map(([k, v]) => `${k}=${v}`).join(', ') : '');
  const before = compact(entry.previous_value);
  const after = compact(entry.new_value);
  return before && after ? `${before}  →  ${after}` : (after || before);
}

/* ---- actions */

function viewActions() {
  const { adjudication: a, claim } = state.detail;
  if (!a) return needAdjudication();

  const submitted = Boolean(a.soap_status) || claim.status === 'submitted';
  if (submitted) {
    return h('p', { class: 'notice info' },
      'This decision was submitted to the core system and is final. It can no longer be reviewed or re-run.');
  }

  const decision = h('select', { id: 'rv-decision' },
    ['PARTIAL', 'APPROVE', 'REJECT', 'QUERY'].map((d) => h('option', { value: d }, d)));
  const amount = h('input', { id: 'rv-amount', type: 'number', min: '0', step: '0.01', required: true, value: a.payable_amount });
  const reason = h('textarea', { id: 'rv-reason', required: true, minlength: '3', placeholder: 'What did you verify, and with whom?' });

  const form = h('form', { class: 'review', onsubmit: (event) => { event.preventDefault(); submitReview(decision.value, amount.value, reason.value); } },
    h('label', {}, 'Decision', decision),
    h('label', {}, `Payable amount (billed ${money(a.billed_amount)})`, amount),
    h('label', {}, 'Reason (kept in the audit trail)', reason),
    h('p', { class: 'snippet' }, 'APPROVE pays the full billed amount, PARTIAL less than billed, REJECT 0. The engine’s own result is kept; this adds a new officer decision that supersedes it.'),
    h('div', {}, h('button', { type: 'submit', class: 'primary', disabled: state.busy }, 'Record decision')));

  return h('div', {},
    h('div', { class: 'card' }, h('h3', {}, 'Officer review'), form),
    h('div', { class: 'card' },
      h('h3', {}, 'Submit to the core system'),
      h('p', {}, `Current decision: ${a.decision}, ${money(a.payable_amount)}${a.decision === 'QUERY' ? ' (indicative)' : ''}. Submitting is final and is retried safely with the same request id if the connection fails.`),
      h('button', { type: 'button', class: 'danger', disabled: state.busy, onclick: confirmSubmit }, 'Submit decision…')));
}

/* ------------------------------------------------------------ operations */

async function withBusy(work) {
  if (state.busy) return;
  state.busy = true;
  renderDetail();
  try {
    await work();
  } catch (error) {
    if (error.status !== 401) toast(error.message, true);
  } finally {
    state.busy = false;
    await loadClaims();
    await loadDetail();
  }
}

function runAdjudication() {
  return withBusy(async () => {
    await api(`/claims/${state.selectedId}/adjudicate`, { method: 'POST' });
    toast('Adjudication complete.');
  });
}

function submitReview(decision, payable, reason) {
  if (!requireOfficer()) return;
  return withBusy(async () => {
    await api(`/claims/${state.selectedId}/review`, {
      method: 'POST',
      body: JSON.stringify({ officer: officer(), decision, payable_amount: payable, reason }),
    });
    toast('Officer decision recorded.');
  });
}

function askConfirmation(title, bodyNodes, okText) {
  const dialog = $('confirm');
  $('confirm-title').textContent = title;
  replaceChildren($('confirm-body'), bodyNodes);
  $('confirm-ok').textContent = okText;
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'ok'), { once: true });
    dialog.returnValue = 'cancel';
    dialog.showModal();
  });
}

async function confirmSubmit() {
  if (!requireOfficer()) return;
  const { adjudication: a, claim } = state.detail;

  const ok = await askConfirmation(
    `Submit decision for ${claim.claim_number}?`,
    [
      h('p', {}, `Decision: ${a.decision}. Payable: ${money(a.payable_amount)} of ${money(a.billed_amount)} billed.`),
      a.decision === 'QUERY'
        ? h('p', { class: 'notice' }, 'This is a QUERY. The amount is indicative and is not an authorisation to pay.')
        : null,
      h('p', {}, 'This is sent to the core system and cannot be changed afterwards.'),
      h('p', { class: 'snippet' }, `Submitted by: ${officer()}`),
    ],
    'Submit to core system');
  if (!ok) return;

  return withBusy(async () => {
    const result = await api(`/claims/${state.selectedId}/submit`, {
      method: 'POST', body: JSON.stringify({ submitted_by: officer() }),
    });
    toast(`Submitted. Reference ${result.soap_reference_number || '—'}.`);
  });
}

/* ------------------------------------------------------------------ boot */

let wired = false;

function boot() {
  $('signout').hidden = !token();

  if (!wired) {
    wired = true;
    $('officer').value = localStorage.getItem('workbench.officer') || '';
    $('officer').addEventListener('change', () => localStorage.setItem('workbench.officer', officer()));
    $('signout').addEventListener('click', () => { sessionStorage.removeItem(TOKEN_KEY); showLogin(''); });

    $('search').addEventListener('input', (event) => { state.search = event.target.value; renderList(); });
    $('status-filter').addEventListener('change', (event) => { state.status = event.target.value; renderList(); });
    $('prev').addEventListener('click', () => { state.skip = Math.max(0, state.skip - PAGE_SIZE); loadClaims(); });
    $('next').addEventListener('click', () => { state.skip += PAGE_SIZE; loadClaims(); });
  }

  const match = location.hash.match(/^#\/claims\/([0-9a-f-]{36})$/i);
  if (match) state.selectedId = match[1];

  loadClaims().then(() => { if (state.selectedId) loadDetail(); });
}

takeTokenFromLink();
boot();
