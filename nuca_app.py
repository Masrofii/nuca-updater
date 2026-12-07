#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NUCA Lands — local interactive comparison app (100% local, no AI, no API keys).

Run:  python nuca_app.py            -> serves http://localhost:8765 and opens your browser
      python nuca_app.py --update   -> refresh all zones from the site, then exit (for schedulers)
      python nuca_app.py --scrape 3585 -> refresh one zone, print result, exit
      python nuca_app.py --rollback 3585 -> restore the newest backup of a zone, then exit
      python nuca_app.py --history     -> print recent update history (JSON lines), then exit
      python nuca_app.py --version     -> print the app version, then exit

Update API (for an AI or any automation — see API.md): while the app runs,
GET /api/zones lists the zones, and POST /api/zones/<ID> with the header
X-API-Key: <token from api_token.txt> replaces a zone's plots with a fresh
available-plots set (validated, backed up, drop-guarded). POST /api/publish
then republishes the public link.

What it does:
- Scrapes lands.nuca.gov.eg zone pages directly (plain ASP.NET postbacks, stdlib only).
- Ranking/scoring is pure math done in the page's JavaScript — no AI involved.
- Add a new zone by pasting its ViewZone link in the bar at the top of the page.
- Maps: stitched from the site's official DeepZoom tiles. Needs Pillow ONLY when adding
  a brand-new zone's map (pip install Pillow). The 5 bundled zones' maps are included.
Data lives next to this file: zones.json (registry), data/zone<ID>.csv, maps/.
"""
import os, re, sys, csv, io, json, math, time, hashlib, tempfile, threading, urllib.request, urllib.parse, urllib.error, http.cookiejar
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
__version__ = "1.3.0"
SITE = "https://lands.nuca.gov.eg"
UA = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}

def _env_int(name, default):
    try: return int(os.environ.get(name, '') or default)
    except (TypeError, ValueError): return default

# Central configuration — every value can be overridden with an environment
# variable (see .env.example / README). No secrets live in code: the Vercel
# token comes from the VERCEL_TOKEN env var or vercel_token.txt, never here.
CONFIG = {
    'bind': os.environ.get('NUCA_BIND', '127.0.0.1'),
    'port': _env_int('NUCA_PORT', 8765),
    'page_timeout': _env_int('NUCA_PAGE_TIMEOUT', 120),
    'http_retries': _env_int('NUCA_HTTP_RETRIES', 3),
    'backup_keep': _env_int('NUCA_BACKUP_KEEP', 10),
    'lock_stale_min': _env_int('NUCA_LOCK_STALE_MIN', 120),
    'history_keep': _env_int('NUCA_HISTORY_KEEP', 200),
    'log_max_bytes': _env_int('NUCA_LOG_MAX_BYTES', 2_000_000),
}
PORT = CONFIG['port']
LOG = []
LOCK = threading.Lock()
RUNNING = {"active": False}
LAST_RUN = {"started": None, "finished": None, "ok": None, "summary": ""}
LAST_OK = {"finished": None}   # last SUCCESSFUL job finish (kept separate from attempts)
JOB = {"cancel": False, "progress": None}  # cooperative cancel + live progress for the UI

# ---------------- logging ----------------
_LOG_FILE = None
_LOG_BYTES = 0
def _log_path(): return os.path.join(BASE, 'logs', 'app.log')
def _log_file():
    global _LOG_FILE, _LOG_BYTES
    if _LOG_FILE is None:
        try:
            os.makedirs(os.path.join(BASE, 'logs'), exist_ok=True)
            _LOG_BYTES = os.path.getsize(_log_path()) if os.path.exists(_log_path()) else 0
            _LOG_FILE = open(_log_path(), 'a', encoding='utf-8')
        except Exception:
            _LOG_FILE = False
    return _LOG_FILE or None

def _rotate_log():
    """Keep app.log bounded: at NUCA_LOG_MAX_BYTES, shift .log -> .log.1 -> .log.2
    (older files dropped). Called from log() when the size cap is crossed."""
    global _LOG_FILE, _LOG_BYTES
    try:
        if _LOG_FILE: _LOG_FILE.close()
    except Exception: pass
    _LOG_FILE = None
    p = _log_path()
    try:
        if os.path.exists(p + '.2'): os.remove(p + '.2')
        if os.path.exists(p + '.1'): os.replace(p + '.1', p + '.2')
        if os.path.exists(p): os.replace(p, p + '.1')
    except OSError: pass
    _LOG_BYTES = 0
    _log_file()

def log(msg, level='INFO'):
    global _LOG_BYTES
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{level}] {msg}"
    LOG.append(line); print(line, flush=True)
    del LOG[:-60]
    f = _log_file()
    if f:
        try:
            f.write(line + "\n"); f.flush()
            _LOG_BYTES += len(line.encode('utf-8')) + 1
            if _LOG_BYTES > CONFIG['log_max_bytes']: _rotate_log()
        except Exception: pass

# ---------------- platform utilities ----------------
def atomic_write(path, data):
    """Write str/bytes atomically (temp file in the same folder + os.replace),
    so a crash or power cut mid-write can never corrupt the existing file."""
    if isinstance(data, str): data = data.encode('utf-8')
    d = os.path.dirname(path) or '.'
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix='.tmp-', suffix='.part')
    try:
        with os.fdopen(fd, 'wb') as f: f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise

def _lock_path(): return os.path.join(BASE, '.nuca.lock')
def acquire_job_lock():
    """Cross-process lock: a scheduled update and a manual one (or two clicks)
    can never run at the same time. A lock older than CONFIG['lock_stale_min']
    minutes is treated as abandoned (crashed job) and taken over."""
    try:
        fd = os.open(_lock_path(), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()} {time.time():.0f}".encode()); os.close(fd)
        return True
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(_lock_path()) > CONFIG['lock_stale_min'] * 60:
                os.remove(_lock_path()); return acquire_job_lock()
        except OSError: pass
        return False
def release_job_lock():
    try: os.remove(_lock_path())
    except OSError: pass

def append_history(record):
    path = os.path.join(BASE, 'history.json')
    hist = []
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as f: hist = json.load(f)
        except Exception: hist = []
    hist.append(record)
    try: atomic_write(path, json.dumps(hist[-CONFIG['history_keep']:], ensure_ascii=False, indent=1))
    except Exception as e: log(f"history write failed: {e}", 'WARN')
def read_history(n=20):
    path = os.path.join(BASE, 'history.json')
    if not os.path.exists(path): return []
    try:
        with open(path, encoding='utf-8') as f: return json.load(f)[-n:]
    except Exception: return []

# ---------------- scraping ----------------
def _retryable(e):
    """Only transient failures deserve a retry: timeouts, connection/DNS
    errors, HTTP 408/429 and 5xx. A 403/404 from the site will not fix itself
    by asking again — fail fast instead of hammering the source."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code in (408, 429, 500, 502, 503, 504)
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError, OSError))

