package com.neo426.ifigoblustudio

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.util.AttributeSet
import android.view.View
import kotlin.math.max
import kotlin.math.min

/** Thermal Spek-style spectrogram Canvas for the Android Fake FLAC Analyzer. */
class SpectrogramView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : View(context, attrs) {

    private var grid: Array<FloatArray>? = null
    private var cutoffHz: Int = 0
    private var nyquistHz: Int = 22050

    private val cellPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val linePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#E0A26A")
        strokeWidth = 3f
        pathEffect = DashPathEffect(floatArrayOf(12f, 8f), 0f)
    }
    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.parseColor("#F2F4F8")
        textSize = 28f
    }

    fun setReport(report: AnalysisReport) {
        grid = report.spectrogramDb
        cutoffHz = report.cutoffHz
        nyquistHz = max(1, report.nyquistHz)
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        canvas.drawColor(Color.parseColor("#12151A"))
        val g = grid ?: return
        if (g.isEmpty() || g[0].isEmpty()) return

        val cols = g.size
        val rows = g[0].size
        val cw = width.toFloat() / cols
        val ch = height.toFloat() / rows

        for (c in 0 until cols) {
            val col = g[c]
            for (r in 0 until rows) {
                cellPaint.color = dbToColor(col[r])
                val top = height - (r + 1) * ch
                canvas.drawRect(c * cw, top, (c + 1) * cw + 1f, top + ch + 1f, cellPaint)
            }
        }

        val frac = min(1f, max(0f, cutoffHz.toFloat() / nyquistHz.toFloat()))
        val cutY = height * (1f - frac)
        canvas.drawLine(0f, cutY, width.toFloat(), cutY, linePaint)
        canvas.drawText(
            "Cutoff: ${String.format("%.1f", cutoffHz / 1000.0)} kHz",
            16f,
            max(34f, cutY - 10f),
            textPaint
        )
    }

    private fun dbToColor(db: Float): Int {
        val t = max(0f, min(1f, (db + 108f) / 96f))
        return when {
            t < 0.25f -> {
                val k = t / 0.25f
                Color.rgb((14 + 28 * k).toInt(), (16 + 18 * k).toInt(), (22 + 54 * k).toInt())
            }
            t < 0.55f -> {
                val k = (t - 0.25f) / 0.30f
                Color.rgb((42 + 135 * k).toInt(), (34 + 44 * k).toInt(), (76 - 26 * k).toInt())
            }
            t < 0.82f -> {
                val k = (t - 0.55f) / 0.27f
                Color.rgb((177 + 62 * k).toInt(), (78 + 92 * k).toInt(), (50 + 22 * k).toInt())
            }
            else -> {
                val k = (t - 0.82f) / 0.18f
                Color.rgb((239 + 16 * k).toInt(), (170 + 78 * k).toInt(), (72 + 145 * k).toInt())
            }
        }
    }
}
