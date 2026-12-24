package com.neo426.ifigoblustudio

import android.content.Context
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min

data class EqPreset(
    val id: String,
    val name: String,
    val description: String,
    val preampDb: Float,
    val gainsDb: FloatArray,
    val xbassEnabled: Boolean = false,
    val xbassDb: Float = 3.5f
)

data class DspSettings(
    val enabled: Boolean = true,
    val preampDb: Float = 0.0f,
    val bandFreqsHz: FloatArray = DEFAULT_FREQS.copyOf(),
    val bandGainsDb: FloatArray = FloatArray(10) { 0f },
    val xbassEnabled: Boolean = false,
    val xbassDb: Float = 3.5f,
    val loudnessEnabled: Boolean = false,
    val subsonicEnabled: Boolean = false,
    val limiterEnabled: Boolean = true,
    val activePresetId: String = "flat"
) {
    fun effectiveGainsDb(): FloatArray {
        val out = bandGainsDb.copyOf()
        if (xbassEnabled) {
            // Analog-modeled XBass+: 31 Hz & 62 Hz lift + subtle 125/250 Hz clarity trim
            out[0] = (out[0] + xbassDb).coerceIn(-12f, 12f)
            out[1] = (out[1] + xbassDb * 0.85f).coerceIn(-12f, 12f)
            out[2] = (out[2] - xbassDb * 0.18f).coerceIn(-12f, 12f)
        }
        if (loudnessEnabled) {
            out[0] = (out[0] + 2.5f).coerceIn(-12f, 12f)
            out[1] = (out[1] + 2.0f).coerceIn(-12f, 12f)
            out[8] = (out[8] + 1.5f).coerceIn(-12f, 12f)
            out[9] = (out[9] + 2.0f).coerceIn(-12f, 12f)
        }
        if (subsonicEnabled) {
            out[0] = (out[0] - 6.0f).coerceIn(-12f, 12f)
        }
        return out
    }

    fun recommendedPreampDb(): Float {
        val peak = effectiveGainsDb().maxOrNull() ?: 0f
        if (peak <= 0.1f) return 0f
        return max(-12f, -ceil(peak * 10f) / 10f)
    }

    companion object {
        val DEFAULT_FREQS = floatArrayOf(
            31f, 62f, 125f, 250f, 500f, 1000f, 2000f, 4000f, 8000f, 16000f
        )

        val PRESETS = listOf(
            EqPreset(
                "flat",
                "Flat (Reference)",
                "Bit-transparent zero baseline",
                0f,
                floatArrayOf(0f, 0f, 0f, 0f, 0f, 0f, 0f, 0f, 0f, 0f)
            ),
            EqPreset(
                "ifi-xbass",
                "iFi XBass+ Analog",
                "Deep 31/62 Hz punch with clean mids",
                -3.5f,
                floatArrayOf(3.5f, 3.0f, -0.5f, 0f, 0f, 0f, 0.5f, 0.5f, 1.0f, 1.0f),
                xbassEnabled = true,
                xbassDb = 2.5f
            ),
            EqPreset(
                "krk-eris",
                "KRK + Eris Room Tidy",
                "Tames 125 Hz room boom & adds airy detail",
                -2.0f,
                floatArrayOf(1.0f, 0.5f, -2.5f, -1.5f, 0f, 0.5f, 1.0f, 1.0f, 1.5f, 1.5f)
            ),
            EqPreset(
                "late-night",
                "Late Night",
                "Tight bass trim & forward vocal clarity",
                -2.0f,
                floatArrayOf(-5.5f, -3.5f, -1.5f, 0.5f, 1.0f, 1.5f, 2.0f, 1.5f, 0.5f, -0.5f)
            ),
            EqPreset(
                "vocal",
                "Vocal & Acoustic",
                "Natural midrange presence & crisp shimmer",
                -2.5f,
                floatArrayOf(-1.0f, -0.5f, -0.5f, 0f, 1.0f, 2.0f, 2.5f, 2.0f, 1.0f, 0.5f)
            ),
            EqPreset(
                "party",
                "Party Energy (V-Curve)",
                "Punchy bass and lively treble sparkle",
                -4.0f,
                floatArrayOf(4.0f, 3.0f, 1.5f, -0.5f, -1.0f, -0.5f, 1.0f, 2.0f, 3.0f, 2.5f)
            )
        )
    }
}

object SettingsStore {
    private const val PREFS = "ifi_go_blu_studio_prefs"

    fun load(context: Context): DspSettings {
        val p = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val freqs = DspSettings.DEFAULT_FREQS.copyOf()
        val gains = FloatArray(10)
        for (i in 0 until 10) {
            freqs[i] = p.getFloat("freq_$i", freqs[i])
            gains[i] = p.getFloat("gain_$i", 0f)
        }
        return DspSettings(
            enabled = p.getBoolean("enabled", true),
            preampDb = p.getFloat("preamp", 0f),
            bandFreqsHz = freqs,
            bandGainsDb = gains,
            xbassEnabled = p.getBoolean("xbass_en", false),
            xbassDb = p.getFloat("xbass_db", 3.5f),
            loudnessEnabled = p.getBoolean("loud_en", false),
            subsonicEnabled = p.getBoolean("sub_en", false),
            limiterEnabled = p.getBoolean("lim_en", true),
            activePresetId = p.getString("preset_id", "flat") ?: "flat"
        )
    }

    fun save(context: Context, s: DspSettings) {
        val ed = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
        ed.putBoolean("enabled", s.enabled)
        ed.putFloat("preamp", min(6f, max(-12f, s.preampDb)))
        for (i in 0 until 10) {
            ed.putFloat("freq_$i", s.bandFreqsHz[i])
            ed.putFloat("gain_$i", s.bandGainsDb[i])
        }
        ed.putBoolean("xbass_en", s.xbassEnabled)
        ed.putFloat("xbass_db", s.xbassDb)
        ed.putBoolean("loud_en", s.loudnessEnabled)
        ed.putBoolean("sub_en", s.subsonicEnabled)
        ed.putBoolean("lim_en", s.limiterEnabled)
        ed.putString("preset_id", s.activePresetId)
        ed.apply()
    }

    fun loadHubUrl(context: Context): String {
        val p = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        return p.getString("hub_url", "http://192.168.1.100:8765") ?: "http://192.168.1.100:8765"
    }

    fun saveHubUrl(context: Context, url: String) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            .edit()
            .putString("hub_url", url.trim())
            .apply()
    }
}
