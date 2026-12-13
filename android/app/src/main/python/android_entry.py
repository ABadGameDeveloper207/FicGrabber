"""Entry point called from MainActivity.java (via Chaquopy) to start the Flask server."""
import os
import traceback


def _describe_sources():
    """Which copies of our files did this build actually contain? Shown if startup fails."""
    import importlib.util
    lines = []
    for name in ("app", "fic_core", "epub_tools"):
        try:
            spec = importlib.util.find_spec(name)
            origin = spec.origin if spec else None
            if not origin:
                lines.append("%s: NOT FOUND" % name)
                continue
            with open(origin, "rb") as f:
                data = f.read()
            text = data.decode("utf-8", "replace").splitlines()
            lines.append("%s: %d bytes, %d lines" % (name, len(data), len(text)))
            lines.append("   line1: %r" % (text[0][:70] if text else ""))
            imports = [t.strip() for t in text if t.startswith(("import ", "from "))][:4]
            lines.append("   imports: %s" % "; ".join(imports))
        except Exception as e:  # noqa: BLE001
            lines.append("%s: could not inspect (%s)" % (name, e))
    return "\n".join(lines)


def start(library, static, ini, port):
    os.environ["FICGRAB_LIBRARY"] = library
    os.environ["FICGRAB_STATIC"] = static
    os.environ["FICGRAB_PERSONAL_INI"] = ini
    try:
        import app as ficgrab  # app.py is copied in at build time (see app/build.gradle)
    except BaseException:  # noqa: BLE001
        raise RuntimeError("FicGrab could not load.\n\n%s\n\n%s" % (_describe_sources(), traceback.format_exc()))

    # Loopback only: nothing outside the phone can reach it.
    ficgrab.app.run(host="127.0.0.1", port=int(port), threaded=True,
                    use_reloader=False, debug=False)
