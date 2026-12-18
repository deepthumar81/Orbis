package dev.orbis.companion;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.hardware.Sensor;
import android.hardware.SensorEvent;
import android.hardware.SensorEventListener;
import android.hardware.SensorManager;
import android.net.Uri;
import android.os.BatteryManager;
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
 * Orbis Android Companion Shell (v0.2.0).
 *
 * - True immersive fullscreen on Android 8.0+ (API 26-34).
 * - Pure #000000 background to prevent AMOLED startup flash.
 * - Hardware ambient light sensor (Sensor.TYPE_LIGHT, non-root) driving a
 *   smoothed, OLED-safe capped brightness curve (min 0.05, hard max cap 0.38).
 * - Dynamic FLAG_KEEP_SCREEN_ON: automatically released when Mac disconnects
 *   so the AMOLED screen sleeps cleanly after Mac shutdown instead of staying lit.
 * - Wake-over-lockscreen support (API 27+) for hands-free Mac boot/wake recovery.
 * - Zero camera, mic, or screen-recording APIs touched.
 */
public class MainActivity extends Activity implements SensorEventListener {

    private static final String ORBIS_BASE_URL = "http://127.0.0.1:8765/";
    private static final String PREFS_NAME = "orbis_prefs";
    private static final String PREF_SAVED_URL = "saved_url";
    private static final float FALLBACK_BRIGHTNESS = 0.20f;
    private static final long RETRY_DELAY_MS = 3000L;
    private static final long WAITING_SLEEP_TIMEOUT_MS = 20000L;

    private WebView webView;
    private SensorManager sensorManager;
    private Sensor lightSensor;
    private final Handler handler = new Handler(Looper.getMainLooper());

    private String targetUrl = ORBIS_BASE_URL;
    private String targetOrigin = "http://127.0.0.1:8765";
    private boolean autoBrightnessEnabled = true;
    private float minBrightnessCap = 0.08f;  // ~35 nits dark room floor
    private float maxBrightnessCap = 0.42f;  // ~180 nits hard OLED safety cap
    private float currentBrightness = FALLBACK_BRIGHTNESS;
    private float smoothedLux = -1f;
    private float rawLux = -1f;
    private boolean waitingForBridge = false;

    private final Runnable retryLoad = new Runnable() {
        @Override
        public void run() {
            if (webView != null && waitingForBridge) {
                webView.loadUrl(targetUrl);
            }
        }
    };

