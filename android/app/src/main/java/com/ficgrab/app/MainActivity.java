package com.ficgrab.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ContentValues;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.view.View;
import android.webkit.JsResult;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class MainActivity extends Activity {
    private static final int PORT = 5057;
    private static final String BASE_URL = "http://127.0.0.1:" + PORT;
    private static final Pattern URL_PATTERN = Pattern.compile("https?://\\S+");
    private static boolean serverStarted = false;

    private WebView web;
    private File libraryDir;
    private String pendingPath = "/";

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout container = new FrameLayout(this);
        container.setBackgroundColor(0xFF1D1B2E);
        // Edge-to-edge is forced on newer Android; keep the page clear of the system bars.
        container.setOnApplyWindowInsetsListener((v, insets) -> {
            v.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });

        web = new WebView(this);
        web.setBackgroundColor(0xFF1D1B2E);
        container.addView(web, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        setContentView(container);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri u = request.getUrl();
                if ("127.0.0.1".equals(u.getHost())) return false;  // our own pages
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                } catch (ActivityNotFoundException ignored) { }
                return true;
            }
        });

        // The page uses confirm() for deletes; WebView needs a chrome client to show it.
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onJsConfirm(WebView view, String url, String message, JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setMessage(message)
                        .setPositiveButton(android.R.string.ok, (d, w) -> result.confirm())
                        .setNegativeButton(android.R.string.cancel, (d, w) -> result.cancel())
                        .setOnCancelListener(d -> result.cancel())
                        .show();
                return true;
            }
        });

        // Tapping the download button saves the EPUB into Downloads/FicGrab and offers to open it.
        web.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) ->
                saveEpub(Uri.parse(url)));

        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }
        libraryDir = new File(getFilesDir(), "library");
        libraryDir.mkdirs();
        File staticDir = new File(getFilesDir(), "static");
        try {
            copyAssetDir("static", staticDir);
        } catch (IOException e) {
            Toast.makeText(this, "Could not unpack UI: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }

        pendingPath = pathFromIntent(getIntent());
        startServer(staticDir);
        waitForServerThenLoad();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String path = pathFromIntent(intent);
        if (!"/".equals(path) || intent.getAction() != null) {
            web.loadUrl(BASE_URL + path);
        }
    }

    /** Pulls a story URL out of a shared-text intent and turns it into a "/?url=..." page. */
    private String pathFromIntent(Intent intent) {
        if (intent != null && Intent.ACTION_SEND.equals(intent.getAction())) {
            String text = intent.getStringExtra(Intent.EXTRA_TEXT);
            if (text != null) {
                Matcher m = URL_PATTERN.matcher(text);
                if (m.find()) return "/?url=" + Uri.encode(m.group());
            }
        }
        return "/";
    }

    private void startServer(File staticDir) {
        if (serverStarted) return;
        serverStarted = true;
        final String lib = libraryDir.getAbsolutePath();
        final String stat = staticDir.getAbsolutePath();
        final String ini = new File(getFilesDir(), "personal.ini").getAbsolutePath();
        Thread t = new Thread(() -> {
            try {
                Python.getInstance().getModule("android_entry")
                        .callAttr("start", lib, stat, ini, PORT);
            } catch (Throwable e) {
                serverStarted = false;
                runOnUiThread(() -> Toast.makeText(this,
                        "Server failed: " + e.getMessage(), Toast.LENGTH_LONG).show());
            }
        }, "ficgrab-server");
        t.setDaemon(true);
        t.start();
    }

    private void waitForServerThenLoad() {
        new Thread(() -> {
            for (int i = 0; i < 100; i++) {  // up to ~20 seconds
                try (Socket sock = new Socket()) {
                    sock.connect(new InetSocketAddress("127.0.0.1", PORT), 200);
                    break;
                } catch (IOException e) {
                    try { Thread.sleep(200); } catch (InterruptedException ignored) { }
                }
            }
            runOnUiThread(() -> web.loadUrl(BASE_URL + pendingPath));
        }, "ficgrab-wait").start();
    }

    private void saveEpub(Uri uri) {
        final String name = uri.getLastPathSegment();  // already URL-decoded
        if (name == null) return;
        final File src = new File(libraryDir, new File(name).getName());  // no path tricks
        if (!src.isFile()) {
            Toast.makeText(this, "File not found", Toast.LENGTH_SHORT).show();
            return;
        }
        new Thread(() -> {
            try {
                ContentValues v = new ContentValues();
                v.put(MediaStore.Downloads.DISPLAY_NAME, src.getName());
                v.put(MediaStore.Downloads.MIME_TYPE, "application/epub+zip");
                v.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/FicGrab");
                Uri out = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                if (out == null) throw new IOException("Could not create file in Downloads");
                try (InputStream in = new FileInputStream(src);
                     OutputStream os = getContentResolver().openOutputStream(out)) {
                    byte[] buf = new byte[32 * 1024];
                    int n;
                    while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
                }
                runOnUiThread(() -> {
                    Toast.makeText(this, "Saved to Downloads/FicGrab", Toast.LENGTH_SHORT).show();
                    Intent view = new Intent(Intent.ACTION_VIEW)
                            .setDataAndType(out, "application/epub+zip")
                            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    try {
                        startActivity(Intent.createChooser(view, "Open with"));
                    } catch (ActivityNotFoundException ignored) { }
                });
            } catch (IOException e) {
                runOnUiThread(() -> Toast.makeText(this,
                        "Save failed: " + e.getMessage(), Toast.LENGTH_LONG).show());
            }
        }).start();
    }

    private void copyAssetDir(String assetPath, File dest) throws IOException {
        String[] children = getAssets().list(assetPath);
        if (children == null || children.length == 0) {  // a file
            dest.getParentFile().mkdirs();
            try (InputStream in = getAssets().open(assetPath);
                 OutputStream out = new java.io.FileOutputStream(dest)) {
                byte[] buf = new byte[16 * 1024];
                int n;
                while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            return;
        }
        dest.mkdirs();
        for (String c : children) copyAssetDir(assetPath + "/" + c, new File(dest, c));
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (web != null) web.destroy();
        super.onDestroy();
    }
}
