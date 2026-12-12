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

- Paste a story URL and tap **Download EPUB**. Modes: normal, update existing, force rebuild.
- Tap the download arrow to save into `Downloads/FicGrab` and pick a reader app to open it.
- In your browser, **Share** a story link to **FicGrab** and it pre-fills the address.
- Requires Android 10+ (minSdk 29). Built for arm64 phones and x86_64 emulators.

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

- `app.py`: Flask server; calls `fanficfare.cli.main` in-process (Android can't spawn Python
  subprocesses), one download at a time
- `static/`: the UI
- `android/`: Gradle project. At build time `app.py` and `static/` are copied in, `MainActivity`
  starts the server on `127.0.0.1:5057` and shows it in a WebView.

## Notes

- FanFicFare's optional native extras (`apsw` browser-cache reading, `brotli`, Pillow) are not
  included in the APK because they have no Android wheels. Normal downloads don't need them;
  image embedding (`include_images`) won't work.
- The APK is debug-signed, which is fine for sideloading. Use your own keystore to publish.