def new_opener():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [('User-Agent', UA['User-Agent'])]
    return op

def hidden_fields(html):
    out = {}
    for m in re.finditer(r'<input[^>]+type="hidden"[^>]*>', html):
        tag = m.group(0)
        name = re.search(r'name="([^"]+)"', tag); val = re.search(r'value="([^"]*)"', tag)
        if name: out[name.group(1)] = val.group(1) if val else ''
    return out

def parse_rows(html):
    m = re.search(r'id="MainContent_grdPlots".*?</table>', html, re.S)
    if not m: return []
    out = []
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', m.group(0), re.S):
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)
        if len(tds) < 11: continue
        c = [re.sub(r'<[^>]+>', '', t).replace('&nbsp;', ' ').strip() for t in tds[:11]]
        try:
            out.append(dict(sq=c[0], plot=int(c[1]), area=float(c[2].replace(',', '')),
                            base=int(c[3]), corner=int(c[4]), garden=int(c[5]), sea=int(c[6]),
                            total_meter=int(c[7]), total_price=float(c[8].replace(',', '')),
                            down=float(c[9].replace(',', '')), available=1, prebooked=1 if 'حجز مبدئى' in c[10] else 0))
        except ValueError:
            continue
    return out

def validate(rows):
    """Check totals; auto-fix the known site quirk (distinction misread while total = base-only price)."""
    fixed = warned = 0
    for r in rows:
        ok = (abs(r['area'] * r['total_meter'] - r['total_price']) <= 0.6
              and abs(r['total_price'] / 4 - r['down']) <= 0.6
              and r['base'] + r['corner'] + r['garden'] + r['sea'] == r['total_meter'])
        if not ok and abs(r['area'] * r['base'] - r['total_price']) <= 0.6:
            r['corner'] = r['garden'] = r['sea'] = 0; r['total_meter'] = r['base']; fixed += 1; ok = True
        if not ok: warned += 1
    return fixed, warned

def scrape_zone(url, progress=None):
    state = {}
    def fresh_session():
        op = new_opener()
        def fetch(data=None):
            req = urllib.request.Request(url, data=data)
            with op.open(req, timeout=CONFIG['page_timeout']) as resp:
                return resp.read().decode('utf-8', 'replace')
        last = None
        for attempt in range(4):
            try:
                html = fetch(); break
            except Exception as e:
                last = e
                if not _retryable(e):
                    log(f"  initial load failed with a non-retryable error: {e}")
                    raise
                log(f"  initial load attempt {attempt+1} failed: {e}"); time.sleep(6)
        else:
            raise last
        state['fetch'] = fetch; state['html'] = html
        return html
    meta_html = fresh_session()
    seen = {}
    for r in parse_rows(meta_html): seen[r['plot']] = r
    complete = True
    page = 2
    while page <= 80:
        html, ok = None, False
        for attempt in range(4):
            try:
                fields = hidden_fields(state['html'])
                fields['__EVENTTARGET'] = 'ctl00$MainContent$grdPlots'
                fields['__EVENTARGUMENT'] = f'Page${page}'
                html = state['fetch'](urllib.parse.urlencode(fields).encode())
                ok = True; break
            except Exception as e:
                if not _retryable(e):
                    log(f"  page {page} failed with a non-retryable error: {e}")
                    break
                log(f"  page {page} attempt {attempt+1} failed: {e}")
                time.sleep(4)
                if attempt == 1:  # rebuild the session and re-walk to the current page
                    try:
                        fresh_session()
                        for p in range(2, page):
                            f2 = hidden_fields(state['html'])
                            f2['__EVENTTARGET'] = 'ctl00$MainContent$grdPlots'
                            f2['__EVENTARGUMENT'] = f'Page${p}'
                            state['html'] = state['fetch'](urllib.parse.urlencode(f2).encode())
                    except Exception as e2:
                        log(f"  session rebuild failed: {e2}")
        if not ok:
            log(f"  page {page}: giving up after retries — stopping with {len(seen)} plots", 'WARN')
            complete = False
            break
        state['html'] = html
        new = [r for r in parse_rows(html) if r['plot'] not in seen]
        if not new: break
        for r in new: seen[r['plot']] = r
        if progress: progress(page, len(seen))
        page += 1
        time.sleep(1)
    if page > 80: complete = False  # hit the page cap while rows were still coming
    rows = sorted(seen.values(), key=lambda r: r['plot'])
    fixed, warned = validate(rows)
    return rows, meta_html, fixed, warned, complete

def zone_meta(meta_html, rows, url):
    zid = int(re.search(r'ID=(\d+)', url).group(1))
    sq = max((r['sq'] for r in rows), key=lambda s: sum(1 for r in rows if r['sq'] == s)) if rows else ''
    title = ''
    m = re.search(r'<title>(.*?)</title>', meta_html, re.S)
    if m: title = re.sub(r'<[^>]+>', '', m.group(1)).strip()
    name = title if ('منطقة' in title or 'مجاورة' in title) else (sq or f'منطقة {zid}')
    base = rows[0]['base'] if rows else 0
    egp = None
    m = re.search(r'سعر المتر[^<]{0,40}?([\d,]{3,})\s*ج', meta_html)
    if m: egp = int(m.group(1).replace(',', ''))
    if not egp: egp = round(base * 51.5)  # fallback estimate — editable in zones.json
    ts = ''
    m = re.search(r'TileSource\s*=\s*["\']([^"\']+)["\']', meta_html)
    if m: ts = m.group(1)
    return zid, name, sq, egp, ts

def stitch_map(zid, tilesource_rel, page_url=None):
    """Download official DeepZoom tiles and stitch. Needs Pillow."""
    try:
        from PIL import Image
    except ImportError:
        log("  Pillow not installed — skipping map (run: pip install Pillow). Data still saved.")
        return False
    rel = tilesource_rel.strip()
    if rel.startswith('http'):
        xml_url = rel
    elif 'Images/' in rel:  # relative path like ../Images/DataImages/... or /Images/...
        xml_url = urllib.parse.urljoin(page_url or (SITE + '/ar/ViewZone.aspx'), rel)
    else:  # bare path like Aug26/NOctober/omrany1/GeneratedImages/dzc_output.xml
        xml_url = f"{SITE}/Images/DataImages/{rel}"
    with urllib.request.urlopen(urllib.request.Request(xml_url, headers=UA), timeout=60) as r:
        xml = r.read().decode('utf-8', 'replace')
    W = int(re.search(r'Width="(\d+)"', xml).group(1)); H = int(re.search(r'Height="(\d+)"', xml).group(1))
    TS = int(re.search(r'TileSize="(\d+)"', xml).group(1))
    maxlevel = math.ceil(math.log2(max(W, H)))
    level = maxlevel  # full resolution — quality first
    w, h = W, H
    folder = xml_url[:-4] + '_files'
    cols, rows_n = math.ceil(w / TS), math.ceil(h / TS)
    def get_tile(xy):
        x, y = xy
        u = f"{folder}/{level}/{x}_{y}.jpg"
        for _ in range(2):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=40) as r:
                    data = r.read()
                p = os.path.join(BASE, f"_tile_{zid}_{x}_{y}.jpg")
                open(p, 'wb').write(data); return p, x, y
            except Exception: time.sleep(1)
        return None, x, y
    img = Image.new("RGB", (w, h))
    with ThreadPoolExecutor(max_workers=8) as ex:
        for p, x, y in ex.map(get_tile, [(x, y) for y in range(rows_n) for x in range(cols)]):
            if p:
                try:
                    t = Image.open(p); t.load()
                    img.paste(t, (x * TS - (1 if x > 0 else 0), y * TS - (1 if y > 0 else 0)))
                except Exception: pass
                os.remove(p)
    full = os.path.join(BASE, 'maps', f'zone_{zid}_map.jpg')
    img.crop((0, 0, w, h)).save(full, quality=90, optimize=True)
    web = img
    if w > 2600:
        web = img.resize((2600, round(h * 2600 / w)), Image.LANCZOS)
    out = os.path.join(BASE, 'maps', f'zone_{zid}_map_web.jpg')
    web.save(out, quality=88, optimize=True)
    log(f"  map stitched at full resolution -> {out}")
    return True

