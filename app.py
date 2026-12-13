+++"""FicGrab - a tiny mobile-first web app that uses FanFicFare to download EPUBs.

Run on a computer:  python app.py   (then open http://<your-ip>:5000 on your phone)
On Android the same code runs inside the APK via Chaquopy (see android/).

fic_core.py talks to FanFicFare, epub_tools.py edits EPUBs (covers, merging); this file is
the web layer: settings, jobs and the HTTP routes.
"""
import contextlib
import io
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
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024

URL_RE = re.compile(r"^https?://[^\s]+$", re.I)
# FanFicFare writes into the current directory, so downloads run one at a time
# (we chdir into the library while one runs). Android has no python subprocess,
# so FanFicFare is called in-process on every platform.
RUN_LOCK = threading.Lock()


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
    "extra_ini": "",                # advanced: raw FanFicFare settings
}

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
        "",
        "[epub]",
        f"epub_version: {s['epub_version']}",
        f"include_tocpage: {str(s['include_tocpage']).lower()}",
        "background_color: ffffff",
        "output_css:",
    ] + body + _CSS_REST + [""]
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


# ---------------------------------------------------------------- downloads

def _snapshot():
    return {p.name: p.stat().st_mtime for p in LIBRARY.glob("*.epub")}


class _LiveLog(io.StringIO):
    """Mirrors FanFicFare's output into the job so the UI can show progress."""

    def __init__(self, job):
        super().__init__()
        self.job = job

    def write(self, s):
        n = super().write(s)
        lines = [l for l in self.getvalue().splitlines() if l.strip()]
        if lines:
            self.job["tail"] = lines[-1][:160]
        return n


def run_fanficfare(job_id, url, update_mode, adult, personal_ini):
    job = JOBS[job_id]
    with RUN_LOCK:  # "queued" means: waiting behind another download
        job["status"] = "running"
        job["tail"] = "Loading FanFicFare…"

        argv = ["-f", "epub", "--non-interactive"]
        if adult:
            argv += ["-o", "is_adult=true"]
        if update_mode == "force":
            argv.append("--force")
        elif update_mode == "update":
            argv.append("-u")
        else:
            # Normal mode: re-downloading a story that is already in the library refreshes it
            # instead of FanFicFare silently skipping the existing file.
            argv += ["-o", "always_overwrite=true"]
        # Config files, later ones win: your personal.ini, the Settings panel, the advanced box.
        cfg_files = []
        if personal_ini and os.path.isfile(personal_ini):
            cfg_files.append(str(personal_ini))
        cfg_files += [str(p) for p in (GENERATED_INI, EXTRA_INI) if p.is_file()]
        for f in cfg_files:
            argv += ["-c", f]
        argv.append(url)

        before = _snapshot()
        buf = _LiveLog(job)
        error = None
        old_cwd = os.getcwd()
        try:
            # Imported inside the try so a failed import shows up as an error in the UI
            from fanficfare import cli as fff_cli
            job["tail"] = "Starting download…"
            os.chdir(LIBRARY)  # FanFicFare writes into the current directory
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                fff_cli.main(argv)
        except SystemExit as e:
            if e.code not in (0, None):
                error = "FanFicFare exited with an error."
        except BaseException as e:  # noqa: BLE001  (never leave a job stuck on "running")
            error = f"{type(e).__name__}: {e}"
        finally:
            os.chdir(old_cwd)

        log = buf.getvalue()
        job["log"] = log[-4000:]

        if not error:
            after = _snapshot()
            changed = [n for n, m in after.items() if n not in before or m > before[n]]
            if changed:
                changed.sort(key=lambda n: after[n], reverse=True)
                job.update(status="done", filename=changed[0])
                return
            lines = [l for l in log.strip().splitlines() if l.strip()]
            if "already contains" in log or "Skipping" in log:
                error = ("Nothing new to download: this story is already in your library "
                         "and hasn't changed. Choose 'Force rebuild' to download it again.")
            else:
                error = lines[-1] if lines else (
                    "Nothing was downloaded. If the story is already in your library, "
                    "choose 'Force rebuild' to download it again.")
        job.update(status="error", error=error[:400])


@app.post("/api/download")
def api_download():
    data = request.get_json(silent=True) or {}
    url, kind, note = fic_core.clean_url(data.get("url"))
    if not URL_RE.match(url):
        return jsonify(error="Please enter a valid http(s) story URL."), 400
    job_id = uuid.uuid4().hex[:10]
    with JOBS_LOCK:
        JOBS[job_id] = {"id": job_id, "url": url, "status": "queued",
                        "created": time.time()}
    threading.Thread(
        target=run_fanficfare,
        args=(job_id, url, data.get("mode", "normal"), bool(data.get("adult")), str(PERSONAL_INI)),
        daemon=True,
    ).start()
    return jsonify(id=job_id)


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


@app.get("/api/debug")
def api_debug():
    import traceback
    names = {t.ident: t.name for t in threading.enumerate()}
    parts = ["JOBS"]
    for j in JOBS.values():
        parts.append(f"{j['id']} {j['status']} {j.get('tail', '')} {j.get('error', '')}")
    parts.append("")
    for tid, frame in sys._current_frames().items():
        parts.append(f"--- thread {names.get(tid, tid)}")
        parts.append("".join(traceback.format_stack(frame)[-12:]))
    return "\n".join(parts), 200, {"Content-Type": "text/plain; charset=utf-8"}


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
        from fanficfare import cli  # noqa: F401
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
