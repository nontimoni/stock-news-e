// Run with node test.cjs. All services are offline mocks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const manifest = require('./appsscript.json');
assert.deepEqual(manifest.oauthScopes.map(x => x.replace('https://www.googleapis.com/auth/','')).sort(),
  ['drive.file','script.external_request','script.scriptapp']);
assert.deepEqual(manifest.dependencies.enabledAdvancedServices,
  [{userSymbol:'Drive',serviceId:'drive',version:'v3'}]);
let uid = 0, locked = false, timerMinutes = 0, http = 200, folder, mediaReads=0;
let truncated = false, failedRead = false, incomplete = false;
const files = new Map(), props = new Map(), triggered = ['unrelated'];
const drive = {
  get(id, options) {
    assert.equal(id, folder.id);
    assert.ok(options.fields.includes('ownedByMe'));
    return folder;
  },
  create(meta, blob, options) {
    assert.ok(options.fields.includes('shared'));
    const f = {...meta, id: 'id-' + (++uid), shared:false, trashed:false, ownedByMe:true};
    if (!blob) {
      assert.equal(meta.mimeType,'application/vnd.google-apps.folder');
      assert.equal(folder,undefined);
      assert.equal(meta.parents,undefined);
      return folder=f;
    }
    assert.equal(meta.parents[0],folder.id);
    assert.equal(files.has(meta.name),false);
    files.set(meta.name,f);
    return this.update({},f.id,blob,options);
  },
  update(meta, id, blob, options) {
    assert.ok(options.fields.includes('appProperties'));
    const f = Array.from(files.values()).find(k=>k.id===id);
    assert.equal(blob.mimeType, 'text/plain');
    assert.equal(f.shared,false);
    assert.equal(f.name,blob.name);
    return Object.assign(f,{text:blob.text,size:String(blob.getBytes().length)});
  },
  list({q,fields,pageSize}) {
    assert.equal(pageSize,2);
    assert.ok(fields.includes('appProperties'));
    assert.ok(q.startsWith("'" + folder.id + "' in parents and trashed=false and name='stock_e_"));
    const f=files.get(q.match(/name='([^']+)'/)[1]);
    return {files:f?[f]:[], incompleteSearch:incomplete};
  }
};
const mock = {
  console: {log() {}},
  Utilities: {base64Encode: b => b.toString('base64'), DigestAlgorithm:{SHA_256:'sha256'},
    Charset: {UTF_8:'utf8'}, computeDigest: (method,s) => require('node:crypto').createHash(method).update(s).digest(),
    getUuid: () => String(++uid), newBlob: (text,mimeType,name) => ({text,mimeType,name,getBytes: () => Buffer.from(text)})},
  Drive: {Files:drive},
  PropertiesService: {getUserProperties: () => ({getProperty: k => props.get(k), setProperty: (k,v) => props.set(k,v)})},
  LockService: {getScriptLock: () => ({tryLock: () => !locked && (locked = true), releaseLock: () => {locked = false;}})},
  ScriptApp: {
    getOAuthToken: () => 'SYNTHETIC',
    getProjectTriggers: () => triggered.map(k => ({getHandlerFunction: () => k})),
    newTrigger(k) { return {timeBased() { return this; }, everyMinutes(m) { timerMinutes = m; return this; },
        create() { triggered.push(k); }}; },
    deleteTrigger(t) { triggered.splice(triggered.indexOf(t.getHandlerFunction()),1); }
  },
  UrlFetchApp: {fetch(url, options) {
    assert.equal(options.followRedirects, false);
    assert.equal(options.timeoutSeconds,6);
    assert.equal(options.validateHttpsCertificates,true);
    if (url.startsWith('https://www.googleapis.com/drive/v3/files/')) {
      assert.equal(options.headers.Authorization, 'Bearer SYNTHETIC');
      const f=Array.from(files.values()).find(k=>url==='https://www.googleapis.com/drive/v3/files/'+k.id+'?alt=media');
      assert.equal(f.shared,false);
      mediaReads++;
      return {getContent: () => truncated ? [] : Buffer.from(f.text),getContentText: () => f.text,getResponseCode:()=>failedRead?403:200};
    }
    assert.equal(options.headers,undefined);
    assert.ok(['https://www.federalreserve.gov/feeds/press_monetary.xml','https://data.gdeltproject.org/gdeltv3/gal/feed.rss'].includes(url));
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
assert.equal(health[5].unchanged,true);
assert.equal(health[5].new_count,0);
assert.equal(health[5].parse_ms,0);
assert.equal(health[0].status,'error');
assert.equal(health[2].new_count,1);
assert.ok(health[2].total_ms >= health[2].fetch_ms + health[2].parse_ms);
const savedFetch = mock.UrlFetchApp.fetch;
mock.UrlFetchApp.fetch = (url,options) => {
  if (url.includes('gdeltproject.org')) throw new Error('feed timeout');
  return savedFetch(url,options);
};
mock.pollStockNews();
const afterTimeout = mock.journal_(folder,'stock_e_health_' + new Date().toISOString().slice(0,10) + '.jsonl').rows;
assert.equal(afterTimeout.at(-2).status,'ok');
assert.equal(afterTimeout.at(-1).status,'error');
assert.equal(afterTimeout.at(-1).error,'fetch');
mock.UrlFetchApp.fetch=savedFetch;
assert.ok(health[4].gap_seconds>450);
assert.equal(props.get('news.folder.v1'),folder.id);
const name='stock_e_fed.jsonl';
const file=files.get(name), saved=file.text, reads=mediaReads;
assert.ok(reads>0);
for (const [k,v] of [['shared',true],['trashed',true],['ownedByMe',false],['appProperties',{}],['mimeType','x']]) {
  for (const resource of [file,folder]) {
    const old=resource[k];resource[k]=v;
    if (resource===folder) assert.throws(()=>mock.pollStockNews(), /Private/);
    else assert.throws(()=>mock.journal_(folder,name), /Private/);
    resource[k]=old;
  }
}
incomplete=true;
assert.throws(()=>mock.journal_(folder,name),/Ambiguous/);
incomplete=false;
assert.equal(mediaReads, reads);
truncated=true;
assert.throws(()=>mock.journal_(folder,name),/Journal read failed/);
truncated=false;
failedRead=true;
assert.throws(()=>mock.journal_(folder,name),/Journal read failed/);
failedRead=false;
assert.equal(saved,file.text);
mock.journal_(folder,name).append([{title:'試験'}]);
assert.equal(mock.journal_(folder,name).rows[1].title,'試験');
mock.stopStockNews();
assert.deepEqual(triggered,['unrelated']);
assert.equal(locked,false);
assert.ok(files.has('stock_e_fed.jsonl'));
console.log('News GAS drive.file offline tests passed.');
