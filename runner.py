#!/usr/bin/env python3
"""NUCA auto-updater runner (Render web service).

Serves a small status page on $PORT and runs an update cycle in the
background: immediately at boot, then every 3600s.

A cycle is:
  1. python3 nuca_app.py --update     (scrape all zones, timeout 2400s)
  2. python3 nuca_app.py --publish    (only if VERCEL_TOKEN is set and is
                                       not the dashboard placeholder;
                                       otherwise recorded as skipped)

Also self-pings RENDER_EXTERNAL_URL every 600s (when set) to delay
free-tier spin-down. State lives in memory and is mirrored to
status.json next to this file.
"""
import io
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

BASE = os.path.dirname(os.path.abspath(__file__))
STATUS_FILE = os.path.join(BASE, "status.json")
PLACEHOLDER = "PASTE_TOKEN_IN_DASHBOARD"
CYCLE_EVERY = 3600
UPDATE_TIMEOUT = 2400
PUBLISH_TIMEOUT = 900
PING_EVERY = 600

_lock = threading.Lock()
_state = {
    "boot_time": None,
    "cycle_count": 0,
    "cycle_running": False,
    "last_cycle_start": None,
    "last_cycle_finish": None,
    "update_status": "not run yet",
    "update_exit": None,
    "update_tail": "",
    "publish_status": "not run yet",
    "publish_exit": None,
    "publish_tail": "",
    "zones": {},
}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def zone_counts():
    counts = {}
    try:
        with open(os.path.join(BASE, "zones.json"), encoding="utf-8") as f:
            registry = json.load(f)
        ids = [z["id"] for z in registry]
    except Exception:
        ids = []
        data_dir = os.path.join(BASE, "data")
        if os.path.isdir(data_dir):
            for name in sorted(os.listdir(data_dir)):
                if name.startswith("zone") and name.endswith(".csv"):
                    ids.append(name[4:-4])
    for zid in ids:
        path = os.path.join(BASE, "data", f"zone{zid}.csv")
        try:
            with open(path, encoding="utf-8") as f:
                counts[str(zid)] = max(0, sum(1 for _ in f) - 1)
        except OSError:
            counts[str(zid)] = None
    return counts


def zone_results():
    """Latest per-zone refresh outcome from nuca_app's history.json."""
    path = os.path.join(BASE, "history.json")
    latest = {}
    try:
        with open(path, encoding="utf-8") as f:
            hist = json.load(f)
    except Exception:
        return latest
    for rec in hist:
        if rec.get("kind") != "refresh":
            continue
        zid = str(rec.get("zone"))
        latest[zid] = {
            "status": rec.get("status"),
            "old": rec.get("old"),
            "new": rec.get("new"),
            "error": rec.get("error"),
            "ts": rec.get("ts"),
        }
    return latest