# ---------------- data store ----------------
def load_registry():
    with open(os.path.join(BASE, 'zones.json'), encoding='utf-8') as f: return json.load(f)
CSV_FIELDS = ["plot", "area", "base", "corner", "garden", "sea", "total_meter", "total_price", "down", "available", "prebooked"]
def save_registry(reg):
    atomic_write(os.path.join(BASE, 'zones.json'), json.dumps(reg, ensure_ascii=False, indent=1))
def save_csv(zid, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS)
    w.writeheader()
    for r in rows: w.writerow({k: r[k] for k in CSV_FIELDS})
    atomic_write(os.path.join(BASE, 'data', f'zone{zid}.csv'), buf.getvalue())
def read_csv_rows(zid):
    """Saved CSV rows in scrape-row shape (for diffing); [] when none/corrupt."""
    path = os.path.join(BASE, 'data', f'zone{zid}.csv')
    if not os.path.exists(path): return []
    out = []
    try:
        with open(path, encoding='utf-8') as f:
            for r in csv.DictReader(f):
                try:
                    out.append(dict(plot=int(r['plot']), area=float(r['area']), base=int(r['base']),
                                    corner=int(r['corner']), garden=int(r['garden']), sea=int(r['sea']),
                                    total_meter=int(r['total_meter']), total_price=float(r['total_price']),
                                    down=float(r['down']), available=int(r['available']),
                                    prebooked=int(r.get('prebooked') or 0)))
                except (ValueError, KeyError, TypeError): continue
    except Exception: return []
    return out
def _rowkey(r):
    return (r['area'], r['base'], r['corner'], r['garden'], r['sea'], r['total_meter'],
            r['total_price'], r['down'], r['available'], r['prebooked'])
def diff_rows(old, new):
    """Change detection between the saved rows and a fresh scrape."""
    o = {r['plot']: r for r in old}; n = {r['plot']: r for r in new}
    return {'added': sorted(set(n) - set(o)), 'removed': sorted(set(o) - set(n)),
            'changed': sorted(p for p in n if p in o and _rowkey(n[p]) != _rowkey(o[p]))}
def backup_csv(zid):
    """Snapshot the current CSV into backups/<zid>/<timestamp>.csv (rotation:
    keeps the newest CONFIG['backup_keep']). Returns the backup path or None."""
    src = os.path.join(BASE, 'data', f'zone{zid}.csv')
    if not os.path.exists(src): return None
    bdir = os.path.join(BASE, 'backups', str(zid)); os.makedirs(bdir, exist_ok=True)
    dst = os.path.join(bdir, time.strftime('%Y%m%d-%H%M%S') + '.csv')
    with open(src, 'rb') as f: atomic_write(dst, f.read())
    names = sorted(os.listdir(bdir))
    for old_name in names[:-CONFIG['backup_keep']] if len(names) > CONFIG['backup_keep'] else []:
        try: os.remove(os.path.join(bdir, old_name))
        except OSError: pass
    return dst
def rollback_zone(zid):
    """Restore the newest backup of a zone. Returns the backup name or None."""
    bdir = os.path.join(BASE, 'backups', str(zid))
    if not os.path.isdir(bdir): return None
    names = sorted(n for n in os.listdir(bdir) if n.endswith('.csv'))
    if not names: return None
    with open(os.path.join(bdir, names[-1]), 'rb') as f: data = f.read()
    atomic_write(os.path.join(BASE, 'data', f'zone{zid}.csv'), data)
    return names[-1]
def load_csv(zid):
    path = os.path.join(BASE, 'data', f'zone{zid}.csv')
    if not os.path.exists(path): return []
    zd = {}
    _dp = os.path.join(BASE, 'dirs.json')
    if os.path.exists(_dp):
        try:
            with open(_dp, encoding='utf-8') as _f: zd = json.load(_f).get(str(zid), {})
        except Exception: zd = {}
    dmap = zd.get('dirs', {}); favs = set(zd.get('fav', []))
    out = []
    with open(path, encoding='utf-8') as f:
        for r in csv.DictReader(f):
            out.append({"plot": int(r['plot']), "area": float(r['area']), "base": int(r['base']),
                        "corner": int(r['corner']), "garden": int(r['garden']), "sea": int(r['sea']),
                        "meter": int(r['total_meter']), "price": float(r['total_price']),
                        "down": float(r['down']), "avail": int(r['available']) == 1, "pre": int(r.get('prebooked') or 0) == 1})
            d = dmap.get(r['plot'])
            if d and d != 'UNK': out[-1]["dir"] = d
            if int(r['plot']) in favs: out[-1]["fav"] = 1
    return out

