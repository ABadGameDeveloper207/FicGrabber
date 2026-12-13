"""EPUB post-processing for FicGrab: custom covers, and merging several EPUBs into one.

Works on the EPUBs FanFicFare writes (content.opf + toc.ncx at the root, chapters in
OEBPS/), but only uses generic OPF/NCX handling, so EPUBs made by this module also work.
Standard library only.
"""
import os
import posixpath
import re
import tempfile
import time
import uuid
import zipfile
from collections import OrderedDict
from html import escape
from urllib.parse import unquote, quote
from xml.dom import minidom

XHTML = "application/xhtml+xml"
NCX_TYPE = "application/x-dtbncx+xml"
COVER_MARK_RE = re.compile(rb"<!--ficgrab-cover-->.*?<!--/ficgrab-cover-->", re.S)
CHAPTER_RE = re.compile(r"(?:^|_)file\d{4}\.xhtml$")
NOT_CHAPTER_RE = re.compile(r"(?:^|_)(?:title_page|toc_page|log_page|cover|series_page)\.xhtml$")
MAX_IMAGE_BYTES = 12 * 1024 * 1024


# ------------------------------------------------------------------ zip helpers

def _read_zip(path):
    entries = OrderedDict()
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            if not info.filename.endswith("/"):
                entries[info.filename] = z.read(info.filename)
    return entries


