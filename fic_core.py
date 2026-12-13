"""FicGrab core: everything that talks to FanFicFare. No web framework in here.

Flow: clean_url() -> run_lookup() previews a story or series -> run_job() downloads it.
A lookup keeps FanFicFare's adapter in a short-lived cache, and the download reuses it, so
previewing a story costs nothing extra on the network.
"""
import contextlib
import io
import logging
import os
import re
import shutil
import threading
import time
import uuid
import warnings
from collections import OrderedDict
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import epub_tools

# FanFicFare's dependencies (bs4) emit a deprecation warning on nearly every call. They are
# harmless, hide real progress, and cost time to format, so drop them.
warnings.simplefilter("ignore")
logging.getLogger("fanficfare").setLevel(logging.WARNING)


class JobCancelled(BaseException):
    """Raised inside a download to stop it. BaseException so FanFicFare's own
    'except Exception: keep going' handlers can't swallow it."""


# ---------------------------------------------------------------------------- jobs

TERMINAL = ("done", "error", "cancelled")
_tls = threading.local()           # the job running on the current thread
RUN_LOCK = threading.Lock()        # one download at a time: polite to the sites


class Job:
    def __init__(self, kind, url):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind            # 'lookup' | 'story' | 'series'
        self.url = url
        self.status = "queued"      # queued | running | done | error | cancelled
        self.phase = ""
        self.detail = ""
        self.progress = None        # 0..1, or None when unknown
        self.title = ""
        self.filename = None
        self.error = None
        self.note = None
        self.result = None          # lookup result
        self.needs_adult = False
        self.created = time.time()
        self.started = None
        self.finished = None
        self.requests = 0
        self.slept = 0.0
        self.parse_secs = 0.0       # time spent turning pages into soup
        self.reqlog = []            # [(what, seconds waiting on the site, KB, from cache)]
        self.cancel_event = threading.Event()
        self.thread = None

    def check(self):
        if self.cancel_event.is_set():
            raise JobCancelled()

    def finish(self, status, **kw):
        if self.status in TERMINAL:     # e.g. already cancelled from the UI
            return
        for k, v in kw.items():
            setattr(self, k, v)
        self.status = status
        self.finished = time.time()

    def cancel(self):
        if self.status in TERMINAL:
            return False
        self.cancel_event.set()
        self.finish("cancelled")
        # If the worker is stuck in a call that can't be interrupted politely, force it out.
        t = threading.Timer(4.0, _force_stop, args=(self.thread,))
        t.daemon = True
        t.start()
        return True

    def to_dict(self):
        end = self.finished or time.time()
        return {
            "id": self.id, "kind": self.kind, "url": self.url, "status": self.status,
            "phase": self.phase, "detail": self.detail, "progress": self.progress,
            "title": self.title, "filename": self.filename, "error": self.error,
            "note": self.note, "result": self.result, "needs_adult": self.needs_adult,
            "elapsed": round(end - self.started, 1) if self.started else 0,
            "requests": self.requests, "slept": round(self.slept, 1),
            "parse": round(self.parse_secs, 1),
            "reqlog": [list(r) for r in self.reqlog],
        }


def _force_stop(thread):
    """Last resort: raise JobCancelled inside a worker thread that ignored the cancel flag."""
    if thread is None or not thread.is_alive():
        return
    try:
        import ctypes
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(thread.ident), ctypes.py_object(JobCancelled))
    except Exception:  # noqa: BLE001
        pass


# FanFicFare pauses *after* every request, so the last request of a lookup or download ends
# with a pointless pause just before the result is shown. Instead we note when the next request
# may go out and wait for that moment only if another request actually follows. The spacing
# between requests is exactly the same; the trailing pause is simply never paid.
_NEXT_REQUEST_AT = 0.0

