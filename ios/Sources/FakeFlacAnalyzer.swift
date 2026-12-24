import Accelerate
import AVFoundation
import Foundation

struct IOSAnalysisReport {
    let filename: String
    let sampleRate: Int
    let channels: Int
    let cutoffHz: Int
    let nyquistHz: Int
    let verdict: String
    let badge: String
    let summary: String
    let spectrogramDb: [[Float]] // [cols][rows]
    let bands: [(String, Float)]
}

enum IOSFakeFlacAnalyzer {
    static let fftSize = 2048

    static func analyze(url: URL) throws -> IOSAnalysisReport {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }

        let file = try AVAudioFile(forReading: url)
        let fmt = file.processingFormat
        let sampleRate = Int(fmt.sampleRate)
        let channels = Int(fmt.channelCount)
        let totalFrames = AVAudioFrameCount(file.length)
        let maxFrames = min(totalFrames, AVAudioFrameCount(sampleRate * 14))
        guard maxFrames >= AVAudioFrameCount(fftSize) else {
            throw NSError(domain: "Analyzer", code: 1, userInfo: [NSLocalizedDescriptionKey: "Audio file too short to analyze."])
        }

        // Start around 25% in to skip intro silence
        if file.length > AVAudioFramePosition(sampleRate * 8) {
            file.framePosition = file.length / 4
        }
        let readCount = min(maxFrames, AVAudioFrameCount(max(0, file.length - file.framePosition)))
        guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: readCount) else {
            throw NSError(domain: "Analyzer", code: 2, userInfo: [NSLocalizedDescriptionKey: "Could not allocate PCM buffer."])
        }
        try file.read(into: buf, frameCount: readCount)

        let nSamples = Int(buf.frameLength)
        guard nSamples >= fftSize, let chData = buf.floatChannelData else {
            throw NSError(domain: "Analyzer", code: 3, userInfo: [NSLocalizedDescriptionKey: "No PCM audio decoded."])
        }

        var mono = [Float](repeating: 0, count: nSamples)
        if channels == 1 {
            mono.withUnsafeMutableBufferPointer { dst in
                dst.baseAddress?.update(from: chData[0], count: nSamples)
            }
        } else {
            let scale = 1.0 / Float(channels)
            for i in 0..<nSamples {
                var sum: Float = 0
                for c in 0..<channels { sum += chData[c][i] }
                mono[i] = sum * scale
            }
        }

        let log2n = vDSP_Length(log2(Float(fftSize)))
        guard let setup = vDSP_create_fftsetup(log2n, FFTRadix(kFFTRadix2)) else {
            throw NSError(domain: "Analyzer", code: 4, userInfo: [NSLocalizedDescriptionKey: "vDSP FFT init failed."])
        }
        defer { vDSP_destroy_fftsetup(setup) }

        var window = [Float](repeating: 0, count: fftSize)
        vDSP_hann_window(&window, vDSP_Length(fftSize), Int32(vDSP_HANN_NORM))

        let bins = fftSize / 2
        let numCols = 72
        let numRows = 64
        let hop = max(fftSize / 2, (nSamples - fftSize) / max(1, numCols - 1))

        var avgMagSq = [Double](repeating: 0, count: bins)
        var spectro: [[Float]] = []
        var realp = [Float](repeating: 0, count: bins)
        var imagp = [Float](repeating: 0, count: bins)
        var windowed = [Float](repeating: 0, count: fftSize)

        var frameCount = 0
        var offset = 0
        while offset + fftSize <= nSamples && frameCount < numCols {
            mono.withUnsafeBufferPointer { mPtr in
                vDSP_vmul(mPtr.baseAddress! + offset, 1, window, 1, &windowed, 1, vDSP_Length(fftSize))
            }
            realp.withUnsafeMutableBufferPointer { rBuf in
                imagp.withUnsafeMutableBufferPointer { iBuf in
                    var split = DSPSplitComplex(realp: rBuf.baseAddress!, imagp: iBuf.baseAddress!)
                    windowed.withUnsafeBytes { raw in
                        let cPtr = raw.bindMemory(to: DSPComplex.self).baseAddress!
                        vDSP_ctoz(cPtr, 2, &split, 1, vDSP_Length(bins))
                    }
                    vDSP_fft_zrip(setup, &split, 1, log2n, FFTDirection(FFT_FORWARD))
                }
            }

            var col = [Float](repeating: -110, count: numRows)
            let norm = Float(fftSize)
            for r in 0..<numRows {
                let b0 = (r * bins) / numRows
                let b1 = max(b0 + 1, ((r + 1) * bins) / numRows)
                var maxDb: Float = -110
                for b in b0..<min(b1, bins) {
                    let mag = hypot(realp[b], imagp[b]) / norm
                    avgMagSq[b] += Double(mag * mag)
                    let db = 20.0 * log10(max(mag, 1e-6))
                    if db > maxDb { maxDb = db }
                }
                col[r] = min(0, max(-110, maxDb))
            }
            spectro.append(col)
            frameCount += 1
            offset += hop
        }

        let binHz = Double(sampleRate) / Double(fftSize)
        let avgDb: [Float] = (0..<bins).map { b in
            let rms = sqrt(avgMagSq[b] / Double(max(1, frameCount)))
            return Float(20.0 * log10(max(rms, 1e-6)))
        }

        func bandAvg(_ fLo: Double, _ fHi: Double) -> Float {
            let b0 = max(1, Int(fLo / binHz))
            let b1 = min(bins - 1, Int(fHi / binHz))
            guard b1 > b0 else { return -110 }
            let sum = avgDb[b0...b1].reduce(0, +)
            return sum / Float(b1 - b0 + 1)
        }

        let midRef = bandAvg(1000, 6000)
        let threshold = max(-86, midRef - 44)
        var cutoffBin = 0
        for b in stride(from: bins - 1, through: 1, by: -1) {
            if avgDb[b] > threshold {
                cutoffBin = b
                break
            }
        }
        let cutoffHz = Int(Double(cutoffBin) * binHz)
        let nyquistHz = sampleRate / 2
        let lower = url.lastPathComponent.lowercased()
        let isLossless = lower.hasSuffix(".flac") || lower.hasSuffix(".wav") || lower.hasSuffix(".aiff") || lower.hasSuffix(".aif") || lower.hasSuffix(".alac") || lower.hasSuffix(".m4a")

        let verdict: String
        let badge: String
        let summary: String
        let cutKhz = String(format: "%.1f", Double(cutoffHz) / 1000.0)

        if sampleRate >= 88200 && cutoffHz < 22500 {
            verdict = "UPSAMPLED_CD"
            badge = "FAKE HI-RES (UPSAMPLED CD)"
            summary = "Container is \(sampleRate / 1000) kHz, but real musical energy drops off at \(cutKhz) kHz—classic upsampled 44.1 kHz CD master."
        } else if isLossless && cutoffHz < 16800 {
            verdict = "FAKE_128K"
            badge = "FAKE FLAC (~128 kbps MP3)"
            summary = "Hard brickwall shelf at \(cutKhz) kHz inside a lossless file—strong signature of a ~128 kbps MP3 transcode."
        } else if isLossless && cutoffHz < 19200 {
            verdict = "FAKE_192K"
            badge = "SUSPECT FLAC (~192–256k)"
            summary = "Spectrum shelves off around \(cutKhz) kHz—likely transcoded from 192–256 kbps lossy audio."
        } else if isLossless && cutoffHz < 20400 && bandAvg(20200, 21800) < -88 {
            verdict = "FAKE_320K"
            badge = "FAKE FLAC (320 kbps MP3)"
            summary = "Sharp brickwall cutoff right at ~20 kHz (\(cutKhz) kHz) with silence above—classic 320 kbps MP3 wrapped as FLAC."
        } else if sampleRate >= 88200 && cutoffHz >= 23500 {
            verdict = "GENUINE_HIRES"
            badge = "GENUINE HI-RES MASTER"
            summary = "Verified ultrasonic content extending to \(cutKhz) kHz in a \(sampleRate / 1000) kHz master."
        } else {
            verdict = "GENUINE_LOSSLESS"
            badge = isLossless ? "GENUINE LOSSLESS" : "LOSSY SOURCE"
            summary = "Full bandwidth extends to \(cutKhz) kHz (Nyquist \(String(format: "%.1f", Double(nyquistHz) / 1000.0)) kHz)."
        }

        let bands: [(String, Float)] = [
            ("20–250 Hz", bandAvg(20, 250)),
            ("250–2 kHz", bandAvg(250, 2000)),
            ("2–8 kHz", bandAvg(2000, 8000)),
            ("8–16 kHz", bandAvg(8000, 16000)),
            ("16–18.5 kHz", bandAvg(16000, 18500)),
            ("18.5–20 kHz", bandAvg(18500, 20000)),
            ("20–22 kHz", bandAvg(20000, 22000)),
        ]

        return IOSAnalysisReport(
            filename: url.lastPathComponent,
            sampleRate: sampleRate,
            channels: channels,
            cutoffHz: cutoffHz,
            nyquistHz: nyquistHz,
            verdict: verdict,
            badge: badge,
            summary: summary,
            spectrogramDb: spectro,
            bands: bands
        )
    }
}
