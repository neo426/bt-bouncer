package com.neo426.ifigoblustudio

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.roundToInt

class MainActivity : AppCompatActivity() {

    private lateinit var settings: DspSettings
    private val scope = CoroutineScope(Dispatchers.Main + Job())

    private lateinit var dspStatusLabel: TextView
    private lateinit var masterSwitch: Switch
    private lateinit var preampSeek: SeekBar
    private lateinit var preampValLabel: TextView
    private lateinit var xbassSwitch: Switch
    private lateinit var loudnessSwitch: Switch
    private lateinit var subsonicSwitch: Switch
    private lateinit var limiterSwitch: Switch
    private val bandSeekBars = arrayOfNulls<SeekBar>(10)
    private val bandGainLabels = arrayOfNulls<TextView>(10)
    private var suppressUiEvents = false

    private lateinit var analyzerStatus: TextView
    private lateinit var analyzerVerdict: TextView
    private lateinit var analyzerDetails: TextView
    private lateinit var spectrogramView: SpectrogramView
    private lateinit var remoteWebView: WebView
    private lateinit var hubUrlInput: EditText

    private val pickAudioLauncher = registerForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            runFakeFlacAudit(uri)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        settings = SettingsStore.load(this)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED
            ) {
                ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), 101)
            }
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#0F1115"))
        }

        // Top Header
        val header = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(16), dp(14), dp(16), dp(10))
            setBackgroundColor(Color.parseColor("#14171D"))
            addView(TextView(context).apply {
                text = "iFi GO blu Studio"
                textSize = 20f
                setTypeface(null, Typeface.BOLD)
                setTextColor(Color.parseColor("#F2F4F8"))
            })
            addView(TextView(context).apply {
                text = "System-Wide Android DSP · Fake FLAC Analyzer · BT Bouncer"
                textSize = 12f
                setTextColor(Color.parseColor("#9AA2B1"))
            })
        }
        root.addView(header)

        // Tab Bar
        val tabBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(dp(8), dp(6), dp(8), dp(6))
            setBackgroundColor(Color.parseColor("#12151A"))
        }
        val contentFrame = FrameLayout(this).apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                0,
                1f
            )
        }

        val eqView = buildEqTab()
        val analyzerView = buildAnalyzerTab()
        val bouncerView = buildBouncerTab()
        val guideView = buildGuideTab()

        val views = listOf(eqView, analyzerView, bouncerView, guideView)
        views.forEachIndexed { idx, v ->
            v.visibility = if (idx == 0) View.VISIBLE else View.GONE
            contentFrame.addView(v)
        }

        val tabTitles = listOf("System EQ", "Fake FLAC", "BT Bouncer", "iFi Guide")
        val tabButtons = mutableListOf<Button>()

        fun selectTab(index: Int) {
            views.forEachIndexed { i, v -> v.visibility = if (i == index) View.VISIBLE else View.GONE }
            tabButtons.forEachIndexed { i, b ->
                b.setTextColor(if (i == index) Color.parseColor("#16120E") else Color.parseColor("#9AA2B1"))
                b.background = roundedBox(if (i == index) "#C88A52" else "#181B21", 10)
            }
        }

        tabTitles.forEachIndexed { idx, title ->
            val btn = Button(this).apply {
                text = title
                textSize = 11.5f
                isAllCaps = false
                setPadding(dp(4), dp(8), dp(4), dp(8))
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f).apply {
                    setMargins(dp(3), 0, dp(3), 0)
                }
                setOnClickListener { selectTab(idx) }
            }
            tabButtons.add(btn)
            tabBar.addView(btn)
        }

        root.addView(tabBar)
        root.addView(contentFrame)
        setContentView(root)
        selectTab(0)

        syncUiFromSettings()
        if (settings.enabled) {
            DspAudioService.applySettings(this, settings)
            dspStatusLabel.text = DspAudioService.lastStatusMessage
        }
    }

    private fun buildEqTab(): View {
        val scroll = ScrollView(this)
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(12), dp(14), dp(24))
        }

        // Master DSP Status Card
        val masterCard = panelCard().apply {
            val row = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
            }
            val meta = LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                addView(sectionTitle("System-Wide Android DSP"))
                dspStatusLabel = TextView(context).apply {
                    text = DspAudioService.lastStatusMessage
                    textSize = 12f
                    setTextColor(Color.parseColor("#3FB87A"))
                }
                addView(dspStatusLabel)
            }
            masterSwitch = Switch(context).apply {
                text = "ON"
                setTextColor(Color.parseColor("#F2F4F8"))
                setOnCheckedChangeListener { _, isChecked ->
                    if (!suppressUiEvents) {
                        settings = settings.copy(enabled = isChecked)
                        applyDsp()
                    }
                }
            }
            row.addView(meta)
            row.addView(masterSwitch)
            addView(row)

            // Preset Spinner
            val presetRow = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, dp(10), 0, 0)
            }
            val spinner = Spinner(context).apply {
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                adapter = ArrayAdapter(
                    context,
                    android.R.layout.simple_spinner_dropdown_item,
                    DspSettings.PRESETS.map { it.name }
                )
                onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
                    override fun onItemSelected(parent: AdapterView<*>?, view: View?, pos: Int, id: Long) {
                        if (suppressUiEvents) return
                        val p = DspSettings.PRESETS[pos]
                        settings = settings.copy(
                            preampDb = p.preampDb,
                            bandGainsDb = p.gainsDb.copyOf(),
                            xbassEnabled = p.xbassEnabled,
                            xbassDb = p.xbassDb,
                            activePresetId = p.id
                        )
                        syncUiFromSettings()
                        applyDsp()
                    }

                    override fun onNothingSelected(parent: AdapterView<*>?) {}
                }
            }
            val autoPreampBtn = accentButton("Auto Preamp") {
                settings = settings.copy(preampDb = settings.recommendedPreampDb())
                syncUiFromSettings()
                applyDsp()
                Toast.makeText(context, "Preamp set to ${String.format("%.1f", settings.preampDb)} dB", Toast.LENGTH_SHORT).show()
            }
            presetRow.addView(spinner)
            presetRow.addView(autoPreampBtn)
            addView(presetRow)

            // Preamp slider
            val preRow = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(0, dp(10), 0, 0)
            }
            preRow.addView(TextView(context).apply {
                text = "Preamp"
                textSize = 12f
                setTextColor(Color.parseColor("#9AA2B1"))
                layoutParams = LinearLayout.LayoutParams(dp(58), ViewGroup.LayoutParams.WRAP_CONTENT)
            })
            preampSeek = SeekBar(context).apply {
                max = 180 // -12.0 to +6.0 dB (0.1 dB steps)
                layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                setOnSeekBarChangeListener(simpleSeek { p ->
                    if (!suppressUiEvents) {
                        val db = (p - 120) / 10f
                        settings = settings.copy(preampDb = db)
                        preampValLabel.text = String.format("%+.1f dB", db)
                        applyDsp()
                    }
                })
            }
            preampValLabel = TextView(context).apply {
                text = "0.0 dB"
                textSize = 12f
                setTextColor(Color.parseColor("#E0A26A"))
                gravity = Gravity.END
                layoutParams = LinearLayout.LayoutParams(dp(64), ViewGroup.LayoutParams.WRAP_CONTENT)
            }
            preRow.addView(preampSeek)
            preRow.addView(preampValLabel)
            addView(preRow)
        }
        col.addView(masterCard)

        // Sound Enhancements Rack
        val fxCard = panelCard().apply {
            addView(sectionTitle("Sound Enhancements Rack"))
            xbassSwitch = toggleRow("Digital XBass+ (62 Hz Sub Lift)") { on ->
                settings = settings.copy(xbassEnabled = on)
                applyDsp()
            }
            loudnessSwitch = toggleRow("Loudness Contour (Low-Vol Fletcher-Munson)") { on ->
                settings = settings.copy(loudnessEnabled = on)
                applyDsp()
            }
            subsonicSwitch = toggleRow("Subsonic Rumble Filter (Protects Monitors)") { on ->
                settings = settings.copy(subsonicEnabled = on)
                applyDsp()
            }
            limiterSwitch = toggleRow("Anti-Clipping Safety Limiter (-0.3 dBFS)") { on ->
                settings = settings.copy(limiterEnabled = on)
                applyDsp()
            }
            addView(xbassSwitch)
            addView(loudnessSwitch)
            addView(subsonicSwitch)
            addView(limiterSwitch)
        }
        col.addView(fxCard)

        // 10-Band EQ Bank
        val eqCard = panelCard().apply {
            addView(sectionTitle("10-Band Equalizer (31 Hz – 16 kHz)"))
            for (i in 0 until 10) {
                val freq = settings.bandFreqsHz[i]
                val freqLabel = if (freq >= 1000f) "${(freq / 1000f).roundToInt()} kHz" else "${freq.roundToInt()} Hz"
                val row = LinearLayout(context).apply {
                    orientation = LinearLayout.HORIZONTAL
                    gravity = Gravity.CENTER_VERTICAL
                    setPadding(0, dp(4), 0, dp(4))
                }
                row.addView(TextView(context).apply {
                    text = freqLabel
                    textSize = 12f
                    setTextColor(Color.parseColor("#9AA2B1"))
                    layoutParams = LinearLayout.LayoutParams(dp(56), ViewGroup.LayoutParams.WRAP_CONTENT)
                })
                val sb = SeekBar(context).apply {
                    max = 240 // -12.0 to +12.0 dB
                    layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
                    setOnSeekBarChangeListener(simpleSeek { p ->
                        if (!suppressUiEvents) {
                            val db = (p - 120) / 10f
                            settings.bandGainsDb[i] = db
                            bandGainLabels[i]?.text = String.format("%+.1f dB", db)
                            applyDsp()
                        }
                    })
                }
                val lbl = TextView(context).apply {
                    text = "0.0 dB"
                    textSize = 12f
                    setTextColor(Color.parseColor("#E0A26A"))
                    gravity = Gravity.END
                    layoutParams = LinearLayout.LayoutParams(dp(64), ViewGroup.LayoutParams.WRAP_CONTENT)
                }
                bandSeekBars[i] = sb
                bandGainLabels[i] = lbl
                row.addView(sb)
                row.addView(lbl)
                addView(row)
            }
        }
        col.addView(eqCard)

        scroll.addView(col)
        return scroll
    }

    private fun buildAnalyzerTab(): View {
        val scroll = ScrollView(this)
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(12), dp(14), dp(24))
        }

        val card = panelCard().apply {
            addView(sectionTitle("Master Quality & Fake FLAC Analyzer"))
            addView(TextView(context).apply {
                text = "Pick any FLAC, WAV, MP3, M4A, or OGG file on your Pixel or HiBy R4 microSD card to inspect its live FFT spectrogram and catch MP3-in-FLAC transcodes."
                textSize = 12.5f
                setTextColor(Color.parseColor("#9AA2B1"))
                setPadding(0, dp(4), 0, dp(12))
            })

            addView(accentButton("Choose Audio File (FLAC / WAV / MP3)") {
                pickAudioLauncher.launch(arrayOf("audio/*", "application/octet-stream"))
            })

            analyzerStatus = TextView(context).apply {
                text = "Ready — runs 100% locally on-device."
                textSize = 12f
                setTextColor(Color.parseColor("#9AA2B1"))
                setPadding(0, dp(10), 0, 0)
            }
            addView(analyzerStatus)
        }
        col.addView(card)

        val resultCard = panelCard().apply {
            analyzerVerdict = TextView(context).apply {
                text = "No file analyzed yet"
                textSize = 16f
                setTypeface(null, Typeface.BOLD)
                setTextColor(Color.parseColor("#E0A26A"))
            }
            addView(analyzerVerdict)

            analyzerDetails = TextView(context).apply {
                text = ""
                textSize = 12.5f
                setTextColor(Color.parseColor("#F2F4F8"))
                setPadding(0, dp(6), 0, dp(10))
            }
            addView(analyzerDetails)

            spectrogramView = SpectrogramView(context).apply {
                layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(220))
            }
            addView(spectrogramView)
        }
        col.addView(resultCard)

        scroll.addView(col)
        return scroll
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun buildBouncerTab(): View {
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
        }

        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(10), dp(8), dp(10), dp(8))
            setBackgroundColor(Color.parseColor("#181B21"))
        }

        hubUrlInput = EditText(this).apply {
            setText(SettingsStore.loadHubUrl(context))
            hint = "http://192.168.1.x:8765"
            textSize = 13f
            setSingleLine(true)
            setTextColor(Color.parseColor("#F2F4F8"))
            setHintTextColor(Color.parseColor("#9AA2B1"))
            layoutParams = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
        }
        val connectBtn = accentButton("Connect") {
            val url = hubUrlInput.text.toString().trim()
            if (url.startsWith("http://") || url.startsWith("https://")) {
                SettingsStore.saveHubUrl(this, url)
                remoteWebView.loadUrl(url)
            } else {
                Toast.makeText(this, "Enter full URL (e.g. http://192.168.1.42:8765)", Toast.LENGTH_SHORT).show()
            }
        }
        bar.addView(hubUrlInput)
        bar.addView(connectBtn)
        col.addView(bar)

        remoteWebView = WebView(this).apply {
            layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f)
            setBackgroundColor(Color.parseColor("#0F1115"))
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            webViewClient = WebViewClient()
            loadUrl(SettingsStore.loadHubUrl(context))
        }
        col.addView(remoteWebView)
        return col
    }

    private fun buildGuideTab(): View {
        val scroll = ScrollView(this)
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(14), dp(12), dp(14), dp(24))
        }

        col.addView(panelCard().apply {
            addView(sectionTitle("iFi GO blu Hardware Controls"))
            val rows = listOf(
                "ChronoDial Turn" to "Smooth 100-step hardware volume",
                "ChronoDial 1× / 2× / 3×" to "Play-Pause / Next / Previous Track",
                "Settings Short Press" to "Cycle Analog XBass → XSpace → Both → Off",
                "Settings Long Press (3s)" to "Force Bluetooth Pairing Mode (Blue/Red)",
                "Power Double Press" to "Voice announces Bluetooth codec & rate",
                "Settings + Dial Click" to "Switch DAC Filter (Standard vs Minimum Phase)"
            )
            rows.forEach { (k, v) -> addView(guideLine(k, v)) }
        })

        col.addView(panelCard().apply {
            addView(sectionTitle("Codec & USB-C LED Color Guide"))
            val leds = listOf(
                "Cyan" to "LDAC (up to 990 kbps / 96 kHz)",
                "White (BT)" to "LHDC / HWA",
                "Yellow" to "AAC",
                "Green" to "aptX Adaptive / aptX HD",
                "Blue" to "aptX / SBC",
                "Solid White (USB-C)" to "Wired 24-bit/96 kHz Lossless USB DAC"
            )
            leds.forEach { (k, v) -> addView(guideLine(k, v)) }
        })

        scroll.addView(col)
        return scroll
    }

    private fun runFakeFlacAudit(uri: android.net.Uri) {
        analyzerStatus.text = "Decoding & computing FFT spectrogram…"
        scope.launch {
            try {
                val report = withContext(Dispatchers.IO) {
                    FakeFlacAnalyzer.analyzeUri(this@MainActivity, uri)
                }
                analyzerStatus.text = "Analyzed: ${report.filename}"
                analyzerVerdict.text = report.badge
                analyzerVerdict.setTextColor(
                    Color.parseColor(
                        if (report.verdict.startsWith("FAKE") || report.verdict == "UPSAMPLED_CD") "#E05A5A" else "#3FB87A"
                    )
                )
                val bandSummary = report.bandEnergiesDb.joinToString("  |  ") { (lbl, db) ->
                    "$lbl: ${db.roundToInt()} dB"
                }
                analyzerDetails.text = "${report.summary}\n\n" +
                    "Format: ${report.sampleRate} Hz · ${report.channels}ch · Cutoff ${String.format("%.1f", report.cutoffHz / 1000.0)} kHz\n" +
                    bandSummary
                spectrogramView.setReport(report)
            } catch (t: Throwable) {
                analyzerStatus.text = "Analysis failed: ${t.message}"
                Toast.makeText(this@MainActivity, t.message ?: "Failed to decode file", Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun syncUiFromSettings() {
        suppressUiEvents = true
        masterSwitch.isChecked = settings.enabled
        preampSeek.progress = ((settings.preampDb + 12f) * 10f).roundToInt().coerceIn(0, 180)
        preampValLabel.text = String.format("%+.1f dB", settings.preampDb)
        xbassSwitch.isChecked = settings.xbassEnabled
        loudnessSwitch.isChecked = settings.loudnessEnabled
        subsonicSwitch.isChecked = settings.subsonicEnabled
        limiterSwitch.isChecked = settings.limiterEnabled
        for (i in 0 until 10) {
            bandSeekBars[i]?.progress = ((settings.bandGainsDb[i] + 12f) * 10f).roundToInt().coerceIn(0, 240)
            bandGainLabels[i]?.text = String.format("%+.1f dB", settings.bandGainsDb[i])
        }
        suppressUiEvents = false
    }

    private fun applyDsp() {
        DspAudioService.applySettings(this, settings)
        dspStatusLabel.text = DspAudioService.lastStatusMessage
    }

    private fun panelCard(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(14), dp(14), dp(14), dp(14))
        background = roundedBox("#181B21", 14)
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, 0, 0, dp(12)) }
    }

    private fun sectionTitle(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 15f
        setTypeface(null, Typeface.BOLD)
        setTextColor(Color.parseColor("#F2F4F8"))
        setPadding(0, 0, 0, dp(6))
    }

    private fun toggleRow(label: String, onChanged: (Boolean) -> Unit): Switch = Switch(this).apply {
        text = label
        textSize = 13f
        setTextColor(Color.parseColor("#F2F4F8"))
        setPadding(0, dp(6), 0, dp(6))
        setOnCheckedChangeListener { _, isChecked ->
            if (!suppressUiEvents) onChanged(isChecked)
        }
    }

    private fun accentButton(label: String, onClick: () -> Unit): Button = Button(this).apply {
        text = label
        isAllCaps = false
        textSize = 12.5f
        setTextColor(Color.parseColor("#16120E"))
        background = roundedBox("#C88A52", 10)
        setPadding(dp(12), dp(8), dp(12), dp(8))
        setOnClickListener { onClick() }
    }

    private fun guideLine(key: String, value: String): TextView = TextView(this).apply {
        text = "$key — $value"
        textSize = 12.5f
        setTextColor(Color.parseColor("#9AA2B1"))
        setPadding(0, dp(4), 0, dp(4))
    }

    private fun roundedBox(hex: String, radiusDp: Int): GradientDrawable = GradientDrawable().apply {
        setColor(Color.parseColor(hex))
        cornerRadius = dp(radiusDp).toFloat()
    }

    private fun simpleSeek(onProgress: (Int) -> Unit) = object : SeekBar.OnSeekBarChangeListener {
        override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
            if (fromUser) onProgress(progress)
        }
        override fun onStartTrackingTouch(seekBar: SeekBar?) {}
        override fun onStopTrackingTouch(seekBar: SeekBar?) {}
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).roundToInt()
}