# When a site answers "too many requests" (HTTP 429) we remember it for a while: the app shows a
# warning, and every pause between requests becomes at least COOLDOWN_PAUSE seconds until the
# cooldown ends, so the next try is gentler without the user changing any setting.
RATE_COOLDOWN = 15 * 60
COOLDOWN_PAUSE = 4.0
_RATE_LIMITED_UNTIL = 0.0


def note_rate_limited():
    global _RATE_LIMITED_UNTIL
    _RATE_LIMITED_UNTIL = time.time() + RATE_COOLDOWN


def rate_limit_left():
    """Seconds of cooldown left (0 when everything is normal)."""
    return max(0, int(_RATE_LIMITED_UNTIL - time.time()))


def _wait_for_turn(job):
    """Called before each request: pay any pause still owed from the previous one."""
    global _NEXT_REQUEST_AT
    left = _NEXT_REQUEST_AT - time.monotonic()
    _NEXT_REQUEST_AT = 0.0
    if left > 0:
        t0 = time.monotonic()
        stopped = job.cancel_event.wait(left)
        job.slept += time.monotonic() - t0
        if stopped:
            raise JobCancelled()


class _TimeShim:
    """Stands in for the `time` module inside FanFicFare's request-delay code (defer=True)
    and urllib3's retry back-off (defer=False), so waiting can be cancelled instantly and is
    counted per job."""

    def __init__(self, defer):
        self._defer = defer

    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, secs):
        global _NEXT_REQUEST_AT
        job = getattr(_tls, "job", None)
        if job is None:
            return time.sleep(secs)
        if self._defer:
            if rate_limit_left():
                secs = max(secs, COOLDOWN_PAUSE)
            _NEXT_REQUEST_AT = max(_NEXT_REQUEST_AT, time.monotonic() + max(0.0, secs))
            return None
        t0 = time.monotonic()
        stopped = job.cancel_event.wait(max(0.0, secs))
        job.slept += time.monotonic() - t0
        if stopped:
            raise JobCancelled()


def _install_shims():
    for modpath, defer in (("fanficfare.fetchers.decorators", True), ("urllib3.util.retry", False)):
        try:
            mod = __import__(modpath, fromlist=["time"])
            if hasattr(mod, "time"):
                mod.time = _TimeShim(defer)
        except Exception:  # noqa: BLE001  (cancel still works, just less instantly)
            pass


_shims_installed = False


def _time_parsing():
    """Add up the time FanFicFare spends parsing pages, so the Debug page can show it."""
    try:
        from fanficfare.adapters.base_adapter import BaseSiteAdapter
        orig = BaseSiteAdapter.make_soup

        def make_soup(self, data):
            t0 = time.monotonic()
            try:
                return orig(self, data)
            finally:
                job = getattr(_tls, "job", None)
                if job is not None:
                    job.parse_secs += time.monotonic() - t0
        BaseSiteAdapter.make_soup = make_soup
    except Exception:  # noqa: BLE001
        pass


def prepare():
    """Import FanFicFare (slow, so done in the background at start-up) and install the shims."""
    global _shims_installed
    from fanficfare import adapters, cli, writers  # noqa: F401
    if not _shims_installed:
        _install_shims()
        _time_parsing()
        _shims_installed = True


# ---------------------------------------------------------------------------- URLs

AO3_HOSTS = ("archiveofourown.org", "archiveofourown.com", "archiveofourown.net",
             "archiveofourown.gay", "ao3.org")
SERIES_HINT = re.compile(r"seriesid=|series\.php\?s(erie)?sid=\d+|/series/\d+", re.I)


