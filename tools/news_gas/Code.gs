/**
 * Optional private standalone Apps Script. Keep the project and folder unshared.
 * installStockNews() polls once, then installs a five-minute clock if a feed
 * responded. stopStockNews() removes only this clock, retaining all data.
 * No broker, LLM, email, web app, article fetch or third-party upload.
 */
const NEWS_SOURCES = {
  fed: 'https://www.federalreserve.gov/feeds/press_monetary.xml',
  gdelt: 'https://data.gdeltproject.org/gdeltv3/gal/feed.rss'
};
// Local watchlist. Only GDELT headlines are filtered. Never sent to a provider.
const NEWS_WATCH = /\b(FOMC|Federal Reserve|Fed rate|tariffs?|earthquake|semiconductors?|profit warning|ceasefire|earnings|innovation|new technology|war|invasion|tsunami|flood|typhoon)\b|日銀|政策金利|業績予想|業績修正|半導体|地震|関税|停戦|戦争|決算|台風|新技術|新製品|津波|洪水/i;
const NEWS_LIMIT = 4 * 1024 * 1024;
const NEWS_FOLDER = 'stock_news_e_private';
const NEWS_META = 'id,name,mimeType,ownedByMe,shared,trashed,size,appProperties';

function requirePrivate_(f, mime) {
  if (!f || !f.id || !f.ownedByMe || f.shared !== false || f.trashed !== false ||
      f.mimeType !== mime || !f.appProperties || f.appProperties.stockNews !== 'v1') {
    throw new Error('Private, unshared, app-created Drive storage required');
  }
  return f;
}

function folder_(props) {
  const id = props.getProperty('news.folder.v1');
  const mimeType = 'application/vnd.google-apps.folder';
  const folder = requirePrivate_(id ? Drive.Files.get(id, {fields: NEWS_META}) :
    Drive.Files.create({name: NEWS_FOLDER, mimeType, appProperties: {stockNews: 'v1'}},
      null, {fields: NEWS_META}), mimeType);
  if (!id) props.setProperty('news.folder.v1', folder.id);
  return folder;
}

// Media download uses the Drive v3 endpoint. Never send credentials to a feed.
function readJournal_(file) {
  const res = UrlFetchApp.fetch('https://www.googleapis.com/drive/v3/files/' +
    encodeURIComponent(file.id) + '?alt=media', {
    headers: {Authorization: 'Bearer ' + ScriptApp.getOAuthToken()},
    timeoutSeconds: 6, followRedirects: false, muteHttpExceptions: true, validateHttpsCertificates: true
  });
  if (res.getResponseCode() !== 200 || res.getContent().length !== Number(file.size)) {
    throw new Error('Journal read failed');
  }
  return res.getContentText('UTF-8');
}

function journal_(folder, name) {
  const result = Drive.Files.list({
    q: "'" + folder.id + "' in parents and trashed=false and name='" + name + "'",
    fields: 'nextPageToken,incompleteSearch,files(' + NEWS_META + ')', pageSize: 2
  });
  const files = result.files || [];
  const mimeType = 'text/plain';
  if (result.nextPageToken || result.incompleteSearch || files.length > 1) throw new Error('Ambiguous journal');
  const file = files.length ? requirePrivate_(files[0], mimeType) : null;
  if (file && !(Number(file.size) <= NEWS_LIMIT)) throw new Error('Journal size limit');
  const text = file ? readJournal_(file) : '';
  if (text && !text.endsWith('\n')) throw new Error('Truncated journal');
  return {
    rows: text.trim() ? text.trim().split('\n').map(line => JSON.parse(line)) : [],
    append(rows) {
      if (!rows.length) return;
      const next = text + rows.map(row => JSON.stringify(row) + '\n').join('');
      const blob = Utilities.newBlob(next, mimeType, name);
      if (blob.getBytes().length > NEWS_LIMIT) throw new Error('Journal size limit');
      const saved = file ? Drive.Files.update({}, file.id, blob, {fields: NEWS_META}) :
        Drive.Files.create({name, mimeType, parents: [folder.id], appProperties: {stockNews: 'v1'}},
          blob, {fields: NEWS_META});
      requirePrivate_(saved, mimeType);
    }
  };
}

function published_(s) {
  // Dates without an explicit timezone or clock are not reliable event times.
  if (!s || !/\d:\d\d/.test(s) || !/(Z|UTC|GMT|[+-]\d{2}:?\d{2})$/i.test(s.trim())) return null;
  const value = Date.parse(s);
  return Number.isFinite(value) ? new Date(value).toISOString() : null;
}

function feedItems_(xml) {
  if (/<!DOCTYPE|<!ENTITY|\x00/i.test(xml)) throw new Error('Unsafe XML');
  const root = XmlService.parse(xml).getRootElement();
  const channel = root.getChild('channel');
  if (root.getName() !== 'rss' || !channel) throw new Error('RSS 2.0 required');
  return channel.getChildren('item').map(item => ({
    title: (item.getChildText('title') || '').trim().replace(/\s+/g, ' '),
    url: (item.getChildText('link') || '').trim(),
    published_at: published_(item.getChildText('pubDate'))
  }));
}