def refresh_zone(z, dry=False):
    zid = z['id']
    rec = {'ts': datetime.now(KSA).isoformat(timespec='seconds'), 'kind': 'refresh',
           'zone': zid, 'status': 'failed', 'old': None, 'new': None}
    log(f"Zone {zid}: fetching {z['url']} ..." + (" (dry run — nothing will be saved)" if dry else ""))
    try:
        rows, _meta, fixed, warned, complete = scrape_zone(z['url'], lambda p, n: log(f"  page {p}: {n} plots so far"))
    except Exception as e:
        log(f"Zone {zid}: fetch failed ({e}) — kept old data.", 'ERROR')
        rec['error'] = str(e); append_history(rec); return False
    if not rows:
        log(f"Zone {zid}: NO rows — kept old data.", 'ERROR')
        rec['error'] = 'no rows'; append_history(rec); return False
    if not complete:
        # A partial scrape must NEVER overwrite good data (a truncated save is
        # exactly how zones got corrupted before). Old CSV stays untouched.
        log(f"Zone {zid}: scrape INCOMPLETE ({len(rows)} plots before the site stopped answering) — kept old data. Re-run to retry.", 'ERROR')
        rec['error'] = 'incomplete scrape'; rec['new'] = len(rows); append_history(rec); return False
    if len({r['plot'] for r in rows}) != len(rows):
        log(f"Zone {zid}: duplicate plot rows in scrape — kept old data.", 'ERROR')
        rec['error'] = 'duplicate rows'; append_history(rec); return False
    old = read_csv_rows(zid)
    rec['old'] = len(old); rec['new'] = len(rows)
    d = diff_rows(old, rows)
    rec.update({'added': d['added'], 'removed': d['removed'], 'changed': d['changed'],
                'preOld': sum(r['prebooked'] for r in old), 'preNew': sum(r['prebooked'] for r in rows)})
    if old and len(rows) < len(old) * 0.5:
        log(f"Zone {zid}: WARNING — plot count dropped {len(old)} -> {len(rows)} (>50%). The scrape completed cleanly so it is saved; see history.json if this looks wrong.", 'WARN')
    if not d['added'] and not d['removed'] and not d['changed']:
        if not dry:
            rec['status'] = 'unchanged'; append_history(rec)
        log(f"Zone {zid}: {len(rows)} plots — no changes, file left untouched.")
        return True
    if dry:
        # Preview only: report what WOULD change; never touch the CSV, the
        # backups or the history.
        log(f"Zone {zid}: DRY RUN — would update to {len(rows)} plots "
            f"(+{len(d['added'])} new, -{len(d['removed'])} removed, {len(d['changed'])} changed). Nothing saved.")
        return True
    backup_csv(zid)
    save_csv(zid, rows)
    rec['status'] = 'updated'; append_history(rec)
    log(f"Zone {zid}: {len(rows)} plots (+{len(d['added'])} new, -{len(d['removed'])} removed, {len(d['changed'])} changed), "
        f"{rec['preNew']} with a preliminary booking"
        + (f", {fixed} quirk-fixed" if fixed else "") + (f", {warned} rows failed validation (kept as-is)" if warned else ""))
    return True

def default_eval(reg, city):
    keys = ['services', 'prestige', 'resale', 'build', 'location', 'transport', 'goods', 'climate']
    pool = [z for z in reg if z.get('city') == city and z.get('eval')] or [z for z in reg if z.get('eval')]
    if not pool: return {k: 0 for k in keys}
    return {k: round(sum(z['eval'][k] for z in pool) / len(pool) * 2) / 2 for k in keys}

def valid_zone_url(url):
    """Only real NUCA zone links are fetched: https, the official host, the
    ViewZone page and a numeric ID. Anything else is rejected before any
    network request is made."""
    try:
        u = urllib.parse.urlparse(url or '')
        if u.scheme != 'https' or u.hostname != 'lands.nuca.gov.eg': return False
        if not u.path.lower().endswith('/viewzone.aspx'): return False
        return any(v.isdigit() for v in urllib.parse.parse_qs(u.query).get('ID', []))
    except Exception: return False

def add_zone(url):
    if not valid_zone_url(url):
        log("Not a valid NUCA ViewZone link (https://lands.nuca.gov.eg/.../ViewZone.aspx?ID=...) — nothing added.", 'WARN'); return False
    reg = load_registry()
    zid = int(re.search(r'ID=(\d+)', url).group(1))
    if any(z['id'] == zid for z in reg): log(f"Zone {zid} already exists."); return False
    log(f"Adding zone {zid}: fetching ...")
    rows, meta_html, fixed, warned, complete = scrape_zone(url, lambda p, n: log(f"  page {p}: {n} plots so far"))
    if not rows: log("No rows found — zone not added."); return False
    if not complete: log("Scrape incomplete — zone not added (nothing was saved). Re-run to retry.", 'ERROR'); return False
    _zid, name, sq, egp, ts = zone_meta(meta_html, rows, url)
    city = 'مدينة سفنكس الجديدة' if 'NSphinex' in ts else 'مدينة أكتوبر الجديدة' if 'NOctober' in ts else 'مدينة أخرى'
    save_csv(zid, rows)
    if ts:
        try: stitch_map(zid, ts, url)
        except Exception as e: log(f"  map stitch failed ({e}) — zone added without a map.")
    else: log("  no map TileSource found on page — zone added without a map.")
    z = {"id": zid, "name": name, "short": sq or name, "city": city, "egpMeter": egp, "url": url,
         "mapNote": "خريطة رسمية من موقع الهيئة (بلاطات DeepZoom) — تُحدّث يدوياً عند تغيّرها.",
         "eval": default_eval(reg, city)}
    reg.append(z); save_registry(reg)
    log(f"Zone {zid} added: {name} ({city}) — {len(rows)} plots, {sum(r['prebooked'] for r in rows)} with a preliminary booking. "
        f"City scores are the {city} average for now — edit zones.json to refine.")
    return True

def update_zones(targets, dry=False):
    """The one update engine used by the UI, the CLI and schedulers: refresh
    each zone in order, tracking live progress and honouring a cooperative
    cancel request between zones. Returns (succeeded, total)."""
    ok = 0
    for i, z in enumerate(targets):
        if JOB['cancel']:
            log(f"Update cancelled by request — {ok}/{len(targets)} zones done; the rest keep their previous data.", 'WARN')
            break
        JOB['progress'] = {'zone': z['id'], 'index': i + 1, 'total': len(targets),
                           'dry': dry, 'stage': 'fetching'}
        if refresh_zone(z, dry=dry): ok += 1
    JOB['progress'] = None
    return ok, len(targets)

def run_job(fn, label='job'):
    if RUNNING["active"] or not acquire_job_lock():
        log("A job is already running — this request was skipped.", 'WARN'); return False
    def work():
        with LOCK:
            RUNNING["active"] = True
            JOB['cancel'] = False; JOB['progress'] = None
            LAST_RUN.update({'started': datetime.now(KSA).isoformat(timespec='seconds'),
                             'finished': None, 'ok': None, 'summary': label})
            try:
                fn(); LAST_RUN['ok'] = True
            except Exception as e:
                log(f"ERROR: {e}", 'ERROR'); LAST_RUN['ok'] = False; LAST_RUN['summary'] = f"{label}: {e}"
            LAST_RUN['finished'] = datetime.now(KSA).isoformat(timespec='seconds')
            if LAST_RUN['ok']: LAST_OK['finished'] = LAST_RUN['finished']
            RUNNING["active"] = False
            release_job_lock()
            log("Done. Reload the page to see fresh data.")
    threading.Thread(target=work, daemon=True).start()
    return True