    private final Runnable releaseWakeOnOffline = new Runnable() {
        @Override
        public void run() {
            if (waitingForBridge) {
                setKeepScreenOnInternal(false);
                applyWindowBrightness(0.02f);
            }
        }
    };

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // Allow hands-free wake into Orbis after Mac boot/unlock (API 27+)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        } else {
            @SuppressWarnings("deprecation")
            int legacyFlags = WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                    | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON;
            getWindow().addFlags(legacyFlags);
        }

        setKeepScreenOnInternal(true);
        applyWindowBrightness(FALLBACK_BRIGHTNESS);

        sensorManager = (SensorManager) getSystemService(Context.SENSOR_SERVICE);
        if (sensorManager != null) {
            lightSensor = sensorManager.getDefaultSensor(Sensor.TYPE_LIGHT);
        }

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
                if (url != null && targetOrigin != null && url.startsWith(targetOrigin)) {
                    waitingForBridge = false;
                    handler.removeCallbacks(retryLoad);
                    handler.removeCallbacks(releaseWakeOnOffline);
                    setKeepScreenOnInternal(true);
                    if (autoBrightnessEnabled && smoothedLux >= 0f) {
                        applyWindowBrightness(mapLuxToBrightness(smoothedLux));
                    }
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
        updateTargetUrl(resolveUrlFromIntent(getIntent()));
        webView.loadUrl(targetUrl);
    }

    private void updateTargetUrl(String url) {
        targetUrl = url;
        targetOrigin = extractOrigin(url);
        if (!url.startsWith(ORBIS_BASE_URL)) {
            maxBrightnessCap = 0.35f;
        } else {
            maxBrightnessCap = 0.42f;
        }
    }

    private static String extractOrigin(String rawUrl) {
        try {
            Uri uri = Uri.parse(rawUrl);
            String scheme = uri.getScheme();
            String host = uri.getHost();
            int port = uri.getPort();
            if (scheme == null || host == null) {
                return ORBIS_BASE_URL;
            }
            return port > 0 ? (scheme + "://" + host + ":" + port) : (scheme + "://" + host);
        } catch (Exception e) {
            return ORBIS_BASE_URL;
        }
    }

    private static boolean isAllowedLocalOrPrivateUrl(String rawUrl) {
        if (rawUrl == null) {
            return false;
        }
        try {
            Uri uri = Uri.parse(rawUrl.trim());
            if (!"http".equalsIgnoreCase(uri.getScheme())) {
                return false;
            }
            String host = uri.getHost();
            if (host == null || host.isEmpty()) {
                return false;
            }
            if ("localhost".equalsIgnoreCase(host) || "127.0.0.1".equals(host)) {
                return true;
            }
            String[] parts = host.split("\\.");
            if (parts.length != 4) {
                return false;
            }
            int[] octets = new int[4];
            for (int i = 0; i < 4; i++) {
                int v = Integer.parseInt(parts[i]);
                if (v < 0 || v > 255) {
                    return false;
                }
                octets[i] = v;
            }
            if (octets[0] == 10) {
                return true;
            }
            if (octets[0] == 192 && octets[1] == 168) {
                return true;
            }
            return octets[0] == 172 && octets[1] >= 16 && octets[1] <= 31;
        } catch (Exception e) {
            return false;
        }
    }

    private String resolveUrlFromIntent(Intent intent) {
        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        if (intent != null) {
            if (intent.getBooleanExtra("reset_url", false)) {
                prefs.edit().remove(PREF_SAVED_URL).apply();
            }
            String rawUrl = intent.getStringExtra("url");
            if (rawUrl != null && isAllowedLocalOrPrivateUrl(rawUrl)) {
                String clean = rawUrl.trim();
                prefs.edit().putString(PREF_SAVED_URL, clean).apply();
                return clean;
            }
            String mode = intent.getStringExtra("mode");
            if ("deck".equalsIgnoreCase(mode)) {
                String saved = prefs.getString(PREF_SAVED_URL, null);
                if (saved != null && isAllowedLocalOrPrivateUrl(saved)) {
                    return saved;
                }
                return ORBIS_BASE_URL + "?mode=deck";
            }
            if ("hud".equalsIgnoreCase(mode)) {
                return ORBIS_BASE_URL;
            }
        }
        String saved = prefs.getString(PREF_SAVED_URL, null);
        if (saved != null && isAllowedLocalOrPrivateUrl(saved)) {
            return saved;
        }
        return ORBIS_BASE_URL;
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String nextUrl = resolveUrlFromIntent(intent);
        if (!nextUrl.equals(targetUrl)) {
            updateTargetUrl(nextUrl);
            if (webView != null) {
                webView.loadUrl(targetUrl);
            }
        }
    }

    private static String sanitizeDisplayUrl(String rawUrl) {
        if (rawUrl == null) {
            return ORBIS_BASE_URL;
        }
        return rawUrl.replaceAll("([?&]token=)[^&]+", "$1***");
    }

    private void showWaitingScreen() {
        boolean firstWait = !waitingForBridge;
        waitingForBridge = true;
        String safeEndpoint = sanitizeDisplayUrl(targetOrigin);
        String html =
                "<!DOCTYPE html><html><body style='margin:0;background:#000;color:#6e6a61;"
                        + "font-family:monospace;height:100vh;display:flex;flex-direction:column;"
                        + "align-items:center;justify-content:center;gap:12px;text-align:center;'>"
                        + "<div style='color:#d9a45b;letter-spacing:0.28em;font-size:22px;'>ORBIS</div>"
                        + "<div style='font-size:14px;'>Waiting for Mac bridge (" + safeEndpoint + ")</div>"
                        + "<div style='font-size:12px;color:#4a4842;'>Screen will auto-sleep if Mac is off</div>"
                        + "</body></html>";
        webView.loadDataWithBaseURL("about:blank", html, "text/html", "UTF-8", null);
        handler.removeCallbacks(retryLoad);
        handler.postDelayed(retryLoad, RETRY_DELAY_MS);
        if (firstWait) {
            handler.removeCallbacks(releaseWakeOnOffline);
            handler.postDelayed(releaseWakeOnOffline, WAITING_SLEEP_TIMEOUT_MS);
        }
    }

    /**
     * Maps ambient room lux (calibrated on MN78911DKDN indoor readings) to an
     * OLED-safe hardware window brightness with hard caps:
     *   0-2 lux    (dark room)       -> minCap (0.08 / ~35 nits)
     *   2-20 lux   (indoor lit desk) -> 0.08 .. 0.28 (~35-120 nits; 10 lux -> ~0.22)
     *   20-100 lux (bright room)     -> 0.28 .. 0.36 (~120-155 nits)
     *   100+ lux   (daylight)        -> 0.36 .. maxCap (hard capped at 0.42 / ~180 nits)
     */
    private float mapLuxToBrightness(float lux) {
        float l = Math.max(0f, lux);
        float target;
        if (l <= 2f) {
            target = minBrightnessCap;
        } else if (l <= 20f) {
            float t = (l - 2f) / 18f;
            target = minBrightnessCap + t * (0.28f - minBrightnessCap);
        } else if (l <= 100f) {
            float t = (l - 20f) / 80f;
            target = 0.28f + t * (0.36f - 0.28f);
        } else {
            float t = Math.min(1f, (l - 100f) / 250f);
            target = 0.36f + t * (maxBrightnessCap - 0.36f);
        }
        return Math.max(minBrightnessCap, Math.min(maxBrightnessCap, target));
    }

    @Override
    public void onSensorChanged(SensorEvent event) {
        if (event == null || event.sensor == null || event.sensor.getType() != Sensor.TYPE_LIGHT) {
            return;
        }
        rawLux = Math.max(0f, event.values[0]);
        if (smoothedLux < 0f) {
            smoothedLux = rawLux;
        } else {
            // Smooth ambient changes to prevent flicker from shadows or monitor flashes
            smoothedLux = (0.25f * rawLux) + (0.75f * smoothedLux);
        }

        if (autoBrightnessEnabled && !waitingForBridge) {
            float target = mapLuxToBrightness(smoothedLux);
            if (Math.abs(target - currentBrightness) >= 0.015f) {
                applyWindowBrightness(target);
            }
        }
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) {
        // No-op
    }

    private void setKeepScreenOnInternal(boolean keepOn) {
        if (keepOn) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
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
        if (sensorManager != null && lightSensor != null) {
            sensorManager.registerListener(this, lightSensor, SensorManager.SENSOR_DELAY_NORMAL);
        }
        if (waitingForBridge && webView != null) {
            webView.loadUrl(targetUrl);
        }
    }

    @Override
    protected void onPause() {
        if (sensorManager != null) {
            sensorManager.unregisterListener(this);
        }
        super.onPause();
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
        handler.removeCallbacks(releaseWakeOnOffline);
        if (sensorManager != null) {
            sensorManager.unregisterListener(this);
        }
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
        public void setAutoBrightness(final boolean enabled) {
            runOnUiThread(() -> {
                autoBrightnessEnabled = enabled;
                if (enabled && smoothedLux >= 0f) {
                    applyWindowBrightness(mapLuxToBrightness(smoothedLux));
                }
            });
        }

        @JavascriptInterface
        public boolean isAutoBrightness() {
            return autoBrightnessEnabled && lightSensor != null;
        }

        @JavascriptInterface
        public void setBrightnessCaps(final float minCap, final float maxCap) {
            runOnUiThread(() -> {
                minBrightnessCap = Math.max(0.01f, Math.min(0.30f, minCap));
                maxBrightnessCap = Math.max(minBrightnessCap, Math.min(0.50f, maxCap));
                if (autoBrightnessEnabled && smoothedLux >= 0f) {
                    applyWindowBrightness(mapLuxToBrightness(smoothedLux));
                }
            });
        }

        @JavascriptInterface
        public void setBrightness(final float level) {
            runOnUiThread(() -> {
                autoBrightnessEnabled = false;
                applyWindowBrightness(level);
            });
        }

        @JavascriptInterface
        public float getBrightness() {
            return currentBrightness;
        }

        @JavascriptInterface
        public float getAmbientLux() {
            return smoothedLux >= 0f ? smoothedLux : rawLux;
        }

        @JavascriptInterface
        public void setKeepScreenOn(final boolean keepOn) {
            runOnUiThread(() -> setKeepScreenOnInternal(keepOn));
        }

        @JavascriptInterface
        public String getDeviceModel() {
            return Build.MODEL != null ? Build.MODEL : "Android";
        }

        @JavascriptInterface
        public int getLocalBatteryPct() {
            Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (bat == null) {
                return -1;
            }
            int level = bat.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            int scale = bat.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
            if (level < 0 || scale <= 0) {
                return -1;
            }
            return Math.round(level * 100f / scale);
        }

        @JavascriptInterface
        public boolean isLocalCharging() {
            Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (bat == null) {
                return false;
            }
            int status = bat.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
            int plugged = bat.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0);
            return status == BatteryManager.BATTERY_STATUS_CHARGING
                    || status == BatteryManager.BATTERY_STATUS_FULL
                    || plugged > 0;
        }

        @JavascriptInterface
        public float getLocalBatteryTempC() {
            Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (bat == null) {
                return -1f;
            }
            int tenths = bat.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1);
            return tenths >= 0 ? tenths / 10.0f : -1f;
        }
    }
}
