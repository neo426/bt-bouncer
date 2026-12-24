import AVFoundation
import Foundation

struct IOSEqPreset: Identifiable {
    let id: String
    let name: String
    let preampDb: Float
    let gains: [Float]
    let xbass: Bool
}

final class AudioEngineManager: ObservableObject {
    static let freqs: [Float] = [31, 62, 125, 250, 500, 1000, 2000, 4000, 8000, 16000]

    static let presets: [IOSEqPreset] = [
        IOSEqPreset(id: "flat", name: "Flat (Reference)", preampDb: 0, gains: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0], xbass: false),
        IOSEqPreset(id: "xbass", name: "iFi XBass+ Analog", preampDb: -3.5, gains: [3.5, 3.0, -0.5, 0, 0, 0, 0.5, 0.5, 1.0, 1.0], xbass: true),
        IOSEqPreset(id: "krk", name: "KRK + Eris Room Tidy", preampDb: -2.0, gains: [1.0, 0.5, -2.5, -1.5, 0, 0.5, 1.0, 1.0, 1.5, 1.5], xbass: false),
        IOSEqPreset(id: "night", name: "Late Night", preampDb: -2.0, gains: [-5.5, -3.5, -1.5, 0.5, 1.0, 1.5, 2.0, 1.5, 0.5, -0.5], xbass: false),
        IOSEqPreset(id: "vocal", name: "Vocal & Acoustic", preampDb: -2.5, gains: [-1.0, -0.5, -0.5, 0, 1.0, 2.0, 2.5, 2.0, 1.0, 0.5], xbass: false),
        IOSEqPreset(id: "party", name: "Party Energy (V-Curve)", preampDb: -4.0, gains: [4.0, 3.0, 1.5, -0.5, -1.0, -0.5, 1.0, 2.0, 3.0, 2.5], xbass: false),
    ]

    @Published var dspEnabled: Bool = true { didSet { applyEQ() } }
    @Published var preampDb: Float = 0.0 { didSet { applyEQ() } }
    @Published var gains: [Float] = Array(repeating: 0.0, count: 10) { didSet { applyEQ() } }
    @Published var xbassEnabled: Bool = false { didSet { applyEQ() } }
    @Published var loudnessEnabled: Bool = false { didSet { applyEQ() } }
    @Published var subsonicEnabled: Bool = false { didSet { applyEQ() } }
    @Published var isPlaying: Bool = false
    @Published var currentTrackName: String = "No local track loaded"
    @Published var statusText: String = "AVAudioUnitEQ Ready (FLAC / ALAC / WAV / MP3)"

    private let engine = AVAudioEngine()
    private let player = AVAudioPlayerNode()
    private let eq = AVAudioUnitEQ(numberOfBands: 10)
    private var currentFile: AVAudioFile?

    init() {
        configureSession()
        setupEngine()
        applyEQ()
    }

    private func configureSession() {
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playback, mode: .default, options: [.allowBluetoothA2DP])
        try? session.setActive(true)
    }

    private func setupEngine() {
        engine.attach(player)
        engine.attach(eq)

        for i in 0..<10 {
            let b = eq.bands[i]
            b.filterType = (i == 0) ? .lowShelf : (i == 9) ? .highShelf : .parametric
            b.frequency = Self.freqs[i]
            b.bandwidth = 1.0
            b.gain = 0.0
            b.bypass = false
        }

        engine.connect(player, to: eq, format: nil)
        engine.connect(eq, to: engine.mainMixerNode, format: nil)
    }

    func applyPreset(_ preset: IOSEqPreset) {
        preampDb = preset.preampDb
        gains = preset.gains
        xbassEnabled = preset.xbass
        applyEQ()
    }

    func autoPreamp() {
        let eff = effectiveGains()
        let peak = eff.max() ?? 0
        preampDb = peak > 0.1 ? max(-12.0, -ceil(peak * 10.0) / 10.0) : 0.0
        applyEQ()
    }

    func effectiveGains() -> [Float] {
        var out = gains
        if xbassEnabled {
            out[0] = min(12, max(-12, out[0] + 3.5))
            out[1] = min(12, max(-12, out[1] + 2.8))
            out[2] = min(12, max(-12, out[2] - 0.6))
        }
        if loudnessEnabled {
            out[0] = min(12, max(-12, out[0] + 2.5))
            out[1] = min(12, max(-12, out[1] + 2.0))
            out[8] = min(12, max(-12, out[8] + 1.5))
            out[9] = min(12, max(-12, out[9] + 2.0))
        }
        if subsonicEnabled {
            out[0] = min(12, max(-12, out[0] - 6.0))
        }
        return out
    }

    func applyEQ() {
        eq.bypass = !dspEnabled
        eq.globalGain = dspEnabled ? preampDb : 0.0
        let eff = effectiveGains()
        for i in 0..<10 {
            eq.bands[i].gain = dspEnabled ? eff[i] : 0.0
            eq.bands[i].bypass = !dspEnabled
        }
    }

    func loadAndPlay(url: URL) {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }
        do {
            // Copy to temp sandbox so playback continues cleanly after security scope closes
            let dst = FileManager.default.temporaryDirectory.appendingPathComponent(url.lastPathComponent)
            try? FileManager.default.removeItem(at: dst)
            try FileManager.default.copyItem(at: url, to: dst)

            let audioFile = try AVAudioFile(forReading: dst)
            currentFile = audioFile
            player.stop()
            engine.disconnectNodeOutput(player)
            engine.connect(player, to: eq, format: audioFile.processingFormat)
            engine.connect(eq, to: engine.mainMixerNode, format: audioFile.processingFormat)
            if !engine.isRunning {
                try engine.start()
            }
            player.scheduleFile(audioFile, at: nil) { [weak self] in
                DispatchQueue.main.async { self?.isPlaying = false }
            }
            player.play()
            currentTrackName = url.lastPathComponent
            let srKhz = String(format: "%.1f", audioFile.fileFormat.sampleRate / 1000.0)
            statusText = "Playing \(srKhz) kHz · \(audioFile.fileFormat.channelCount)ch through 10-Band AVAudioUnitEQ"
            isPlaying = true
        } catch {
            statusText = "Playback error: \(error.localizedDescription)"
        }
    }

    func togglePlayPause() {
        guard currentFile != nil else { return }
        if isPlaying {
            player.pause()
            isPlaying = false
        } else {
            if !engine.isRunning { try? engine.start() }
            player.play()
            isPlaying = true
        }
    }
}