# ---------------- web app ----------------
ADMIN_BAR = """
<div style="background:#10222e;color:#fff;padding:10px 14px;font-family:'Segoe UI',Tahoma,sans-serif">
 <div style="max-width:1240px;margin:0 auto;display:flex;gap:8px;flex-wrap:wrap;align-items:center">
  <b style="font-size:13.5px">🖥️ نسختك المحلية</b>
  <button onclick="if(confirm('تحديث كل المناطق من الموقع الآن؟'))api('/api/update',{})" style="border:0;border-radius:9px;padding:8px 13px;font-weight:700;cursor:pointer;background:#0e7c66;color:#fff;font-family:inherit">🔄 تحديث كل المناطق من الموقع</button>
  <input id="addUrl" placeholder="الصق رابط منطقة جديدة ViewZone.aspx?ID=..." style="flex:1;min-width:230px;padding:8px 11px;border-radius:9px;border:1px solid #33505f;background:#fff;color:#10222e;font-family:inherit">
  <button onclick="api('/api/add',{url:document.getElementById('addUrl').value})" style="border:0;border-radius:9px;padding:8px 13px;font-weight:700;cursor:pointer;background:#b45309;color:#fff;font-family:inherit">➕ إضافة منطقة</button>
  <button onclick="if(confirm('نشر النسخة الحالية على الرابط العام؟'))api('/api/publish',{})" style="border:0;border-radius:9px;padding:8px 13px;font-weight:700;cursor:pointer;background:#2563eb;color:#fff;font-family:inherit">☁️ نشر على Vercel</button>
  <button onclick="if(confirm('تحديث تجريبي؟ هيجيب البيانات ويقارنها ويقولك إيه اللي كان هيتغير — من غير ما يحفظ أي حاجة.'))api('/api/update',{dry:true})" style="border:0;border-radius:9px;padding:8px 13px;font-weight:700;cursor:pointer;background:#475569;color:#fff;font-family:inherit">🧪 تحديث تجريبي</button>
  <button id="cancelBtn" onclick="api('/api/cancel',{})" style="border:0;border-radius:9px;padding:8px 13px;font-weight:700;cursor:pointer;background:#dc2626;color:#fff;font-family:inherit;display:none">⛔ إيقاف</button>
  <button onclick="toggleHist()" style="border:0;border-radius:9px;padding:8px 13px;font-weight:700;cursor:pointer;background:#0f766e;color:#fff;font-family:inherit">📜 سجل التغييرات</button>
  <span id="jobstate" style="font-size:12px;opacity:.85"></span>
  <span id="cfgline" style="font-size:11px;opacity:.6"></span>
 </div>
 <pre id="joblog" style="max-width:1240px;margin:8px auto 0;font-size:11.5px;line-height:1.7;white-space:pre-wrap;display:none;background:rgba(255,255,255,.06);border-radius:9px;padding:8px 11px;max-height:150px;overflow:auto"></pre>
 <pre id="histbox" style="max-width:1240px;margin:8px auto 0;font-size:11.5px;line-height:1.8;white-space:pre-wrap;display:none;background:rgba(255,255,255,.06);border-radius:9px;padding:8px 11px;max-height:180px;overflow:auto"></pre>
</div>
<script>
async function api(path, body){
  await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  poll();
}
async function toggleHist(){
  const hb = document.getElementById('histbox');
  if(hb.style.display === 'block'){ hb.style.display = 'none'; return; }
  const r = await fetch('/api/history'); const h = await r.json();
  hb.textContent = h.length ? h.slice().reverse().map(x =>
    `${(x.ts||'').replace('T',' ').slice(0,16)} • منطقة ${x.zone} • ${x.status}` +
    (x.old != null ? ` • ${x.old} ← ${x.new} قطعة` : '') +
    (x.added ? ` • +${x.added.length} جديدة` : '') + (x.removed ? ` • -${x.removed.length} اتشالت` : '') +
    (x.error ? ` • ${x.error}` : '')).join('\\n') : 'لا يوجد سجل تغييرات بعد.';
  hb.style.display = 'block';
}
let cfgShown = false;
async function poll(){
  const r = await fetch('/api/status'); const s = await r.json();
  const st = document.getElementById('jobstate'), lg = document.getElementById('joblog');
  document.getElementById('cancelBtn').style.display = s.active ? '' : 'none';
  if(!cfgShown && s.config){ cfgShown = true;
    document.getElementById('cfgline').textContent =
      `v${s.version} • منفذ ${s.config.port} • محاولات ${s.config.http_retries} • نسخ احتياطية ${s.config.backup_keep} • سجل ${s.config.history_keep}`; }
  if(s.active && s.progress) st.textContent = `⏳ جارٍ العمل — منطقة ${s.progress.zone} (${s.progress.index} من ${s.progress.total})${s.progress.dry ? ' — تجريبي' : ''}...`;
  else if(s.active) st.textContent = '⏳ جارٍ العمل...';
  else if(s.lastRun && s.lastRun.finished) st.textContent = (s.lastRun.ok ? '✅ آخر مهمة نجحت: ' : '❌ آخر مهمة فشلت: ') + s.lastRun.finished.replace('T',' ').slice(0,16)
    + (s.lastOk && s.lastOk.finished && s.lastOk.finished !== s.lastRun.finished ? ' • آخر نجاح: ' + s.lastOk.finished.replace('T',' ').slice(0,16) : '');
  else st.textContent = '✅ جاهز';
  if(s.log.length){ lg.style.display='block'; lg.textContent = s.log.join('\\n'); lg.scrollTop = lg.scrollHeight; }
  if(s.active) setTimeout(poll, 1500);
}
poll();
</script>
"""


from datetime import datetime, timezone, timedelta
KSA = timezone(timedelta(hours=3))
AR_M = ['يناير','فبراير','مارس','أبريل','مايو','يونيو','يوليو','أغسطس','سبتمبر','أكتوبر','نوفمبر','ديسمبر']
AR_D = ['الاثنين','الثلاثاء','الأربعاء','الخميس','الجمعة','السبت','الأحد']
def fmt_ar(dt):
    h = dt.strftime('%I:%M').lstrip('0') or '12'
    return f"{AR_D[dt.weekday()]} {dt.day} {AR_M[dt.month-1]} {dt.year} — {h} {'ص' if dt.hour < 12 else 'م'}"
def gen_meta(pub):
    import glob as _g
    zts = {}
    for p in _g.glob(os.path.join(BASE, 'data', 'zone*.csv')):
        zts[os.path.basename(p)[4:-4]] = int(os.path.getmtime(p))
    newest = max(zts.values()) if zts else None
    oldest = min(zts.values()) if zts else None
    return {"data": fmt_ar(datetime.fromtimestamp(newest, KSA)) if newest else '—',
            "staleDate": fmt_ar(datetime.fromtimestamp(oldest, KSA)) if oldest else None,
            "zts": zts, "pub": pub}
def last_publish_str():
    p = os.path.join(BASE, 'last_publish.txt')
    if os.path.exists(p):
        try: return fmt_ar(datetime.fromisoformat(open(p, encoding='utf-8').read().strip()))
        except Exception: return None
    return None

