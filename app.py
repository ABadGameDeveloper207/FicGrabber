"""FicGrab - a tiny mobile-first web app that uses FanFicFare to download EPUBs.

Run on a computer:  python app.py   (then open http://<your-ip>:5000 on your phone)
On Android the same module runs inside the APK via Chaquopy (see android/).
"""
import contextlib
import io
import os
import re
import sys
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory

BASE = Path(__file__).parent.resolve()
LIBRARY = Path(os.environ.get("FICGRAB_LIBRARY", BASE / "library")).resolve()
STATIC = Path(os.environ.get("FICGRAB_STATIC", BASE / "static")).resolve()
LIBRARY.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(STATIC), static_url_path="/static")

JOBS = {}  # job_id -> dict
JOBS_LOCK = threading.Lock()
URL_RE = re.compile(r"^https?://[^\s]+$", re.I)
# FanFicFare writes into the current directory, so downloads run one at a time
# (we chdir into the library while one runs). Android has no python subprocess,
# so FanFicFare is called in-process on every platform.
RUN_LOCK = threading.Lock()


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
        if personal_ini and os.path.isfile(personal_ini):
            argv += ["-c", str(personal_ini)]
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
            error = lines[-1] if lines else "No EPUB was produced."
        job.update(status="error", error=error[:400])


@app.post("/api/download")
def api_download():
    data = request.get_json(silent=True) or {}
    url = (data.get("url") or "").strip()
    if not URL_RE.match(url):
        return jsonify(error="Please enter a valid http(s) story URL."), 400
    job_id = uuid.uuid4().hex[:10]
    ini = os.environ.get("FICGRAB_PERSONAL_INI", str(BASE / "personal.ini"))
    with JOBS_LOCK:
        JOBS[job_id] = {"id": job_id, "url": url, "status": "queued",
                        "created": time.time()}
    threading.Thread(
        target=run_fanficfare,
        args=(job_id, url, data.get("mode", "normal"), bool(data.get("adult")), ini),
        daemon=True,
    ).start()
    return jsonify(id=job_id)


@app.get("/api/jobs/<job_id>")
def api_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    return jsonify({k: v for k, v in job.items() if k != "log"})


@app.get("/api/library")
def api_library():
    items = []
    for p in sorted(LIBRARY.glob("*.epub"), key=lambda p: p.stat().st_mtime, reverse=True):
        st = p.stat()
        items.append({"name": p.name, "size": st.st_size, "modified": st.st_mtime})
    return jsonify(items)


@app.get("/files/<path:name>")
def files(name):
    return send_from_directory(LIBRARY, name, as_attachment=True,
                               mimetype="application/epub+zip")


@app.delete("/api/library/<path:name>")
def api_delete(name):
    target = (LIBRARY / name).resolve()
    if target.parent != LIBRARY or target.suffix != ".epub" or not target.is_file():
        abort(404)
    target.unlink()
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
    return send_from_directory(STATIC, "manifest.webmanifest",
                               mimetype="application/manifest+json")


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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
