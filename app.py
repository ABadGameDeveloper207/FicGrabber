"""FicGrab - a tiny mobile-first web app that uses FanFicFare to download EPUBs.

Run on a computer:  python app.py   (then open http://<your-ip>:5000 on your phone)
On Android the same code runs inside the APK via Chaquopy (see android/).

fic_core.py talks to FanFicFare, epub_tools.py edits EPUBs (covers, merging); this file is
the web layer: settings, jobs and the HTTP routes.
"""
import hashlib
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory

import epub_tools
import fic_core

BASE = Path(__file__).parent.resolve()
LIBRARY = Path(os.environ.get("FICGRAB_LIBRARY", BASE / "library")).resolve()
STATIC = Path(os.environ.get("FICGRAB_STATIC", BASE / "static")).resolve()
LIBRARY.mkdir(parents=True, exist_ok=True)

# Settings live next to the personal.ini path (on Android: the app's private files dir).
PERSONAL_INI = Path(os.environ.get("FICGRAB_PERSONAL_INI", BASE / "personal.ini"))
CONFIG_DIR = PERSONAL_INI.parent
SETTINGS_PATH = CONFIG_DIR / "ficgrab_settings.json"
GENERATED_INI = CONFIG_DIR / "ficgrab_generated.ini"   # built from the friendly settings
EXTRA_INI = CONFIG_DIR / "ficgrab_extra.ini"           # the "advanced" box, passed as its own file

app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024

URL_RE = re.compile(r"^https?://[^\s]+$", re.I)
LIB_LOCK = threading.Lock()   # guards edits to existing library files


# ---------------------------------------------------------------- settings

DEFAULT_SETTINGS = {
    "filename_template": "${title}-${siteabbrev}_${storyId}${formatext}",
    "include_titlepage": True,
    "include_tocpage": False,
    "epub_version": "2.0",          # "2.0" or "3.0"
    "add_chapter_numbers": "false",  # "false", "true" or "toconly"
    "text_align": "justify",        # "justify" or "left"
    "margin_pct": 2,                # page side margins, percent
    "font_size_pct": 100,           # body text size, percent
    "line_height": "",              # "" (reader default) or e.g. "1.4"
    "font_family": "",              # "", "serif" or "sans-serif"
    "user_agent": "fanficfare",     # how requests identify themselves: "fanficfare" or "android"
    "request_delay": "fast",        # AO3 pause between requests: "fast", "balanced" or "default"
    "cover_in_chapter1": True,      # custom covers: top of chapter 1 (True) or a separate cover page
    "extra_ini": "",                # advanced: raw FanFicFare settings
}

# AO3: FanFicFare's built-in pause is a random 0.5x-1.5x of 4 seconds after every request.
DELAYS = {"fast": "1.5", "balanced": "2.5"}

# FanFicFare identifies itself as "FFF/4.X". "android" sends a browser-style identity that still
# names the app, which some sites answer faster than an unknown tool name.
USER_AGENTS = {"android": "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/126.0 Mobile Safari/537.36 FicGrab/1.0 (FanFicFare)"}

# FanFicFare's stock EPUB stylesheet, minus the <body> rule (which we build from the settings).
# Each line starts with a space (ini continuation) and % is doubled (ini escaping).
_CSS_REST = [
    " pre { font-size: x-small; }",
    " h1 { text-align: center; }",
    " h2 { text-align: center; }",
    " h3 { text-align: center; }",
    " h4 { text-align: center; }",
    " h5 { text-align: center; }",
    " h6 { text-align: center; }",
    " .CI { text-align:center; margin-top:0px; margin-bottom:0px; padding:0px; }",
    " .center   {text-align: center;}",
    " .cover    {text-align: center;}",
    " .full     {width: 100%%; }",
    " .quarter  {width: 25%%; }",
    " .smcap    {font-variant: small-caps;}",
    " .u        {text-decoration: underline;}",
    " .bold     {font-weight: bold;}",
    " .big { font-size: larger; }",
    " .small { font-size: smaller; }",
]


def _clamp_int(value, lo, hi, default):
    try:
        return max(lo, min(hi, int(float(value))))
    except (TypeError, ValueError):
        return default