def render_index():
    reg = load_registry()
    zones = {}
    for z in reg:
        zid = str(z['id'])
        mapfile = f"zone_{zid}_map_web.jpg"
        zones[zid] = {**z, "map": f"/maps/{mapfile}" if os.path.exists(os.path.join(BASE, 'maps', mapfile)) else "",
                      "plots": load_csv(z['id'])}
    css = open(os.path.join(BASE, 'template.css'), encoding='utf-8').read()
    body = open(os.path.join(BASE, 'template_body.html'), encoding='utf-8').read()
    js = open(os.path.join(BASE, 'template.js'), encoding='utf-8').read().replace("__DATA__", json.dumps(zones, ensure_ascii=False)).replace("__GEN__", json.dumps(gen_meta(last_publish_str()), ensure_ascii=False))
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>قطع أراضي NUCA — نسخة محلية</title>
<style>{css}</style>
</head>
<body>
{ADMIN_BAR}
{body}
<script>
{js}
</script>
</body>
</html>""".encode('utf-8')


def render_export(slim=False):
    """Standalone HTML (no admin bar) for publishing.

    slim=False (default): single-file export — all 13 maps embedded as
    base64, ~15 MB. Keep this for the offline ZIP, where the file must open
    on its own with no folder next to it.
    slim=True: maps stay as separate files (``maps/zone_<id>_map_web.jpg``)
    and only the ~0.5 MB page is downloaded up front; the browser fetches
    one map (~0.6–1.1 MB) only when that zone is shown. This is what
    publish_vercel() uses — the 15 MB single file is why the live link
    looked dead on slow connections (2026-12-05). The page JS already
    treats ``z.map`` as an <img> src, so relative paths work unchanged,
    exactly like the local app's render_index() already does.
    Returns (html_bytes, assets) where assets is a list of
    (relative_path, absolute_path) for the map files referenced, so the
    caller can upload them alongside the page. A zone whose map file is
    missing falls back to base64 (or "" if no map at all)."""
    import base64
    reg = load_registry()
    zones = {}
    assets = []
    for z in reg:
        zid = str(z['id'])
        mappath = os.path.join(BASE, 'maps', f"zone_{zid}_map_web.jpg")
        if slim and os.path.exists(mappath):
            rel = f"maps/zone_{zid}_map_web.jpg"
            zones[zid] = {**z, "map": rel, "plots": load_csv(z['id'])}
            assets.append((rel, mappath))
            continue
        b64 = ""
        if os.path.exists(mappath):
            b64 = "data:image/jpeg;base64," + base64.b64encode(open(mappath, 'rb').read()).decode()
        zones[zid] = {**z, "map": b64, "plots": load_csv(z['id'])}
    css = open(os.path.join(BASE, 'template.css'), encoding='utf-8').read()
    body = open(os.path.join(BASE, 'template_body.html'), encoding='utf-8').read()
    js = open(os.path.join(BASE, 'template.js'), encoding='utf-8').read().replace("__DATA__", json.dumps(zones, ensure_ascii=False)).replace("__GEN__", json.dumps(gen_meta(fmt_ar(datetime.now(KSA))), ensure_ascii=False))
    html = f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>قطع أراضي NUCA — مقارنة تفاعلية عادلة مرتبة بالتميز</title>
<style>{css}</style>
</head>
<body>
{body}
<script>
{js}
</script>
</body>
</html>""".encode('utf-8')
    return html, assets

VERCEL_PROJECT = "nuca-zones"
VERCEL_LIVE_URL = "https://nuca-zones-calamondin-chaudhurys-projects.vercel.app"

def publish_vercel():
    token = (os.environ.get('VERCEL_TOKEN') or '').strip()
    if not token:
        token_path = os.path.join(BASE, 'vercel_token.txt')
        if os.path.exists(token_path):
            with open(token_path, encoding='utf-8') as f: token = f.read().strip()
    if not token:
        log("Publish stopped: no Vercel token found. Set the VERCEL_TOKEN environment variable, or create a token at "
            "vercel.com -> Settings -> API Tokens and save it (only the token text) in vercel_token.txt next to nuca_app.py.", 'WARN')
        return
    # Slim publish: the page (~0.5 MB) + each map as its own file, so the
    # browser downloads one map on demand instead of all 13 up front.
    # If a zone has no map file, render_export(slim=True) already fell back
    # to base64 for that zone, so nothing here can silently drop a map.
    html, assets = render_export(slim=True)
    files = [("index.html", html)] + [
        (rel, open(path, 'rb').read()) for rel, path in assets]
    def api(method, url, data=None, headers=None):
        last = None
        for attempt in range(CONFIG['http_retries']):
            req = urllib.request.Request(url, data=data, method=method,
                                         headers={'Authorization': 'Bearer ' + token, **(headers or {})})
            try:
                with urllib.request.urlopen(req, timeout=120) as r:
                    return json.loads(r.read().decode('utf-8'))
            except urllib.error.HTTPError as e:
                body = e.read().decode('utf-8', 'replace')[:300]
                if e.code < 500 and e.code != 429:
                    raise RuntimeError(f"Vercel API {e.code}: {body}")
                last = RuntimeError(f"Vercel API {e.code}: {body}")
            except Exception as e:
                last = e
            if attempt + 1 < CONFIG['http_retries']:
                log(f"  Vercel API attempt {attempt+1} failed ({last}) — retrying ...", 'WARN')
                time.sleep(3 * (attempt + 1))
        raise RuntimeError(f"Vercel API failed after {CONFIG['http_retries']} attempts: {last}")
    total = sum(len(data) for _, data in files)
    log(f"Publishing slim {len(html)/1e6:.2f} MB page + {len(files)-1} map files "
        f"({total/1e6:.1f} MB total) to Vercel project '{VERCEL_PROJECT}' ...")
    entries = []
    for fname, data in files:
        sha = hashlib.sha1(data).hexdigest()
        api('POST', 'https://api.vercel.com/v2/files?filename=' + urllib.parse.quote(fname, safe='/'),
            data=data, headers={'Content-Type': 'application/octet-stream', 'x-vercel-digest': sha})
        entries.append({"file": fname, "sha": sha, "size": len(data)})
    dep = api('POST', 'https://api.vercel.com/v13/deployments', data=json.dumps({
        "name": VERCEL_PROJECT, "target": "production",
        "files": entries,
        "projectSettings": {"framework": None, "buildCommand": None,
                            "installCommand": None, "outputDirectory": None}}).encode(),
        headers={'Content-Type': 'application/json'})
    log(f"Published. State: {dep.get('readyState', '?')} — live at {VERCEL_LIVE_URL} (give it a few seconds). "
        f"Verify a map loads, e.g. {VERCEL_LIVE_URL}/maps/zone_3611_map_web.jpg — if it 404s, "
        f"republish the single-file export instead.")
    try: open(os.path.join(BASE, 'last_publish.txt'), 'w', encoding='utf-8').write(datetime.now(KSA).isoformat())
    except Exception: pass

