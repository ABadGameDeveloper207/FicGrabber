package com.ficgrab.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.UriPermission;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.provider.DocumentsContract;
import android.provider.MediaStore;
import android.util.Log;
import android.webkit.JavascriptInterface;
import android.webkit.JsResult;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ScrollView;
import android.widget.TextView;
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
    private static final int REQ_PICK_FOLDER = 42;
    private static final int REQ_PICK_IMAGE = 43;
    private static final String PREFS = "ficgrab";
    private static final String KEY_TREE = "tree_uri";
    private static final String EPUB_MIME = "application/epub+zip";
    private static boolean serverStarted = false;

    private WebView web;
    private File libraryDir;
    private String pendingPath = "/";
    private ValueCallback<Uri[]> fileCallback;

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

            // <input type=file> (cover pictures): WebView does nothing unless we open the picker.
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                if (fileCallback != null) fileCallback.onReceiveValue(null);
                fileCallback = callback;
                try {
                    startActivityForResult(params.createIntent(), REQ_PICK_IMAGE);
                } catch (ActivityNotFoundException e) {
                    fileCallback = null;
                    toast("No file picker available");
                    return false;
                }
                return true;
            }
        });

        // Lets the page choose a save folder and copy finished EPUBs into it.
        web.addJavascriptInterface(new Bridge(), "FicGrabAndroid");

        // Tapping the download arrow saves the EPUB (chosen folder, or Downloads/FicGrab)
        // and offers to open it.
        web.setDownloadListener((url, userAgent, contentDisposition, mimetype, contentLength) -> {
            String name = Uri.parse(url).getLastPathSegment();  // already URL-decoded
            if (name != null) saveEpub(name, true);
        });

        if (!Python.isStarted()) {
            Python.start(new AndroidPlatform(this));
        }
        libraryDir = new File(getFilesDir(), "library");
        libraryDir.mkdirs();
        File staticDir = new File(getFilesDir(), "static");
        try {
            copyAssetDir("static", staticDir);
        } catch (IOException e) {
            showFatal("Could not unpack UI", e);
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

    // ------------------------------------------------------------------ folder picker

    /** Methods the page can call as window.FicGrabAndroid.xxx() */
    private class Bridge {
        @JavascriptInterface
        public boolean hasFolder() {
            return getTreeUri() != null;
        }

        @JavascriptInterface
        public String folderName() {
            Uri tree = getTreeUri();
            return tree == null ? "" : displayName(tree);
        }

        @JavascriptInterface
        public void pickFolder() {
            runOnUiThread(() -> {
                Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
                i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                        | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
                        | Intent.FLAG_GRANT_PREFIX_URI_PERMISSION);
                try {
                    startActivityForResult(i, REQ_PICK_FOLDER);
                } catch (ActivityNotFoundException e) {
                    toast("No file manager available to pick a folder");
                }
            });
        }

        @JavascriptInterface
        public void clearFolder() {
            Uri tree = getTreeUri();
            if (tree != null) {
                try {
                    getContentResolver().releasePersistableUriPermission(tree,
                            Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
                } catch (SecurityException ignored) { }
            }
            prefs().edit().remove(KEY_TREE).apply();
        }

        @JavascriptInterface
        public void saveToFolder(String name) {
            saveEpub(name, false);
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == REQ_PICK_IMAGE) {
            // The callback must always be answered, even when the picker was cancelled.
            if (fileCallback != null) {
                fileCallback.onReceiveValue(
                        WebChromeClient.FileChooserParams.parseResult(resultCode, data));
                fileCallback = null;
            }
            return;
        }
        if (requestCode != REQ_PICK_FOLDER || resultCode != RESULT_OK || data == null) return;
        Uri tree = data.getData();
        if (tree == null) return;
        try {
            getContentResolver().takePersistableUriPermission(tree,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        } catch (SecurityException e) {
            toast("Couldn't get permission for that folder");
            return;
        }
        prefs().edit().putString(KEY_TREE, tree.toString()).apply();
        web.evaluateJavascript("window.onFolderChanged && window.onFolderChanged()", null);
    }

    private SharedPreferences prefs() {
        return getSharedPreferences(PREFS, MODE_PRIVATE);
    }

    /** The chosen folder, or null if none is set or we no longer have permission for it. */
    private Uri getTreeUri() {
        String saved = prefs().getString(KEY_TREE, null);
        if (saved == null) return null;
        Uri tree = Uri.parse(saved);
        for (UriPermission p : getContentResolver().getPersistedUriPermissions()) {
            if (p.getUri().equals(tree) && p.isWritePermission()) return tree;
        }
        return null;
    }

    private String displayName(Uri tree) {
        String docId = DocumentsContract.getTreeDocumentId(tree);
        Uri docUri = DocumentsContract.buildDocumentUriUsingTree(tree, docId);
        try (Cursor c = getContentResolver().query(docUri,
                new String[]{DocumentsContract.Document.COLUMN_DISPLAY_NAME}, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                String n = c.getString(0);
                if (n != null && !n.isEmpty()) return n;
            }
        } catch (RuntimeException ignored) { }
        int colon = docId.indexOf(':');
        return colon >= 0 ? docId.substring(colon + 1) : docId;
    }

    // ------------------------------------------------------------------ saving EPUBs

    /** Copies a library EPUB to the chosen folder (or Downloads/FicGrab), optionally offering to open it. */
    private void saveEpub(String name, boolean openAfter) {
        final File src = new File(libraryDir, new File(name).getName());  // no path tricks
        if (!src.isFile()) {
            toast("File not found");
            return;
        }
        new Thread(() -> {
            try {
                Uri tree = getTreeUri();
                final Uri out;
                final String where;
                if (tree != null) {
                    out = copyToTree(src, tree);
                    where = displayName(tree);
                } else {
                    out = copyToDownloads(src);
                    where = "Downloads/FicGrab";
                }
                toast("Saved to " + where);
                if (openAfter) {
                    runOnUiThread(() -> {
                        Intent view = new Intent(Intent.ACTION_VIEW)
                                .setDataAndType(out, EPUB_MIME)
                                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                        try {
                            startActivity(Intent.createChooser(view, "Open with"));
                        } catch (ActivityNotFoundException ignored) { }
                    });
                }
            } catch (IOException | RuntimeException e) {
                toast("Save failed: " + e.getMessage());
            }
        }).start();
    }

    private Uri copyToDownloads(File src) throws IOException {
        ContentValues v = new ContentValues();
        v.put(MediaStore.Downloads.DISPLAY_NAME, src.getName());
        v.put(MediaStore.Downloads.MIME_TYPE, EPUB_MIME);
        v.put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/FicGrab");
        Uri out = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
        if (out == null) throw new IOException("Could not create file in Downloads");
        copyFile(src, out);
        return out;
    }

    private Uri copyToTree(File src, Uri tree) throws IOException {
        ContentResolver cr = getContentResolver();
        String treeDocId = DocumentsContract.getTreeDocumentId(tree);
        Uri parent = DocumentsContract.buildDocumentUriUsingTree(tree, treeDocId);

        // Replace any earlier copy of the same story instead of creating "name (1).epub".
        Uri children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, treeDocId);
        try (Cursor c = cr.query(children, new String[]{
                DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                DocumentsContract.Document.COLUMN_DISPLAY_NAME}, null, null, null)) {
            while (c != null && c.moveToNext()) {
                if (src.getName().equals(c.getString(1))) {
                    try {
                        DocumentsContract.deleteDocument(cr,
                                DocumentsContract.buildDocumentUriUsingTree(tree, c.getString(0)));
                    } catch (Exception ignored) { }
                }
            }
        } catch (RuntimeException ignored) { }

        Uri out = DocumentsContract.createDocument(cr, parent, EPUB_MIME, src.getName());
        if (out == null) throw new IOException("Could not create the file in that folder");
        copyFile(src, out);
        return out;
    }

    private void copyFile(File src, Uri dest) throws IOException {
        try (InputStream in = new FileInputStream(src);
             OutputStream os = getContentResolver().openOutputStream(dest)) {
            if (os == null) throw new IOException("Could not open the destination file");
            byte[] buf = new byte[32 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) os.write(buf, 0, n);
        }
    }

    private void toast(String msg) {
        runOnUiThread(() -> Toast.makeText(this, msg, Toast.LENGTH_SHORT).show());
    }

    // ------------------------------------------------------------------ server + helpers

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
                showFatal("Server failed to start", e);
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

    /** Shows an error in a dialog that stays open, with a Copy button. */
    private void showFatal(String title, Throwable e) {
        final String text = Log.getStackTraceString(e);
        runOnUiThread(() -> {
            TextView tv = new TextView(this);
            tv.setText(text.length() > 4000 ? text.substring(0, 4000) : text);
            tv.setTextIsSelectable(true);
            tv.setTextSize(11);
            tv.setPadding(40, 20, 40, 20);
            ScrollView sv = new ScrollView(this);
            sv.addView(tv);
            new AlertDialog.Builder(this)
                    .setTitle(title)
                    .setView(sv)
                    .setPositiveButton(android.R.string.ok, null)
                    .setNeutralButton("Copy", (d, w) -> {
                        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                        cm.setPrimaryClip(ClipData.newPlainText("FicGrab error", text));
                    })
                    .show();
        });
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