def clean_url(raw):
    """Tidy a pasted link. Returns (url, kind, note), kind being 'story', 'series' or 'other'.

    AO3 chapter links (/works/123/chapters/456) become the whole story (/works/123), which also
    saves FanFicFare a request. Collections, query strings and #fragments are dropped too.
    """
    url = (raw or "").strip().strip("<>\"'").strip()
    if not url:
        return "", "other", None
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I) and re.match(r"^(www\.)?(archiveofourown|ao3)\.", url, re.I):
        url = "https://" + url
    parts = urlsplit(url)
    host = parts.netloc.lower()
    bare = host[4:] if host.startswith("www.") else host
    if bare in AO3_HOSTS:
        m = re.match(r"^(?:/collections/[^/]+)?/works/(\d+)", parts.path)
        if m:
            clean = urlunsplit(("https", parts.netloc, "/works/" + m.group(1), "", ""))
            note = None
            if "/chapters/" in parts.path:
                note = "Chapter link trimmed to the whole story"
            elif clean != url.rstrip("/"):
                note = "Link cleaned up"
            return clean, "story", note
        m = re.match(r"^/series/(\d+)", parts.path)
        if m:
            clean = urlunsplit(("https", parts.netloc, "/series/" + m.group(1), "", ""))
            return clean, "series", ("Link cleaned up" if clean != url.rstrip("/") else None)
        return url, "other", None
    return url, ("series" if SERIES_HINT.search(url) else "story"), None


def safe_filename(name, default="Story"):
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", " ", name or "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:140] or default


def _ranges(nums):
    nums = sorted(set(nums))
    out, start, prev = [], None, None
    for n in nums:
        if start is None:
            start = prev = n
        elif n == prev + 1:
            prev = n
        else:
            out.append((start, prev))
            start = prev = n
    if start is not None:
        out.append((start, prev))
    return ",".join(str(a) if a == b else "%d-%d" % (a, b) for a, b in out)


def series_filename(name, positions, total):
    base = safe_filename(name, "Series")
    if total and len(set(positions)) >= total:
        return base + ".epub"
    return "%s (parts %s).epub" % (base, _ranges(positions))


# ---------------------------------------------------------------------------- FanFicFare setup

def make_config(url, cfg_files, adult=False, overrides=()):
    from fanficfare import cli
    argv = ["-f", "epub", "--non-interactive"]
    if adult:
        argv += ["-o", "is_adult=true"]
    for o in overrides:
        argv += ["-o", o]
    for f in cfg_files:
        argv += ["-c", str(f)]
    argv.append(url)
    options, _ = cli.mkParser(False, None).parse_args(argv)
    cli.expandOptions(options)
    return cli.get_configuration(url, None, None, options)


def _time_fetcher(fetcher):
    """Record how long each real request spent waiting on the site (excluding our own pauses)."""
    if getattr(fetcher, "_ficgrab_timed", False):
        return
    inner = fetcher.do_request

    def timed(method, url, *a, **k):
        job = getattr(_tls, "job", None)
        t0, s0 = time.monotonic(), (job.slept if job else 0.0)
        size, cached = 0, False
        try:
            resp = inner(method, url, *a, **k)
            try:
                size = len(resp.content) // 1024
                cached = bool(resp.fromcache)
            except Exception:  # noqa: BLE001
                pass
            return resp
        finally:
            if job is not None:
                sp = urlsplit(url)
                what = sp.path + (("?" + sp.query[:24]) if sp.query else "")
                dt = time.monotonic() - t0 - (job.slept - s0)
                job.reqlog.append((what[-48:], round(max(dt, 0.0), 1), size, cached))
    fetcher.do_request = timed
    fetcher._ficgrab_timed = True


def _wire(job, cfg):
    """FanFicFare calls this before every request: count it, and stop if cancelled."""
    try:
        _time_fetcher(cfg.get_fetcher())
    except Exception:  # noqa: BLE001  (timing is a nicety)
        cfg.get_fetcher()

    def quit_fn():
        job.requests += 1
        if job.cancel_event.is_set():
            raise JobCancelled()
        _wait_for_turn(job)
        return False
    cfg.set_quit(quit_fn)


_PREVIEWS = OrderedDict()
_PLOCK = threading.Lock()
PREVIEW_TTL = 20 * 60