# ---------------- external update API (for an AI / automation) ----------------
def api_token():
    """Token guarding the write API: the NUCA_API_TOKEN env var, else
    api_token.txt next to this file (auto-created with a random token the
    first time it is needed). Give the token to the AI/tool that pushes
    updates; it is sent as the X-API-Key header (or Authorization: Bearer)."""
    t = os.environ.get('NUCA_API_TOKEN', '').strip()
    if t: return t
    p = os.path.join(BASE, 'api_token.txt')
    try:
        with open(p, encoding='utf-8') as f: t = f.read().strip()
    except OSError: t = ''
    if not t:
        import secrets
        t = secrets.token_urlsafe(24)
        try: atomic_write(p, t + '\n')
        except Exception: pass
        log("Update-API token created in api_token.txt — see API.md.", 'WARN')
    return t

def validate_api_rows(raw_rows):
    """Normalize + validate plot rows pushed through the API. Returns
    (rows, errors): rows in save_csv shape; ANY invalid row rejects the
    whole update (same arithmetic rules as the site-report parser:
    base+corner+garden+sea == total_meter, total == area x meter,
    down == total / 4)."""
    rows, errors, seen = [], [], set()
    for i, r in enumerate(raw_rows or []):
        try:
            row = dict(plot=int(r['plot']), area=float(r['area']), base=int(r['base']),
                       corner=int(r.get('corner') or 0), garden=int(r.get('garden') or 0),
                       sea=int(r.get('sea') or 0), total_meter=int(r['total_meter']),
                       total_price=float(r['total_price']), down=float(r['down']),
                       available=1, prebooked=1 if r.get('prebooked') else 0)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            errors.append(f"row {i + 1}: bad or missing field ({e})"); continue
        if row['plot'] in seen:
            errors.append(f"row {i + 1}: duplicate plot {row['plot']}"); continue
        seen.add(row['plot'])
        if row['base'] + row['corner'] + row['garden'] + row['sea'] != row['total_meter']:
            errors.append(f"plot {row['plot']}: base+corner+garden+sea != total_meter"); continue
        if abs(row['area'] * row['total_meter'] - row['total_price']) > 0.6:
            errors.append(f"plot {row['plot']}: total_price != area x total_meter"); continue
        if abs(row['total_price'] / 4 - row['down']) > 0.6:
            errors.append(f"plot {row['plot']}: down != total_price / 4"); continue
        rows.append(row)
    return rows, errors

def parse_report_text(text):
    """Parse site-report lines into row dicts:
    SQ_NAME | plot | area | base | corner | garden | sea | total_meter |
    total_price | down | MARKER (حجز مبدئى or empty). Lines that do not
    parse are skipped here and caught later by validate_api_rows."""
    out = []
    for line in (text or '').splitlines():
        parts = [p.strip() for p in line.split('|')]
        if len(parts) < 10: continue
        try:
            def n(s): return float(str(s).replace(',', ''))
            out.append(dict(plot=int(n(parts[1])), area=n(parts[2]), base=int(n(parts[3])),
                            corner=int(n(parts[4])), garden=int(n(parts[5])), sea=int(n(parts[6])),
                            total_meter=int(n(parts[7])), total_price=n(parts[8]), down=n(parts[9]),
                            prebooked=1 if len(parts) > 10 and 'حجز' in parts[10] else 0))
        except (ValueError, IndexError): continue
    return out

