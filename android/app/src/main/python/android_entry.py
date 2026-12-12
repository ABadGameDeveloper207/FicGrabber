"""Entry point called from MainActivity.java (via Chaquopy) to start the Flask server."""
import os


def start(library, static, ini, port):
    os.environ["FICGRAB_LIBRARY"] = library
    os.environ["FICGRAB_STATIC"] = static
    os.environ["FICGRAB_PERSONAL_INI"] = ini
    import app as ficgrab  # app.py is copied in at build time (see app/build.gradle)

    # Loopback only: nothing outside the phone can reach it.
    ficgrab.app.run(host="127.0.0.1", port=int(port), threaded=True,
                    use_reloader=False, debug=False)
