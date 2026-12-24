package com.neo426.ifigoblustudio

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.audiofx.DynamicsProcessing
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat

/**
 * Foreground service hosting Android's native system-wide DynamicsProcessing DSP engine
 * attached to global output session 0 (applies to Spotify, Tidal, YouTube Music, HiBy Music, etc.
 * feeding your iFi GO blu over Bluetooth or USB-C).
 */
class DspAudioService : Service() {

    private var dp: DynamicsProcessing? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        val notif = buildNotification("System-wide EQ active for iFi GO blu")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK)
        } else {
            startForeground(NOTIF_ID, notif)
        }
        initOrApply(SettingsStore.load(this))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                releaseDsp()
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }
            else -> {
                val settings = SettingsStore.load(this)
                initOrApply(settings)
                val statusText = if (settings.enabled) {
                    "DSP ON · Preamp ${String.format("%.1f", settings.preampDb)} dB" +
                        if (settings.xbassEnabled) " · XBass+" else ""
                } else {
                    "DSP BYPASSED (Flat)"
                }
                val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                nm.notify(NOTIF_ID, buildNotification(statusText))
            }
        }
        return START_STICKY
    }

    private fun initOrApply(settings: DspSettings) {
        try {
            if (dp == null) {
                val cfg = DynamicsProcessing.Config.Builder(
                    DynamicsProcessing.VARIANT_FAVOR_FREQUENCY_RESOLUTION,
                    2, // Stereo
                    true, 10, // 10-band Pre-EQ
                    false, 0, // MBC off for phase-clean hi-fi playback
                    false, 0, // Post-EQ off
                    true // Anti-clipping Safety Limiter enabled
                ).build()
                dp = DynamicsProcessing(0, 0, cfg)
            }

            val engine = dp ?: return
            engine.setInputGainAllChannelsTo(if (settings.enabled) settings.preampDb else 0f)

            val gains = settings.effectiveGainsDb()
            val eq = DynamicsProcessing.Eq(true, settings.enabled, 10)
            for (i in 0 until 10) {
                val cutoff = settings.bandFreqsHz[i].coerceIn(20f, 20000f)
                val gain = if (settings.enabled) gains[i].coerceIn(-12f, 12f) else 0f
                eq.setBand(i, DynamicsProcessing.EqBand(true, cutoff, gain))
            }
            engine.setPreEqAllChannelsTo(eq)

            val limiter = DynamicsProcessing.Limiter(
                true,
                settings.enabled && settings.limiterEnabled,
                0,
                1.0f, // 1 ms attack
                60.0f, // 60 ms release
                10.0f, // 10:1 safety ceiling
                -0.3f, // -0.3 dBFS ceiling prevents digital clipping
                0.0f
            )
            engine.setLimiterAllChannelsTo(limiter)
            engine.enabled = settings.enabled

            lastStatusMessage = if (settings.enabled) {
                "Android DynamicsProcessing LIVE (Session 0)"
            } else {
                "DSP Bypassed (Bit-transparent)"
            }
        } catch (t: Throwable) {
            lastStatusMessage = "DSP unavailable on this ROM: ${t.message ?: t.javaClass.simpleName}"
        }
    }

    private fun releaseDsp() {
        try {
            dp?.enabled = false
            dp?.release()
        } catch (_: Throwable) {
        }
        dp = null
    }

    override fun onDestroy() {
        releaseDsp()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "iFi GO blu Studio DSP",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps system-wide Parametric & Graphic EQ active in the background"
            }
            val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            nm.createNotificationChannel(ch)
        }
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = Intent(this, MainActivity::class.java)
        val pi = PendingIntent.getActivity(
            this,
            0,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("iFi GO blu Studio")
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_launcher)
            .setContentIntent(pi)
            .setOngoing(true)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "ifi_dsp_channel"
        private const val NOTIF_ID = 42601
        const val ACTION_APPLY = "com.neo426.ifigoblustudio.APPLY"
        const val ACTION_STOP = "com.neo426.ifigoblustudio.STOP"

        @Volatile
        var lastStatusMessage: String = "Tap Enable DSP to start system-wide EQ"

        fun applySettings(context: Context, settings: DspSettings) {
            SettingsStore.save(context, settings)
            val intent = Intent(context, DspAudioService::class.java).apply {
                action = ACTION_APPLY
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }
    }
}