def _cache_put(key, adapter, cfg):
    with _PLOCK:
        _PREVIEWS[key] = (time.time(), adapter, cfg)
        while len(_PREVIEWS) > 6:
            _PREVIEWS.popitem(last=False)


def _cache_take(key):
    with _PLOCK:
        entry = _PREVIEWS.pop(key, None)
    if entry and time.time() - entry[0] < PREVIEW_TTL:
        return entry[1], entry[2]
    return None


def _plain(html, limit=700):
    if not html:
        return ""
    text = re.sub(r"(?i)<\s*(br|/p|/div)\s*/?>", "\n", str(html))
    text = unescape(re.sub(r"<[^>]+>", "", text))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def friendly_error(e):
    """(message, needs_adult) for showing to the user."""
    try:
        from fanficfare import exceptions as X
    except Exception:  # noqa: BLE001
        X = None
    if X is not None:
        if isinstance(e, X.AdultCheckRequired):
            return "This story is marked adult. Tick “I'm 18+” and try again.", True
        if isinstance(e, X.StoryDoesNotExist):
            return "That story doesn't exist, or it's been deleted or made private.", False
        if isinstance(e, X.FailedToLogin):
            return ("That story needs a login. Add your username and password in Settings > Advanced "
                    "(for example under [archiveofourown.org])."), False
        if isinstance(e, X.UnknownSite):
            return "FanFicFare doesn't support that site.", False
        if isinstance(e, X.InvalidStoryURL):
            return "That doesn't look like a story link FanFicFare understands.", False
        if isinstance(e, X.HTTPErrorFFF):
            code = getattr(e, "status_code", None)
            if code == 429:
                note_rate_limited()
                return ("The site asked us to slow down (HTTP 429, too many requests). "
                        "Wait 15 to 30 minutes, or switch between Wi-Fi and mobile data."), False
            return "The site returned an error (HTTP %s)." % code, False
        if isinstance(e, X.FailedToDownload):
            return str(e)[:300], False
    name = type(e).__name__
    msg = str(e)
    if "429" in msg or "too many" in msg.lower() or "RetryError" in name:
        note_rate_limited()
        return ("AO3 is asking for a break: it answered \u201ctoo many requests\u201d (HTTP 429). "
                "Wait 15 to 30 minutes before the next try, or switch between Wi-Fi and mobile data."), False
    if "ProxyError" in name or "ConnectionError" in name or "Timeout" in name or "SSLError" in name:
        return "Couldn't reach the site. Check your connection and try again.", False
    return ("%s: %s" % (name, msg))[:300], False


# ---------------------------------------------------------------------------- lookup (preview)

def describe_story(adapter):
    s = adapter.story
    g = lambda k: (s.getMetadata(k) or "").strip()  # noqa: E731
    fandoms = g("fandoms") or g("category")
    chapters = g("numChapters")
    total = g("chapterstotal")
    series, series_url = g("series"), g("seriesUrl")
    return {
        "kind": "story", "url": adapter.url, "title": g("title") or "Untitled",
        "author": g("author"), "summary": _plain(g("description")),
        "chapters": chapters, "chapters_total": total, "words": g("numWords"),
        "status": g("status"), "rating": g("rating"),
        "fandoms": "" if fandoms == "None" else fandoms,
        "updated": g("dateUpdated"), "series": series, "series_url": series_url,
    }