def _write_zip(path, entries):
    """Write an EPUB atomically: 'mimetype' first and uncompressed, as the spec requires."""
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".epub-", suffix=".tmp", dir=folder)
    os.close(fd)
    try:
        now = time.localtime()[:6]
        with zipfile.ZipFile(tmp, "w") as z:
            info = zipfile.ZipInfo("mimetype", date_time=now)
            info.compress_type = zipfile.ZIP_STORED
            z.writestr(info, b"application/epub+zip")
            for name, data in entries.items():
                if name == "mimetype":
                    continue
                zi = zipfile.ZipInfo(name, date_time=now)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o644 << 16
                z.writestr(zi, data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _opf_path(entries):
    try:
        dom = minidom.parseString(entries["META-INF/container.xml"])
        for rf in dom.getElementsByTagName("rootfile"):
            p = rf.getAttribute("full-path")
            if p in entries:
                return p
    except (KeyError, Exception):  # noqa: BLE001
        pass
    if "content.opf" in entries:
        return "content.opf"
    for name in entries:
        if name.endswith(".opf"):
            return name
    raise ValueError("This file doesn't look like an EPUB (no package file found).")


def _one(dom, tag):
    found = dom.getElementsByTagName(tag)
    return found[0] if found else None


def _text(el):
    return "".join(n.data for n in el.childNodes if n.nodeType in (n.TEXT_NODE, n.CDATA_SECTION_NODE)).strip()


def _resolve(base_dir, href):
    return posixpath.normpath(posixpath.join(base_dir, unquote(href.split("#")[0])))


def _relative(from_dir, target):
    rel = posixpath.relpath(target, from_dir or ".")
    return quote(rel, safe="/-_.~")


# ------------------------------------------------------------------ images

def sniff_image(data):
    """Return (extension, media type) for JPEG/PNG/GIF bytes, or raise ValueError."""
    if not data or len(data) < 16:
        raise ValueError("That image file is empty.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("That image is too large (limit 12 MB).")
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    if data[:4] == b"GIF8":
        return "gif", "image/gif"
    raise ValueError("Please use a JPEG, PNG or GIF image.")


# ------------------------------------------------------------------ custom cover

def apply_cover(epub_path, image_bytes, in_first_chapter=True):
    """Replace (or add) the cover of an EPUB.

    The image always becomes the book's cover (what library apps show as the thumbnail).
    in_first_chapter=True also shows it at the top of the first chapter and skips the
    separate cover page; False adds a normal cover page as the first page instead.
    Safe to run repeatedly: earlier custom covers are replaced.
    """
    ext, mime = sniff_image(image_bytes)
    entries = _read_zip(epub_path)
    opf_path = _opf_path(entries)
    opf_dir = posixpath.dirname(opf_path)
    opf = minidom.parseString(entries[opf_path])
    package = opf.documentElement
    manifest, spine, metadata = _one(opf, "manifest"), _one(opf, "spine"), _one(opf, "metadata")
    if manifest is None or spine is None or metadata is None:
        raise ValueError("This EPUB's package file is missing its manifest, spine or metadata.")

    # 1. take out any existing cover (the site's own, or one we added before)
    cover_metas = [m for m in metadata.getElementsByTagName("meta") if m.getAttribute("name") == "cover"]
    old_image_ids = {m.getAttribute("content") for m in cover_metas}
    dropped = set()
    for item in list(manifest.getElementsByTagName("item")):
        iid = item.getAttribute("id")
        if iid in old_image_ids or iid == "cover" or iid.startswith("ficgrab-cover"):
            dropped.add(iid)
            entries.pop(_resolve(opf_dir, item.getAttribute("href")), None)
            manifest.removeChild(item)
    for ref in list(spine.getElementsByTagName("itemref")):
        if ref.getAttribute("idref") in dropped:
            spine.removeChild(ref)
    for m in cover_metas:
        m.parentNode.removeChild(m)
    for guide in list(opf.getElementsByTagName("guide")):
        for ref in list(guide.getElementsByTagName("reference")):
            if ref.getAttribute("type") == "cover":
                guide.removeChild(ref)
        if not guide.getElementsByTagName("reference"):
            guide.parentNode.removeChild(guide)

    # 2. strip a block we injected into a chapter earlier
    for name, data in list(entries.items()):
        if name.endswith((".xhtml", ".html")) and b"<!--ficgrab-cover-->" in data:
            entries[name] = COVER_MARK_RE.sub(b"", data)

    # 3. find the first real chapter
    by_id = {i.getAttribute("id"): i for i in manifest.getElementsByTagName("item")}
    chapter_path = fallback_path = None
    for ref in spine.getElementsByTagName("itemref"):
        item = by_id.get(ref.getAttribute("idref"))
        if item is None or item.getAttribute("media-type") != XHTML:
            continue
        path = _resolve(opf_dir, item.getAttribute("href"))
        base = posixpath.basename(path)
        if CHAPTER_RE.search(base):
            chapter_path = path
            break
        if fallback_path is None and not NOT_CHAPTER_RE.search(base):
            fallback_path = path
    chapter_path = chapter_path or fallback_path
    content_dir = posixpath.dirname(chapter_path) if chapter_path else opf_dir

    # 4. add the image
    img_path = posixpath.join(content_dir, "images", "ficgrab_cover." + ext)
    entries[img_path] = image_bytes
    img_attrs = {"id": "ficgrab-cover-img", "href": _relative(opf_dir, img_path), "media-type": mime}
    if package.getAttribute("version").startswith("3"):
        img_attrs["properties"] = "cover-image"
    manifest.appendChild(_el(opf, "item", img_attrs))
    metadata.appendChild(_el(opf, "meta", {"name": "cover", "content": "ficgrab-cover-img"}))
    rel_for_pages = "images/ficgrab_cover." + ext

    if in_first_chapter and chapter_path:
        block = ('<!--ficgrab-cover--><div class="ficgrab-cover" style="text-align:center; margin:0 0 1.5em 0;">'
                 '<img src="%s" alt="Cover" style="max-width:100%%; height:auto;"/></div><!--/ficgrab-cover-->'
                 % rel_for_pages).encode("utf-8")
        data = entries[chapter_path]
        m = re.search(rb"<body\b[^>]*>", data)
        if m is None:
            raise ValueError("Couldn't find the start of the first chapter to place the cover in.")
        entries[chapter_path] = data[:m.end()] + block + data[m.end():]
    else:
        page_path = posixpath.join(content_dir, "cover.xhtml")
        entries[page_path] = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en"><head><title>Cover</title>'
            '<style type="text/css" title="override_css">\n@page {padding: 0pt; margin:0pt}\n'
            'body { text-align: center; padding:0pt; margin: 0pt; }\ndiv { margin: 0pt; padding: 0pt; }\n'
            '</style></head><body class="fff_coverpage"><div>\n<img src="%s" alt="cover"/>\n</div></body></html>\n'
            % rel_for_pages).encode("utf-8")
        # the id of the cover page must be 'cover' for Nook (as FanFicFare does)
        manifest.appendChild(_el(opf, "item", {"id": "cover", "href": _relative(opf_dir, page_path),
                                               "media-type": XHTML}))
        first = spine.firstChild
        ref = _el(opf, "itemref", {"idref": "cover", "linear": "yes"})
        spine.insertBefore(ref, first) if first else spine.appendChild(ref)
        guide = _el(opf, "guide", {})
        guide.appendChild(_el(opf, "reference", {"type": "cover", "title": "Cover",
                                                  "href": _relative(opf_dir, page_path)}))
        package.appendChild(guide)

    entries[opf_path] = opf.toxml(encoding="utf-8")
    _write_zip(epub_path, entries)


def _el(dom, tag, attrs):
    e = dom.createElement(tag)
    for k, v in attrs.items():
        e.setAttribute(k, v)
    return e


# ------------------------------------------------------------------ merging

class _Source:
    """One EPUB read in for merging."""

    def __init__(self, path):
        self.path = path
        self.entries = _read_zip(path)
        self.opf_path = _opf_path(self.entries)
        self.dir = posixpath.dirname(self.opf_path)
        self.dom = minidom.parseString(self.entries[self.opf_path])
        meta = _one(self.dom, "metadata")
        self.title = self._dc(meta, "dc:title") or os.path.basename(path)
        self.authors = [t for t in (_text(e) for e in meta.getElementsByTagName("dc:creator")) if t]
        self.subjects = [t for t in (_text(e) for e in meta.getElementsByTagName("dc:subject")) if t]
        self.description = self._dc(meta, "dc:description")
        self.language = self._dc(meta, "dc:language") or "en"
        self.source_url = self._dc(meta, "dc:source")
        self.items = OrderedDict()   # id -> (zip path, media type)
        for it in _one(self.dom, "manifest").getElementsByTagName("item"):
            self.items[it.getAttribute("id")] = (_resolve(self.dir, it.getAttribute("href")),
                                                 it.getAttribute("media-type"))
        self.spine = [r.getAttribute("idref")
                      for r in _one(self.dom, "spine").getElementsByTagName("itemref")]
        cover_meta = [m for m in meta.getElementsByTagName("meta") if m.getAttribute("name") == "cover"]
        self.cover_image_id = cover_meta[0].getAttribute("content") if cover_meta else None
        self.ncx_path = next((p for (p, t) in self.items.values() if t == NCX_TYPE), None)

    @staticmethod
    def _dc(meta, tag):
        els = meta.getElementsByTagName(tag)
        return _text(els[0]) if els else ""

    def nav_points(self):
        """Flat list of (label, zip path of target) from the NCX, in reading order."""
        if not self.ncx_path or self.ncx_path not in self.entries:
            return []
        ncx = minidom.parseString(self.entries[self.ncx_path])
        out = []
        for np_ in ncx.getElementsByTagName("navPoint"):
            label_el = _one(np_, "text")
            content = _one(np_, "content")
            if label_el is None or content is None:
                continue
            out.append((_text(label_el),
                        _resolve(posixpath.dirname(self.ncx_path), content.getAttribute("src"))))
        return out


_REF_RE = re.compile(r"""(?P<q>["'])(?P<ref>[^"'#?<>\s]+)(?P<frag>[#?][^"'<>]*)?(?P=q)""")
_CSS_URL_RE = re.compile(r"""url\(\s*(?P<q>["']?)(?P<ref>[^)"']+)(?P=q)\s*\)""")


def _rewrite_refs(data, own_old_path, own_new_path, path_map):
    """Point links/images/stylesheets inside one file at the renamed copies."""
    old_dir, new_dir = posixpath.dirname(own_old_path), posixpath.dirname(own_new_path)

    def target(ref):
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", ref) or ref.startswith("/"):
            return None
        return path_map.get(posixpath.normpath(posixpath.join(old_dir, unquote(ref))))

    def sub_attr(m):
        new = target(m.group("ref"))
        if new is None:
            return m.group(0)
        return "%s%s%s%s" % (m.group("q"), _relative(new_dir, new), m.group("frag") or "", m.group("q"))

    def sub_css(m):
        new = target(m.group("ref"))
        if new is None:
            return m.group(0)
        return "url(%s%s%s)" % (m.group("q"), _relative(new_dir, new), m.group("q"))

    text = data.decode("utf-8", "surrogateescape")
    text = _REF_RE.sub(sub_attr, text)
    text = _CSS_URL_RE.sub(sub_css, text)
    return text.encode("utf-8", "surrogateescape")


def merge_epubs(paths, out_path, title, description="", source_url="", work_labels=None, subjects_extra=()):
    """Merge EPUBs (in the order given) into one book.

    Each source becomes a part with its own title page and chapters, grouped under its
    title in the table of contents, behind a generated 'series' page that lists them.
    Returns the number of chapters in the merged book.
    """
    if not paths:
        raise ValueError("Nothing to merge.")
    sources = [_Source(p) for p in paths]
    out = OrderedDict()
    manifest_xml, spine_ids, nav_parts = [], [], []
    play = [0]
    authors, subjects = [], []
    chapter_count = 0
    cover = None   # (page id) if a source brought its own cover

    def add_unique(target, values):
        for v in values:
            if v and v not in target:
                target.append(v)

    for n, src in enumerate(sources, 1):
        prefix = "w%02d_" % n
        path_map = {}
        for iid, (p, mtype) in src.items.items():
            if mtype == NCX_TYPE or p not in src.entries:
                continue
            base = posixpath.basename(p)
            if mtype.startswith("image/"):
                path_map[p] = "OEBPS/images/" + prefix + base
            else:
                path_map[p] = "OEBPS/" + prefix + base
        use_cover = cover is None and src.cover_image_id in src.items and "cover" in src.items
        ids = {}
        for iid, (p, mtype) in src.items.items():
            if p not in path_map:
                continue
            is_cover_part = iid == "cover" or iid == src.cover_image_id
            if is_cover_part and not use_cover:
                continue
            new_id = prefix + iid
            if is_cover_part:
                new_id = "cover" if iid == "cover" else "ficgrab-merged-cover-img"
            ids[iid] = new_id
            data = src.entries[p]
            if mtype in (XHTML, "text/css"):
                data = _rewrite_refs(data, p, path_map[p], path_map)
            out[path_map[p]] = data
            manifest_xml.append('<item id="%s" href="%s" media-type="%s"/>'
                                % (escape(new_id, True), escape(path_map[p], True), escape(mtype, True)))
        if use_cover:
            cover = ids.get("cover")
            cover_page = path_map[src.items["cover"][0]]
        part_ids = [ids[i] for i in src.spine if i in ids and i != "cover"]
        spine_ids.extend(part_ids)
        chapter_count += sum(1 for i in src.spine if i in src.items and CHAPTER_RE.search(posixpath.basename(src.items[i][0])))

        # table of contents: this work's title, with its chapters nested below
        first_old = next((i for i in src.spine if i in ids and i != "cover"), None)
        first_target = path_map.get(src.items[first_old][0]) if first_old else None
        label = (work_labels[n - 1] if work_labels and n - 1 < len(work_labels) else None) or src.title
        children = []
        for (lab, target_path) in src.nav_points():
            new_target = path_map.get(target_path)
            if new_target is None or new_target == first_target:
                continue
            children.append((lab, new_target))
        nav_parts.append((label, first_target, children))
        add_unique(authors, src.authors)
        add_unique(subjects, src.subjects)

    # a generated first page listing the parts
    series_rows = []
    for n, src in enumerate(sources, 1):
        _, first_target, _ = nav_parts[n - 1]
        label = nav_parts[n - 1][0]
        link = '<a href="%s">%s</a>' % (escape(posixpath.relpath(first_target, "OEBPS"), True), escape(label)) \
            if first_target else escape(label)
        by = (" by " + escape(", ".join(src.authors))) if src.authors else ""
        series_rows.append("<li>%s%s</li>" % (link, by))
    series_page = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>%s</title>'
        '<link href="%s" type="text/css" rel="stylesheet"/></head><body class="fff_titlepage">'
        '<h3>%s</h3>%s<p><b>Contains %d works:</b></p><ol>%s</ol></body></html>\n'
        % (escape(title), escape(posixpath.relpath(next(p for p in out if p.endswith(".css")), "OEBPS"), True)
           if any(p.endswith(".css") for p in out) else "",
           escape(title),
           ("<div>%s</div>" % description) if description and "<" in description else
           ("<p>%s</p>" % escape(description) if description else ""),
           len(sources), "".join(series_rows)))
    out["OEBPS/series_page.xhtml"] = series_page.encode("utf-8")
    manifest_xml.append('<item id="series_page" href="OEBPS/series_page.xhtml" media-type="%s"/>' % XHTML)
    spine_ids.insert(0, "series_page")

    # --- toc.ncx
    def navpoint(label, src, children):
        play[0] += 1
        pid = "np%d" % play[0]
        xml = '<navPoint id="%s" playOrder="%d"><navLabel><text>%s</text></navLabel><content src="%s"/>' % (
            pid, play[0] - 1, escape(label), escape(src or "", True))
        for (lab, tgt) in children:
            play[0] += 1
            xml += '<navPoint id="np%d" playOrder="%d"><navLabel><text>%s</text></navLabel><content src="%s"/></navPoint>' % (
                play[0], play[0] - 1, escape(lab), escape(tgt, True))
        return xml + "</navPoint>"

    uid = "ficgrab-merge:" + uuid.uuid4().hex
    nav = navpoint(title, "OEBPS/series_page.xhtml", []) + "".join(navpoint(*p) for p in nav_parts)
    depth = 2 if any(c for (_, _, c) in nav_parts) else 1
    out["toc.ncx"] = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<ncx version="2005-1" xmlns="http://www.daisy.org/z3986/2005/ncx/"><head>'
        '<meta name="dtb:uid" content="%s"/><meta name="dtb:depth" content="%d"/>'
        '<meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head>'
        '<docTitle><text>%s</text></docTitle><navMap>%s</navMap></ncx>\n'
        % (escape(uid, True), depth, escape(title), nav)).encode("utf-8")

    # --- content.opf
    md = ['<dc:identifier id="bookid">%s</dc:identifier>' % escape(uid),
          "<dc:title>%s</dc:title>" % escape(title)]
    md += ['<dc:creator opf:role="aut">%s</dc:creator>' % escape(a) for a in authors] or \
          ['<dc:creator opf:role="aut">Unknown</dc:creator>']
    md += ["<dc:contributor>FicGrab, merged from FanFicFare EPUBs</dc:contributor>",
           "<dc:language>%s</dc:language>" % escape(sources[0].language),
           '<dc:date opf:event="creation">%s</dc:date>' % time.strftime("%Y-%m-%d")]
    if description:
        plain = re.sub(r"<[^>]+>", " ", description)
        md.append("<dc:description>%s</dc:description>" % escape(re.sub(r"\s+", " ", plain).strip()))
    all_subjects = []
    add_unique(all_subjects, list(subjects_extra) + subjects)
    md += ["<dc:subject>%s</dc:subject>" % escape(s) for s in all_subjects[:150]]
    if source_url:
        md += ['<dc:source>%s</dc:source>' % escape(source_url)]
    guide = ""
    if cover:
        md.append('<meta name="cover" content="ficgrab-merged-cover-img"/>')
        guide = '<guide><reference type="cover" title="Cover" href="%s"/></guide>' % escape(cover_page, True)
        spine_ids.insert(0, "cover")
    out["content.opf"] = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package version="2.0" xmlns="http://www.idpf.org/2007/opf" unique-identifier="bookid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">%s</metadata>'
        '<manifest><item id="ncx" href="toc.ncx" media-type="%s"/>%s</manifest>'
        '<spine toc="ncx">%s</spine>%s</package>\n'
        % ("".join(md), NCX_TYPE, "".join(manifest_xml),
           "".join('<itemref idref="%s" linear="yes"/>' % escape(i, True) for i in spine_ids), guide)
    ).encode("utf-8")
    out["META-INF/container.xml"] = (
        '<?xml version="1.0"?>\n<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>\n'
    ).encode("utf-8")
    # container first (after mimetype, which _write_zip adds), then the rest
    ordered = OrderedDict((k, out[k]) for k in ["META-INF/container.xml", "content.opf", "toc.ncx"])
    for k, v in out.items():
        ordered.setdefault(k, v)
    _write_zip(out_path, ordered)
    return chapter_count
