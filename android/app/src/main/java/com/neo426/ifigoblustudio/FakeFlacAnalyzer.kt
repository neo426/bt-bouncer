package com.neo426.ifigoblustudio

import android.content.Context
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.net.Uri
import android.provider.OpenableColumns
import java.nio.ByteOrder
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

data class AnalysisReport(
    val filename: String,
    val sampleRate: Int,
    val channels: Int,
    val durationSec: Double,
    val cutoffHz: Int,
    val nyquistHz: Int,
    val verdict: String,
    val badge: String,
    val summary: String,
    val spectrogramDb: Array<FloatArray>, // [cols][rows], rows bottom->top
    val bandEnergiesDb: List<Pair<String, Float>>
)

/**
 * On-device Master Quality & Fake FLAC Spectral Analyzer using Android's native
 * MediaExtractor + MediaCodec decoder (handles FLAC, WAV, MP3, AAC, M4A, OGG, OPUS)
 * and a pure-Kotlin Radix-2 FFT.
 */
object FakeFlacAnalyzer {

    private const val FFT_SIZE = 2048

    fun analyzeUri(context: Context, uri: Uri): AnalysisReport {
        val displayName = queryDisplayName(context, uri)
        val extractor = MediaExtractor()
        extractor.setDataSource(context, uri, null)

        var audioTrack = -1
        var format: MediaFormat? = null
        for (i in 0 until extractor.trackCount) {
            val f = extractor.getTrackFormat(i)
            val mime = f.getString(MediaFormat.KEY_MIME) ?: ""
            if (mime.startsWith("audio/")) {
                audioTrack = i
                format = f
                break
            }
        }
        if (audioTrack < 0 || format == null) {
            extractor.release()
            throw IllegalArgumentException("No audio track found in $displayName")
        }

        extractor.selectTrack(audioTrack)
        val mime = format.getString(MediaFormat.KEY_MIME) ?: "audio/raw"
        var sampleRate = if (format.containsKey(MediaFormat.KEY_SAMPLE_RATE)) format.getInteger(MediaFormat.KEY_SAMPLE_RATE) else 44100
        var channels = if (format.containsKey(MediaFormat.KEY_CHANNEL_COUNT)) format.getInteger(MediaFormat.KEY_CHANNEL_COUNT) else 2
        val durationUs = if (format.containsKey(MediaFormat.KEY_DURATION)) format.getLong(MediaFormat.KEY_DURATION) else 0L

        // Seek near 25% into the track to avoid intro silence
        if (durationUs > 8_000_000L) {
            extractor.seekTo(durationUs / 4L, MediaExtractor.SEEK_TO_CLOSEST_SYNC)
        }

        val maxMonoSamples = sampleRate * 14 // Up to 14 seconds of audio for fast spectral audit
        val monoBuffer = FloatArray(maxMonoSamples)
        var collected = 0

        val codec = MediaCodec.createDecoderByType(mime)
        codec.configure(format, null, null, 0)
        codec.start()

        val info = MediaCodec.BufferInfo()
        var sawInputEos = false
        var sawOutputEos = false

        try {
            while (!sawOutputEos && collected < maxMonoSamples) {
                if (!sawInputEos) {
                    val inIdx = codec.dequeueInputBuffer(10_000)
                    if (inIdx >= 0) {
                        val inBuf = codec.getInputBuffer(inIdx)!!
                        val read = extractor.readSampleData(inBuf, 0)
                        if (read < 0) {
                            codec.queueInputBuffer(inIdx, 0, 0, 0L, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                            sawInputEos = true
                        } else {
                            codec.queueInputBuffer(inIdx, 0, read, extractor.sampleTime, 0)
                            extractor.advance()
                        }
                    }
                }

                val outIdx = codec.dequeueOutputBuffer(info, 10_000)
                if (outIdx >= 0) {
                    val outBuf = codec.getOutputBuffer(outIdx)
                    if (outBuf != null && info.size > 0) {
                        outBuf.position(info.offset)
                        outBuf.limit(info.offset + info.size)
                        val shortBuf = outBuf.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
                        val countShorts = shortBuf.remaining()
                        var i = 0
                        while (i + channels <= countShorts && collected < maxMonoSamples) {
                            var sum = 0f
                            for (c in 0 until channels) {
                                sum += shortBuf.get(i + c) / 32768f
                            }
                            monoBuffer[collected++] = sum / channels
                            i += channels
                        }
                    }
                    codec.releaseOutputBuffer(outIdx, false)
                    if ((info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) {
                        sawOutputEos = true
                    }
                } else if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    val outFmt = codec.outputFormat
                    if (outFmt.containsKey(MediaFormat.KEY_SAMPLE_RATE)) {
                        sampleRate = outFmt.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                    }
                    if (outFmt.containsKey(MediaFormat.KEY_CHANNEL_COUNT)) {
                        channels = outFmt.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                    }
                }
            }
        } finally {
            codec.stop()
            codec.release()
            extractor.release()
        }

        if (collected < FFT_SIZE) {
            throw IllegalArgumentException("Audio clip too short to analyze ($collected samples decoded).")
        }

        return computeSpectralReport(
            filename = displayName,
            samples = monoBuffer,
            sampleCount = collected,
            sampleRate = sampleRate,
            channels = channels,
            durationSec = if (durationUs > 0) durationUs / 1_000_000.0 else collected.toDouble() / sampleRate
        )
    }

    private fun computeSpectralReport(
        filename: String,
        samples: FloatArray,
        sampleCount: Int,
        sampleRate: Int,
        channels: Int,
        durationSec: Double
    ): AnalysisReport {
        val bins = FFT_SIZE / 2
        val numCols = 72
        val numRows = 64
        val hop = max(FFT_SIZE / 2, (sampleCount - FFT_SIZE) / max(1, numCols - 1))
        val window = DoubleArray(FFT_SIZE) { i -> 0.5 * (1.0 - cos(2.0 * PI * i / (FFT_SIZE - 1))) }

        val avgMagSq = DoubleArray(bins)
        val spectroCols = ArrayList<FloatArray>(numCols)
        val re = DoubleArray(FFT_SIZE)
        val im = DoubleArray(FFT_SIZE)

        var frameCount = 0
        var offset = 0
        while (offset + FFT_SIZE <= sampleCount && frameCount < numCols) {
            for (i in 0 until FFT_SIZE) {
                re[i] = samples[offset + i].toDouble() * window[i]
                im[i] = 0.0
            }
            fftRadix2(re, im)

            val col = FloatArray(numRows)
            for (r in 0 until numRows) {
                val b0 = (r * bins) / numRows
                val b1 = max(b0 + 1, ((r + 1) * bins) / numRows)
                var maxDb = -110f
                for (b in b0 until min(b1, bins)) {
                    val mag = sqrt(re[b] * re[b] + im[b] * im[b]) / (FFT_SIZE / 2.0)
                    avgMagSq[b] += mag * mag
                    val db = (20.0 * log10(max(mag, 1e-6))).toFloat()
                    if (db > maxDb) maxDb = db
                }
                col[r] = maxDb.coerceIn(-110f, 0f)
            }
            spectroCols.add(col)
            frameCount++
            offset += hop
        }

        val binHz = sampleRate.toDouble() / FFT_SIZE
        val avgDb = FloatArray(bins) { b ->
            val rms = sqrt(avgMagSq[b] / max(1, frameCount))
            (20.0 * log10(max(rms, 1e-6))).toFloat()
        }

        fun bandAvg(fLo: Double, fHi: Double): Float {
            val b0 = max(1, (fLo / binHz).toInt())
            val b1 = min(bins - 1, (fHi / binHz).toInt())
            if (b1 <= b0) return -110f
            var s = 0f
            for (b in b0..b1) s += avgDb[b]
            return s / (b1 - b0 + 1)
        }

        val midRef = bandAvg(1000.0, 6000.0)
        val threshold = max(-86f, midRef - 44f)
        var cutoffBin = 0
        for (b in bins - 1 downTo 1) {
            if (avgDb[b] > threshold) {
                cutoffBin = b
                break
            }
        }
        val cutoffHz = (cutoffBin * binHz).toInt()
        val nyquistHz = sampleRate / 2
        val isLosslessContainer = filename.lowercase().let {
            it.endsWith(".flac") || it.endsWith(".wav") || it.endsWith(".aiff") || it.endsWith(".aif") || it.endsWith(".alac")
        }

        val (verdict, badge, summary) = when {
            sampleRate >= 88200 && cutoffHz < 22500 -> Triple(
                "UPSAMPLED_CD",
                "FAKE HI-RES (UPSAMPLED CD)",
                "Container is ${sampleRate / 1000} kHz, but real musical energy drops off at ${String.format("%.1f", cutoffHz / 1000.0)} kHz—classic upsampled 44.1 kHz CD master."
            )
            isLosslessContainer && cutoffHz < 16800 -> Triple(
                "FAKE_128K",
                "FAKE FLAC (~128 kbps MP3)",
                "Hard brickwall frequency shelf at ${String.format("%.1f", cutoffHz / 1000.0)} kHz inside a lossless container—strong signature of a ~128 kbps MP3 transcode."
            )
            isLosslessContainer && cutoffHz < 19200 -> Triple(
                "FAKE_192K",
                "SUSPECT FLAC (~192–256k)",
                "Spectrum shelves off around ${String.format("%.1f", cutoffHz / 1000.0)} kHz—likely transcoded from 192–256 kbps lossy audio."
            )
            isLosslessContainer && cutoffHz < 20400 && bandAvg(20200.0, 21800.0) < -88f -> Triple(
                "FAKE_320K",
                "FAKE FLAC (320 kbps MP3)",
                "Sharp brickwall cutoff right at ~20 kHz (${String.format("%.1f", cutoffHz / 1000.0)} kHz) with dead silence above—classic 320 kbps CBR MP3 wrapped as FLAC."
            )
            sampleRate >= 88200 && cutoffHz >= 23500 -> Triple(
                "GENUINE_HIRES",
                "GENUINE HI-RES MASTER",
                "Verified ultrasonic content extending to ${String.format("%.1f", cutoffHz / 1000.0)} kHz inside a ${sampleRate / 1000} kHz master."
            )
            else -> Triple(
                "GENUINE_LOSSLESS",
                if (isLosslessContainer) "GENUINE LOSSLESS" else "LOSSY SOURCE",
                "Full bandwidth extends to ${String.format("%.1f", cutoffHz / 1000.0)} kHz (Nyquist ${String.format("%.1f", nyquistHz / 1000.0)} kHz)."
            )
        }

        val bands = listOf(
            "20–250 Hz" to bandAvg(20.0, 250.0),
            "250–2 kHz" to bandAvg(250.0, 2000.0),
            "2–8 kHz" to bandAvg(2000.0, 8000.0),
            "8–16 kHz" to bandAvg(8000.0, 16000.0),
            "16–18.5 kHz" to bandAvg(16000.0, 18500.0),
            "18.5–20 kHz" to bandAvg(18500.0, 20000.0),
            "20–22 kHz" to bandAvg(20000.0, 22000.0)
        )

        return AnalysisReport(
            filename = filename,
            sampleRate = sampleRate,
            channels = channels,
            durationSec = durationSec,
            cutoffHz = cutoffHz,
            nyquistHz = nyquistHz,
            verdict = verdict,
            badge = badge,
            summary = summary,
            spectrogramDb = spectroCols.toTypedArray(),
            bandEnergiesDb = bands
        )
    }

    private fun fftRadix2(re: DoubleArray, im: DoubleArray) {
        val n = re.size
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) {
                j = j xor bit
                bit = bit shr 1
            }
            j = j xor bit
            if (i < j) {
                val tr = re[i]; re[i] = re[j]; re[j] = tr
                val ti = im[i]; im[i] = im[j]; im[j] = ti
            }
        }
        var len = 2
        while (len <= n) {
            val ang = -2.0 * PI / len
            val wlenRe = cos(ang)
            val wlenIm = sin(ang)
            var i = 0
            while (i < n) {
                var wRe = 1.0
                var wIm = 0.0
                for (k in 0 until len / 2) {
                    val uRe = re[i + k]
                    val uIm = im[i + k]
                    val vRe = re[i + k + len / 2] * wRe - im[i + k + len / 2] * wIm
                    val vIm = re[i + k + len / 2] * wIm + im[i + k + len / 2] * wRe
                    re[i + k] = uRe + vRe
                    im[i + k] = uIm + vIm
                    re[i + k + len / 2] = uRe - vRe
                    im[i + k + len / 2] = uIm - vIm
                    val nextRe = wRe * wlenRe - wIm * wlenIm
                    wIm = wRe * wlenIm + wIm * wlenRe
                    wRe = nextRe
                }
                i += len
            }
            len = len shl 1
        }
    }

    private fun queryDisplayName(context: Context, uri: Uri): String {
        context.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0) return c.getString(idx) ?: "audio.flac"
            }
        }
        return uri.lastPathSegment ?: "audio.flac"
    }
}
