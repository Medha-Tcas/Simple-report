// Runs apps-script/Code.gs against a small stand-in for Google Sheets: node --test tests/*.test.js
const { test } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const KEY = 'k'.repeat(40);

class Sheet {
  constructor(name, id) { this.name = name; this.id = id; this.cells = {}; this.rows = 1000; this.cols = 26; this.notes = {}; }
  getSheetId() { return this.id; }
  setName(n) { this.name = n; }
  getMaxRows() { return this.rows; }
  getMaxColumns() { return this.cols; }
  insertRowsAfter(_, n) { this.rows += n; }
  deleteColumns(_, n) { this.cols -= n; }
  getLastRow() { return Math.max(0, ...Object.entries(this.cells).filter(([, v]) => v !== '').map(([k]) => +k.split(',')[0])); }
  setFrozenRows() {} setColumnWidths() {} setColumnWidth() {} hideColumns() {}
  getRange(r, c, h = 1, w = 1) {
    if (r === 'A2:A' || r === 'A2') { r = 2; c = 1; }
    if (r + h - 1 > this.rows || c + w - 1 > this.cols) throw new Error('Range is outside the sheet');
    const s = this, at = (i, j) => `${r + i},${c + j}`;
    const range = {
      setValues(v) { assert.equal(v.length, h); v.forEach((row, i) => { assert.equal(row.length, w); row.forEach((x, j) => { s.cells[at(i, j)] = x; }); }); return range; },
      getValues: () => Array.from({ length: h }, (_, i) => Array.from({ length: w }, (_, j) => s.cells[at(i, j)] ?? '')),
      setValue(v) { s.cells[at(0, 0)] = v; return range; },
      setFormula(v) { s.formula = v; return range; },
      getNote: () => s.notes[at(0, 0)] || '',
      setNote(v) { s.notes[at(0, 0)] = v; return range; },
      clearContent() { for (let i = 0; i < h; i++) for (let j = 0; j < w; j++) delete s.cells[at(i, j)]; return range; },
    };
    for (const m of ['setNumberFormats', 'setNumberFormat', 'setFontWeight', 'setBackground', 'setFontColor']) range[m] = () => range;
    return range;
  }
}

function setup(limit) {
  const sheets = [];
  const book = {
    getSheetByName: n => sheets.find(s => s.name === n) || null,
    insertSheet: n => { const s = new Sheet(n, sheets.length + 1); sheets.push(s); return s; },
    getSpreadsheetTimeZone: () => 'Asia/Kolkata',
  };
  const context = vm.createContext({
    SpreadsheetApp: { getActiveSpreadsheet: () => book, flush() {} },
    LockService: { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) },
    ContentService: { MimeType: {}, createTextOutput: t => ({ setMimeType: () => t }) },
    Utilities: { formatDate: () => '2026-12-25 101500' },
  });
  let code = fs.readFileSync(path.join(__dirname, '../apps-script/Code.gs'), 'utf8').replace('PASTE_KEY_HERE', KEY);
  if (limit) code = code.replace('MAX_LOG_ROWS = 100000', `MAX_LOG_ROWS = ${limit}`);
  vm.runInContext(code, context);
  const post = (rows, key = KEY, machines = ['PC1', 'PC2', 'PC3']) => JSON.parse(context.doPost({ postData: { contents: JSON.stringify({
    key, rows, status: { updated: 46381.4, machines: machines.map(m => [m, 'Collecting', 46381.3, 'F1 Stop', 1, '']) } }) } }));
  return { sheets, book, post };
}
const row = (id, machine = 'PC1', event = 'Stop') => [46381.375, machine, 'F1', event, '', 2.5, 'FAULT', id];

test('writes the log, status and one tab per PC', () => {
  const { sheets, book, post } = setup();
  assert.deepEqual(post([row('a'), row('b', 'PC2')]), { ok: true, added: 2 });
  assert.deepEqual(sheets.map(s => s.name).sort(), ['Latest', 'Log', 'PC1', 'PC2', 'PC3', 'Status']);
  assert.equal(book.getSheetByName('Log').getLastRow(), 3);
  assert.match(book.getSheetByName('PC2').formula, /Log!B2:B="PC2"/);
  assert.equal(book.getSheetByName('Status').getLastRow(), 4);
  post([], KEY, ['PC1']);
  assert.equal(book.getSheetByName('Status').getLastRow(), 2);
});

test('a batch sent twice is stored once', () => {
  const { book, post } = setup();
  post([row('a'), row('b')]);
  assert.equal(post([row('a'), row('b'), row('c')]).added, 1);
  assert.equal(book.getSheetByName('Log').getLastRow(), 4);
});

test('refuses a wrong key', () => {
  const { sheets, post } = setup();
  assert.equal(post([row('a')], 'x').ok, false);
  assert.equal(sheets.length, 0);
});

test('log text never becomes a formula', () => {
  const { book, post } = setup();
  post([row('a', 'PC1', '=IMPORTXML("http://x")')]);
  assert.equal(book.getSheetByName('Log').cells['2,4'], '\'=IMPORTXML("http://x")');
});

test('grows past 1000 rows and starts a new Log when full', () => {
  const { book, post } = setup(1500);
  const rows = (from, n) => Array.from({ length: n }, (_, i) => row('r' + (from + i)));
  post(rows(0, 1200));
  const before = book.getSheetByName('PC1').notes['2,1'];
  assert.deepEqual(post(rows(1200, 500)), { ok: true, added: 500 });
  assert.equal(book.getSheetByName('Log').getLastRow(), 501);
  assert.equal(book.getSheetByName('Log to 2026-12-25 101500').getLastRow(), 1201);
  assert.notEqual(book.getSheetByName('PC1').notes['2,1'], before);
});