def _use_full_work_for_info(adapter, cfg):
    """AO3: read the story info from the whole-work page instead of the chapter-1 page.

    FanFicFare normally fetches /works/ID (chapter 1) just for the title, tags and stats, and
    later /works/ID?view_full_work=true for the text. On big works the chapter-1 page can take
    ~50 s to arrive while the whole-work page comes back in a few seconds, so we fetch the
    whole-work page first and hand it to FanFicFare in place of the chapter-1 page. FanFicFare
    has built-in support for exactly this (readers who set AO3 to "show the whole work by
    default" get it), and the download then needs no further request for the text.
    Anything unexpected falls back to the normal requests."""
    if not hasattr(adapter, "populate_whole_work"):
        return
    try:
        if not adapter.getConfig("use_view_full_work", True) or adapter.getConfig("always_reload_first_chapter"):
            return
    except Exception:  # noqa: BLE001
        return
    orig = adapter.get_request
    state = {"nav": None, "tried": False}

    def looks_like_work(page):
        return isinstance(page, str) and "bychapter" in page and re.search(r'id="chapter-\d+"', page) is not None

    def get_request(url, *a, **k):
        addurl = getattr(adapter, "addurl", "")
        base = adapter.url
        if url == base + addurl and state["nav"] is not None and not state["tried"]:
            state["tried"] = True
            ids = set(re.findall(r'href="/works/%s/chapters/(\d+)"' % re.escape(adapter.story.getMetadata("storyId") or ""),
                                 state["nav"]))
            if len(ids) > 1:
                full_url = base + "?view_full_work=true" + addurl.replace("?", "&")
                try:
                    page = orig(full_url)
                    if looks_like_work(page):
                        return page
                    # An age-check or error page: make sure FanFicFare never reuses it from its cache.
                    try:
                        cfg.get_basic_cache().basic_cache.pop(full_url, None)
                    except Exception:  # noqa: BLE001
                        pass
                except Exception:  # noqa: BLE001  (JobCancelled is a BaseException and passes through)
                    pass
        data = orig(url, *a, **k)
        if url == base + "/navigate" + addurl:
            state["nav"] = data
        return data

    adapter.get_request = get_request


def _lookup_story(job, url, cfg_files, adult, sig):
    from fanficfare import adapters
    cfg = make_config(url, cfg_files, adult)
    _wire(job, cfg)
    job.phase = "Reading story info"
    adapter = adapters.getAdapter(cfg, url)
    _use_full_work_for_info(adapter, cfg)
    adapter.getStoryMetadataOnly()
    _cache_put((url, bool(adult), (), sig), adapter, cfg)
    return describe_story(adapter)


def _lookup_series(job, url, cfg_files, adult):
    from fanficfare.geturls import GetURLs
    cfg = make_config(url, cfg_files, adult)
    _wire(job, cfg)
    job.phase = "Reading series"
    data = GetURLs(cfg).get_urls_from_page(url)
    urls = data.get("urllist") or []
    if not urls:
        raise ValueError("No stories were found on that page.")
    details = data.get("storydata") or []
    works = []
    for i, u in enumerate(urls):
        m = details[i] if i < len(details) and isinstance(details[i], dict) else {}
        works.append({"n": i + 1, "url": u,
                      "title": _plain(m.get("title"), 160) or "Work %d" % (i + 1),
                      "author": _plain(m.get("author"), 80),
                      "words": str(m.get("numWords") or ""),
                      "chapters": str(m.get("numChapters") or ""),
                      "status": str(m.get("status") or "")})
    return {"kind": "series", "url": url, "name": _plain(data.get("name"), 200) or "Series",
            "desc": _plain(data.get("desc")), "desc_html": str(data.get("desc") or ""),
            "status": str(data.get("status") or ""), "works": works}


def run_lookup(job, url, kind_hint, cfg_files, adult, sig):
    _tls.job = job
    job.status, job.started = "running", time.time()
    try:
        prepare()
        if kind_hint == "series":
            result = _lookup_series(job, url, cfg_files, adult)
        else:
            try:
                result = _lookup_story(job, url, cfg_files, adult, sig)
            except Exception as e:  # noqa: BLE001
                from fanficfare import exceptions as X
                if isinstance(e, X.InvalidStoryURL):    # maybe it's a series/list page
                    result = _lookup_series(job, url, cfg_files, adult)
                else:
                    raise
        job.finish("done", result=result)
    except JobCancelled:
        job.finish("cancelled")
    except BaseException as e:  # noqa: BLE001
        msg, adult_needed = friendly_error(e)
        job.finish("error", error=msg, needs_adult=adult_needed)
    finally:
        _tls.job = None


