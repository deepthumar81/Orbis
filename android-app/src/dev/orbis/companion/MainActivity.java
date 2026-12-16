package dev.orbis.companion;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/**
 * Orbis Android Companion Shell.
 *
 * - True immersive fullscreen on Android 8.0+ (API 26-34).
 * - Pure #000000 background to prevent AMOLED startup flash.
 * - Hardware window brightness control via JS bridge (defaults to ~0.06 for low OLED wear).
 * - Connects strictly over local USB loopback (http://127.0.0.1:8765) via `adb reverse`.
 * - Zero camera, mic, or screen-recording APIs touched.
 */
public class MainActivity extends Activity {

    private static final String ORBIS_URL = "http://127.0.0.1:8765/";
    private static final float DEFAULT_BRIGHTNESS = 0.06f; // ~25 nits on Visionox AMOLED
    private static final long RETRY_DELAY_MS = 3000L;

    private WebView webView;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private float currentBrightness = DEFAULT_BRIGHTNESS;
    private boolean waitingForBridge = false;

    private final Runnable retryLoad = new Runnable() {
        @Override
        public void run() {
            if (webView != null && waitingForBridge) {
                webView.loadUrl(ORBIS_URL);
            }
        }
    };

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        applyWindowBrightness(DEFAULT_BRIGHTNESS);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.BLACK);
        webView.setVerticalScrollBarEnabled(false);
        webView.setHorizontalScrollBarEnabled(false);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setMediaPlaybackRequiresUserGesture(false);

        webView.addJavascriptInterface(new OrbisNativeBridge(), "OrbisNative");
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                if (url != null && url.startsWith(ORBIS_URL)) {
                    waitingForBridge = false;
                    handler.removeCallbacks(retryLoad);
                }
            }

            @Override
            public void onReceivedError(
                    WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    showWaitingScreen();
                }
            }
        });

        setContentView(webView);
        applyImmersiveMode();
        webView.loadUrl(ORBIS_URL);
    }

    private void showWaitingScreen() {
        waitingForBridge = true;
        String html =
                "<!DOCTYPE html><html><body style='margin:0;background:#000;color:#6e6a61;"
                        + "font-family:monospace;height:100vh;display:flex;flex-direction:column;"
                        + "align-items:center;justify-content:center;gap:10px;text-align:center;'>"
                        + "<div style='color:#c98f49;letter-spacing:0.25em;font-size:18px;'>ORBIS</div>"
                        + "<div style='font-size:12px;'>Waiting for Mac USB bridge (127.0.0.1:8765)...</div>"
                        + "<div style='font-size:11px;color:#3d3b36;'>Run ./scripts/start.sh on your Mac</div>"
                        + "</body></html>";
        webView.loadDataWithBaseURL("about:blank", html, "text/html", "UTF-8", null);
        handler.removeCallbacks(retryLoad);
        handler.postDelayed(retryLoad, RETRY_DELAY_MS);
    }

    private void applyWindowBrightness(float level) {
        float clamped = Math.max(0.01f, Math.min(0.50f, level));
        currentBrightness = clamped;
        WindowManager.LayoutParams lp = getWindow().getAttributes();
        lp.screenBrightness = clamped;
        getWindow().setAttributes(lp);
    }

    @SuppressWarnings("deprecation")
    private void applyImmersiveMode() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            getWindow().setDecorFitsSystemWindows(false);
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                controller.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                controller.setSystemBarsBehavior(
                        WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            View decor = getWindow().getDecorView();
            decor.setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_FULLSCREEN);
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        applyImmersiveMode();
        if (waitingForBridge && webView != null) {
            webView.loadUrl(ORBIS_URL);
        }
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            applyImmersiveMode();
        }
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(retryLoad);
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    private class OrbisNativeBridge {
        @JavascriptInterface
        public boolean isNativeApp() {
            return true;
        }

        @JavascriptInterface
        public void setBrightness(final float level) {
            runOnUiThread(() -> applyWindowBrightness(level));
        }

        @JavascriptInterface
        public float getBrightness() {
            return currentBrightness;
        }

        @JavascriptInterface
        public String getDeviceModel() {
            return Build.MODEL != null ? Build.MODEL : "Android";
        }
    }
}
