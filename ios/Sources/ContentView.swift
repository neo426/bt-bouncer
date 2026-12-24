import SwiftUI
import UniformTypeIdentifiers
import WebKit

struct ContentView: View {
    @StateObject private var audio = AudioEngineManager()
    @AppStorage("hub_url") private var hubUrl: String = "http://192.168.1.100:8765"

    var body: some View {
        TabView {
            EQPlayerView(audio: audio)
                .tabItem { Label("Hi-Res EQ", systemImage: "slider.vertical.3") }

            AnalyzerView()
                .tabItem { Label("Fake FLAC", systemImage: "waveform.path.ecg") }

            BouncerRemoteTab(hubUrl: $hubUrl)
                .tabItem { Label("BT Bouncer", systemImage: "dot.radiowaves.left.and.right") }

            IfiGuideView()
                .tabItem { Label("iFi Guide", systemImage: "dial.high") }
        }
        .background(Color(red: 0.06, green: 0.07, blue: 0.08))
    }
}

struct EQPlayerView: View {
    @ObservedObject var audio: AudioEngineManager
    @State private var showPicker = false

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("10-Band AVAudioUnitEQ Player").font(.headline)
                                Text(audio.statusText).font(.caption).foregroundColor(.secondary)
                            }
                            Spacer()
                            Toggle("DSP", isOn: $audio.dspEnabled).labelsHidden()
                        }
                        Text("Note: iOS sandboxes third-party apps from EQ'ing Spotify/Apple Music directly. Use this player for local FLAC/ALAC/WAV on the go, or the BT Bouncer tab to control your Linux/Windows Hub's system-wide EQ.")
                            .font(.caption2)
                            .foregroundColor(.secondary)

                        HStack {
                            Button("Load Audio File") { showPicker = true }
                                .buttonStyle(.borderedProminent)
                            Button(audio.isPlaying ? "Pause" : "Play") { audio.togglePlayPause() }
                                .buttonStyle(.bordered)
                            Spacer()
                            Button("Auto Preamp") { audio.autoPreamp() }
                                .buttonStyle(.bordered)
                        }
                        Text(audio.currentTrackName).font(.caption).foregroundColor(.orange)
                    }
                    .padding()
                    .background(Color(white: 0.11))
                    .cornerRadius(12)

                    VStack(alignment: .leading, spacing: 8) {
                        Text("Presets").font(.subheadline.bold())
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack {
                                ForEach(AudioEngineManager.presets) { p in
                                    Button(p.name) { audio.applyPreset(p) }
                                        .buttonStyle(.bordered)
                                        .font(.caption)
                                }
                            }
                        }
                        Toggle("Digital XBass+ (62 Hz Lift)", isOn: $audio.xbassEnabled)
                        Toggle("Loudness Contour (Fletcher-Munson)", isOn: $audio.loudnessEnabled)
                        Toggle("Subsonic Rumble Filter", isOn: $audio.subsonicEnabled)
                    }
                    .padding()
                    .background(Color(white: 0.11))
                    .cornerRadius(12)

                    VStack(alignment: .leading, spacing: 8) {
                        HStack {
                            Text("Preamp Headroom").font(.subheadline.bold())
                            Spacer()
                            Text(String(format: "%+.1f dB", audio.preampDb)).font(.caption.monospacedDigit())
                        }
                        Slider(value: $audio.preampDb, in: -12...6, step: 0.1)

                        Divider()

                        ForEach(0..<10, id: \.self) { i in
                            let f = AudioEngineManager.freqs[i]
                            let label = f >= 1000 ? "\(Int(f / 1000)) kHz" : "\(Int(f)) Hz"
                            HStack {
                                Text(label).font(.caption.monospacedDigit()).frame(width: 52, alignment: .leading)
                                Slider(value: $audio.gains[i], in: -12...12, step: 0.5)
                                Text(String(format: "%+.1f", audio.gains[i]))
                                    .font(.caption.monospacedDigit())
                                    .frame(width: 44, alignment: .trailing)
                            }
                        }
                    }
                    .padding()
                    .background(Color(white: 0.11))
                    .cornerRadius(12)
                }
                .padding()
            }
            .navigationTitle("iFi GO blu Studio")
            .fileImporter(isPresented: $showPicker, allowedContentTypes: [.audio]) { res in
                if case .success(let url) = res { audio.loadAndPlay(url: url) }
            }
        }
    }
}

