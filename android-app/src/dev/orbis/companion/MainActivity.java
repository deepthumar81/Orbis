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
import android.os.PowerManager;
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

import org.json.JSONObject;

import java.util.Calendar;

/**
 * Orbis Android Companion Shell (v0.4.0 — Autonomous Core).
 *
 * - Offline-first HUD: loads bundled ui/ directly from file:///android_asset/ui/index.html
 *   so clock, 7 faces, Monday calendar, palettes, Night Mode, and Chessboard OLED protection
 *   work immediately with Mac ON or OFF (no "Waiting for Mac bridge" lock-out).
 * - Fixes ON_CHANGE light-sensor EMA freeze via 1-second convergence ticker + rawLux getter.
 * - P0-P5 Power & Schedule State Engine:
 *     P0: Battery guard (<= 35% on battery) or >= 40C forces sleep & pauses proximity.
 *     P1: Connected awake host keeps OLED active.
 *     P2: Proximity hand-wave (NEAR -> FAR in 0.15-1.2s) triggers 2-min peek wake.
 *     P3: Outside active hours (08:00-24:00) or < 2 lux for 10 min when host is OFF -> sleep.
 *     P4: AlarmManager morning auto-wake at active_start (guarded by battery safety).
 *     P5: Daytime standalone clock stays awake cleanly inside active hours.
 * - Strict Camo safety: unregisters ALL sensors in onPause() whenever screen stays interactive
 *   (i.e. another foreground app such as Camo Studio opened). Zero camera/mic permissions.
 */
public class MainActivity extends Activity implements SensorEventListener {

    private static final String ORBIS_BASE_URL = "http://127.0.0.1:8765/";
    private static final String BUNDLED_HUD_URL = "file:///android_asset/ui/index.html";
    private static final String DEFAULT_HUD_WS_URL = "ws://127.0.0.1:8765/ws?role=hud";
    private static final String PREFS_NAME = "orbis_prefs";
    private static final String PREF_SAVED_URL = "saved_url";
    private static final String PREF_LOCAL_THEME = "local_theme_json";

    private static final float FALLBACK_BRIGHTNESS = 0.26f;
    private static final long RETRY_DELAY_MS = 3000L;
    private static final long WAITING_SLEEP_TIMEOUT_MS = 20000L;
    private static final long TICK_MS = 1000L;
    private static final long OFFLINE_NIGHT_GRACE_MS = 10L * 60L * 1000L;
    private static final long PEEK_DURATION_MS = 120L * 1000L;
    private static final long WAVE_MIN_MS = 150L;
    private static final long WAVE_MAX_MS = 1200L;
    private static final long COVER_SLEEP_MS = 5000L;

    private WebView webView;
    private SensorManager sensorManager;
    private Sensor lightSensor;
    private Sensor proximitySensor;
    private PowerManager powerManager;
    private final Handler handler = new Handler(Looper.getMainLooper());

    private boolean isHudMode = true;
    private String targetUrl = BUNDLED_HUD_URL;
    private String targetOrigin = "file:///android_asset";
    private String bridgeWsUrl = DEFAULT_HUD_WS_URL;

    private boolean autoBrightnessEnabled = true;
    private float minBrightnessCap = 0.08f;
    private float maxBrightnessCap = 0.42f;
    private float currentBrightness = FALLBACK_BRIGHTNESS;
    private float smoothedLux = -1f;
    private float rawLux = -1f;
    private boolean waitingForBridge = false;

    // Autonomous power policy (persisted in SharedPreferences)
    private boolean policyStandalone = true;
    private String policyActiveStart = "08:00";
    private String policyActiveEnd = "24:00";
    private int policyPowerGuardPct = 35;
    private boolean policyDarkSleepEnabled = false;
    private float policyDarkSleepLux = 0.5f;
    private int policyDarkSleepMin = 10;
    private String policyNightStart = "20:00";
    private String policyNightEnd = "07:00";
    private float policyDayMinBrightness = 0.24f;
    private float policyNightMinBrightness = 0.12f;
    private String policyBurninMesh = "chessboard";
    private boolean policyProximityWake = true;

