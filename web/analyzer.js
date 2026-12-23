/* iFi GO blu Studio Hardware Deck, Sound Enhancements Rack & Master Quality / Fake FLAC Analyzer */
(() => {
  "use strict";

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatSize(bytes) {
    if (!bytes) return "—";
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    return `${Math.round(bytes / 1024)} KB`;
  }

  function formatDuration(sec) {
    if (!sec) return "—";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  // Thermal studio color ramp for spectrogram (-110 dBFS -> 0 dBFS)
  function dbToSpectroRGB(db) {
    const t = Math.max(0, Math.min(1, (db + 108) / 96));
    if (t < 0.25) {
      const k = t / 0.25;
      return [Math.round(14 + 28 * k), Math.round(16 + 18 * k), Math.round(22 + 54 * k)];
    }
    if (t < 0.55) {
      const k = (t - 0.25) / 0.3;
      return [Math.round(42 + 135 * k), Math.round(34 + 44 * k), Math.round(76 - 26 * k)];
    }
    if (t < 0.82) {
      const k = (t - 0.55) / 0.27;
      return [Math.round(177 + 62 * k), Math.round(78 + 92 * k), Math.round(50 + 22 * k)];
    }
    const k = (t - 0.82) / 0.18;
    return [Math.round(239 + 16 * k), Math.round(170 + 78 * k), Math.round(72 + 145 * k)];
  }

  function createStudioController({ api, showToast, onStateUpdate }) {
    let lastAnalysis = null;
    let enhTimer = null;
    let currentEnh = null;

    const els = {
      // iFi GO blu Hardware Deck
      ifiLed: document.getElementById("ifi-hw-led"),
      ifiName: document.getElementById("ifi-hw-name"),
      ifiBadge: document.getElementById("ifi-hw-badge"),
      ifiRate: document.getElementById("ifi-hw-rate"),
      ifiBit: document.getElementById("ifi-hw-bit"),
      ifiCodec: document.getElementById("ifi-hw-codec"),
      ifiChain: document.getElementById("ifi-hw-chain"),
      ifiButtonsList: document.getElementById("ifi-button-guide"),
      ifiLedsList: document.getElementById("ifi-led-guide"),

      // Sound Enhancements DSP Rack
      xbassToggle: document.getElementById("enh-xbass-toggle"),
      xbassSlider: document.getElementById("enh-xbass-slider"),
      xbassVal: document.getElementById("enh-xbass-val"),
      xspaceToggle: document.getElementById("enh-xspace-toggle"),
      xspaceSlider: document.getElementById("enh-xspace-slider"),
      xspaceVal: document.getElementById("enh-xspace-val"),
      loudToggle: document.getElementById("enh-loud-toggle"),
      loudSlider: document.getElementById("enh-loud-slider"),
      loudVal: document.getElementById("enh-loud-val"),
      subsonicToggle: document.getElementById("enh-subsonic-toggle"),
      subsonicSlider: document.getElementById("enh-subsonic-slider"),
      subsonicVal: document.getElementById("enh-subsonic-val"),
      balanceSlider: document.getElementById("enh-balance-slider"),
      balanceVal: document.getElementById("enh-balance-val"),
      balanceCenterBtn: document.getElementById("enh-balance-center"),
      enhResetBtn: document.getElementById("enh-reset-btn"),

      // Master Quality / Fake FLAC Analyzer
      dropzone: document.getElementById("analyzer-dropzone"),
      fileInput: document.getElementById("analyzer-file-input"),
      ffmpegHint: document.getElementById("analyzer-ffmpeg-hint"),
      folderInput: document.getElementById("analyzer-folder-input"),
      scanFolderBtn: document.getElementById("analyzer-scan-btn"),
      demoSampleSelect: document.getElementById("analyzer-demo-select"),
      demoRunBtn: document.getElementById("analyzer-demo-btn"),
      busyIndicator: document.getElementById("analyzer-busy"),

      resultSection: document.getElementById("analyzer-result"),
      verdictBanner: document.getElementById("analyzer-verdict-banner"),
      verdictBadge: document.getElementById("analyzer-verdict-badge"),
      verdictFile: document.getElementById("analyzer-verdict-file"),
      verdictText: document.getElementById("analyzer-verdict-text"),
      metricsGrid: document.getElementById("analyzer-metrics-grid"),
      spectroCanvas: document.getElementById("analyzer-spectro-canvas"),
      bandsList: document.getElementById("analyzer-bands-list"),

      scanSection: document.getElementById("analyzer-scan-section"),
      scanSummary: document.getElementById("analyzer-scan-summary"),
      scanTableBody: document.getElementById("analyzer-scan-tbody"),
    };

    function syncEnhancements(patch, immediate = false, toastMsg = "") {
      clearTimeout(enhTimer);
      const send = async () => {
        try {
          const res = await api("/api/eq", {
            method: "POST",
            body: JSON.stringify({ enhancements: patch }),
          });
          if (res.state) onStateUpdate(res.state);
          if (toastMsg) showToast(toastMsg);
        } catch (err) {
          showToast(err.message);
        }
      };
      if (immediate) send();
      else enhTimer = setTimeout(send, 90);
    }

    function renderIfi(ifi, eq, analyzerMeta) {
      if (ifi) {
        els.ifiLed.className = ifi.connected ? "led led-ok" : "led led-off";
        els.ifiName.textContent = ifi.device_name || "iFi GO blu";
        els.ifiBadge.textContent = ifi.connected
          ? ifi.connection === "usb-c"
            ? "USB-C DAC"
            : "BLUETOOTH"
          : "OFFLINE";
        els.ifiBadge.className = `status-readout ${ifi.connected ? "" : "locked"}`;
        els.ifiRate.textContent = ifi.sample_rate ? `${(ifi.sample_rate / 1000).toFixed(1)} kHz` : "—";
        els.ifiBit.textContent = ifi.bit_depth ? `${ifi.bit_depth}-bit` : "—";
        els.ifiCodec.textContent = ifi.codec || "—";
        els.ifiChain.textContent = ifi.signal_chain || "";

        if (ifi.button_guide && !els.ifiButtonsList.dataset.built) {
          els.ifiButtonsList.dataset.built = "1";
          els.ifiButtonsList.innerHTML = ifi.button_guide
            .map(
              (item) => `
            <div class="guide-row">
              <span class="guide-key">${escapeHtml(item.control)}</span>
              <span class="guide-val">${escapeHtml(item.action)}</span>
            </div>`
            )
            .join("");
        }
        if (ifi.led_guide && !els.ifiLedsList.dataset.built) {
          els.ifiLedsList.dataset.built = "1";
          els.ifiLedsList.innerHTML = ifi.led_guide
            .map(
              (item) => `
            <div class="guide-row">
              <span class="guide-key">${escapeHtml(item.led)}</span>
              <span class="guide-val">${escapeHtml(item.meaning)}</span>
            </div>`
            )
            .join("");
        }
      }

      if (eq && eq.enhancements) {
        const enh = eq.enhancements;
        currentEnh = { ...enh };
        els.xbassToggle.checked = Boolean(enh.xbass_enabled);
        if (document.activeElement !== els.xbassSlider) els.xbassSlider.value = String(enh.xbass_db);
        els.xbassVal.textContent = `+${Number(enh.xbass_db).toFixed(1)} dB`;

        els.xspaceToggle.checked = Boolean(enh.xspace_enabled);
        if (document.activeElement !== els.xspaceSlider) els.xspaceSlider.value = String(enh.xspace_width);
        const w = Number(enh.xspace_width);
        els.xspaceVal.textContent =
          w < 0.96 ? `${Math.round(w * 100)}% (Crossfeed)` : w > 1.04 ? `${Math.round(w * 100)}% (Wide)` : "100% (Neutral)";

        els.loudToggle.checked = Boolean(enh.loudness_enabled);
        if (document.activeElement !== els.loudSlider) els.loudSlider.value = String(enh.loudness_level);
        els.loudVal.textContent = `${enh.loudness_level}%`;

        els.subsonicToggle.checked = Boolean(enh.subsonic_enabled);
        if (document.activeElement !== els.subsonicSlider) els.subsonicSlider.value = String(enh.subsonic_hz);
        els.subsonicVal.textContent = `${Math.round(enh.subsonic_hz)} Hz`;

        if (document.activeElement !== els.balanceSlider) els.balanceSlider.value = String(enh.balance);
        els.balanceVal.textContent =
          enh.balance === 0 ? "Center" : enh.balance < 0 ? `L ${Math.abs(enh.balance)}%` : `R ${enh.balance}%`;
      }

      if (analyzerMeta) {
        if (!els.folderInput.value && analyzerMeta.default_folder) {
          els.folderInput.value = analyzerMeta.default_folder;
        }
        els.ffmpegHint.textContent = analyzerMeta.ffmpeg_available
          ? "ffmpeg detected — full FLAC, WAV, ALAC, AIFF, MP3, M4A, and OGG decoding enabled."
          : "WAV decoding built in; install ffmpeg on Linux (sudo apt install ffmpeg / sudo pacman -S ffmpeg) for FLAC/MP3/ALAC decoding, or try the test signals below.";
      }
    }

    function drawSpectrogram(analysis) {
      if (!analysis || !els.spectroCanvas) return;
      const spec = analysis.spectrogram;
      const rect = els.spectroCanvas.getBoundingClientRect();
      if (rect.width < 40 || rect.height < 40) return;

      const dpr = window.devicePixelRatio || 1;
      const w = Math.round(rect.width);
      const h = Math.round(rect.height);
      if (els.spectroCanvas.width !== w * dpr || els.spectroCanvas.height !== h * dpr) {
        els.spectroCanvas.width = w * dpr;
        els.spectroCanvas.height = h * dpr;
      }

      const ctx = els.spectroCanvas.getContext("2d");
      ctx.save();
      ctx.scale(dpr, dpr);

      const padL = 46;
      const padR = 16;
      const padT = 14;
      const padB = 24;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;

      ctx.fillStyle = "#0e1014";
      ctx.fillRect(0, 0, w, h);

      // Render thermal spectrogram cells
      const cols = spec.cols || 1;
      const rows = spec.rows || 1;
      const cellW = plotW / cols;
      const cellH = plotH / rows;
      for (let c = 0; c < cols; c++) {
        const colData = spec.data[c];
        for (let r = 0; r < rows; r++) {
          const [R, G, B] = dbToSpectroRGB(colData[r]);
          ctx.fillStyle = `rgb(${R},${G},${B})`;
          const x = padL + c * cellW;
          const y = padT + plotH - (r + 1) * cellH;
          ctx.fillRect(x, y, Math.ceil(cellW) + 0.5, Math.ceil(cellH) + 0.5);
        }
      }

      // Frequency Y-axis labels & horizontal reference markers
      const maxF = spec.max_freq_hz || 22050;
      const stepK = maxF >= 40000 ? 8000 : 4000;
      ctx.font = '10px "JetBrains Mono", monospace';
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (let f = 0; f <= maxF; f += stepK) {
        const y = padT + plotH - (f / maxF) * plotH;
        ctx.strokeStyle = "rgba(255,255,255,0.12)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(padL + plotW, y);
        ctx.stroke();
        ctx.fillStyle = "#a1a6b3";
        ctx.fillText(`${(f / 1000).toFixed(0)}k`, padL - 6, y);
      }

      // Mark detected cutoff shelf line
      const cutoff = analysis.metrics.cutoff_hz || 0;
      if (cutoff > 0 && cutoff <= maxF) {
        const cy = padT + plotH - (cutoff / maxF) * plotH;
        ctx.save();
        ctx.setLineDash([6, 4]);
        ctx.strokeStyle =
          analysis.verdict.startsWith("FAKE_") || analysis.verdict === "UPSAMPLED_CD" ? "#ff6b6b" : "#4ee29a";
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(padL, cy);
        ctx.lineTo(padL + plotW, cy);
        ctx.stroke();
        ctx.restore();

        ctx.fillStyle = "#101114";
        const tag = `Cutoff ≈ ${(cutoff / 1000).toFixed(1)} kHz`;
        ctx.fillRect(padL + 8, Math.max(padT + 2, cy - 20), 126, 17);
        ctx.fillStyle =
          analysis.verdict.startsWith("FAKE_") || analysis.verdict === "UPSAMPLED_CD" ? "#ff8b8b" : "#6ff0ae";
        ctx.textAlign = "left";
        ctx.fillText(tag, padL + 13, Math.max(padT + 10, cy - 11));
      }

      // Axis caption
      ctx.fillStyle = "#7a8090";
      ctx.textAlign = "left";
      ctx.textBaseline = "top";
      ctx.fillText("Time → (sampled across track) · Brighter = higher energy (dBFS)", padL, h - padB + 6);

      ctx.restore();
    }

    function renderAnalysis(analysis) {
      if (!analysis) return;
      lastAnalysis = analysis;
      els.resultSection.hidden = false;

      const v = analysis.verdict;
      const isFake = v.startsWith("FAKE_") || v === "UPSAMPLED_CD";
      const isGenuine = v === "GENUINE_HIRES" || v === "GENUINE_LOSSLESS";

      els.verdictBanner.className = `verdict-banner ${
        isFake ? "verdict-fake" : isGenuine ? "verdict-genuine" : "verdict-warn"
      }`;
      els.verdictBadge.textContent = analysis.badge;
      els.verdictFile.textContent = analysis.filename;
      els.verdictText.textContent = analysis.explanation;

      const m = analysis.metadata;
      const met = analysis.metrics;
      const bitStr = m.padded_24bit ? `${m.bit_depth}-bit (PADDED 16-bit!)` : `${m.bit_depth}-bit`;

      els.metricsGrid.innerHTML = [
        { k: "Format", v: `${m.codec} · ${bitStr}` },
        { k: "Sample Rate", v: `${(m.sample_rate / 1000).toFixed(1)} kHz (Nyquist ${(m.nyquist_hz / 1000).toFixed(1)} kHz)` },
        { k: "Measured Cutoff", v: `${(met.cutoff_hz / 1000).toFixed(1)} kHz (${met.shelf_drop_db > 0 ? `-${met.shelf_drop_db} dB shelf` : "smooth"})` },
        { k: "Bitrate / Size", v: `${m.bitrate_kbps ? `${m.bitrate_kbps} kbps` : "—"} · ${formatSize(m.file_size_bytes)}` },
        { k: "Dynamic Range", v: `CR ${met.crest_factor_db} dB · RMS ${met.rms_dbfs} dBFS` },
        { k: "Peak / Clipping", v: `${met.peak_dbfs} dBFS · ${met.clipped_samples} clips · ${formatDuration(m.duration_sec)}` },
      ]
        .map(
          (item) => `
        <div class="metric-box">
          <span class="metric-label">${escapeHtml(item.k)}</span>
          <span class="metric-val">${escapeHtml(item.v)}</span>
        </div>`
        )
        .join("");

      els.bandsList.innerHTML = (met.band_levels || [])
        .map((b) => {
          const hasData = b.db !== null && b.db !== undefined;
          const pct = hasData ? Math.max(2, Math.min(100, Math.round(((b.db + 110) / 105) * 100))) : 0;
          const isDead = hasData && b.db <= -88;
          return `
            <div class="band-meter-row">
              <span class="band-meter-label">${escapeHtml(b.label)}</span>
              <div class="band-meter-track">
                <div class="band-meter-fill ${isDead ? "dead" : ""}" style="width: ${pct}%"></div>
              </div>
              <span class="band-meter-db">${hasData ? `${b.db.toFixed(1)} dB` : "N/A"}</span>
            </div>`;
        })
        .join("");

      requestAnimationFrame(() => drawSpectrogram(analysis));
    }

    function setBusy(isBusy, label = "Analyzing audio spectrum…") {
      els.busyIndicator.textContent = label;
      els.busyIndicator.hidden = !isBusy;
    }

    async function uploadAndAnalyze(file) {
      if (!file) return;
      setBusy(true, `Analyzing ${file.name}…`);
      try {
        const res = await fetch("/api/analyzer/upload", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Filename": encodeURIComponent(file.name),
          },
          body: file,
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(payload.error || `Upload failed (${res.status})`);
        renderAnalysis(payload.analysis);
        showToast(`${file.name}: ${payload.analysis.badge}`);
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
    }

    // Sound Enhancements events
    els.xbassToggle.addEventListener("change", () =>
      syncEnhancements({ xbass_enabled: els.xbassToggle.checked }, true, els.xbassToggle.checked ? "Digital XBass+ ON" : "Digital XBass+ OFF")
    );
    els.xbassSlider.addEventListener("input", () => {
      const v = Number(els.xbassSlider.value);
      els.xbassVal.textContent = `+${v.toFixed(1)} dB`;
      syncEnhancements({ xbass_enabled: true, xbass_db: v }, false);
    });

    els.xspaceToggle.addEventListener("change", () =>
      syncEnhancements({ xspace_enabled: els.xspaceToggle.checked }, true, els.xspaceToggle.checked ? "XSpace Stereo DSP ON" : "XSpace Stereo DSP OFF")
    );
    els.xspaceSlider.addEventListener("input", () => {
      const v = Number(els.xspaceSlider.value);
      els.xspaceVal.textContent =
        v < 0.96 ? `${Math.round(v * 100)}% (Crossfeed)` : v > 1.04 ? `${Math.round(v * 100)}% (Wide)` : "100% (Neutral)";
      syncEnhancements({ xspace_enabled: true, xspace_width: v }, false);
    });

    els.loudToggle.addEventListener("change", () =>
      syncEnhancements({ loudness_enabled: els.loudToggle.checked }, true, els.loudToggle.checked ? "Loudness Contour ON" : "Loudness Contour OFF")
    );
    els.loudSlider.addEventListener("input", () => {
      const v = Number(els.loudSlider.value);
      els.loudVal.textContent = `${v}%`;
      syncEnhancements({ loudness_enabled: true, loudness_level: v }, false);
    });

    els.subsonicToggle.addEventListener("change", () =>
      syncEnhancements({ subsonic_enabled: els.subsonicToggle.checked }, true, els.subsonicToggle.checked ? "Subsonic Filter ON" : "Subsonic Filter OFF")
    );
    els.subsonicSlider.addEventListener("input", () => {
      const v = Number(els.subsonicSlider.value);
      els.subsonicVal.textContent = `${Math.round(v)} Hz`;
      syncEnhancements({ subsonic_enabled: true, subsonic_hz: v }, false);
    });

    els.balanceSlider.addEventListener("input", () => {
      const v = Number(els.balanceSlider.value);
      els.balanceVal.textContent = v === 0 ? "Center" : v < 0 ? `L ${Math.abs(v)}%` : `R ${v}%`;
      syncEnhancements({ balance: v }, false);
    });
    els.balanceCenterBtn.addEventListener("click", () => {
      els.balanceSlider.value = "0";
      els.balanceVal.textContent = "Center";
      syncEnhancements({ balance: 0 }, true, "Balance centered");
    });

    els.enhResetBtn.addEventListener("click", () => {
      syncEnhancements(
        {
          xbass_enabled: false,
          xbass_db: 3.5,
          xspace_enabled: false,
          xspace_width: 1.25,
          loudness_enabled: false,
          loudness_level: 40,
          subsonic_enabled: false,
          subsonic_hz: 26,
          balance: 0,
        },
        true,
        "Sound enhancements reset to reference"
      );
    });

    // Analyzer file drag & drop / picker
    els.dropzone.addEventListener("click", () => els.fileInput.click());
    els.fileInput.addEventListener("change", () => {
      if (els.fileInput.files && els.fileInput.files[0]) {
        uploadAndAnalyze(els.fileInput.files[0]);
        els.fileInput.value = "";
      }
    });
    els.dropzone.addEventListener("dragover", (e) => {
      e.preventDefault();
      els.dropzone.classList.add("drag-over");
    });
    els.dropzone.addEventListener("dragleave", () => els.dropzone.classList.remove("drag-over"));
    els.dropzone.addEventListener("drop", (e) => {
      e.preventDefault();
      els.dropzone.classList.remove("drag-over");
      if (e.dataTransfer?.files?.[0]) uploadAndAnalyze(e.dataTransfer.files[0]);
    });

    // Folder batch scan on Linux PC
    els.scanFolderBtn.addEventListener("click", async () => {
      const folder = els.folderInput.value.trim();
      if (!folder) return;
      setBusy(true, `Scanning ${folder} for fake FLACs…`);
      try {
        const res = await api("/api/analyzer/scan", {
          method: "POST",
          body: JSON.stringify({ folder, limit: 40 }),
        });
        const scan = res.scan;
        els.scanSection.hidden = false;
        els.scanSummary.textContent = `${scan.total_scanned} files scanned · ${scan.counts.genuine} genuine · ${scan.counts.fake} fake/upsampled · ${scan.counts.suspicious} suspicious`;
        els.scanTableBody.innerHTML = scan.tracks
          .map((t) => {
            const isFake = t.verdict.startsWith("FAKE_") || t.verdict === "UPSAMPLED_CD";
            const isOk = t.verdict === "GENUINE_HIRES" || t.verdict === "GENUINE_LOSSLESS";
            const cls = isFake ? "role-blocked" : isOk ? "role-output" : "role-guest";
            return `
              <tr data-scan-path="${escapeHtml(t.path || "")}">
                <td>${escapeHtml(t.filename)}</td>
                <td><span class="role-badge ${cls}">${escapeHtml(t.badge)}</span></td>
                <td class="mono-small">${t.sample_rate ? `${t.bit_depth}b/${(t.sample_rate / 1000).toFixed(1)}k` : "—"}</td>
                <td class="mono-small">${t.cutoff_hz ? `${(t.cutoff_hz / 1000).toFixed(1)} kHz` : "—"}</td>
                <td><button type="button" class="btn btn-xs btn-subtle" data-inspect-path="${escapeHtml(t.path || "")}">Inspect</button></td>
              </tr>`;
          })
          .join("");
        showToast(`Scanned ${scan.total_scanned} tracks`);
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
    });

    els.scanTableBody.addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-inspect-path]");
      if (!btn) return;
      const fpath = btn.dataset.inspectPath;
      if (!fpath) return;
      setBusy(true, "Loading full spectrogram…");
      try {
        const res = await api("/api/analyzer/file", {
          method: "POST",
          body: JSON.stringify({ path: fpath }),
        });
        renderAnalysis(res.analysis);
        els.resultSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
    });

    // Demo / Calibration Signals
    els.demoRunBtn.addEventListener("click", async () => {
      const sample = els.demoSampleSelect.value;
      setBusy(true, "Synthesizing & running FFT spectral analysis…");
      try {
        const res = await api("/api/analyzer/demo", {
          method: "POST",
          body: JSON.stringify({ sample }),
        });
        renderAnalysis(res.analysis);
        showToast(`Result: ${res.analysis.badge}`);
      } catch (err) {
        showToast(err.message);
      } finally {
        setBusy(false);
      }
    });

    window.addEventListener("resize", () => {
      if (lastAnalysis) drawSpectrogram(lastAnalysis);
    });

    return {
      render: renderIfi,
      redraw: () => {
        if (lastAnalysis) drawSpectrogram(lastAnalysis);
      },
    };
  }

  window.createStudioController = createStudioController;
})();
