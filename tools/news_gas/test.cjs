// node tools/news_gas/test.cjs — offline Apps Script service doubles only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
let uid = 0, locked = false, timerMinutes = 0, http = 200, shared = false;
const files = new Map(), props = new Map(), triggered = ['unrelated'];
const owner = {getEmail: () => 'owner@example.invalid'};
const privateResource = {getOwner: () => owner, isTrashed: () => false,
  getEditors: () => [], getViewers: () => shared ? [owner] : [], getSharingAccess: () => 'PRIVATE'};
const folder = {...privateResource, getId: () => 'private-folder',
  getFilesByName(name) {
    let file = files.get(name);
    return {hasNext: () => !!file, next() { const v = file; file = null; return v; }};
  },
  createFile(name, text) {
    const file = {...privateResource, getSize: () => text.length, getMimeType: () => 'text/plain',
      getBlob: () => ({getDataAsString: () => text}), setContent(next) { text = next; }};
    files.set(name, file);
  }};
const mock = {
  console: {log() {}},
  Utilities: {getUuid: () => String(++uid), newBlob: s => ({getBytes: () => Buffer.from(s)})},
  Session: {getEffectiveUser: () => owner},
  MimeType: {PLAIN_TEXT: 'text/plain'},
  DriveApp: {Access: {PRIVATE: 'PRIVATE'}, createFolder: () => folder, getFolderById: () => folder},
  PropertiesService: {getUserProperties: () => ({getProperty: k => props.get(k), setProperty: (k,v) => props.set(k,v)})},
  LockService: {getScriptLock: () => ({tryLock: () => !locked && (locked = true), releaseLock: () => {locked = false;}})},
  ScriptApp: {
    getProjectTriggers: () => triggered.map(k => ({getHandlerFunction: () => k})),
    newTrigger(k) { return {timeBased() { return this; }, everyMinutes(m) { timerMinutes = m; return this; },
        create() { triggered.push(k); }}; },
    deleteTrigger(t) { triggered.splice(triggered.indexOf(t.getHandlerFunction()),1); }
  },
  UrlFetchApp: {fetch(url, options) {
    assert.ok(url.startsWith('https://')); assert.equal(options.followRedirects, false);
    return {getContent: () => [1], getContentText: () => 'mock', getResponseCode: () => http};
  }},
  XmlService: {parse: () => ({getRootElement: () => ({getName: () => 'rss', getChild: () => ({
    getChildren: () => [{getChildText(k) { return {title: 'FOMC statement', link:'https://example.org/feed'}[k]; }}]
  })})})}
};
vm.createContext(mock);
vm.runInContext(fs.readFileSync(path.join(__dirname, 'Code.gs'), 'utf8'), mock);
assert.equal(triggered.length,1);
assert.equal(mock.published_('2026-05-01'), null);
assert.equal(mock.published_('2026-05-01T12:00:00'), null);
assert.equal(mock.published_('Wed, 18 Dec 2024 14:00:00 -0500'), '2024-12-18T19:00:00.000Z');
assert.throws(() => mock.feedItems_('<!DOCTYPE rss>'));
const item = {title:'FOMC rate', url:'https://example.org/a', published_at:null};
const t = '2025-11-01T00:00:01.000Z';
const batch = mock.newItems_('gdelt', t, [], [item,item,{...item,url:'https://example.org/b',title:'Other'}]);
assert.equal(batch.rows.length,1);
assert.equal(batch.rows[0].first_seen,t);
assert.equal(batch.duplicates,1);
assert.equal(batch.filtered,1);
const correction = mock.newItems_('gdelt', t, batch.rows, [{...item,title:'withdrawn'}]);
assert.equal(correction.rows[0].supersedes, batch.rows[0].id);
http=503;
assert.throws(() => mock.installStockNews(),/No working feeds/);
assert.deepEqual(triggered,['unrelated']);
http=200;
mock.installStockNews();
mock.installStockNews();
assert.deepEqual(triggered,['unrelated','pollStockNews']);
assert.equal(timerMinutes,5);
props.set('news.last.fed',t);
mock.pollStockNews();
const fed = mock.journal_(folder,'stock_e_fed.jsonl').rows;
assert.equal(fed.length,1);
assert.equal(fed[0].published_at,null);
const health = Array.from(files.keys()).filter(s=>s.includes('health')).flatMap(n=>mock.journal_(folder,n).rows);
assert.equal(health.length,6);
assert.equal(health[0].status,'error');
assert.equal(health[2].new_count,1);
assert.ok(health[4].gap_seconds>450);
shared=true;
assert.throws(() => mock.pollStockNews(),/Private/);
mock.stopStockNews();
assert.deepEqual(triggered,['unrelated']);
assert.equal(locked,false);
assert.ok(files.has('stock_e_fed.jsonl'));
console.log('News GAS offline tests passed.');