def clean_settings(data):
    """Coerce whatever the client sent into a safe, complete settings dict."""
    d = data if isinstance(data, dict) else {}
    s = dict(DEFAULT_SETTINGS)

    tmpl = str(d.get("filename_template", s["filename_template"])).strip()
    if not tmpl or ".." in tmpl or any(c in tmpl for c in "/\\\r\n\t"):
        tmpl = DEFAULT_SETTINGS["filename_template"]
    if "${formatext}" not in tmpl:
        tmpl += "${formatext}"
    s["filename_template"] = tmpl[:150]

    s["include_titlepage"] = bool(d.get("include_titlepage", s["include_titlepage"]))
    s["include_tocpage"] = bool(d.get("include_tocpage", s["include_tocpage"]))
    s["epub_version"] = "3.0" if str(d.get("epub_version", "")) in ("3", "3.0") else "2.0"
    chnum = str(d.get("add_chapter_numbers", "false")).lower()
    s["add_chapter_numbers"] = chnum if chnum in ("false", "true", "toconly") else "false"
    s["text_align"] = "left" if d.get("text_align") == "left" else "justify"
    s["margin_pct"] = _clamp_int(d.get("margin_pct"), 0, 15, 2)
    s["font_size_pct"] = _clamp_int(d.get("font_size_pct"), 60, 250, 100)
    lh = str(d.get("line_height", ""))
    s["line_height"] = lh if lh in ("", "1.2", "1.4", "1.6", "1.8", "2.0") else ""
    ff = str(d.get("font_family", ""))
    s["font_family"] = ff if ff in ("", "serif", "sans-serif") else ""
    rd = str(d.get("request_delay", s["request_delay"]))
    s["request_delay"] = rd if rd in ("fast", "balanced", "default") else DEFAULT_SETTINGS["request_delay"]
    ua = str(d.get("user_agent", s["user_agent"]))
    s["user_agent"] = ua if ua in ("fanficfare", "android") else DEFAULT_SETTINGS["user_agent"]
    s["cover_in_chapter1"] = bool(d.get("cover_in_chapter1", s["cover_in_chapter1"]))
    s["extra_ini"] = str(d.get("extra_ini", ""))[:20000]
    return s