def api_update_zone(zid, raw_rows, force=False):
    """Validate + save a full available-plots set for one zone (API path).
    Safety mirrors a scrape refresh: invalid rows reject everything, the old
    CSV is backed up first, and a >15% count drop is refused (409) unless
    force=True. Returns (http_code, response_dict)."""
    reg = load_registry()
    if not any(z['id'] == zid for z in reg):
        return 404, {'ok': False, 'error': f'zone {zid} is not in zones.json'}
    rows, errors = validate_api_rows(raw_rows)
    if errors: return 422, {'ok': False, 'errors': errors[:20]}
    if not rows: return 422, {'ok': False, 'error': 'no rows'}
    old = read_csv_rows(zid)
    if old and not force and len(rows) < len(old) * 0.85:
        return 409, {'ok': False, 'error': f'plot count would drop {len(old)} -> {len(rows)} (>15%). '
                                           'If this is a real sell-down, resend with "force": true.'}
    d = diff_rows(old, rows)
    rec = {'ts': datetime.now(KSA).isoformat(timespec='seconds'), 'kind': 'api-update', 'zone': zid,
           'status': 'updated', 'old': len(old), 'new': len(rows), 'added': d['added'],
           'removed': d['removed'], 'changed': d['changed'],
           'preOld': sum(r['prebooked'] for r in old), 'preNew': sum(r['prebooked'] for r in rows)}
    if not d['added'] and not d['removed'] and not d['changed']:
        rec['status'] = 'unchanged'; append_history(rec)
        return 200, {'ok': True, 'zone': zid, 'plots': len(rows), 'prebooked': rec['preNew'], 'unchanged': True}
    backup_csv(zid); save_csv(zid, rows); append_history(rec)
    log(f"Zone {zid}: API update saved — {len(rows)} plots (+{len(d['added'])} new, "
        f"-{len(d['removed'])} removed, {len(d['changed'])} changed), {rec['preNew']} with a preliminary booking.")
    return 200, {'ok': True, 'zone': zid, 'plots': len(rows), 'prebooked': rec['preNew'],
                 'added': d['added'], 'removed': d['removed'], 'changed': d['changed']}

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _host_ok(self):
        # Local-only app: reject requests whose Host is not this machine
        # (blocks DNS-rebinding attacks against the admin endpoints).
        h = (self.headers.get('Host') or '').split(':')[0].strip().lower()
        return h in ('127.0.0.1', 'localhost', '')
    def _api_key_ok(self):
        import hmac
        given = (self.headers.get('X-API-Key') or '').strip()
        if not given:
            a = self.headers.get('Authorization') or ''
            if a.lower().startswith('bearer '): given = a[7:].strip()
        t = api_token()
        return bool(given) and hmac.compare_digest(given, t)
    def _send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else body.encode('utf-8')
        self.send_response(code); self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy',
                         "default-src 'self' data: blob:; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:")
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        if not self._host_ok(): self._send(403, '{}'); return
        if self.path == '/' or self.path.startswith('/?'):
            self._send(200, render_index(), 'text/html; charset=utf-8')
        elif self.path == '/api/status':
            self._send(200, json.dumps({"active": RUNNING["active"], "log": LOG[-25:], "version": __version__,
                                        "lastRun": LAST_RUN, "lastOk": LAST_OK, "progress": JOB['progress'],
                                        "config": {"port": CONFIG['port'], "bind": CONFIG['bind'],
                                                   "page_timeout": CONFIG['page_timeout'],
                                                   "http_retries": CONFIG['http_retries'],
                                                   "backup_keep": CONFIG['backup_keep'],
                                                   "history_keep": CONFIG['history_keep'],
                                                   "lock_stale_min": CONFIG['lock_stale_min'],
                                                   "scheduler": "external (Windows Task Scheduler / cron / GitHub Actions)"},
                                        "history": read_history(5)}, ensure_ascii=False))
        elif self.path == '/api/health':
            reg = load_registry()
            total = sum(len(read_csv_rows(z['id'])) for z in reg)
            self._send(200, json.dumps({"ok": True, "version": __version__, "zones": len(reg), "plots": total,
                                        "running": RUNNING["active"], "lastRun": LAST_RUN}, ensure_ascii=False))
        elif self.path == '/api/history':
            self._send(200, json.dumps(read_history(30), ensure_ascii=False))
        elif self.path.split('?')[0] == '/api/zones':
            reg = load_registry()
            out = []
            for z in reg:
                rows = read_csv_rows(z['id'])
                out.append({"id": z['id'], "name": z.get('name'), "short": z.get('short'),
                            "city": z.get('city'), "url": z.get('url'), "plots": len(rows),
                            "prebooked": sum(r['prebooked'] for r in rows)})
            self._send(200, json.dumps({"zones": out}, ensure_ascii=False))
        elif self.path.split('?')[0].startswith('/api/zones/'):
            try: zid = int(self.path.split('?')[0].rsplit('/', 1)[1])
            except (ValueError, IndexError): self._send(400, '{"ok":false}'); return
            if not any(z['id'] == zid for z in load_registry()): self._send(404, '{"ok":false}'); return
            self._send(200, json.dumps({"zone": zid, "plots": read_csv_rows(zid)}, ensure_ascii=False))
        elif self.path.startswith('/maps/'):
            p = os.path.join(BASE, 'maps', os.path.basename(self.path))
            if os.path.exists(p): self._send(200, open(p, 'rb').read(), 'image/jpeg')
            else: self._send(404, '{}')
        else: self._send(404, '{}')
    def do_POST(self):
        if not self._host_ok(): self._send(403, '{}'); return
        if self.path.split('?')[0].startswith('/api/zones/'):
            # External update API (see API.md): token-protected, larger body
            # cap than the admin endpoints. Body is either JSON
            # {"plots": [ {...}, ... ], "force": false} or JSON
            # {"report": "<site-report lines>"} or raw report text.
            if not self._api_key_ok():
                self._send(401, '{"ok":false,"error":"missing or wrong API token (X-API-Key header)"}'); return
            try: zid = int(self.path.split('?')[0].rsplit('/', 1)[1])
            except (ValueError, IndexError): self._send(400, '{"ok":false}'); return
            n = int(self.headers.get('Content-Length', 0) or 0)
            if n > 4_000_000: self._send(413, '{}'); return
            raw = self.rfile.read(n) if n else b''
            force = False; rows_in = None
            try:
                body = json.loads(raw or b'{}')
                if isinstance(body, dict):
                    force = body.get('force') is True
                    if isinstance(body.get('plots'), list): rows_in = body['plots']
                    elif isinstance(body.get('report'), str): rows_in = parse_report_text(body['report'])
            except Exception: pass
            if rows_in is None:
                try: rows_in = parse_report_text(raw.decode('utf-8'))
                except Exception: rows_in = []
            code, resp = api_update_zone(zid, rows_in, force=force)
            self._send(code, json.dumps(resp, ensure_ascii=False)); return
        n = int(self.headers.get('Content-Length', 0) or 0)
        if n > 65536: self._send(413, '{}'); return
        try: payload = json.loads(self.rfile.read(n) or b'{}')
        except Exception: payload = {}
        if self.path == '/api/update':
            zid = payload.get('id')
            if zid is not None and not isinstance(zid, int): self._send(400, '{"ok":false}'); return
            dry = payload.get('dry') is True
            reg = load_registry()
            targets = [z for z in reg if zid is None or z['id'] == zid]
            run_job(lambda: update_zones(targets, dry=dry), 'dry-run update (nothing saved)' if dry else 'update')
            self._send(200, '{"ok":true}')
        elif self.path == '/api/cancel':
            JOB['cancel'] = True
            log("Cancel requested — the running job will stop between zones.", 'WARN')
            self._send(200, '{"ok":true}')
        elif self.path == '/api/add':
            url = (payload.get('url') or '').strip()
            run_job(lambda: add_zone(url), 'add-zone')
            self._send(200, '{"ok":true}')
        elif self.path == '/api/publish':
            run_job(publish_vercel, 'publish')
            self._send(200, '{"ok":true}')
        else: self._send(404, '{}')

def _cli_job(fn):
    if not acquire_job_lock():
        print("Another NUCA job is already running (lock file present). Wait for it to finish; "
              f"if it crashed, delete {_lock_path()} and retry.")
        return 2
    try:
        r = fn()
        return r if isinstance(r, int) else 0
    finally: release_job_lock()

def main():
    if '--version' in sys.argv:
        print(f"nuca_app {__version__}"); return
    if '--rollback' in sys.argv:
        zid = int(sys.argv[sys.argv.index('--rollback') + 1])
        name = rollback_zone(zid)
        print(f"Zone {zid}: restored backup {name}" if name else f"Zone {zid}: no backup found — nothing restored.")
        return
    if '--history' in sys.argv:
        for r in read_history(20): print(json.dumps(r, ensure_ascii=False))
        return
    if '--update' in sys.argv:
        dry = '--dry-run' in sys.argv
        def _upd():
            ok, total = update_zones(load_registry(), dry=dry)
            if total and ok == 0:
                print("UPDATE FAILED: no zone could be refreshed — previous data kept everywhere.")
                return 1
            print(f"Update finished: {ok}/{total} zones refreshed" + (" (dry run — nothing saved)." if dry else "."))
            return 0
        sys.exit(_cli_job(_upd))
    if '--scrape' in sys.argv:
        zid = int(sys.argv[sys.argv.index('--scrape') + 1])
        match = [z for z in load_registry() if z['id'] == zid]
        if not match: print(f"Zone {zid} is not in zones.json."); sys.exit(2)
        sys.exit(_cli_job(lambda: 0 if refresh_zone(match[0], dry='--dry-run' in sys.argv) else 1))
    if '--add' in sys.argv:
        sys.exit(_cli_job(lambda: 0 if add_zone(sys.argv[sys.argv.index('--add') + 1]) else 1))
    if '--publish' in sys.argv:
        # CLI publish for schedulers (e.g. GitHub Actions): token from the
        # VERCEL_TOKEN env var or vercel_token.txt next to this file; rebuilds
        # the standalone HTML and deploys it.
        sys.exit(_cli_job(publish_vercel))
    api_token()  # make sure api_token.txt exists before the first API call
    srv = ThreadingHTTPServer((CONFIG['bind'], PORT), Handler)
    print(f"NUCA local app v{__version__}: http://localhost:{PORT}  (Ctrl+C to stop)")
    print(f"Update API: POST http://localhost:{PORT}/api/zones/<ID> with header X-API-Key: <token in api_token.txt> — see API.md")
    try:
        import webbrowser; webbrowser.open(f'http://localhost:{PORT}')
    except Exception: pass
    srv.serve_forever()

if __name__ == '__main__':
    main()