struct AnalyzerView: View {
    @State private var showPicker = false
    @State private var busy = false
    @State private var errorMsg: String?
    @State private var report: IOSAnalysisReport?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Master Quality & Fake FLAC Analyzer").font(.headline)
                        Text("Inspect FLAC, ALAC, WAV, AIFF, or MP3 files on-device with Apple Accelerate vDSP FFT to catch upsampled CDs and MP3 transcodes.")
                            .font(.caption)
                            .foregroundColor(.secondary)
                        Button(busy ? "Analyzing…" : "Choose Audio File") { showPicker = true }
                            .buttonStyle(.borderedProminent)
                            .disabled(busy)
                        if let err = errorMsg {
                            Text(err).font(.caption).foregroundColor(.red)
                        }
                    }
                    .padding()
                    .background(Color(white: 0.11))
                    .cornerRadius(12)

                    if let r = report {
                        VStack(alignment: .leading, spacing: 10) {
                            Text(r.badge)
                                .font(.headline)
                                .foregroundColor(r.verdict.hasPrefix("FAKE") || r.verdict == "UPSAMPLED_CD" ? .red : .green)
                            Text("\(r.filename) · \(r.sampleRate) Hz · \(r.channels)ch · Cutoff \(String(format: "%.1f", Double(r.cutoffHz) / 1000.0)) kHz")
                                .font(.caption.monospacedDigit())
                                .foregroundColor(.secondary)
                            Text(r.summary).font(.caption)

                            SpectrogramCanvasView(report: r)
                                .frame(height: 200)
                                .cornerRadius(8)

                            ForEach(r.bands, id: \.0) { band in
                                HStack {
                                    Text(band.0).font(.caption2).frame(width: 82, alignment: .leading)
                                    ProgressView(value: Double(max(0, min(1, (band.1 + 100) / 90))))
                                    Text("\(Int(band.1)) dB").font(.caption2.monospacedDigit()).frame(width: 48, alignment: .trailing)
                                }
                            }
                        }
                        .padding()
                        .background(Color(white: 0.11))
                        .cornerRadius(12)
                    }
                }
                .padding()
            }
            .navigationTitle("Fake FLAC Audit")
            .fileImporter(isPresented: $showPicker, allowedContentTypes: [.audio]) { res in
                if case .success(let url) = res {
                    busy = true
                    errorMsg = nil
                    DispatchQueue.global(qos: .userInitiated).async {
                        do {
                            let r = try IOSFakeFlacAnalyzer.analyze(url: url)
                            DispatchQueue.main.async {
                                report = r
                                busy = false
                            }
                        } catch {
                            DispatchQueue.main.async {
                                errorMsg = error.localizedDescription
                                busy = false
                            }
                        }
                    }
                }
            }
        }
    }
}

struct SpectrogramCanvasView: View {
    let report: IOSAnalysisReport

    var body: some View {
        Canvas { ctx, size in
            ctx.fill(Path(CGRect(origin: .zero, size: size)), with: .color(Color(red: 0.07, green: 0.08, blue: 0.10)))
            let cols = report.spectrogramDb.count
            guard cols > 0, let rows = report.spectrogramDb.first?.count, rows > 0 else { return }
            let cw = size.width / CGFloat(cols)
            let ch = size.height / CGFloat(rows)
            for c in 0..<cols {
                for r in 0..<rows {
                    let db = report.spectrogramDb[c][r]
                    let rect = CGRect(x: CGFloat(c) * cw, y: size.height - CGFloat(r + 1) * ch, width: cw + 0.8, height: ch + 0.8)
                    ctx.fill(Path(rect), with: .color(dbColor(db)))
                }
            }
            let frac = max(0, min(1, CGFloat(report.cutoffHz) / CGFloat(max(1, report.nyquistHz))))
            let cutY = size.height * (1 - frac)
            var line = Path()
            line.move(to: CGPoint(x: 0, y: cutY))
            line.addLine(to: CGPoint(x: size.width, y: cutY))
            ctx.stroke(line, with: .color(.orange), style: StrokeStyle(lineWidth: 2, dash: [6, 4]))
        }
    }