def save_status():
    try:
        snap = dict(_state)
        snap["zones"] = zone_counts()
        snap["zone_results"] = zone_results()
        snap["status_time"] = now_iso()
        with open(STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def set_state(**kw):
    with _lock:
        _state.update(kw)
    save_status()


def run_cmd(args, timeout):
    """Run a subprocess, return (exit_code, tail_of_output)."""
    try:
        p = subprocess.run(
            args, cwd=BASE, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        return p.returncode, (p.stdout or "")[-3000:]
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return None, f"TIMEOUT after {timeout}s\n{out[-2000:]}"
    except Exception as e:  # noqa: BLE001 - record anything, never crash the loop
        return None, f"runner error: {e}"


# --- Phase-11 new-zone map harvest (bounded allowlist) ---------------------
# GET /map/<zid>.jpg serves a stitched web-size map image for the phase-11
# zones that have available plots in the atlas. Render can reach NUCA; the
# atlas VM cannot. Fixed allowlist only — not an open proxy.
MAP_ZONES = {3582, 3698, 3699, 3780, 3796, 3797, 3798, 3799}
MAP_CACHE = os.path.join(BASE, "maps_cache")
MAP_MAX_W = 2600
_map_building = set()
_map_lock = threading.Lock()
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
_SITE = "https://lands.nuca.gov.eg"


def _http_get(url, timeout=60, tries=3):
    last = None
    for _ in range(tries):
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5)
    raise last


def _build_map(zid):
    """Stitch the zone's DeepZoom map at a web-friendly level and cache it."""
    os.makedirs(MAP_CACHE, exist_ok=True)
    path = os.path.join(MAP_CACHE, f"zone{zid}_map.jpg")
    page_url = f"{_SITE}/ar/ViewZone.aspx?ID={zid}"
    html = _http_get(page_url).decode("utf-8", "replace")
    m = re.search(r'TileSource\s*=\s*["\']([^"\']+)["\']', html)
    if not m:
        raise RuntimeError(f"zone {zid}: no TileSource on page")
    rel = m.group(1).strip()
    if rel.startswith("http"):
        xml_url = rel
    elif "Images/" in rel:
        xml_url = urllib.parse.urljoin(page_url, rel)
    else:
        xml_url = f"{_SITE}/Images/DataImages/{rel}"
    xml = _http_get(xml_url).decode("utf-8", "replace")
    W = int(re.search(r'Width="(\d+)"', xml).group(1))
    H = int(re.search(r'Height="(\d+)"', xml).group(1))
    TS = int(re.search(r'TileSize="(\d+)"', xml).group(1))
    max_level = math.ceil(math.log2(max(W, H)))
    level = max_level
    while level > 0 and math.ceil(W / 2 ** (max_level - level)) > 3400:
        level -= 1
    div = 2 ** (max_level - level)
    Wl, Hl = math.ceil(W / div), math.ceil(H / div)
    folder = xml_url[:-4] + "_files"
    cols, rows = math.ceil(Wl / TS), math.ceil(Hl / TS)

    def fetch(xy):
        x, y = xy
        try:
            data = _http_get(f"{folder}/{level}/{x}_{y}.jpg", timeout=40)
            t = Image.open(io.BytesIO(data))
            t.load()
            return x, y, t
        except Exception:  # noqa: BLE001
            return x, y, None

    img = Image.new("RGB", (Wl, Hl))
    missing = 0
    with ThreadPoolExecutor(max_workers=12) as ex:
        for x, y, t in ex.map(fetch, [(x, y) for y in range(rows) for x in range(cols)]):
            if t is None:
                missing += 1
                continue
            img.paste(t, (x * TS - (1 if x > 0 else 0), y * TS - (1 if y > 0 else 0)))
    if Wl > MAP_MAX_W:
        img = img.resize((MAP_MAX_W, round(Hl * MAP_MAX_W / Wl)), Image.LANCZOS)
    img.save(path, quality=88, optimize=True)
    print(f"map {zid}: source {W}x{H} level {level} ({Wl}x{Hl}) "
          f"tiles {cols * rows} missing {missing} -> {os.path.getsize(path) // 1024} KB",
          flush=True)
    return path


def ensure_map(zid):
    """Return the cached map path, building it in the background if needed.
    Returns None while a build is in progress."""
    path = os.path.join(MAP_CACHE, f"zone{zid}_map.jpg")
    if os.path.exists(path):
        return path
    with _map_lock:
        if zid in _map_building:
            return None
        _map_building.add(zid)

    def job():
        try:
            _build_map(zid)
        except Exception as e:  # noqa: BLE001
            print(f"map {zid}: FAILED {e}", flush=True)
        finally:
            with _map_lock:
                _map_building.discard(zid)

    threading.Thread(target=job, daemon=True).start()
    return None


DIRS_URL = "https://raw.githubusercontent.com/Masrofii/nuca-updater/main/dirs.json"


def refresh_dirs():
    """Pull the latest corner directions from the repo at the start of every
    cycle, so direction fixes go live without an image rebuild. Any failure
    keeps the local dirs.json and never fails the cycle."""
    try:
        req = urllib.request.Request(DIRS_URL, headers={"User-Agent": "nuca-updater"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not isinstance(data, dict) or "4813" not in data:
            print("dirs.json refresh: unexpected content, keeping local file", flush=True)
            return
        with open(os.path.join(BASE, "dirs.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        print("dirs.json refreshed from repo", flush=True)
    except Exception as e:  # noqa: BLE001 - never fail the cycle over this
        print(f"dirs.json refresh failed ({e}); keeping local file", flush=True)


def run_cycle():
    set_state(cycle_running=True, last_cycle_start=now_iso(),
              update_status="running", publish_status="pending")
    refresh_dirs()
    code, tail = run_cmd([sys.executable, "nuca_app.py", "--update"], UPDATE_TIMEOUT)
    if code is None:
        upd_status = "failed (timeout/error)"
    elif code == 0:
        upd_status = "ok"
    else:
        upd_status = f"failed (exit {code})"
    set_state(update_status=upd_status, update_exit=code, update_tail=tail)

    token = (os.environ.get("VERCEL_TOKEN") or "").strip()
    if token and token != PLACEHOLDER:
        pcode, ptail = run_cmd([sys.executable, "nuca_app.py", "--publish"], PUBLISH_TIMEOUT)
        if pcode is None:
            pub_status = "failed (timeout/error)"
        elif pcode == 0:
            pub_status = "ok"
        else:
            pub_status = f"failed (exit {pcode})"
        set_state(publish_status=pub_status, publish_exit=pcode, publish_tail=ptail)
    else:
        set_state(publish_status="skipped: VERCEL_TOKEN not set", publish_exit=None,
                  publish_tail="")

    with _lock:
        _state["cycle_count"] += 1
    set_state(cycle_running=False, last_cycle_finish=now_iso())


def cycle_loop():
    while True:
        try:
            run_cycle()
        except Exception as e:  # noqa: BLE001
            set_state(cycle_running=False, update_status=f"runner error: {e}")
        time.sleep(CYCLE_EVERY)


def ping_loop():
    url = (os.environ.get("RENDER_EXTERNAL_URL") or "").strip()
    if not url:
        return
    while True:
        time.sleep(PING_EVERY)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "nuca-updater-selfping"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read(512)
        except Exception:
            pass


def render_html():
    with _lock:
        s = dict(_state)
    s["zones"] = zone_counts()
    results = zone_results()
    rows = "".join(
        f"<tr><td>{zid}</td><td>{'?' if n is None else n}</td>"
        f"<td>{(results.get(zid) or {}).get('status') or ''}</td>"
        f"<td>{((results.get(zid) or {}).get('error') or '').replace('<', '&lt;')}</td></tr>"
        for zid, n in sorted(s["zones"].items())
    )
    total = sum(n for n in s["zones"].values() if n)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="60">
<title>NUCA auto-updater</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;background:#111;color:#eee}}
table{{border-collapse:collapse}}td,th{{border:1px solid #444;padding:.3rem .8rem}}
pre{{background:#222;padding:1rem;overflow:auto;max-height:16rem;font-size:.8rem}}
.ok{{color:#7d7}}.bad{{color:#f88}}.run{{color:#fd7}}</style></head>
<body><h1>NUCA auto-updater</h1>
<p>Boot: {s['boot_time']} &middot; Cycles completed: {s['cycle_count']} &middot;
Running now: {s['cycle_running']}<br>
Last cycle: {s['last_cycle_start']} &rarr; {s['last_cycle_finish']}</p>
<p>Update: <b>{s['update_status']}</b> (exit {s['update_exit']})<br>
Publish: <b>{s['publish_status']}</b> (exit {s['publish_exit']})</p>
<h2>Zones (total {total} plots)</h2>
<table><tr><th>Zone</th><th>Plots</th><th>Last refresh</th><th>Error</th></tr>{rows}</table>
<h2>Update output (tail)</h2><pre>{(s['update_tail'] or '').replace('<','&lt;')}</pre>
<h2>Publish output (tail)</h2><pre>{(s['publish_tail'] or '').replace('<','&lt;')}</pre>
<p><a href="/status.json" style="color:#9cf">status.json</a></p>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        mm = re.match(r"^/map/(\d+)\.jpg$", self.path.split("?")[0])
        if mm and int(mm.group(1)) in MAP_ZONES:
            path = ensure_map(int(mm.group(1)))
            if path is None:
                body = b"building - retry shortly"
                self.send_response(202)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            with open(path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path.startswith("/status.json"):
            with _lock:
                snap = dict(_state)
            snap["zones"] = zone_counts()
            snap["zone_results"] = zone_results()
            snap["status_time"] = now_iso()
            body = json.dumps(snap, ensure_ascii=False, indent=1).encode()
            ctype = "application/json; charset=utf-8"
        else:
            body = render_html().encode()
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    set_state(boot_time=now_iso())
    threading.Thread(target=cycle_loop, daemon=True).start()
    threading.Thread(target=ping_loop, daemon=True).start()
    port = int(os.environ.get("PORT", "10000"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"nuca-updater runner: http://0.0.0.0:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
