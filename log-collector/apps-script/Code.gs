// Receives records from the log collector and writes them to this Google Sheet.
// Use "Copy Google script" on the dashboard: it fills in the key for you.
var KEY = 'PASTE_KEY_HERE';
var LOG_COLS = ['Time', 'Machine', 'Code', 'Event', 'Signal', 'Value', 'State', 'Record ID'];
var STATUS_COLS = ['Machine', 'State', 'Last event time', 'Last event', 'Events today', 'Last new log data'];
var MAX_LOG_ROWS = 100000;
var TIME = 'yyyy-mm-dd hh:mm:ss';

function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    var req = JSON.parse(e.postData.contents);
    if (KEY.length < 32 || req.key !== KEY) throw new Error('Wrong key. Copy the script from the dashboard again and deploy a new version.');
    lock.waitLock(30000);
    var book = SpreadsheetApp.getActiveSpreadsheet();
    var added = addRecords_(book, req.rows);
    writeStatus_(book, req.status);
    makeViews_(book, req.status.machines.map(function (m) { return m[0]; }));
    SpreadsheetApp.flush();
    return reply_({ ok: true, added: added });
  } catch (err) {
    return reply_({ ok: false, error: err.message });
  } finally {
    lock.releaseLock();
  }
}

function reply_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

function addRecords_(book, rows) {
  var log = book.getSheetByName('Log') || newLog_(book);
  var used = log.getLastRow() - 1;
  if (!rows.length) return 0;
  // The collector sends a batch again when a reply got lost, so leave out what is already here.
  if (used > 0) {
    var known = {};
    log.getRange(2, LOG_COLS.length, used, 1).getValues().forEach(function (r) { known[r[0]] = true; });
    rows = rows.filter(function (r) { return !known[r[LOG_COLS.length - 1]]; });
    if (!rows.length) return 0;
  }
  if (used + rows.length > MAX_LOG_ROWS) {
    log.setName('Log to ' + Utilities.formatDate(new Date(), book.getSpreadsheetTimeZone(), 'yyyy-MM-dd HHmmss'));
    log = newLog_(book);
    used = 0;
  }
  var missing = used + 1 + rows.length - log.getMaxRows();
  if (missing > 0) log.insertRowsAfter(log.getMaxRows(), missing);
  var range = log.getRange(used + 2, 1, rows.length, LOG_COLS.length);
  range.setNumberFormats(rows.map(function () { return [TIME, '@', '@', '@', '@', 'General', '@', '@']; }));
  range.setValues(rows.map(function (r) { return r.map(safe_); }));
  return rows.length;
}

// Text from a log must never run as a formula.
function safe_(v) {
  return typeof v === 'string' && /^[=+']/.test(v) ? "'" + v : v === null ? '' : v;
}

function newLog_(book) {
  var log = book.insertSheet('Log');
  heading_(log, LOG_COLS);
  log.hideColumns(LOG_COLS.length);
  return log;
}

function heading_(sheet, cols) {
  // Unused columns count towards the size limit of a Google Sheet.
  var spare = sheet.getMaxColumns() - Math.max(cols.length, 8);
  if (spare > 0) sheet.deleteColumns(sheet.getMaxColumns() - spare + 1, spare);
  sheet.getRange(1, 1, 1, cols.length).setValues([cols]).setFontWeight('bold').setBackground('#2F5597').setFontColor('#FFFFFF');
  sheet.setFrozenRows(1);
  sheet.setColumnWidths(1, cols.length, 140);
  sheet.setColumnWidth(4, 320);
}

function writeStatus_(book, status) {
  var sheet = book.getSheetByName('Status');
  if (!sheet) {
    sheet = book.insertSheet('Status', 0);
    heading_(sheet, STATUS_COLS);
    sheet.getRange(1, 8).setValue('Collector last reported').setFontWeight('bold');
    sheet.setColumnWidth(8, 180);
  }
  var old = sheet.getLastRow() - 1;
  if (old > 0) sheet.getRange(2, 1, old, STATUS_COLS.length).clearContent();
  var range = sheet.getRange(2, 1, status.machines.length, STATUS_COLS.length);
  range.setNumberFormats(status.machines.map(function () { return ['@', '@', TIME, '@', '0', TIME]; }));
  range.setValues(status.machines.map(function (r) { return r.map(safe_); }));
  sheet.getRange(2, 8).setNumberFormat(TIME).setValue(status.updated);
}

// These tabs only show rows of the Log tab, newest first. Nothing is stored twice.
function makeViews_(book, machines) {
  var log = book.getSheetByName('Log'), id = String(log.getSheetId());
  view_(book, id, 'Latest', '=ARRAY_CONSTRAIN(SORT(Log!A2:G,1,FALSE),1000,7)');
  machines.forEach(function (name) {
    view_(book, id, name, '=IFERROR(ARRAY_CONSTRAIN(SORT(FILTER(Log!A2:G,Log!B2:B="' + name + '"),1,FALSE),5000,7),"No records yet")');
  });
}

function view_(book, logId, name, formula) {
  var sheet = book.getSheetByName(name);
  if (!sheet) {
    sheet = book.insertSheet(name);
    heading_(sheet, LOG_COLS.slice(0, 7));
    sheet.getRange('A2:A').setNumberFormat(TIME);
  }
  // A full Log tab is renamed and a new one started; the formula must then point to the new one.
  var cell = sheet.getRange('A2');
  if (cell.getNote() !== logId) cell.setFormula(formula).setNote(logId);
}
