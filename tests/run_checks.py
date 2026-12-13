"""Offline end-to-end checks for FicGrab, using FanFicFare's built-in fake site (test1.com).

    python tests/run_checks.py

Needs the project's requirements, plus Pillow and epubcheck if you want the EPUB validation
(optional: those checks are skipped when they aren't installed).
"""
import io
import os
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TMP = Path(tempfile.mkdtemp(prefix="ficgrab-test-"))
os.environ["FICGRAB_LIBRARY"] = str(TMP / "lib")
os.environ["FICGRAB_PERSONAL_INI"] = str(TMP / "cfg" / "personal.ini")
os.environ["FICGRAB_STATIC"] = str(ROOT / "static")

import app as ficapp          # noqa: E402
import fic_core               # noqa: E402

client = ficapp.app.test_client()
failures = []


def check(cond, label, extra=""):
    print(("  ok    " if cond else "  FAIL  ") + label + (("   " + str(extra)) if extra and not cond else ""))
    if not cond:
        failures.append(label)


def wait(job_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get("/api/jobs/" + job_id).get_json()
        if j["status"] in ("done", "error", "cancelled"):
            return j
        time.sleep(0.1)
    raise TimeoutError(job_id)


def lookup(url, adult=False):
    r = client.post("/api/preview", json={"url": url, "adult": adult}).get_json()
    return r, wait(r["id"])


def download(**body):
    r = client.post("/api/download", json=body).get_json()
    return r, wait(r["id"], 120)


def png_cover():
    try:
        from PIL import Image
    except ImportError:
        return None
    buf = io.BytesIO()
    Image.new("RGB", (400, 600), (40, 30, 90)).save(buf, "JPEG")
    return buf.getvalue()


def validate(path, label):
    try:
        from epubcheck import EpubCheck
    except ImportError:
        return
    r = EpubCheck(str(path))
    errs = {(m.id, re.sub(r"\s+", " ", m.message)[:100]) for m in r.messages if m.level in ("ERROR", "FATAL")}
    # the fake site's chapter text contains deliberately odd HTML; anything else is ours
    ours = [e for e in errs if 'element "s" not allowed' not in e[1]]
    check(not ours, "EPUBCheck: no structural errors in " + label, ours[:3])


print("URL cleanup")
cases = [
    ("https://archiveofourown.org/works/123/chapters/456", "https://archiveofourown.org/works/123", "story"),
    ("https://archiveofourown.org/works/123/chapters/456#workskin", "https://archiveofourown.org/works/123", "story"),
    ("http://www.archiveofourown.org/works/123?view_adult=true&view_full_work=true", "https://www.archiveofourown.org/works/123", "story"),
    ("https://archiveofourown.org/collections/Foo/works/123/chapters/9", "https://archiveofourown.org/works/123", "story"),
    ("archiveofourown.org/works/123/navigate", "https://archiveofourown.org/works/123", "story"),
    ("https://archiveofourown.org/series/777?page=2", "https://archiveofourown.org/series/777", "series"),
    ("https://archiveofourown.org/works/123", "https://archiveofourown.org/works/123", "story"),
    ("https://www.fanfiction.net/s/123/4/Title", "https://www.fanfiction.net/s/123/4/Title", "story"),
    ("  <https://ao3.org/works/5/chapters/6>  ", "https://ao3.org/works/5", "story"),
]
for raw, want, kind in cases:
    got, k, _ = fic_core.clean_url(raw)
    check(got == want and k == kind, "clean_url(%s)" % raw[:60], (got, k))
check(fic_core.clean_url("https://archiveofourown.org/works/1/chapters/2")[2] == "Chapter link trimmed to the whole story", "chapter trim is announced")
check(fic_core.clean_url("https://archiveofourown.org/works/1")[2] is None, "an already-clean link says nothing")
check(fic_core.series_filename("The Great Test", [1, 2, 3], 3) == "The Great Test.epub", "series name, whole series")
check(fic_core.series_filename("The Great Test", [2, 3, 4, 7], 9) == "The Great Test (parts 2-4,7).epub", "series name, some parts")

print("Story preview, then download reusing it")
r, j = lookup("http://test1.com?sid=5")
check(j["status"] == "done" and j["result"]["kind"] == "story", "preview finishes", j)
res = j["result"]
check(res["title"] == "Test Story Title 5", "preview shows the title", res["title"])
check(bool(res["author"]) and bool(res["chapters"]), "preview shows author and chapter count", res)
check(bool(res["series"]) and "seriesid=1" in res["series_url"], "preview knows the story is in a series", res)
before = list((TMP / "lib").glob("*.epub"))
r, j = download(url="http://test1.com?sid=5", mode="normal")
check(j["status"] == "done" and j["filename"], "download finishes", j)
path = TMP / "lib" / j["filename"]
check(path.is_file() and zipfile.is_zipfile(path), "EPUB written to the library")
check(not [p for p in (TMP / "lib").iterdir() if p.name.startswith(".")], "no temp files left behind")
check(j["progress"] == 1.0 and j["title"] == "Test Story Title 5", "progress and title reported", (j["progress"], j["title"]))
validate(path, "single story")

print("Custom cover on a download")
cov = png_cover()
if cov:
    up = client.post("/api/cover", data={"file": (io.BytesIO(cov), "c.jpg")}, content_type="multipart/form-data").get_json()
    check("token" in up, "cover upload accepted", up)
    bad = client.post("/api/cover", data={"file": (io.BytesIO(b"not an image at all, sorry"), "c.txt")}, content_type="multipart/form-data")
    check(bad.status_code == 400, "non-image upload rejected")
    r, j = download(url="http://test1.com?sid=6", cover_token=up["token"])
    z = zipfile.ZipFile(TMP / "lib" / j["filename"])
    check(j["status"] == "done" and "OEBPS/images/ficgrab_cover.jpg" in z.namelist(), "cover stored in the EPUB")
    check(b"ficgrab-cover" in z.read("OEBPS/file0001.xhtml"), "cover shown at top of chapter 1 (default)")
    validate(TMP / "lib" / j["filename"], "story with cover")
    # change cover of an existing library book, as a separate cover page
    r = client.post("/api/library/%s/cover" % j["filename"], data={"file": (io.BytesIO(cov), "c.jpg"), "inline": "0"},
                    content_type="multipart/form-data")
    z = zipfile.ZipFile(TMP / "lib" / j["filename"])
    check(r.status_code == 200 and "OEBPS/cover.xhtml" in z.namelist() and b"ficgrab-cover" not in z.read("OEBPS/file0001.xhtml"),
          "library 'change cover' switches to a cover page", r.get_json())
else:
    print("  (Pillow not installed: cover checks skipped)")

print("Adult check")
r, j = lookup("http://test1.com?sid=665")
check(j["status"] == "error" and j["needs_adult"], "adult story asks for the 18+ tick", j)
r, j = lookup("http://test1.com?sid=665", adult=True)
check(j["status"] == "done", "adult story previews once ticked", j)
r, j = lookup("http://test1.com?sid=666")
check(j["status"] == "error" and "doesn't exist" in j["error"], "missing story gives a plain message", j["error"])

print("Series")
r, j = lookup("http://test1.com/seriesid=1")
check(j["status"] == "done" and j["result"]["kind"] == "series", "series preview finishes", j)
works = j["result"]["works"]
check(len(works) == 9 and works[0]["n"] == 1, "series lists its works", len(works))
pick = [w for w in works if w["n"] in (2, 3, 4)]
r, j = download(url="http://test1.com/seriesid=1", kind="series", works=pick, name=j["result"]["name"],
                desc=j["result"]["desc"], total=len(works), cover_token=None)
check(j["status"] == "done" and j["filename"] == "The Great Test (parts 2-4).epub", "partial series saved with a parts name", j)
mp = TMP / "lib" / j["filename"]
z = zipfile.ZipFile(mp)
check(sum(1 for n in z.namelist() if re.search(r"w\d\d_file\d{4}\.xhtml$", n)) == 27, "merged book holds all 27 chapters")
check(len([p for p in (TMP / "lib").iterdir() if p.name.startswith(".")]) == 0, "series temp folder cleaned up")
validate(mp, "merged series")
r, j = download(url="http://test1.com/seriesid=1", kind="series", works=works[:2], name="Two Of Nine", total=9, keep_parts=True)
names = sorted(p.name for p in (TMP / "lib").glob("*.epub"))
check(j["status"] == "done" and "Two Of Nine (parts 1-2).epub" in names and any("Test Story Title 1" in n for n in names),
      "'keep individual EPUBs' keeps the parts", names)
r = client.post("/api/download", json={"url": "http://test1.com/seriesid=1", "kind": "series", "works": []})
check(r.status_code == 400, "series with nothing selected is refused")

print("Update mode")
r, j = download(url="http://test1.com?sid=5", mode="update")
check(j["status"] == "done" and (j["note"] == "Already up to date" or j["filename"]), "update of an unchanged story is not an error", j)

print("Cancel")
fic_core.prepare()
r = client.post("/api/download", json={"url": "http://test1.com?sid=670"}).get_json()   # sleeps during download
time.sleep(0.4)
t0 = time.time()
c = client.post("/api/jobs/%s/cancel" % r["id"]).get_json()
check(c["status"] == "cancelled" and time.time() - t0 < 1, "cancel is instant in the UI", c["status"])
time.sleep(0.5)
nxt = client.post("/api/download", json={"url": "http://test1.com?sid=7"}).get_json()
jn = wait(nxt["id"], 30)
check(jn["status"] == "done", "next download works after a cancel (lock released)", jn)
check(not [p for p in (TMP / "lib").iterdir() if p.name.startswith(".part")], "cancelled download leaves no partial file")
# cancelled while still waiting in the queue
fic_core.RUN_LOCK.acquire()
r = client.post("/api/download", json={"url": "http://test1.com?sid=8"}).get_json()
time.sleep(0.3)
q = client.post("/api/jobs/%s/cancel" % r["id"]).get_json()
fic_core.RUN_LOCK.release()
time.sleep(0.8)
check(q["status"] == "cancelled" and not any("Title 8" in p.name for p in (TMP / "lib").glob("*.epub")), "a queued download can be cancelled")
# cancelling a delay: the shimmed sleep must wake at once
job = fic_core.Job("story", "x")
fic_core._tls.job = job
import threading
threading.Timer(0.3, job.cancel_event.set).start()
t0 = time.time()
try:
    fic_core._TimeShim(False).sleep(10)
    woke = False
except fic_core.JobCancelled:
    woke = True
check(woke and time.time() - t0 < 2, "a 10-second request delay is cancelled within a moment", time.time() - t0)
fic_core._tls.job = None
# FanFicFare's pause after a request is now paid only if another request follows
job = fic_core.Job("story", "x")
fic_core._tls.job = job
fic_core._NEXT_REQUEST_AT = 0.0
t0 = time.time()
fic_core._TimeShim(True).sleep(1.2)
check(time.time() - t0 < 0.1, "the pause after the last request is not waited for", time.time() - t0)
t0 = time.time()
fic_core._wait_for_turn(job)
check(0.9 < time.time() - t0 < 2.0 and job.slept > 0.9, "...but the next request still waits it out", time.time() - t0)
t0 = time.time()
fic_core._wait_for_turn(job)
check(time.time() - t0 < 0.1, "and only once", time.time() - t0)
fic_core._TimeShim(True).sleep(30)
threading.Timer(0.3, job.cancel_event.set).start()
t0 = time.time()
try:
    fic_core._wait_for_turn(job)
    woke = False
except fic_core.JobCancelled:
    woke = True
check(woke and time.time() - t0 < 2, "an owed pause can be cancelled", time.time() - t0)
fic_core._tls.job = None
fic_core._NEXT_REQUEST_AT = 0.0

print("Settings")
s = client.post("/api/settings", json={"request_delay": "balanced", "cover_in_chapter1": False}).get_json()["settings"]
ini = ficapp.GENERATED_INI.read_text()
check("[archiveofourown.org]" in ini and "slow_down_sleep_time: 2.5" in ini, "request delay setting reaches FanFicFare's config")
cfg = fic_core.make_config("https://archiveofourown.org/works/1", [str(ficapp.GENERATED_INI)])
check(cfg.getConfig("slow_down_sleep_time") == "2.5", "FanFicFare reads the new AO3 delay", cfg.getConfig("slow_down_sleep_time"))
client.post("/api/settings", json={"request_delay": "default"})
cfg = fic_core.make_config("https://archiveofourown.org/works/1", [str(ficapp.GENERATED_INI)])
check(cfg.getConfig("slow_down_sleep_time") == "4", "'default' keeps FanFicFare's own 4s", cfg.getConfig("slow_down_sleep_time"))
client.post("/api/settings/reset")

print("Rate-limit warning")
fic_core._RATE_LIMITED_UNTIL = 0.0
st = client.get("/api/status").get_json()
check(st["rate_limited_seconds"] == 0 and st["version"], "no warning when nothing has happened", st)
msg, _ = fic_core.friendly_error(RuntimeError("Max retries exceeded (too many 429 error responses)"))
check("too many requests" in msg and "15 to 30 minutes" in msg, "a 429 failure gives the 'asking for a break' message", msg)
st = client.get("/api/status").get_json()
check(800 < st["rate_limited_seconds"] <= 900, "...and starts a 15 minute cooldown", st)
job = fic_core.Job("story", "x")
fic_core._tls.job = job
fic_core._NEXT_REQUEST_AT = 0.0
fic_core._TimeShim(True).sleep(1.5)
left = fic_core._NEXT_REQUEST_AT - time.monotonic()
check(3.5 < left <= 4.1, "during the cooldown every pause is at least 4 s", left)
fic_core._RATE_LIMITED_UNTIL = 0.0
fic_core._NEXT_REQUEST_AT = 0.0
fic_core._TimeShim(True).sleep(1.5)
left = fic_core._NEXT_REQUEST_AT - time.monotonic()
check(1.0 < left <= 1.6, "after it, the fast 1.5 s pause is back", left)
fic_core._NEXT_REQUEST_AT = 0.0
fic_core._tls.job = None
check(client.get("/api/speedtest").status_code == 404, "the speed-test page is gone from the release")

print("AO3 whole-work lookup (offline, fake AO3 pages)")
sys.path.insert(0, str(Path(__file__).parent))
import ao3_fixture as fx
from fanficfare import adapters as _ad, writers as _wr
from fanficfare.adapters.base_adapter import BaseSiteAdapter as _BSA
_real_get = _BSA.get_request
SEEN = []
MODE = {"full": "ok", "single": False}


def _fake(self, url, *a, **k):
    SEEN.append(url.replace("https://archiveofourown.org", ""))
    if url.endswith("/navigate"):
        return fx.NAVPAGE.replace('<li><a href="/works/123/chapters/12">2. Two</a> <span class="datetime">(2020-01-02)</span></li>', "") if MODE["single"] else fx.NAVPAGE
    if "view_full_work=true" in url:
        if MODE["full"] == "boom":
            MODE["full"] = "ok"      # fails once, then the site recovers
            raise OSError("simulated network failure")
        if MODE["full"] == "adult":
            MODE["full"] = "ok"      # the age-check page is only served to the first (cookie-less) request
            return fx.page(True, adult=True)
        return fx.page(True)
    return fx.page(False)


def ao3_run(full="ok", single=False, speedup=True):
    MODE.update(full=full, single=single)
    SEEN.clear()
    job = fic_core.Job("lookup", "x")
    fic_core._tls.job = job
    cfg = fic_core.make_config("https://archiveofourown.org/works/123", [], False)
    ad = _ad.getAdapter(cfg, "https://archiveofourown.org/works/123")
    if speedup:
        fic_core._use_full_work_for_info(ad, cfg)
    ad.getStoryMetadataOnly()
    lookup_reqs = list(SEEN)
    SEEN.clear()
    ad.getStory()
    out = Path(tempfile.mkdtemp()) / "t.epub"
    _wr.getWriter("epub", cfg, ad).writeStory(outfilename=str(out), forceOverwrite=True)
    import zipfile as _z
    with _z.ZipFile(out) as z:
        text = "".join(z.read(n).decode() for n in z.namelist() if re.search(r"file\d+\.xhtml$", n))
    fic_core._tls.job = None
    return lookup_reqs, list(SEEN), fic_core.describe_story(ad), text


_BSA.get_request = _fake
try:
    lk, dl, info, text = ao3_run()
    check(lk == ["/works/123/navigate", "/works/123?view_full_work=true"], "multi-chapter work: story info comes from the whole-work page", lk)
    check(dl == [], "...and the download needs no further request", dl)
    check(info["title"] == "My Test Story" and info["author"] == "Bob" and info["chapters"] == "2", "story info is complete", info)
    check("Text of chapter 1" in text and "Text of chapter 2" in text, "both chapters are in the EPUB")
    lk0, dl0, info0, text0 = ao3_run(speedup=False)
    check(lk0 == ["/works/123/navigate", "/works/123"] and dl0 == ["/works/123?view_full_work=true"], "plain FanFicFare makes the extra chapter-1 request", (lk0, dl0))
    check(info == info0 and text == text0, "same info and same chapter text as plain FanFicFare")
    lk, dl, info, text = ao3_run(full="adult")
    check("/works/123" in lk and "Text of chapter 2" in text, "an age-check page is not used; normal requests take over", (lk, dl))
    lk, dl, info, text = ao3_run(full="boom")
    check(info["title"] == "My Test Story" and "/works/123" in lk, "a failed whole-work request falls back to the normal ones", lk)
    lk, dl, info, text = ao3_run(single=True)
    check("/works/123?view_full_work=true" not in lk and "Text of chapter 1" in text, "single-chapter work: no whole-work request", lk)
finally:
    _BSA.get_request = _real_get
    fic_core._tls.job = None

print()
print("ALL CHECKS PASSED" if not failures else "%d CHECK(S) FAILED: %s" % (len(failures), failures))
sys.exit(1 if failures else 0)
