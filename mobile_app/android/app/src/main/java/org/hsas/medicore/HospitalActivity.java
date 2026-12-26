package org.hsas.medicore;

import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.WindowManager;
import android.webkit.*;
import android.widget.Toast;
import android.widget.FrameLayout;
import androidx.core.view.WindowCompat;
import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.FileProvider;
import androidx.core.view.ViewCompat;
import androidx.core.view.WindowInsetsCompat;
import java.io.*;
import java.net.URL;
import java.util.Collections;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;

/** Server pages have a first-party session and no native JavaScript bridge. */
public final class HospitalActivity extends AppCompatActivity {
    private WebView web;
    private Uri login;
    private File pending;
    private ValueCallback<Uri[]> upload;
    private final ExecutorService files = Executors.newSingleThreadExecutor();
    private final ActivityResultLauncher<String> save = saver("application/pdf");
    private final ActivityResultLauncher<String> saveText = saver("text/plain");
    private ActivityResultLauncher<String> saver(String type) {
        return registerForActivityResult(new ActivityResultContracts.CreateDocument(type), uri -> {
            File source = pending;
            if (uri == null || source == null) return;
            files.execute(() -> {
                try (InputStream in = new FileInputStream(source);
                     OutputStream out = getContentResolver().openOutputStream(uri)) {
                    if (out == null) throw new IOException();
                    copy(in, out);
                    toast("PDF saved");
                } catch (IOException | SecurityException e) { toast("Unable to save the report"); }
            });
        });
    }
    private final ActivityResultLauncher<String> choose = registerForActivityResult(
        new ActivityResultContracts.GetContent(), uri -> {
            if (upload != null) upload.onReceiveValue(uri == null ? null : new Uri[]{uri});
            upload = null;
        });

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        login = getIntent().getData();
        if (login == null || !"https".equals(login.getScheme())) { finish(); return; }
        web = new WebView(this);
        // Measure the WebView inside the unobscured window, including in landscape.
        WindowCompat.setDecorFitsSystemWindows(getWindow(), false);
        FrameLayout frame = new FrameLayout(this);
        frame.addView(web);
        setContentView(frame);
        ViewCompat.setOnApplyWindowInsetsListener(frame, (v, insets) -> {
            androidx.core.graphics.Insets i = insets.getInsets(WindowInsetsCompat.Type.systemBars()
                | WindowInsetsCompat.Type.displayCutout() | WindowInsetsCompat.Type.ime());
            v.setPadding(i.left,i.top,i.right,i.bottom);
            return WindowInsetsCompat.CONSUMED;
        });
        ViewCompat.requestApplyInsets(frame);
        WebSettings settings = web.getSettings();
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(false);
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(true);
        settings.setDisplayZoomControls(false);
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setUserAgentString(settings.getUserAgentString()+" HSAS/1.0");
        CookieManager.getInstance().setAcceptThirdPartyCookies(web,false);
        web.setWebChromeClient(new WebChromeClient(){
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                                       FileChooserParams params) {
                if (view.getUrl()==null || !trusted(Uri.parse(view.getUrl()))) return false;
                if (upload != null) upload.onReceiveValue(null);
                upload = callback;
                choose.launch("*/*");
                return true;
            }
        });
        web.setWebViewClient(new WebViewClient(){
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                Uri uri=request.getUrl();
                if (!request.isForMainFrame()) return false;
                if (!trusted(uri)) { toast("Only the configured hospital can open here"); return true; }
                if (report(uri)) { download(uri); return true; }
                return false;
            }
            @Override public void onPageFinished(WebView v,String url) {
                String path=Uri.parse(url).getPath();
                if ("/login".equals(path) || "/dashboard".equals(path) ||
                    (path!=null && path.endsWith("-dashboard"))) v.clearHistory();
                CookieManager.getInstance().flush();
            }
            @Override public void onReceivedError(WebView v,WebResourceRequest req,WebResourceError error) {
                if (req.isForMainFrame()) connectionError();
            }
            @Override public void onReceivedHttpError(WebView v,WebResourceRequest req,WebResourceResponse response) {
                if (req.isForMainFrame() && response.getStatusCode()>=400) connectionError();
            }
        });
        web.setDownloadListener((url,ua,disposition,type,length) -> {
            Uri uri=Uri.parse(url);
            if (trusted(uri) && report(uri)) download(uri);
            else toast("Open a report from the hospital reports page");
        });
        getOnBackPressedDispatcher().addCallback(this,new OnBackPressedCallback(true){
            @Override public void handleOnBackPressed() {
                web.evaluateJavascript("Boolean(window.hsasBack && window.hsasBack())", handled -> {
                    if ("true".equals(handled)) return;
                    if (web.canGoBack()) web.goBack();
                    else if (web.getUrl()!=null && "/login".equals(Uri.parse(web.getUrl()).getPath())) finish();
                    else new AlertDialog.Builder(HospitalActivity.this).setMessage("Sign out of the hospital?")
                        .setNegativeButton("Stay",null).setPositiveButton("Sign out",(d,w) ->
                            web.loadUrl(login.buildUpon().path("/logout").clearQuery().build().toString())).show();
                });
            }
        });
        web.loadUrl(login.toString(),Collections.singletonMap("ngrok-skip-browser-warning","1"));
    }

    private boolean trusted(Uri uri) {
        return "https".equals(uri.getScheme()) && login.getEncodedAuthority().equals(uri.getEncodedAuthority());
    }
    private boolean report(Uri uri) {
        return uri.getPath()!=null && uri.getPath().matches(
            "/(api/patient/prescriptions/[0-9]+/download|report/(view|download)/[0-9]+|reports/[0-9]+/(view|download)|static/reports/[A-Za-z0-9_.-]+\\.pdf)");
    }
    private void connectionError() {
        if (isFinishing() || isDestroyed()) return;
        new AlertDialog.Builder(this).setMessage("Unable to open the hospital. Check the HTTPS address and server.")
            .setPositiveButton("Retry",(d,w)->web.reload())
            .setNegativeButton("Server settings",(d,w)->finish()).show();
    }
    private void toast(String message) {
        runOnUiThread(()->Toast.makeText(this,message,Toast.LENGTH_SHORT).show());
    }
    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] buffer=new byte[16384];
        int size=0;
        for(int n;(n=in.read(buffer))!=-1;) {
            if((size+=n)>32*1024*1024) throw new IOException();
            out.write(buffer,0,n);
        }
    }
    private void download(Uri uri) {
        final boolean text=uri.getPath().startsWith("/api/patient/prescriptions/");
        final String mime=text ? "text/plain" : "application/pdf";
        final String cookie=CookieManager.getInstance().getCookie(uri.toString());
        if (cookie==null) {toast("Please sign in again");return;}
        files.execute(()->{
            File pdf=null;
            try {
                Uri next=uri;
                for(int i=0;i<3;i++){
                    if(!trusted(next)||!report(next))throw new IOException();
                    URL url=new URL(next.toString());
                    HttpsURLConnection c=(HttpsURLConnection)url.openConnection();
                    c.setInstanceFollowRedirects(false);
                    c.setConnectTimeout(12000);
                    c.setReadTimeout(30000);
                    c.setRequestProperty("Cookie",cookie);
                    c.setRequestProperty("ngrok-skip-browser-warning","1");
                    try {
                        int code=c.getResponseCode();
                        if(code==302||code==301){
                            next=Uri.parse(new URL(url,c.getHeaderField("Location")).toString());
                            continue;
                        }
                        if(code!=200||c.getContentType()==null||!c.getContentType().startsWith(mime))
                            throw new IOException();
                        pdf=File.createTempFile("HSAS-", text?".txt":".pdf",getCacheDir());
                        try(InputStream in=c.getInputStream(); OutputStream out=new FileOutputStream(pdf)){
                            copy(in,out);
                        }
                        File ready=pdf;
                        runOnUiThread(()->showActions(ready));
                        return;
                    } finally {c.disconnect();}
                }
                throw new IOException();
            } catch(IOException | RuntimeException e) {
                if(pdf!=null)pdf.delete();
                toast("Report unavailable. Check your session and access.");
            }
        });
    }
    private void showActions(File pdf) {
        if(isDestroyed()||isFinishing()){pdf.delete();return;}
        Uri uri=FileProvider.getUriForFile(this,getPackageName()+".fileprovider",pdf);
        boolean text=pdf.getName().endsWith(".txt");
        String mime=text?"text/plain":"application/pdf";
        String label=text?"prescription":"PDF";
        new AlertDialog.Builder(this).setTitle(text?"Prescription":"Hospital report")
            .setItems(new String[]{"Open "+label,"Save "+label,"Share "+label},(d,which)->{
                if(which==1){pending=pdf;if(text)saveText.launch("Prescription.txt");else save.launch("Hospital-report.pdf");return;}
                Intent intent=which==0 ? new Intent(Intent.ACTION_VIEW).setDataAndType(uri,mime)
                    : new Intent(Intent.ACTION_SEND).setType(mime).putExtra(Intent.EXTRA_STREAM,uri);
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                try {startActivity(Intent.createChooser(intent,"Hospital report"));}
                catch(ActivityNotFoundException e){toast("Install a PDF viewer or save the file");}
            }).show();
    }
    @Override protected void onDestroy(){
        if(upload!=null)upload.onReceiveValue(null);
        web.destroy();
        files.shutdownNow();
        File[] cached=getCacheDir().listFiles((d,n)->n.startsWith("HSAS-")&&(n.endsWith(".pdf")||n.endsWith(".txt")));
        if(cached!=null)for(File pdf:cached)pdf.delete();
        super.onDestroy();
    }
}