    // Runtime state machine tracking
    private volatile boolean hostOnline = false;
    private long hostOfflineSinceMs = 0L;
    private long darkSinceMs = 0L;
    private long peekUntilMs = 0L;
    private long nearSinceMs = 0L;
    private boolean proxRegistered = false;
    private boolean lightRegistered = false;
    private boolean inPowerGuardSleep = false;
    private boolean lastKeepScreenOn = true;
    private String lastPowerState = "BOOT";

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
            if (waitingForBridge && !isHudMode) {
                setKeepScreenOnInternal(false);
                applyWindowBrightness(0.02f);
            }
        }
    };

    private final Runnable policyTicker = new Runnable() {
        @Override
        public void run() {
            convergeLightAndBrightness();
            if (isHudMode) {
                evaluatePowerState();
            }
            handler.postDelayed(this, TICK_MS);
        }
    };

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        } else {
            @SuppressWarnings("deprecation")
            int legacyFlags = WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                    | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON;
            getWindow().addFlags(legacyFlags);
        }

        loadPolicyFromPrefs();
        hostOfflineSinceMs = System.currentTimeMillis();

        powerManager = (PowerManager) getSystemService(Context.POWER_SERVICE);
        sensorManager = (SensorManager) getSystemService(Context.SENSOR_SERVICE);
        if (sensorManager != null) {
            lightSensor = sensorManager.getDefaultSensor(Sensor.TYPE_LIGHT);
            proximitySensor = sensorManager.getDefaultSensor(Sensor.TYPE_PROXIMITY);
        }

        setKeepScreenOnInternal(true);
        applyWindowBrightness(FALLBACK_BRIGHTNESS);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.BLACK);
        webView.setVerticalScrollBarEnabled(false);
        webView.setHorizontalScrollBarEnabled(false);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setMediaPlaybackRequiresUserGesture(false);

        webView.addJavascriptInterface(new OrbisNativeBridge(), "OrbisNative");
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                if (url != null && (url.startsWith("file:///android_asset")
                        || (targetOrigin != null && url.startsWith(targetOrigin)))) {
                    waitingForBridge = false;
                    handler.removeCallbacks(retryLoad);
                    handler.removeCallbacks(releaseWakeOnOffline);
                    if (isHudMode) {
                        evaluatePowerState();
                    } else {
                        setKeepScreenOnInternal(true);
                    }
                    if (autoBrightnessEnabled && smoothedLux >= 0f) {
                        applyWindowBrightness(mapLuxToBrightness(smoothedLux));
                    }
                }
            }

            @Override
            public void onReceivedError(
                    WebView view, WebResourceRequest request, WebResourceError error) {
                if (!isHudMode && request != null && request.isForMainFrame()) {
                    showWaitingScreen();
                }
            }
        });

        setContentView(webView);
        applyImmersiveMode();
        updateTargetUrl(resolveUrlFromIntent(getIntent()));
        handleWakeIntent(getIntent());
        if (isHudMode) {
            MorningWakeReceiver.scheduleNextMorningWake(this, policyStandalone, policyActiveStart);
        }
        webView.loadUrl(targetUrl);
        handler.postDelayed(policyTicker, TICK_MS);
    }

    private void handleWakeIntent(Intent intent) {
        if (intent != null && intent.getBooleanExtra("from_morning_wake", false)) {
            peekUntilMs = System.currentTimeMillis() + PEEK_DURATION_MS;
            setKeepScreenOnInternal(true);
        }
    }

    private void loadPolicyFromPrefs() {
        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        policyStandalone = prefs.getBoolean("policy_standalone", true);
        policyActiveStart = prefs.getString("policy_active_start", "08:00");
        policyActiveEnd = prefs.getString("policy_active_end", "24:00");
        policyPowerGuardPct = prefs.getInt("policy_power_guard_pct", 35);
        policyDarkSleepEnabled = prefs.getBoolean("policy_dark_sleep_enabled", false);
        policyDarkSleepLux = prefs.getFloat("policy_dark_sleep_lux", 0.5f);
        policyDarkSleepMin = prefs.getInt("policy_dark_sleep_min", 10);
        policyNightStart = prefs.getString("policy_night_start", "20:00");
        policyNightEnd = prefs.getString("policy_night_end", "07:00");
        policyDayMinBrightness = prefs.getFloat("policy_day_min_brightness", 0.24f);
        policyNightMinBrightness = prefs.getFloat("policy_night_min_brightness", 0.12f);
        policyBurninMesh = prefs.getString("policy_burnin_mesh", "chessboard");
        policyProximityWake = prefs.getBoolean("policy_proximity_wake", true);
    }

    private void savePolicyJson(String rawJson) {
        if (rawJson == null || rawJson.trim().isEmpty()) {
            return;
        }
        try {
            JSONObject obj = new JSONObject(rawJson);
            if (obj.has("standalone_mode")) {
                policyStandalone = obj.optBoolean("standalone_mode", true);
            }
            if (obj.has("active_start")) {
                String s = obj.optString("active_start", "08:00").trim();
                if (s.matches("^([01]\\d|2[0-3]):[0-5]\\d$")) {
                    policyActiveStart = s;
                }
            }
            if (obj.has("active_end")) {
                String e = obj.optString("active_end", "24:00").trim();
                if (e.matches("^(([01]\\d|2[0-3]):[0-5]\\d|24:00)$")) {
                    policyActiveEnd = e;
                }
            }
            if (obj.has("power_guard_pct")) {
                policyPowerGuardPct = Math.max(15, Math.min(80, obj.optInt("power_guard_pct", 35)));
            }
            if (obj.has("dark_sleep_enabled")) {
                policyDarkSleepEnabled = obj.optBoolean("dark_sleep_enabled", false);
            }
            if (obj.has("dark_sleep_lux")) {
                policyDarkSleepLux = (float) Math.max(0.5, Math.min(20.0, obj.optDouble("dark_sleep_lux", 0.5)));
            }
            if (obj.has("dark_sleep_min")) {
                policyDarkSleepMin = Math.max(1, Math.min(120, obj.optInt("dark_sleep_min", 10)));
            }
            if (obj.has("night_start")) {
                String ns = obj.optString("night_start", "20:00").trim();
                if (ns.matches("^([01]\\d|2[0-3]):[0-5]\\d$")) {
                    policyNightStart = ns;
                }
            }
            if (obj.has("night_end")) {
                String ne = obj.optString("night_end", "07:00").trim();
                if (ne.matches("^([01]\\d|2[0-3]):[0-5]\\d$")) {
                    policyNightEnd = ne;
                }
            }
            if (obj.has("day_min_brightness")) {
                double val = obj.optDouble("day_min_brightness", 0.24);
                if (Double.isFinite(val)) {
                    policyDayMinBrightness = (float) Math.max(0.10, Math.min(0.42, val));
                }
            }
            if (obj.has("night_min_brightness")) {
                double val = obj.optDouble("night_min_brightness", 0.12);
                if (Double.isFinite(val)) {
                    policyNightMinBrightness = (float) Math.max(0.05, Math.min(0.30, val));
                }
            }
            policyNightMinBrightness = Math.min(policyNightMinBrightness, policyDayMinBrightness);
            if (obj.has("burnin_mesh")) {
                String mesh = obj.optString("burnin_mesh", "chessboard").trim();
                if ("chessboard".equals(mesh) || "subtle".equals(mesh) || "off".equals(mesh)) {
                    policyBurninMesh = mesh;
                }
            }
            if (obj.has("proximity_wake")) {
                policyProximityWake = obj.optBoolean("proximity_wake", true);
            }

            SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
            prefs.edit()
                    .putBoolean("policy_standalone", policyStandalone)
                    .putString("policy_active_start", policyActiveStart)
                    .putString("policy_active_end", policyActiveEnd)
                    .putInt("policy_power_guard_pct", policyPowerGuardPct)
                    .putBoolean("policy_dark_sleep_enabled", policyDarkSleepEnabled)
                    .putFloat("policy_dark_sleep_lux", policyDarkSleepLux)
                    .putInt("policy_dark_sleep_min", policyDarkSleepMin)
                    .putString("policy_night_start", policyNightStart)
                    .putString("policy_night_end", policyNightEnd)
                    .putFloat("policy_day_min_brightness", policyDayMinBrightness)
                    .putFloat("policy_night_min_brightness", policyNightMinBrightness)
                    .putString("policy_burnin_mesh", policyBurninMesh)
                    .putBoolean("policy_proximity_wake", policyProximityWake)
                    .apply();

            if (isHudMode) {
                MorningWakeReceiver.scheduleNextMorningWake(this, policyStandalone, policyActiveStart);
                updateProximityRegistration();
                evaluatePowerState();
                if (autoBrightnessEnabled && lastKeepScreenOn && !inPowerGuardSleep) {
                    applyWindowBrightness(mapLuxToBrightness(smoothedLux >= 0f ? smoothedLux : 0f));
                }
            }
        } catch (Exception ignored) {
        }
    }

    private void updateTargetUrl(String url) {
        targetUrl = url;
        if (url.startsWith("file:///android_asset")) {
            isHudMode = true;
            targetOrigin = "file:///android_asset";
            bridgeWsUrl = DEFAULT_HUD_WS_URL;
            maxBrightnessCap = 0.42f;
        } else if (url.startsWith(ORBIS_BASE_URL) && !url.contains("mode=deck")) {
            isHudMode = true;
            targetUrl = BUNDLED_HUD_URL;
            targetOrigin = "file:///android_asset";
            bridgeWsUrl = DEFAULT_HUD_WS_URL;
            maxBrightnessCap = 0.42f;
        } else {
            isHudMode = false;
            targetOrigin = extractOrigin(url);
            bridgeWsUrl = buildWsFromHttp(url);
            maxBrightnessCap = 0.35f;
        }
    }

    private static String buildWsFromHttp(String httpUrl) {
        try {
            Uri uri = Uri.parse(httpUrl);
            String host = uri.getHost();
            int port = uri.getPort();
            String token = uri.getQueryParameter("token");
            String base = "ws://" + host + (port > 0 ? (":" + port) : "") + "/ws?role=deck";
            if (token != null && !token.isEmpty()) {
                return base + "&token=" + Uri.encode(token);
            }
            return base;
        } catch (Exception e) {
            return DEFAULT_HUD_WS_URL;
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
                return BUNDLED_HUD_URL;
            }
        }
        String saved = prefs.getString(PREF_SAVED_URL, null);
        if (saved != null && isAllowedLocalOrPrivateUrl(saved)) {
            return saved;
        }
        return BUNDLED_HUD_URL;
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleWakeIntent(intent);
        String nextUrl = resolveUrlFromIntent(intent);
        String resolvedTarget = nextUrl.startsWith(ORBIS_BASE_URL) && !nextUrl.contains("mode=deck")
                ? BUNDLED_HUD_URL : nextUrl;
        if (!resolvedTarget.equals(targetUrl)) {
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

    private boolean isWithinNightWindow() {
        int startMin = parseHhMm(policyNightStart, 20 * 60);
        int endMin = parseHhMm(policyNightEnd, 7 * 60);
        Calendar cal = Calendar.getInstance();
        int nowMin = cal.get(Calendar.HOUR_OF_DAY) * 60 + cal.get(Calendar.MINUTE);
        if (startMin == endMin) {
            return true;
        }
        if (startMin < endMin) {
            return nowMin >= startMin && nowMin < endMin;
        }
        return nowMin >= startMin || nowMin < endMin;
    }

    private float mapLuxToBrightness(float lux) {
        float l = Math.max(0f, lux);
        boolean nightNow = isHudMode && isWithinNightWindow();
        float floor = isHudMode
                ? (nightNow ? policyNightMinBrightness : policyDayMinBrightness)
                : minBrightnessCap;
        float cap = maxBrightnessCap;
        float midLow = Math.max(floor, 0.32f);
        float midHigh = Math.max(midLow, 0.38f);
        float target;
        if (l <= 2f) {
            target = floor;
        } else if (l <= 20f) {
            float t = (l - 2f) / 18f;
            target = floor + t * (midLow - floor);
        } else if (l <= 100f) {
            float t = (l - 20f) / 80f;
            target = midLow + t * (midHigh - midLow);
        } else {
            float t = Math.min(1f, (l - 100f) / 250f);
            target = midHigh + t * (cap - midHigh);
        }
        // Compensate for 2x2 alternating Chessboard 50% duty-cycle dimming
        if (isHudMode && "chessboard".equals(policyBurninMesh)) {
            target += nightNow ? 0.03f : 0.06f;
        }
        return Math.max(floor, Math.min(cap, target));
    }

    private void convergeLightAndBrightness() {
        if (rawLux >= 0f) {
            if (smoothedLux < 0f) {
                smoothedLux = rawLux;
            } else {
                float delta = rawLux - smoothedLux;
                if (Math.abs(delta) <= 0.15f) {
                    smoothedLux = rawLux;
                } else {
                    // Time-based convergence fixes ON_CHANGE light sensors getting stuck after 1 event
                    smoothedLux += delta * 0.35f;
                }
            }
        }
        if (autoBrightnessEnabled && !waitingForBridge && !inPowerGuardSleep && lastKeepScreenOn) {
            float effectiveLux = smoothedLux >= 0f ? smoothedLux : 0f;
            float target = mapLuxToBrightness(effectiveLux);
            if (Math.abs(target - currentBrightness) >= 0.015f) {
                applyWindowBrightness(target);
            }
        }
    }

    private boolean isWithinActiveHours() {
        int startMin = parseHhMm(policyActiveStart, 8 * 60);
        int endMin = parseHhMm(policyActiveEnd, 24 * 60);
        Calendar cal = Calendar.getInstance();
        int nowMin = cal.get(Calendar.HOUR_OF_DAY) * 60 + cal.get(Calendar.MINUTE);
        if (startMin == endMin) {
            return true;
        }
        if (startMin < endMin) {
            return nowMin >= startMin && nowMin < endMin;
        }
        return nowMin >= startMin || nowMin < endMin;
    }

    private static int parseHhMm(String s, int fallback) {
        if (s == null) {
            return fallback;
        }
        String t = s.trim();
        if ("24:00".equals(t)) {
            return 24 * 60;
        }
        String[] parts = t.split(":");
        if (parts.length != 2) {
            return fallback;
        }
        try {
            return Integer.parseInt(parts[0]) * 60 + Integer.parseInt(parts[1]);
        } catch (NumberFormatException e) {
            return fallback;
        }
    }

    private int readLocalBatteryPct() {
        Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (bat == null) {
            return -1;
        }
        int level = bat.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = bat.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
        return (level >= 0 && scale > 0) ? Math.round(level * 100f / scale) : -1;
    }

    private boolean readLocalCharging() {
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

    private float readLocalBatteryTempC() {
        Intent bat = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (bat == null) {
            return -1f;
        }
        int tenths = bat.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1);
        return tenths >= 0 ? tenths / 10.0f : -1f;
    }

    private void evaluatePowerState() {
        long now = System.currentTimeMillis();
        int pct = readLocalBatteryPct();
        boolean charging = readLocalCharging();
        float tempC = readLocalBatteryTempC();

        // P0: Hard Battery / Thermal Safety
        if ((!charging && pct >= 0 && pct <= policyPowerGuardPct) || tempC >= 40.0f) {
            inPowerGuardSleep = true;
            lastPowerState = "P0_GUARD_SLEEP";
            darkSinceMs = 0L;
            setKeepScreenOnInternal(false);
            applyWindowBrightness(0.01f);
            unregisterProximity();
            return;
        }
        if (inPowerGuardSleep) {
            inPowerGuardSleep = false;
            updateProximityRegistration();
        }

        // P1: Host Active (Mac awake)
        if (hostOnline) {
            boolean wasSleeping = !lastKeepScreenOn;
            lastPowerState = "P1_HOST_ACTIVE";
            hostOfflineSinceMs = 0L;
            darkSinceMs = 0L;
            setKeepScreenOnInternal(true);
            if (wasSleeping && autoBrightnessEnabled) {
                applyWindowBrightness(mapLuxToBrightness(smoothedLux >= 0f ? smoothedLux : 0f));
            }
            return;
        }
        if (hostOfflineSinceMs == 0L) {
            hostOfflineSinceMs = now;
        }

        // P2: Proximity Hand-Wave Peek
        if (now < peekUntilMs) {
            boolean wasSleeping = !lastKeepScreenOn;
            lastPowerState = "P2_PROX_PEEK";
            setKeepScreenOnInternal(true);
            if (wasSleeping && autoBrightnessEnabled) {
                applyWindowBrightness(mapLuxToBrightness(smoothedLux >= 0f ? smoothedLux : 0f));
            }
            return;
        }

        if (!policyStandalone) {
            lastPowerState = "STANDALONE_OFF";
            setKeepScreenOnInternal(false);
            applyWindowBrightness(0.01f);
            return;
        }

        // P3: Outside Active Hours (after 10-min grace) -> sleep cleanly
        long offlineElapsed = now - hostOfflineSinceMs;
        if (!isWithinActiveHours()) {
            if (offlineElapsed >= OFFLINE_NIGHT_GRACE_MS) {
                lastPowerState = "P3_NIGHT_SLEEP";
                setKeepScreenOnInternal(false);
                applyWindowBrightness(0.01f);
                return;
            }
            lastPowerState = "P3_NIGHT_GRACE";
            setKeepScreenOnInternal(true);
            return;
        }

        // P3b: Optional Dark-Room Auto-Sleep (opt-in only, and NEVER during daytime)
        if (policyDarkSleepEnabled && isWithinNightWindow() && rawLux >= 0f && rawLux < policyDarkSleepLux) {
            if (darkSinceMs == 0L) {
                darkSinceMs = now;
            }
            if (now - darkSinceMs >= policyDarkSleepMin * 60L * 1000L) {
                lastPowerState = "P3_DARK_SLEEP";
                setKeepScreenOnInternal(false);
                applyWindowBrightness(0.01f);
                return;
            }
        } else {
            darkSinceMs = 0L;
        }

        // P5: Daytime Standalone Clock
        boolean wasSleeping = !lastKeepScreenOn;
        lastPowerState = "P5_STANDALONE_ON";
        setKeepScreenOnInternal(true);
        if (wasSleeping && autoBrightnessEnabled) {
            applyWindowBrightness(mapLuxToBrightness(smoothedLux >= 0f ? smoothedLux : 0f));
        }
    }

    @SuppressWarnings("deprecation")
    private void wakeForPeek() {
        long now = System.currentTimeMillis();
        peekUntilMs = now + PEEK_DURATION_MS;
        lastPowerState = "P2_PROX_PEEK";
        try {
            if (powerManager != null && !powerManager.isInteractive()) {
                PowerManager.WakeLock wl = powerManager.newWakeLock(
                        PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP,
                        "orbis:prox_peek");
                wl.setReferenceCounted(false);
                wl.acquire(3000L);
            }
        } catch (Exception ignored) {
        }
        setKeepScreenOnInternal(true);
        if (smoothedLux >= 0f) {
            applyWindowBrightness(mapLuxToBrightness(smoothedLux));
        } else {
            applyWindowBrightness(FALLBACK_BRIGHTNESS);
        }
    }

    @Override
    public void onSensorChanged(SensorEvent event) {
        if (event == null || event.sensor == null) {
            return;
        }
        int type = event.sensor.getType();
        if (type == Sensor.TYPE_LIGHT) {
            rawLux = Math.max(0f, event.values[0]);
            if (smoothedLux < 0f) {
                smoothedLux = rawLux;
            }
            return;
        }
        if (type == Sensor.TYPE_PROXIMITY && isHudMode && policyProximityWake && !inPowerGuardSleep) {
            float dist = event.values[0];
            float maxRange = event.sensor.getMaximumRange();
            boolean isNear = dist < Math.min(3.5f, maxRange);
            long now = System.currentTimeMillis();
            if (isNear) {
                if (nearSinceMs == 0L) {
                    nearSinceMs = now;
                } else if (!hostOnline && (now - nearSinceMs >= COVER_SLEEP_MS)) {
                    peekUntilMs = 0L;
                    setKeepScreenOnInternal(false);
                }
            } else {
                if (nearSinceMs > 0L) {
                    long held = now - nearSinceMs;
                    nearSinceMs = 0L;
                    if (held >= WAVE_MIN_MS && held <= WAVE_MAX_MS) {
                        wakeForPeek();
                    }
                }
            }
        }
    }

    @Override
    public void onAccuracyChanged(Sensor sensor, int accuracy) {
        // No-op
    }

    private void updateProximityRegistration() {
        if (sensorManager == null || proximitySensor == null) {
            return;
        }
        boolean want = isHudMode && policyProximityWake && !inPowerGuardSleep;
        if (want && !proxRegistered) {
            sensorManager.registerListener(this, proximitySensor, SensorManager.SENSOR_DELAY_NORMAL);
            proxRegistered = true;
        } else if (!want && proxRegistered) {
            sensorManager.unregisterListener(this, proximitySensor);
            proxRegistered = false;
        }
    }

    private void unregisterProximity() {
        if (sensorManager != null && proximitySensor != null && proxRegistered) {
            sensorManager.unregisterListener(this, proximitySensor);
            proxRegistered = false;
        }
    }

    private void unregisterLight() {
        if (sensorManager != null && lightSensor != null && lightRegistered) {
            sensorManager.unregisterListener(this, lightSensor);
            lightRegistered = false;
        }
    }

    private void setKeepScreenOnInternal(boolean keepOn) {
        lastKeepScreenOn = keepOn;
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
        if (sensorManager != null && lightSensor != null && !lightRegistered) {
            sensorManager.registerListener(this, lightSensor, SensorManager.SENSOR_DELAY_NORMAL);
            lightRegistered = true;
        }
        updateProximityRegistration();
        if (isHudMode) {
            evaluatePowerState();
        }
        if (waitingForBridge && !isHudMode && webView != null) {
            webView.loadUrl(targetUrl);
        }
    }

    @Override
    protected void onPause() {
        boolean screenInteractive = powerManager == null || powerManager.isInteractive();
        // If another app (e.g., Camo Studio) took focus while screen is ON, release ALL sensors!
        if (screenInteractive || inPowerGuardSleep || !isHudMode) {
            unregisterLight();
            unregisterProximity();
        } else {
            unregisterLight();
            // Keep wake-up proximity active only while screen slept inside Orbis HUD
            updateProximityRegistration();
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
        handler.removeCallbacks(policyTicker);
        unregisterLight();
        unregisterProximity();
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
        public String getBridgeWsUrl() {
            return bridgeWsUrl;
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
        public float getRawAmbientLux() {
            return rawLux;
        }

        @JavascriptInterface
        public void setKeepScreenOn(final boolean keepOn) {
            if (!isHudMode) {
                runOnUiThread(() -> setKeepScreenOnInternal(keepOn));
            }
        }

        @JavascriptInterface
        public void setHostOnline(final boolean online) {
            runOnUiThread(() -> {
                hostOnline = online;
                if (online) {
                    hostOfflineSinceMs = 0L;
                    darkSinceMs = 0L;
                } else if (hostOfflineSinceMs == 0L) {
                    hostOfflineSinceMs = System.currentTimeMillis();
                }
                if (isHudMode) {
                    evaluatePowerState();
                }
            });
        }

        @JavascriptInterface
        public void setPowerPolicy(final String rawJson) {
            runOnUiThread(() -> savePolicyJson(rawJson));
        }

        @JavascriptInterface
        public void saveLocalPrefs(final String rawJson) {
            if (rawJson != null) {
                getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                        .edit()
                        .putString(PREF_LOCAL_THEME, rawJson)
                        .apply();
            }
        }

        @JavascriptInterface
        public String loadLocalPrefs() {
            return getSharedPreferences(PREFS_NAME, MODE_PRIVATE).getString(PREF_LOCAL_THEME, "");
        }

        @JavascriptInterface
        public String getPowerStateSummary() {
            return lastPowerState;
        }

        @JavascriptInterface
        public String getDeviceModel() {
            return Build.MODEL != null ? Build.MODEL : "Android";
        }

        @JavascriptInterface
        public int getLocalBatteryPct() {
            return readLocalBatteryPct();
        }

        @JavascriptInterface
        public boolean isLocalCharging() {
            return readLocalCharging();
        }

        @JavascriptInterface
        public float getLocalBatteryTempC() {
            return readLocalBatteryTempC();
        }
    }
}