def load_settings():
    try:
        return clean_settings(json.loads(SETTINGS_PATH.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return dict(DEFAULT_SETTINGS)


def build_generated_ini(s):
    body = [" body { background-color: #%(background_color)s;",
            f"        text-align: {s['text_align']};",
            f"        margin: {s['margin_pct']}%%;"]
    if s["font_size_pct"] != 100:
        body.append(f"        font-size: {s['font_size_pct']}%%;")
    if s["line_height"]:
        body.append(f"        line-height: {s['line_height']};")
    if s["font_family"]:
        body.append(f"        font-family: {s['font_family']};")
    body.append("        adobe-hyphenate: none; }")

    lines = [
        "[defaults]",
        "output_filename: " + s["filename_template"].replace("%", "%%"),
        f"include_titlepage: {str(s['include_titlepage']).lower()}",
        f"add_chapter_numbers: {s['add_chapter_numbers']}",
    ] + (["user_agent: " + USER_AGENTS[s["user_agent"]]] if s["user_agent"] in USER_AGENTS else []) + [
        "",
        "[epub]",
        f"epub_version: {s['epub_version']}",
        f"include_tocpage: {str(s['include_tocpage']).lower()}",
        "background_color: ffffff",
        "output_css:",
    ] + body + _CSS_REST + [""]
    ao3 = []
    if s["request_delay"] in DELAYS:
        ao3.append("slow_down_sleep_time: " + DELAYS[s["request_delay"]])
    if s["user_agent"] in USER_AGENTS:
        ao3.append("user_agent: " + USER_AGENTS[s["user_agent"]])
    if ao3:
        lines += ["[archiveofourown.org]"] + ao3 + [""]
    return "\n".join(lines)


def write_ini_files(s):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    GENERATED_INI.write_text(build_generated_ini(s), encoding="utf-8")
    extra = s["extra_ini"].strip()
    if extra:
        EXTRA_INI.write_text(extra + "\n", encoding="utf-8")
    elif EXTRA_INI.exists():
        EXTRA_INI.unlink()


def save_settings(s):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(s, indent=2), encoding="utf-8")
    write_ini_files(s)


def config_context():
    """Config files FanFicFare should read (later ones win) + a signature that changes when
    any of them does, so a cached preview made with old settings is never reused."""
    files = [p for p in (PERSONAL_INI, GENERATED_INI, EXTRA_INI) if p.is_file()]
    h = hashlib.sha1()
    for p in files:
        h.update(p.read_bytes())
    return [str(p) for p in files], h.hexdigest()[:12]


@app.get("/api/settings")
def api_settings_get():
    return jsonify(settings=load_settings(), defaults=DEFAULT_SETTINGS)


@app.post("/api/settings")
def api_settings_post():
    s = clean_settings(request.get_json(silent=True))
    save_settings(s)
    return jsonify(settings=s)


@app.post("/api/settings/reset")
def api_settings_reset():
    s = dict(DEFAULT_SETTINGS)
    save_settings(s)
    return jsonify(settings=s)


# ---------------------------------------------------------------- jobs and covers

JOBS = {}
JOBS_LOCK = threading.Lock()
COVERS = {}   # upload token -> (bytes, time)


def _register(job):
    with JOBS_LOCK:
        JOBS[job.id] = job
        done = sorted((j for j in JOBS.values() if j.status in fic_core.TERMINAL),
                      key=lambda j: j.finished or 0)
        for old in done[:-40]:
            JOBS.pop(old.id, None)


@app.post("/api/cover")
def api_cover_upload():
    f = request.files.get("file")
    if f is None:
        return jsonify(error="No image received."), 400
    data = f.read()
    try:
        epub_tools.sniff_image(data)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    token = os.urandom(6).hex()
    COVERS[token] = (data, time.time())
    for t in sorted(COVERS, key=lambda k: COVERS[k][1])[:-4]:   # keep the newest few
        COVERS.pop(t, None)
    return jsonify(token=token)


@app.post("/api/preview")
def api_preview():
    data = request.get_json(silent=True) or {}
    url, kind, note = fic_core.clean_url(data.get("url"))
    if not URL_RE.match(url):
        return jsonify(error="Please enter a valid http(s) story link."), 400
    job = fic_core.Job("lookup", url)
    _register(job)
    cfg_files, sig = config_context()
    fic_core.start(job, fic_core.run_lookup, url, kind, cfg_files, bool(data.get("adult")), sig)
    return jsonify(id=job.id, url=url, kind=kind, note=note)


@app.post("/api/download")
def api_download():
    data = request.get_json(silent=True) or {}
    url, kind, note = fic_core.clean_url(data.get("url"))
    if not URL_RE.match(url):
        return jsonify(error="Please enter a valid http(s) story link."), 400
    settings = load_settings()
    spec = {"url": url, "adult": bool(data.get("adult")), "mode": data.get("mode", "normal"),
            "cover_inline": settings["cover_in_chapter1"], "kind": "story"}
    token = data.get("cover_token")
    if token:
        if token not in COVERS:
            return jsonify(error="The cover image expired. Please choose it again."), 400
        spec["cover"] = COVERS[token][0]

    if data.get("kind") == "series":
        works = []
        for w in (data.get("works") or [])[:300]:
            wurl = str((w or {}).get("url", "")).strip()
            if URL_RE.match(wurl):
                works.append({"n": int(w.get("n") or len(works) + 1), "url": wurl,
                              "title": str(w.get("title") or "")[:200]})
        if not works:
            return jsonify(error="Select at least one work from the series."), 400
        spec.update(kind="series", works=works, name=str(data.get("name") or "Series")[:200],
                    desc=str(data.get("desc") or "")[:6000], desc_html=str(data.get("desc_html") or "")[:20000],
                    total=int(data.get("total") or 0), keep_parts=bool(data.get("keep_parts")))
        job = fic_core.Job("series", url)
        job.title = spec["name"]
    else:
        job = fic_core.Job("story", url)
    _register(job)
    cfg_files, sig = config_context()
    fic_core.start(job, fic_core.run_job, spec, {"library": LIBRARY, "cfg_files": cfg_files, "sig": sig})
    return jsonify(id=job.id, url=url, note=note)


@app.get("/api/jobs/<job_id>")
def api_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    return jsonify(job.to_dict())


@app.post("/api/jobs/<job_id>/cancel")
def api_cancel(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    job.cancel()
    return jsonify(job.to_dict())


# ---------------------------------------------------------------- library

def _library_file(name):
    target = (LIBRARY / name).resolve()
    if target.parent != LIBRARY or target.suffix != ".epub" or not target.is_file():
        abort(404)
    return target


@app.get("/api/library")
def api_library():
    items = []
    for p in sorted(LIBRARY.glob("*.epub"), key=lambda p: p.stat().st_mtime, reverse=True):
        if p.name.startswith("."):
            continue
        st = p.stat()
        items.append({"name": p.name, "size": st.st_size, "modified": st.st_mtime})
    return jsonify(items)


@app.get("/files/<path:name>")
def files(name):
    return send_from_directory(LIBRARY, name, as_attachment=True, mimetype="application/epub+zip")


@app.delete("/api/library/<path:name>")
def api_delete(name):
    with LIB_LOCK:
        _library_file(name).unlink()
    return jsonify(ok=True)


@app.post("/api/library/<path:name>/cover")
def api_library_cover(name):
    target = _library_file(name)
    f = request.files.get("file")
    if f is None:
        return jsonify(error="No image received."), 400
    inline = request.form.get("inline")
    inline = load_settings()["cover_in_chapter1"] if inline is None else inline == "1"
    try:
        with LIB_LOCK:
            epub_tools.apply_cover(str(target), f.read(), inline)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    except Exception as e:  # noqa: BLE001
        return jsonify(error="Couldn't change the cover: %s" % e), 500
    return jsonify(ok=True)


# ---------------------------------------------------------------- misc routes

@app.get("/api/debug")
def api_debug():
    import traceback
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = ["FILES IN THIS BUILD (compare with the zip's checksums)"]
    for mod in (sys.modules[__name__], fic_core, epub_tools):
        try:
            try:
                data = Path(mod.__file__).read_bytes()
            except OSError:      # Android keeps app sources inside the APK, not as plain files
                data = mod.__loader__.get_data(mod.__file__)
            parts.append("%-14s %6d bytes %4d lines  sha256 %s" % (
                Path(mod.__file__).name, len(data), data.count(b"\n"), hashlib.sha256(data).hexdigest()[:16]))
        except Exception as e:  # noqa: BLE001
            parts.append("%s: could not read (%s)" % (getattr(mod, "__name__", "?"), e))
    parts.append("merge_epubs present: %s" % hasattr(epub_tools, "merge_epubs"))
    parts.append("")
    parts.append("JOBS (newest last)")
    for j in sorted(JOBS.values(), key=lambda j: j.created):
        d = j.to_dict()
        parts.append("%s %-7s %-9s %-26s %5.1fs fetches=%d waited=%.1fs %s %s" % (
            d["id"], d["kind"], d["status"], d["phase"][:26], d["elapsed"], d["requests"], d["slept"],
            d["error"] or "", d["detail"] or ""))
        if d["requests"] or d["reqlog"]:
            parts.append("      parsing pages: %.1fs" % d["parse"])
            for what, secs, kb, cached in d["reqlog"]:
                parts.append("      %6.1fs  %5d KB  %s%s" % (secs, kb, what, "  (cached)" if cached else ""))
    parts.append("")
    for tid, frame in sys._current_frames().items():
        parts.append("--- thread %s" % names.get(tid, tid))
        parts.append("".join(traceback.format_stack(frame)[-12:]))
    return "\n".join(parts), 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.get("/api/netcheck")
def api_netcheck():
    """How fast is the phone's connection to AO3, separately from how slow AO3's pages are?"""
    import socket
    import ssl
    host = "archiveofourown.org"
    out = ["NETWORK CHECK for %s (each step has an 8 s limit)" % host]
    try:
        t0 = time.monotonic()
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        out.append("DNS lookup: %.2fs" % (time.monotonic() - t0))
    except OSError as e:
        return "\n".join(out + ["DNS lookup failed: %s" % e]), 200, {"Content-Type": "text/plain; charset=utf-8"}
    seen = []
    for fam, _, _, _, addr in infos:
        if addr[0] in seen:
            continue
        seen.append(addr[0])
        kind = "IPv6" if fam == socket.AF_INET6 else "IPv4"
        t0 = time.monotonic()
        try:
            with socket.create_connection((addr[0], 443), timeout=8):
                out.append("%s %s: connected in %.2fs" % (kind, addr[0], time.monotonic() - t0))
        except OSError as e:
            out.append("%s %s: FAILED after %.2fs (%s)" % (kind, addr[0], time.monotonic() - t0, e))
    try:
        t0 = time.monotonic()
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=8) as raw:
            t1 = time.monotonic()
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                out.append("Normal connection: TCP %.2fs, then TLS %.2fs" % (t1 - t0, time.monotonic() - t1))
                tls.settimeout(8)
                t2 = time.monotonic()
                tls.sendall(("GET /robots.txt HTTP/1.1\r\nHost: %s\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n" % host).encode())
                first = tls.recv(200)
                out.append("Tiny page (robots.txt): first bytes after %.2fs: %s" % (
                    time.monotonic() - t2, first.split(b"\r\n")[0].decode("latin-1")))
    except OSError as e:
        out.append("Connection test failed: %s" % e)
    out.append("")
    out.append("A fast result here but slow downloads means AO3 itself is slow to build the pages.")
    return "\n".join(out), 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.get("/api/speedtest")
def api_speedtest():
    """Fetch the same AO3 pages with two different HTTP stacks, one at a time with idle gaps,
    to find out whether the slowness depends on how the request is made."""
    import socket
    from flask import Response
    work = re.search(r"/works/(\d+)", request.args.get("url", "") or "")
    work = work.group(1) if work else re.sub(r"\D", "", request.args.get("work", ""))[:12]
    UA = "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36"
    pages = ["https://archiveofourown.org/works/%s/navigate?view_adult=true" % work,
             "https://archiveofourown.org/works/%s?view_full_work=true&view_adult=true" % work]

    def python_fetch(url):
        import requests
        t0 = time.monotonic()
        r = requests.get(url, headers={"User-Agent": UA}, stream=True, timeout=(15, 110))
        first = time.monotonic() - t0
        size = 0
        for chunk in r.iter_content(65536):
            size += len(chunk)
        return r.status_code, first, time.monotonic() - t0, size, r.headers

    def java_fetch(url):
        from java import jarray, jbyte
        from java.net import URL
        t0 = time.monotonic()
        conn = URL(url).openConnection()
        conn.setRequestProperty("User-Agent", UA)
        conn.setConnectTimeout(15000)
        conn.setReadTimeout(110000)
        code = conn.getResponseCode()
        first = time.monotonic() - t0
        stream = conn.getInputStream() if code < 400 else conn.getErrorStream()
        buf = jarray(jbyte)(65536)
        size = 0
        while stream is not None:
            n = stream.read(buf)
            if n < 0:
                break
            size += n
        hdrs = {"retry-after": conn.getHeaderField("Retry-After"), "server": conn.getHeaderField("Server")}
        return code, first, time.monotonic() - t0, size, hdrs

    if not work:
        # No story given yet: show a small form here, so nothing else (like the app's automatic
        # lookup) runs at the same time and skews the timings.
        return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                "<body style='font:16px system-ui;margin:20px;background:#1d1b2e;color:#f2f0ff'>"
                "<h3>Speed test</h3><p>Paste the story link, then tap Start. Nothing else runs while it works.</p>"
                "<form method=get action=/api/speedtest>"
                "<input name=url type=url required placeholder='https://archiveofourown.org/works/...' "
                "style='width:100%;box-sizing:border-box;padding:12px;font:inherit;border-radius:10px;border:0;margin-bottom:12px'>"
                "<button style='padding:12px 18px;font:inherit;font-weight:600;border:0;border-radius:10px;background:#ff7a59'>Start</button>"
                "</form></body>"), 200, {"Content-Type": "text/html; charset=utf-8"}

    def run():
        yield "SPEED TEST for work %s\nEach page is fetched by two methods, one at a time, with a 12 s break between them.\nThis can take several minutes if AO3 is slow. Keep this page open.\n\n" % work
        steps = []
        for url in pages:
            steps += [("Python (what FicGrab uses)", python_fetch, url), ("Android's own HTTP", java_fetch, url)]
        for i, (label, fn, url) in enumerate(steps):
            if i:
                time.sleep(12)
            yield "%s  %s\n" % (label, url.replace("https://archiveofourown.org", "").split("?")[0] + ("  (whole work)" if "full" in url else ""))
            try:
                code, first, total, size, hdrs = fn(url)
                extra = {k: v for k, v in dict(hdrs).items() if str(k).lower() in ("retry-after", "server") and v}
                yield "   HTTP %s, first reply after %.1fs, finished after %.1fs, %d KB %s\n\n" % (code, first, total, size // 1024, extra or "")
            except ImportError:
                yield "   not available here\n\n"
            except Exception as e:  # noqa: BLE001
                yield "   FAILED: %s\n\n" % e
        yield "Done. If one method is much faster than the other, that is the fix to build.\n"

    return Response(run(), mimetype="text/plain; charset=utf-8", headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/")
def index():
    return send_from_directory(STATIC, "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return send_from_directory(STATIC, "manifest.webmanifest", mimetype="application/manifest+json")


@app.get("/sw.js")
def sw():
    return send_from_directory(STATIC, "sw.js", mimetype="application/javascript")


def _warm_up():
    """Load FanFicFare's many site adapters in the background so the first download starts fast."""
    try:
        fic_core.prepare()
    except BaseException:  # noqa: BLE001  (a real failure will be reported by the job itself)
        pass


threading.Thread(target=_warm_up, daemon=True, name="ficgrab-warmup").start()

# Make sure the generated config exists from the very first run.
try:
    write_ini_files(load_settings())
except OSError:
    pass


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