    private func dbColor(_ db: Float) -> Color {
        let t = Double(max(0, min(1, (db + 108) / 96)))
        if t < 0.25 {
            let k = t / 0.25
            return Color(red: (14 + 28 * k) / 255, green: (16 + 18 * k) / 255, blue: (22 + 54 * k) / 255)
        } else if t < 0.55 {
            let k = (t - 0.25) / 0.30
            return Color(red: (42 + 135 * k) / 255, green: (34 + 44 * k) / 255, blue: (76 - 26 * k) / 255)
        } else if t < 0.82 {
            let k = (t - 0.55) / 0.27
            return Color(red: (177 + 62 * k) / 255, green: (78 + 92 * k) / 255, blue: (50 + 22 * k) / 255)
        } else {
            let k = (t - 0.82) / 0.18
            return Color(red: (239 + 16 * k) / 255, green: (170 + 78 * k) / 255, blue: (72 + 145 * k) / 255)
        }
    }
}

struct BouncerRemoteTab: View {
    @Binding var hubUrl: String
    @State private var activeUrl: String = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                TextField("http://192.168.1.x:8765", text: $hubUrl)
                    .textFieldStyle(.roundedBorder)
                    .autocorrectionDisabled()
                    .textInputAutocapitalization(.never)
                Button("Go") { activeUrl = hubUrl.trimmingCharacters(in: .whitespacesAndNewlines) }
                    .buttonStyle(.borderedProminent)
            }
            .padding(10)
            .background(Color(white: 0.11))

            RemoteWebView(urlString: activeUrl.isEmpty ? hubUrl : activeUrl)
        }
        .onAppear { activeUrl = hubUrl }
    }
}

struct RemoteWebView: UIViewRepresentable {
    let urlString: String

    func makeUIView(context: Context) -> WKWebView {
        let wv = WKWebView()
        wv.isOpaque = false
        wv.backgroundColor = UIColor(red: 0.06, green: 0.07, blue: 0.08, alpha: 1)
        return wv
    }

    func updateUIView(_ uiView: WKWebView, context: Context) {
        if let url = URL(string: urlString), uiView.url?.absoluteString != urlString {
            uiView.load(URLRequest(url: url))
        }
    }
}

struct IfiGuideView: View {
    let controls: [(String, String)] = [
        ("ChronoDial Turn", "Smooth 100-step hardware volume"),
        ("ChronoDial 1× / 2× / 3×", "Play-Pause / Next / Previous"),
        ("Settings Short Press", "Cycle Analog XBass → XSpace → Both → Off"),
        ("Settings Long Press (3s)", "Force Bluetooth Pairing Mode"),
        ("Power Double Press", "Voice announces Bluetooth codec & rate"),
        ("Settings + Dial Click", "Switch DAC Filter (Standard vs Minimum Phase)"),
    ]
    let leds: [(String, String)] = [
        ("Cyan", "LDAC (up to 990 kbps / 96 kHz)"),
        ("White (BT)", "LHDC / HWA"),
        ("Yellow", "AAC"),
        ("Green", "aptX Adaptive / aptX HD"),
        ("Blue", "aptX / SBC"),
        ("Solid White (USB-C)", "Wired 24-bit/96 kHz Lossless USB DAC"),
    ]

    var body: some View {
        NavigationStack {
            List {
                Section("Hardware Controls") {
                    ForEach(controls, id: \.0) { item in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.0).font(.subheadline.bold())
                            Text(item.1).font(.caption).foregroundColor(.secondary)
                        }
                    }
                }
                Section("Codec & USB-C LEDs") {
                    ForEach(leds, id: \.0) { item in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.0).font(.subheadline.bold())
                            Text(item.1).font(.caption).foregroundColor(.secondary)
                        }
                    }
                }
            }
            .navigationTitle("iFi GO blu Reference")
        }
    }
}