function newItems_(source, at, previous, items) {
  const latest = new Map(), seen = new Set(), rows = [];
  const version = x => JSON.stringify([x.url, x.title]);
  function remember(x) {
    seen.add(version(x));
    latest.set(x.url, x.id);
  }
  previous.forEach(remember);
  let rejected = 0, filtered = 0, duplicates = 0;
  for (const item of items) {
    if (!item.title || item.title.length > 4096 || item.url.length > 8192 ||
        !/^https?:\/\/[^\s/@?#]+(?:[/?#][^\s]*)?$/i.test(item.url)) {
      rejected++;
      continue;
    }
    if (source === 'gdelt' && !latest.has(item.url) && !NEWS_WATCH.test(item.title.normalize('NFKC'))) {
      filtered++;
      continue;
    }
    if (seen.has(version(item))) {
      duplicates++;
      continue;
    }
    const row = Object.assign({}, item, {
      id: Utilities.getUuid(), source, first_seen: at, supersedes: latest.get(item.url) || null
    });
    remember(row);
    rows.push(row);
  }
  if (rejected && rejected === items.length) throw new Error('No usable items');
  return {rows, rejected, filtered, duplicates};
}

function pollSource_(source, folder, props) {
  const previous = props.getProperty('news.last.' + source);
  const result = {source, status: 'error', new_count: 0, gap_seconds: null};
  const start = Date.now();
  let phase = 'fetch';
  try {
    const response = UrlFetchApp.fetch(NEWS_SOURCES[source], {
      timeoutSeconds: 6, followRedirects: false, muteHttpExceptions: true, validateHttpsCertificates: true
    });
    result.fetch_ms = Date.now() - start;
    result.http = response.getResponseCode();
    if (result.http !== 200) throw new Error('HTTP status');
    phase = 'size';
    const xml = response.getContentText('UTF-8');
    if (xml.length > NEWS_LIMIT || response.getContent().length > NEWS_LIMIT) throw new Error('Large feed');
    const version = source === 'gdelt' ? Utilities.base64Encode(
      Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256, xml, Utilities.Charset.UTF_8)) : '';
    const stamp = new Date().toISOString();
    if (previous && previous.slice(0, 10) === stamp.slice(0, 10) && version &&
        version === props.getProperty('news.gdelt.version')) {
      props.setProperty('news.last.' + source, stamp);
      return Object.assign(result, {status: 'ok', at: stamp, unchanged: true, parse_ms: 0,
        total_ms: Date.now() - start, gap_seconds: gapSeconds_(stamp, previous)});
    }
    phase = 'parse';
    const items = feedItems_(xml);
    if (!items.length) throw new Error('Empty feed');
    result.parse_ms = Date.now() - start - result.fetch_ms;
    const at = new Date().toISOString(), day = at.slice(0, 10);
    const yesterday = new Date(Date.parse(at) - 86400000).toISOString().slice(0, 10);
    result.at = at;
    phase = 'store';
    const file = journal_(folder, source === 'fed' ? 'stock_e_fed.jsonl' : 'stock_e_gdelt_' + day + '.jsonl');
    const prior = source === 'fed' ? [] : journal_(folder, 'stock_e_gdelt_' + yesterday + '.jsonl').rows;
    const data = newItems_(source, at, prior.concat(file.rows), items);
    file.append(data.rows);
    if (version) props.setProperty('news.gdelt.version', version);
    props.setProperty('news.last.' + source, at);
    Object.assign(result, {status: 'ok', new_count: data.rows.length,
      rejected: data.rejected, filtered: data.filtered, duplicates: data.duplicates});
  } catch (e) {
    result.error = phase; // Do not expose exception payloads or the contents of a feed.
  }
  result.total_ms = Date.now() - start;
  result.at = result.at || new Date().toISOString();
  result.gap_seconds = gapSeconds_(result.at, previous);
  return result;
}

function gapSeconds_(at, previous) {
  const elapsed = previous ? (Date.parse(at) - Date.parse(previous)) / 1000 : 0;
  return elapsed > 450 ? elapsed : null;
}

function runNews_(props) {
  const folder = folder_(props);
  const results = Object.keys(NEWS_SOURCES).map(k => pollSource_(k, folder, props));
  const day = new Date().toISOString().slice(0, 10);
  journal_(folder, 'stock_e_health_' + day + '.jsonl').append(results);
  console.log(JSON.stringify(results));
  return results;
}

function newsClock_() {
  return ScriptApp.getProjectTriggers().filter(t => t.getHandlerFunction() === 'pollStockNews');
}

function withNewsLock_(callback) {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) throw new Error('Collector busy');
  try { return callback(PropertiesService.getUserProperties()); }
  finally { lock.releaseLock(); }
}

function installStockNews() {
  withNewsLock_(props => {
    if (newsClock_().length) return;
    const results = runNews_(props);
    if (!results.some(r => r.status === 'ok')) throw new Error('No working feeds. Check health before retrying.');
    ScriptApp.newTrigger('pollStockNews').timeBased().everyMinutes(5).create();
  });
}

function pollStockNews() {
  withNewsLock_(props => runNews_(props));
}

function stopStockNews() {
  withNewsLock_(() => newsClock_().forEach(t => ScriptApp.deleteTrigger(t)));
}