# ---------------------------------------------------------------------------- downloading

def _fetch_story_epub(job, url, out_path, cfg_files, adult, sig, overrides=(), span=(0.0, 1.0)):
    """Download one story into out_path. Returns (story, suggested file name)."""
    from fanficfare import adapters, writers
    key = (url, bool(adult), tuple(overrides), sig)
    cached = _cache_take(key)
    if cached:
        adapter, cfg = cached
        _wire(job, cfg)                 # point the quit hook at this job
    else:
        cfg = make_config(url, cfg_files, adult, overrides)
        _wire(job, cfg)
        job.phase = "Reading story info"
        job.progress = None
        adapter = adapters.getAdapter(cfg, url)
        _use_full_work_for_info(adapter, cfg)
    adapter.getStoryMetadataOnly()
    story = adapter.story
    job.title = (story.getMetadata("title") or "").strip() or job.title
    lo, hi = span
    total = max(1, story.getChapterCount())
    done = [0]

    def notify(pct, _url):
        done[0] += 1
        job.phase = "Downloading chapters"
        job.detail = (job.detail.split(" · ")[0] + " · " if job.detail.startswith("Work ") else "") + \
            "chapter %d of %d" % (min(done[0], total), total)
        job.progress = lo + (hi - lo) * 0.9 * pct
        job.check()

    job.phase = "Downloading chapters"
    job.progress = lo
    adapter.getStory(notify)
    job.check()
    job.phase = "Building EPUB"
    job.progress = lo + (hi - lo) * 0.92
    writer = writers.getWriter("epub", cfg, adapter)
    name = os.path.basename(writer.getOutputFileName())
    writer.writeStory(outfilename=str(out_path), forceOverwrite=True)
    job.progress = hi
    return story, safe_filename(name.rsplit(".", 1)[0]) + ".epub"


def _pause(job, secs):
    t0 = time.monotonic()
    stopped = job.cancel_event.wait(secs)
    job.slept += time.monotonic() - t0
    if stopped:
        raise JobCancelled()


def _download_story(job, spec, ctx):
    library = ctx["library"]
    tmp = library / (".part-%s.epub" % job.id)
    try:
        story, name = _fetch_story_epub(job, spec["url"], tmp, ctx["cfg_files"], spec["adult"], ctx["sig"])
        job.check()
        if spec.get("cover"):
            job.phase = "Adding cover"
            epub_tools.apply_cover(str(tmp), spec["cover"], spec.get("cover_inline", True))
        job.check()
        final = library / name
        os.replace(tmp, final)
        job.filename = final.name
    finally:
        if tmp.exists():
            tmp.unlink()


