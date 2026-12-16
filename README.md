# FicGrab

An Android app (and small web app) that downloads fanfiction as EPUBs with
[FanFicFare](https://github.com/JimmXinu/FanFicFare). FanFicFare runs on the phone itself, so
nothing goes through a server of ours: the app talks directly to the story site.

## Features

- **Preview first.** Paste a link and see the title, author, chapters, words and summary before
  anything is downloaded. AO3 chapter links are trimmed to the whole story automatically.
- **Progress and Cancel** for every download.
- **Series.** Pick all or some works of an AO3 series and get one merged EPUB with a series page
  and a table of contents grouped by work.
- **Custom covers**, at download time or later from the library. The cover is shown at the top of
  chapter 1 (or on its own cover page, your choice in Settings).
- **Update existing** stories with only the new chapters.
- **Settings** for the save folder, file names, EPUB version and text style, plus any raw
  FanFicFare option.
- **Fast by default, polite when needed.** See [Speed and rate limits](#speed-and-rate-limits).

  **Note:** It is fast at installing, but takes a while to read story info due to current Ao3 rate limits.

## Install

Get the latest `FicGrab-x.y.z.apk` from the repository's **Releases** page and open it on your
phone (Android 10 or newer). Android will ask you to allow installing from your browser or files
app the first time.

Updates: install the newer APK over the old one. This only works if both APKs were signed with
the same key (see [Releasing](#releasing)); otherwise uninstall first. Uninstalling removes the
app's own library list and settings, but EPUBs you saved to Downloads or your chosen folder stay.

## Using it

1. Paste a story or series link. The preview appears by itself.
2. Tap **Download EPUB** (or tick the works you want for a series).
3. When it finishes, tap the download arrow to save/open it, or find it in
   `Downloads/FicGrab` (or the folder you picked in Settings).

You can also share a link from your browser to FicGrab.

## Speed and rate limits

For AO3 FicGrab reads a story's information from the whole-work page, so a story needs two
requests instead of three, and it waits about 1.5 s between requests (FanFicFare's own default is
about 4 s). That is the fastest setting and it is the default.

AO3 limits how fast any one connection may ask for pages. If it answers "too many requests"
(HTTP 429), FicGrab:

- shows a warning banner with the time left,
- pauses at least 4 s between requests for the next 15 minutes, and
- tells you to wait 15 to 30 minutes, or switch between Wi-Fi and mobile data, if a download fails.

Things that make rate limits more likely: many downloads in a row, big series, several devices on
the same network, a VPN. If it keeps happening, set **Settings > Speed** to Balanced or
FanFicFare's default. AO3's own response time also varies a lot; a slow story page is usually
AO3, not the phone.

## Privacy

FicGrab has no account, analytics or server. The only network traffic is the requests to the
story sites you ask for. Downloads, settings and your library stay on the phone. If you add
site logins under Settings > Advanced, they are stored in the app's private storage only.

## Please be kind to the sites

Use FicGrab for personal copies of stories you could read anyway, respect each site's terms and
authors' wishes, and don't share downloaded files without the author's permission.

## Build it yourself

### GitHub Actions (no local setup)

1. Push this folder to a GitHub repository.
2. Open **Actions > Build APK**. It runs on every push. Download the artifact
   **FicGrab-x.y.z** from the run page and unzip it to get the APK.

### Locally

With JDK 17, the Android SDK (API 35) and Gradle 8.9:

    cd android && gradle assembleRelease

The APK is `android/app/build/outputs/apk/release/app-release.apk`. The first build downloads
Python and the pip packages (Chaquopy), so it takes a few minutes. Android Studio can also open
the `android/` folder.

### Run as a web app (computer)

    pip install -r requirements.txt
    python app.py

Then open `http://<your-computer's-ip>:5000` on your phone. Anyone on your network can use it,
so only do this on a network you trust.

## Releasing

1. Change `VERSION = "x.y.z"` in `app.py` (the APK version is read from there) and add a section
   for it at the top of `CHANGELOG.md`.
2. Commit, then tag and push: `git tag vx.y.z && git push --tags`. The workflow builds the APK
   and publishes it on the Releases page with the changelog section as the notes. It refuses to
   publish if the tag and `VERSION` disagree.

### Signing key (do this once, before your first public release)

Android only installs an update over an app signed with the same key, so create one key and keep
it forever.

    keytool -genkeypair -v -keystore ficgrab.jks -alias ficgrab -keyalg RSA -keysize 4096 -validity 36500
    base64 -w0 ficgrab.jks > ficgrab.jks.b64      # on Windows: certutil -encode ficgrab.jks ficgrab.jks.b64

In the repository go to **Settings > Secrets and variables > Actions** and add:

| Secret | Value |
|---|---|
| `KEYSTORE_BASE64` | the contents of `ficgrab.jks.b64` |
| `KEYSTORE_PASSWORD` | the keystore password |
| `KEY_ALIAS` | `ficgrab` |
| `KEY_PASSWORD` | the key password |

Back up `ficgrab.jks` and its passwords somewhere safe, and never commit them (`.gitignore`
already excludes `*.jks`). Without the secrets the workflow still builds, but signs with a
temporary key and prints a warning; such an APK can't be updated in place.

## How it fits together

- `app.py`: Flask routes (preview, download, cancel, library, covers, settings, status)
- `fic_core.py`: all FanFicFare work in-process, URL cleanup, previews, single and series
  downloads, cancellation, pacing and rate-limit handling
- `epub_tools.py`: standard-library EPUB editing (custom covers, merging works into one book)
- `static/`: the user interface
- `android/`: the Gradle project; `MainActivity` starts the server on `127.0.0.1:5057` and shows
  it in a WebView, and provides the folder and picture pickers. At build time the three `.py`
  files and `static/` are copied in.
- `tests/run_checks.py`: offline end-to-end checks (`python tests/run_checks.py`); optional
  extras: `pip install pillow epubcheck`

Notes: merged series EPUBs are always EPUB 2. Cover images can be JPEG, PNG or GIF (other types
are converted by the page first). Images inside stories are not downloaded in the Android app.

## Credits and licence

FicGrab is a front end for [FanFicFare](https://github.com/JimmXinu/FanFicFare) by Jim Miller and
contributors (Apache-2.0), and bundles html2text (GPL-3.0). FicGrab is therefore released under
the **GNU GPL v3**: see `LICENSE`. Other components are listed in `THIRD_PARTY_NOTICES.md`.
FicGrab is not affiliated with FanFicFare or with any story site.
