package dev.orbis.companion;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.os.BatteryManager;
import android.os.Build;
import android.os.PowerManager;

import java.util.Calendar;

/**
 * Scheduled morning auto-wake receiver for standalone Moto G31 clock mode.
 * Always checks battery safety (Power Guard) before waking the screen and
 * reschedules the next day's alarm automatically.
 */
public class MorningWakeReceiver extends BroadcastReceiver {

    private static final int ALARM_REQUEST_CODE = 7041;
    private static final String PREFS_NAME = "orbis_prefs";

    @Override
    public void onReceive(Context context, Intent intent) {
        SharedPreferences prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
        boolean standalone = prefs.getBoolean("policy_standalone", true);
        int guardPct = prefs.getInt("policy_power_guard_pct", 35);
        String activeStart = prefs.getString("policy_active_start", "08:00");

        if (standalone && isBatterySafeForWake(context, guardPct)) {
            wakeDeviceAndOpenOrbis(context);
        }
        scheduleNextMorningWake(context, standalone, activeStart);
    }

    private static boolean isBatterySafeForWake(Context context, int guardPct) {
        Intent bat = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (bat == null) {
            return true;
        }
        int status = bat.getIntExtra(BatteryManager.EXTRA_STATUS, -1);
        int plugged = bat.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0);
        boolean charging = status == BatteryManager.BATTERY_STATUS_CHARGING
                || status == BatteryManager.BATTERY_STATUS_FULL
                || plugged > 0;
        int level = bat.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = bat.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
        int pct = (level >= 0 && scale > 0) ? Math.round(level * 100f / scale) : -1;
        int tempTenths = bat.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1);
        float tempC = tempTenths >= 0 ? tempTenths / 10.0f : 0f;

        if (tempC >= 40.0f) {
            return false;
        }
        if (charging) {
            return true;
        }
        return pct < 0 || pct >= (guardPct + 10);
    }

    @SuppressWarnings("deprecation")
    private static void wakeDeviceAndOpenOrbis(Context context) {
        try {
            PowerManager pm = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
            if (pm != null) {
                PowerManager.WakeLock wl = pm.newWakeLock(
                        PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP,
                        "orbis:morning_wake");
                wl.setReferenceCounted(false);
                wl.acquire(4000L);
            }
        } catch (Exception ignored) {
        }
        try {
            Intent launch = new Intent(context, MainActivity.class);
            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
            launch.putExtra("mode", "hud");
            launch.putExtra("from_morning_wake", true);
            context.startActivity(launch);
        } catch (Exception ignored) {
        }
    }

    public static void scheduleNextMorningWake(
            Context context, boolean enabled, String activeStartHhMm) {
        AlarmManager am = (AlarmManager) context.getSystemService(Context.ALARM_SERVICE);
        if (am == null) {
            return;
        }
        Intent i = new Intent(context, MorningWakeReceiver.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        PendingIntent pi = PendingIntent.getBroadcast(context, ALARM_REQUEST_CODE, i, flags);
        am.cancel(pi);

        if (!enabled) {
            return;
        }

        int hour = 8;
        int minute = 0;
        if (activeStartHhMm != null) {
            String[] parts = activeStartHhMm.trim().split(":");
            if (parts.length == 2) {
                try {
                    hour = Math.max(0, Math.min(23, Integer.parseInt(parts[0])));
                    minute = Math.max(0, Math.min(59, Integer.parseInt(parts[1])));
                } catch (NumberFormatException ignored) {
                }
            }
        }

        Calendar next = Calendar.getInstance();
        next.set(Calendar.HOUR_OF_DAY, hour);
        next.set(Calendar.MINUTE, minute);
        next.set(Calendar.SECOND, 0);
        next.set(Calendar.MILLISECOND, 0);
        if (next.getTimeInMillis() <= System.currentTimeMillis() + 5000L) {
            next.add(Calendar.DAY_OF_YEAR, 1);
        }

        long triggerAt = next.getTimeInMillis();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pi);
        } else {
            am.set(AlarmManager.RTC_WAKEUP, triggerAt, pi);
        }
    }
}