def _download_series(job, spec, ctx):
    library = ctx["library"]
    works = spec["works"]
    n = len(works)
    tmp = library / (".tmp-" + job.id)
    tmp.mkdir(exist_ok=True)
    try:
        parts = []
        for i, w in enumerate(works):
            job.check()
            job.title = w.get("title") or ""
            job.detail = "Work %d of %d" % (i + 1, n)
            path = tmp / ("part%02d.epub" % (i + 1))
            # EPUB 2 for every part: the merged book is built from EPUB 2 files.
            story, name = _fetch_story_epub(job, w["url"], path, ctx["cfg_files"], spec["adult"], ctx["sig"],
                                            overrides=("epub_version=2.0",), span=(i / n, (i + 1) / n))
            parts.append(path)
            if spec.get("keep_parts"):
                shutil.copy(path, library / name)
            if i < n - 1:
                job.phase = "Pausing between works"
                _pause(job, 2.5)
        job.check()
        job.phase, job.detail, job.progress = "Merging into one EPUB", "", 0.97
        merged = tmp / "merged.epub"
        epub_tools.merge_epubs([str(p) for p in parts], str(merged), spec["name"],
                               description=spec.get("desc_html") or spec.get("desc") or "",
                               source_url=spec["url"], subjects_extra=[spec["name"]])
        job.check()
        if spec.get("cover"):
            job.phase = "Adding cover"
            epub_tools.apply_cover(str(merged), spec["cover"], spec.get("cover_inline", True))
        job.check()
        final = library / series_filename(spec["name"], [w["n"] for w in works], spec.get("total") or 0)
        os.replace(merged, final)
        job.filename = final.name
        job.title = spec["name"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class _LiveLog(io.StringIO):
    """Collects FanFicFare's console output (update mode) and keeps the latest line for the UI."""

    def __init__(self, job):
        super().__init__()
        self.job = job
        self._partial = ""

    def write(self, s):
        n = super().write(s)
        self._partial += s
        if "\n" in self._partial:
            *lines, self._partial = self._partial.split("\n")
            for line in reversed(lines):
                if line.strip():
                    self.job.detail = line.strip()[:160]
                    break
        return n


def _update_story(job, spec, ctx):
    """'Update existing': FanFicFare's own epub-update logic, which only fetches new chapters."""
    from fanficfare import cli
    library = ctx["library"]
    argv = ["-f", "epub", "--non-interactive", "-u"]
    if spec["adult"]:
        argv += ["-o", "is_adult=true"]
    for f in ctx["cfg_files"]:
        argv += ["-c", str(f)]
    argv.append(spec["url"])
    before = {p.name: p.stat().st_mtime for p in library.glob("*.epub")}
    buf, old_cwd, error = _LiveLog(job), os.getcwd(), None
    job.phase = "Updating"
    try:
        os.chdir(library)
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            cli.main(argv)
    except SystemExit as e:
        if e.code not in (0, None):
            error = "FanFicFare exited with an error."
    finally:
        os.chdir(old_cwd)
    log = buf.getvalue()
    changed = sorted((p for p in library.glob("*.epub")
                      if p.name not in before or p.stat().st_mtime > before[p.name]),
                     key=lambda p: p.stat().st_mtime, reverse=True)
    if error:
        raise RuntimeError(error)
    if changed:
        job.filename = changed[0].name
        if spec.get("cover"):
            epub_tools.apply_cover(str(changed[0]), spec["cover"], spec.get("cover_inline", True))
        return
    if "already contains" in log or "Skipping" in log:
        job.note = "Already up to date"
        return
    lines = [l for l in log.strip().splitlines() if l.strip()]
    raise RuntimeError(lines[-1] if lines else "Nothing was downloaded.")


def run_job(job, spec, ctx):
    """Worker-thread entry point for a download. spec/ctx are plain dicts built by app.py."""
    _tls.job = job
    try:
        while not RUN_LOCK.acquire(timeout=0.4):        # wait for our turn, but stay cancellable
            if job.cancel_event.is_set():
                job.finish("cancelled")
                return
        try:
            job.check()
            job.status, job.started = "running", time.time()
            prepare()
            if spec["kind"] == "series":
                _download_series(job, spec, ctx)
            elif spec.get("mode") == "update":
                _update_story(job, spec, ctx)
            else:
                _download_story(job, spec, ctx)
            job.finish("done")
        finally:
            RUN_LOCK.release()
    except JobCancelled:
        job.finish("cancelled")
    except BaseException as e:  # noqa: BLE001  (never leave a job stuck on "running")
        msg, adult_needed = friendly_error(e)
        job.finish("error", error=msg, needs_adult=adult_needed)
    finally:
        _tls.job = None


def start(job, target, *args):
    job.thread = threading.Thread(target=target, args=(job,) + args, daemon=True, name="job-" + job.id)
    job.thread.start()
