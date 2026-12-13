# FicGrab

A tiny mobile-first app that wraps [FanFicFare](https://github.com/JimmXinu/FanFicFare)
to download fanfiction as EPUBs. It runs two ways:

- **Android APK**: FanFicFare runs on the phone itself (Python embedded via Chaquopy)
- **Web app**: run `app.py` on a computer and open it from your phone

## Credits

FicGrab is a mobile front end for [FanFicFare](https://github.com/JimmXinu/FanFicFare)
by Jim Miller and contributors (Apache License 2.0), which does all of the actual
story downloading and EPUB building. This project is not affiliated with or endorsed
by FanFicFare or any of the story sites it supports.

The Android app embeds Python using [Chaquopy](https://chaquo.com/chaquopy/) and uses
Flask and other open-source libraries. See `THIRD_PARTY_NOTICES.md`.

## Build the APK

The `android/` folder is a complete Gradle project. You need network access to Google/Maven
and Gradle servers, so build it somewhere with normal internet.

### Option A: GitHub Actions (no local setup)

1. Push this whole folder to a new GitHub repo (`.github/workflows/build-apk.yml` is included).
2. Open the repo's **Actions** tab, run **Build APK** (it also runs on every push).
3. Download the **FicGrab-debug-apk** artifact, unzip it, and install `app-debug.apk`
   (allow "install unknown apps" for your browser/files app when prompted).

### Option B: Android Studio

1. **File > Open** the `android/` folder and let Gradle sync.
2. **Build > Build APK(s)**, or press Run with a phone/emulator connected.
3. APK path: `android/app/build/outputs/apk/debug/app-debug.apk`

### Option C: command line

With JDK 17, Android SDK (API 35) and Gradle 8.9 installed:

    cd android && gradle assembleDebug

The first build downloads Python and the pip packages (Chaquopy), so it takes a few minutes.

## Using the app

- **Paste a link.** FicGrab looks it up straight away and shows the title, author, length and
  summary before anything is downloaded. AO3 chapter links (`/works/123/chapters/456`) are
  trimmed to the whole story automatically.
- **Download EPUB.** A progress bar shows the chapter being fetched. **Cancel** stops it
  immediately, and nothing half-finished is left behind.
- **Series.** Paste an AO3 series link (or tap "view the whole series" on a work that belongs to
  one). Tick the works you want, or use All / None / a range, and they are merged into one EPUB
  with a series page and a two-level table of contents. "Also keep each work as its own EPUB"
  saves the separate files too.
- **Custom cover.** Pick a picture under the link box before downloading, or tap the picture
  button on any book in the library. By default it is the book's cover *and* appears at the top
  of chapter 1; untick that in Settings to get a separate cover page instead.
- **Update existing** fetches only new chapters of a story you already have.
- Tap the download arrow to save into `Downloads/FicGrab` (or the folder chosen in Settings)
  and pick a reader app to open it.
- In your browser, **Share** a story link to **FicGrab** and it pre-fills the address.
- Requires Android 10+ (minSdk 29). Built for arm64 phones and x86_64 emulators.

### Speed

Most of a download's time is FanFicFare's polite pause after every request to the site. For AO3
the default is about 4 s per request, and a story needs a few requests. FicGrab defaults to about
1.5 s (Settings > Speed); if AO3 starts answering "retry later", switch to Balanced or
FanFicFare's default. The lookup you see in the preview is reused by the download, so the story
page isn't fetched twice. Parsing is unchanged, so the EPUBs are identical to what FanFicFare
normally makes.

## Run as a web app instead

    pip install -r requirements.txt
    python app.py

Open `http://<computer-ip>:5000` on your phone. There is no authentication, so keep it on a
trusted network.

## Config

- `FICGRAB_LIBRARY`: where EPUBs are stored (default `./library`)
- `FICGRAB_PERSONAL_INI`: path to a FanFicFare `personal.ini` for site logins, cookies or
  output settings (default `./personal.ini` if it exists; on Android
  `<app files>/personal.ini`, which isn't exposed in the UI yet)
- `PORT`: web app only, default 5000

## How it fits together

- `app.py`: Flask routes (preview, download, cancel, library, covers, settings)
- `fic_core.py`: FanFicFare work in-process (Android can't spawn Python subprocesses): URL
  cleanup, previews, single and series downloads, cancellation, one download at a time
- `epub_tools.py`: standard-library EPUB editing: custom covers and merging works into one book
- `static/`: the UI
- `android/`: Gradle project. At build time the three `.py` files and `static/` are copied in,
  and `MainActivity` starts the server on `127.0.0.1:5057` and shows it in a WebView (it also
  provides the folder and picture pickers).
- `tests/run_checks.py`: offline end-to-end checks using FanFicFare's built-in test site

## Notes

- FanFicFare's optional native extras (`apsw` browser-cache reading, `brotli`, Pillow) are not
  included in the APK because they have no Android wheels. Normal downloads don't need them;
  image embedding (`include_images`) won't work.
- The APK is debug-signed, which is fine for sideloading. Use your own keystore to publish.
- Merged series EPUBs are EPUB 2 whatever the EPUB-version setting says.
- Cover images: JPEG, PNG or GIF (other formats are converted to JPEG by the page first).

## Credits and licence

FicGrab is a front end for [FanFicFare](https://github.com/JimmXinu/FanFicFare) by Jim Miller and
contributors (Apache-2.0). It bundles html2text (GPL-3.0), so FicGrab is released under
GPL-3.0 if you share the APK. See `THIRD_PARTY_NOTICES.md`.
