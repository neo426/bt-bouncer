/* BT Bouncer DSP Equalizer Module — Biquad Frequency Curve, Easy 10-Band, & Parametric PEQ */
(() => {
  "use strict";

  const FILTER_TYPES = [
    { value: "peaking", label: "PK · Peaking" },
    { value: "lowshelf", label: "LSC · Low Shelf" },
    { value: "highshelf", label: "HSC · High Shelf" },
    { value: "highpass", label: "HP · High Pass" },
    { value: "lowpass", label: "LP · Low Pass" },
    { value: "notch", label: "NO · Notch" },
  ];

  const MIN_FREQ = 20;
  const MAX_FREQ = 20000;
  const DB_RANGE = 15;
  const SAMPLE_RATE = 48000;

  function biquadCoeffs(type, freq, gainDb, q) {
    const w0 = (2 * Math.PI * Math.min(freq, SAMPLE_RATE * 0.49)) / SAMPLE_RATE;
    const cosW0 = Math.cos(w0);
    const sinW0 = Math.sin(w0);
    const alpha = sinW0 / (2 * Math.max(q, 0.1));
    const A = Math.pow(10, gainDb / 40);
    let b0 = 1, b1 = 0, b2 = 0, a0 = 1, a1 = 0, a2 = 0;

    if (type === "peaking") {
      b0 = 1 + alpha * A;
      b1 = -2 * cosW0;
      b2 = 1 - alpha * A;
      a0 = 1 + alpha / A;
      a1 = -2 * cosW0;
      a2 = 1 - alpha / A;
    } else if (type === "lowshelf") {
      const sqA = Math.sqrt(A);
      b0 = A * (A + 1 - (A - 1) * cosW0 + 2 * sqA * alpha);
      b1 = 2 * A * (A - 1 - (A + 1) * cosW0);
      b2 = A * (A + 1 - (A - 1) * cosW0 - 2 * sqA * alpha);
      a0 = A + 1 + (A - 1) * cosW0 + 2 * sqA * alpha;
      a1 = -2 * (A - 1 + (A + 1) * cosW0);
      a2 = A + 1 + (A - 1) * cosW0 - 2 * sqA * alpha;
    } else if (type === "highshelf") {
      const sqA = Math.sqrt(A);
      b0 = A * (A + 1 + (A - 1) * cosW0 + 2 * sqA * alpha);
      b1 = -2 * A * (A - 1 + (A + 1) * cosW0);
      b2 = A * (A + 1 + (A - 1) * cosW0 - 2 * sqA * alpha);
      a0 = A + 1 - (A - 1) * cosW0 + 2 * sqA * alpha;
      a1 = 2 * (A - 1 - (A + 1) * cosW0);
      a2 = A + 1 - (A - 1) * cosW0 - 2 * sqA * alpha;
    } else if (type === "lowpass") {
      b0 = (1 - cosW0) / 2;
      b1 = 1 - cosW0;
      b2 = (1 - cosW0) / 2;
      a0 = 1 + alpha;
      a1 = -2 * cosW0;
      a2 = 1 - alpha;
    } else if (type === "highpass") {
      b0 = (1 + cosW0) / 2;
      b1 = -(1 + cosW0);
      b2 = (1 + cosW0) / 2;
      a0 = 1 + alpha;
      a1 = -2 * cosW0;
      a2 = 1 - alpha;
    } else if (type === "notch") {
      b0 = 1;
      b1 = -2 * cosW0;
      b2 = 1;
      a0 = 1 + alpha;
      a1 = -2 * cosW0;
      a2 = 1 - alpha;
    }
    return [b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0];
  }

  function bandMagDb(band, evalFreq) {
    if (!band.enabled) return 0;
    if ((band.type === "peaking" || band.type === "lowshelf" || band.type === "highshelf") && Math.abs(band.gain) < 0.001) {
      return 0;
    }
    const [b0, b1, b2, a1, a2] = biquadCoeffs(band.type, band.freq, band.gain, band.q);
    const w = (2 * Math.PI * evalFreq) / SAMPLE_RATE;
    const phi = Math.sin(w / 2) ** 2;
    const num = (b0 + b1 + b2) ** 2 - 4 * (b0 * b1 + 4 * b0 * b2 + b1 * b2) * phi + 16 * b0 * b2 * phi * phi;
    const den = (1 + a1 + a2) ** 2 - 4 * (a1 + 4 * a2 + a1 * a2) * phi + 16 * a2 * phi * phi;
    if (num <= 1e-18 || den <= 1e-18) return -30;
    return Math.max(-24, Math.min(24, 10 * Math.log10(num / den)));
  }

  function formatFreq(f) {
    return f >= 1000 ? `${(f / 1000).toFixed(f % 1000 === 0 ? 0 : 1)}k` : `${Math.round(f)}`;
  }

  function createEQController({ api, showToast, onStateUpdate }) {
    let eq = null;
    let sendTimer = null;
    let dragBandIdx = -1;
    let selectedBandIdx = 0;

    const els = {
      navEqDot: document.getElementById("nav-eq-dot"),
      bypassBtn: document.getElementById("eq-bypass-btn"),
      modeGraphicBtn: document.getElementById("eq-mode-graphic"),
      modeParametricBtn: document.getElementById("eq-mode-parametric"),
      dspStatusBadge: document.getElementById("eq-dsp-status"),
      presetSelect: document.getElementById("eq-preset-select"),
      presetDesc: document.getElementById("eq-preset-desc"),
      savePresetBtn: document.getElementById("eq-save-preset-btn"),
      deletePresetBtn: document.getElementById("eq-delete-preset-btn"),
      resetFlatBtn: document.getElementById("eq-reset-flat-btn"),
      preampSlider: document.getElementById("eq-preamp-slider"),
      preampReadout: document.getElementById("eq-preamp-readout"),
      autoPreampBtn: document.getElementById("eq-auto-preamp-btn"),
      canvas: document.getElementById("eq-canvas"),
      canvasHint: document.getElementById("eq-canvas-hint"),
      graphicPanel: document.getElementById("eq-graphic-panel"),
      graphicGrid: document.getElementById("eq-graphic-grid"),
      parametricPanel: document.getElementById("eq-parametric-panel"),
      parametricList: document.getElementById("eq-parametric-list"),
      apoTextarea: document.getElementById("eq-apo-textarea"),
      apoImportBtn: document.getElementById("eq-apo-import-btn"),
      apoCopyBtn: document.getElementById("eq-apo-copy-btn"),
      toneWarmBtn: document.getElementById("eq-tone-warm"),
      toneAirBtn: document.getElementById("eq-tone-air"),
      toneSubCutBtn: document.getElementById("eq-tone-subcut"),
    };

    function getActiveBands() {
      if (!eq) return [];
      if (eq.mode === "graphic") {
        return eq.graphic_freqs.map((freq, idx) => ({
          id: idx + 1,
          enabled: true,
          type: "peaking",
          freq,
          gain: eq.graphic_gains[idx] || 0,
          q: 1.41,
        }));
      }
      return eq.parametric_bands || [];
    }

    function scheduleSync(patch) {
      clearTimeout(sendTimer);
      sendTimer = setTimeout(async () => {
        try {
          const res = await api("/api/eq", {
            method: "POST",
            body: JSON.stringify(patch),
          });
          if (res.state) onStateUpdate(res.state);
        } catch (err) {
          showToast(err.message);
        }
      }, 95);
    }

    async function immediateSync(patch, toastMsg) {
      clearTimeout(sendTimer);
      try {
        const res = await api("/api/eq", {
          method: "POST",
          body: JSON.stringify(patch),
        });
        if (res.state) onStateUpdate(res.state);
        if (toastMsg) showToast(toastMsg);
      } catch (err) {
        showToast(err.message);
      }
    }

    function freqToX(freq, padL, plotW) {
      const ratio = Math.log10(Math.max(MIN_FREQ, Math.min(MAX_FREQ, freq)) / MIN_FREQ) / Math.log10(MAX_FREQ / MIN_FREQ);
      return padL + ratio * plotW;
    }

    function xToFreq(x, padL, plotW) {
      const ratio = Math.max(0, Math.min(1, (x - padL) / plotW));
      return MIN_FREQ * Math.pow(MAX_FREQ / MIN_FREQ, ratio);
    }

    function dbToY(db, padT, plotH) {
      const clamped = Math.max(-DB_RANGE, Math.min(DB_RANGE, db));
      return padT + ((DB_RANGE - clamped) / (2 * DB_RANGE)) * plotH;
    }

    function yToDb(y, padT, plotH) {
      const ratio = Math.max(0, Math.min(1, (y - padT) / plotH));
      return DB_RANGE - ratio * (2 * DB_RANGE);
    }

    function drawGraph() {
      if (!eq || !els.canvas) return;
      const rect = els.canvas.getBoundingClientRect();
      if (rect.width < 40 || rect.height < 40) return;
      const dpr = window.devicePixelRatio || 1;
      const w = Math.round(rect.width);
      const h = Math.round(rect.height);
      if (els.canvas.width !== w * dpr || els.canvas.height !== h * dpr) {
        els.canvas.width = w * dpr;
        els.canvas.height = h * dpr;
      }

      const ctx = els.canvas.getContext("2d");
      ctx.save();
      ctx.scale(dpr, dpr);

      const padL = 38;
      const padR = 14;
      const padT = 14;
      const padB = 26;
      const plotW = w - padL - padR;
      const plotH = h - padT - padB;

      // Background
      ctx.fillStyle = "#121419";
      ctx.fillRect(0, 0, w, h);

      // Grid lines — horizontal (dB)
      const dbTicks = [12, 6, 0, -6, -12];
      ctx.font = '10px "JetBrains Mono", monospace';
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      for (const db of dbTicks) {
        const y = dbToY(db, padT, plotH);
        ctx.beginPath();
        ctx.strokeStyle = db === 0 ? "rgba(255,255,255,0.2)" : "rgba(255,255,255,0.06)";
        ctx.lineWidth = db === 0 ? 1.2 : 1;
        ctx.moveTo(padL, y);
        ctx.lineTo(w - padR, y);
        ctx.stroke();
        ctx.fillStyle = db === 0 ? "#a1a6b3" : "#666c7a";
        ctx.fillText(`${db > 0 ? "+" : ""}${db}`, padL - 6, y);
      }

      // Grid lines — vertical (Hz)
      const freqTicks = [30, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000];
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      for (const f of freqTicks) {
        const x = freqToX(f, padL, plotW);
        ctx.beginPath();
        ctx.strokeStyle = "rgba(255,255,255,0.06)";
        ctx.lineWidth = 1;
        ctx.moveTo(x, padT);
        ctx.lineTo(x, h - padB);
        ctx.stroke();
        ctx.fillStyle = "#666c7a";
        ctx.fillText(formatFreq(f), x, h - padB + 6);
      }

      const bands = getActiveBands();
      const preamp = eq.enabled ? Number(eq.preamp || 0) : 0;
      const zeroY = dbToY(0, padT, plotH);

      // Combined response curve
      const samples = Math.max(120, Math.min(320, Math.round(plotW)));
      ctx.beginPath();
      const points = [];
      for (let i = 0; i <= samples; i++) {
        const x = padL + (i / samples) * plotW;
        const f = xToFreq(x, padL, plotW);
        let db = preamp;
        for (const b of bands) {
          db += bandMagDb(b, f);
        }
        const y = dbToY(db, padT, plotH);
        points.push([x, y]);
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }

      // Fill under curve relative to 0 dB
      ctx.save();
      ctx.lineTo(padL + plotW, zeroY);
      ctx.lineTo(padL, zeroY);
      ctx.closePath();
      const grad = ctx.createLinearGradient(0, padT, 0, h - padB);
      if (eq.enabled) {
        grad.addColorStop(0, "rgba(217, 138, 78, 0.28)");
        grad.addColorStop(0.5, "rgba(217, 138, 78, 0.08)");
        grad.addColorStop(1, "rgba(217, 138, 78, 0.22)");
      } else {
        grad.addColorStop(0, "rgba(160, 166, 179, 0.12)");
        grad.addColorStop(1, "rgba(160, 166, 179, 0.06)");
      }
      ctx.fillStyle = grad;
      ctx.fill();
      ctx.restore();

      // Main curve stroke
      ctx.beginPath();
      points.forEach(([x, y], idx) => (idx === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      ctx.strokeStyle = eq.enabled ? "#eaa36b" : "#6e7482";
      ctx.lineWidth = 2.2;
      if (!eq.enabled) ctx.setLineDash([5, 4]);
      ctx.stroke();
      ctx.setLineDash([]);

      // Band nodes (draggable in PEQ mode, visual dots in Graphic mode)
      bands.forEach((b, idx) => {
        const bx = freqToX(b.freq, padL, plotW);
        const by = dbToY(b.type === "highpass" || b.type === "lowpass" || b.type === "notch" ? 0 : b.gain, padT, plotH);
        const active = b.enabled && eq.enabled;
        const isSelected = eq.mode === "parametric" && idx === selectedBandIdx;

        ctx.beginPath();
        ctx.arc(bx, by, eq.mode === "parametric" ? (isSelected ? 9 : 7) : 4.5, 0, Math.PI * 2);
        ctx.fillStyle = active ? (isSelected ? "#f3bc8d" : "#d98a4e") : "#363b47";
        ctx.fill();
        ctx.lineWidth = isSelected ? 2 : 1.5;
        ctx.strokeStyle = "#101114";
        ctx.stroke();

        if (eq.mode === "parametric") {
          ctx.fillStyle = active ? "#14100c" : "#a1a6b3";
          ctx.font = '700 9px "JetBrains Mono", monospace';
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.fillText(String(idx + 1), bx, by + 0.5);
        }
      });

      ctx.restore();
    }

    function renderGraphicFaders() {
      const freqs = eq.graphic_freqs || [];
      const gains = eq.graphic_gains || [];
      const key = freqs.join(",");
      if (els.graphicGrid.dataset.built !== key) {
        els.graphicGrid.dataset.built = key;
        els.graphicGrid.innerHTML = freqs
          .map(
            (f, idx) => `
          <div class="fader-col">
            <span class="fader-val" id="geq-val-${idx}">0.0</span>
            <div class="fader-rail">
              <input
                type="range"
                min="-12"
                max="12"
                step="0.5"
                value="${gains[idx] ?? 0}"
                data-geq-idx="${idx}"
                aria-label="${formatFreq(f)} Hz gain"
                class="fader-input"
              />
            </div>
            <span class="fader-freq">${formatFreq(f)}</span>
          </div>
        `
          )
          .join("");
      }

      gains.forEach((g, idx) => {
        const input = els.graphicGrid.querySelector(`input[data-geq-idx="${idx}"]`);
        const valEl = document.getElementById(`geq-val-${idx}`);
        if (input && document.activeElement !== input) {
          input.value = String(g);
        }
        if (valEl) {
          valEl.textContent = `${g > 0 ? "+" : ""}${Number(g).toFixed(1)}`;
          valEl.classList.toggle("boosted", g > 0.05);
          valEl.classList.toggle("cut", g < -0.05);
        }
      });
    }

    function renderParametricBands() {
      const bands = eq.parametric_bands || [];
      const activeEl = document.activeElement;
      if (activeEl && els.parametricList.contains(activeEl) && dragBandIdx === -1) {
        // Avoid nuking focus while user types into a band input
        return;
      }

      els.parametricList.innerHTML = bands
        .map((b, idx) => {
          const isGainless = b.type === "highpass" || b.type === "lowpass" || b.type === "notch";
          const typeOptions = FILTER_TYPES.map(
            (ft) => `<option value="${ft.value}" ${b.type === ft.value ? "selected" : ""}>${ft.label}</option>`
          ).join("");
          return `
            <div class="peq-row ${b.enabled ? "" : "is-disabled"} ${idx === selectedBandIdx ? "is-selected" : ""}" data-band-idx="${idx}">
              <div class="peq-band-head">
                <label class="peq-check">
                  <input type="checkbox" data-peq-field="enabled" data-idx="${idx}" ${b.enabled ? "checked" : ""} />
                  <span class="peq-num">#${idx + 1}</span>
                </label>
                <select class="select-input peq-type" data-peq-field="type" data-idx="${idx}" aria-label="Band ${idx + 1} filter type">
                  ${typeOptions}
                </select>
              </div>
              <div class="peq-fields">
                <label class="peq-field">
                  <span>Freq (Hz)</span>
                  <input type="number" min="20" max="20000" step="1" value="${Math.round(b.freq)}" data-peq-field="freq" data-idx="${idx}" />
                </label>
                <label class="peq-field">
                  <span>Gain (dB)</span>
                  <input type="number" min="-12" max="12" step="0.1" value="${Number(b.gain).toFixed(1)}" data-peq-field="gain" data-idx="${idx}" ${isGainless ? "disabled" : ""} />
                </label>
                <label class="peq-field">
                  <span>Q</span>
                  <input type="number" min="0.2" max="12" step="0.05" value="${Number(b.q).toFixed(2)}" data-peq-field="q" data-idx="${idx}" />
                </label>
              </div>
            </div>
          `;
        })
        .join("");
    }

    function render(eqData) {
      if (!eqData) return;
      eq = eqData;

      // Top nav indicator dot
      if (els.navEqDot) {
        els.navEqDot.className = eq.enabled ? "led led-ok" : "led led-off";
      }

      // Bypass button
      els.bypassBtn.textContent = eq.enabled ? "EQ ON" : "BYPASSED";
      els.bypassBtn.classList.toggle("eq-active", Boolean(eq.enabled));
      els.bypassBtn.setAttribute("aria-pressed", String(Boolean(eq.enabled)));

      // Mode tabs
      const isGraphic = eq.mode === "graphic";
      els.modeGraphicBtn.classList.toggle("active", isGraphic);
      els.modeParametricBtn.classList.toggle("active", !isGraphic);
      els.graphicPanel.hidden = !isGraphic;
      els.parametricPanel.hidden = isGraphic;
      els.canvasHint.textContent = isGraphic
        ? "10-band Graphic EQ curve · Double-click any fader to snap to 0.0 dB"
        : "Parametric EQ · Drag numbered points horizontally (Hz) or vertically (dB)";

      // DSP status badge
      const dsp = eq.dsp || {};
      if (dsp.mode === "pipewire") {
        els.dspStatusBadge.textContent = dsp.running ? "PipeWire DSP Live" : "PipeWire Standby";
      } else if (dsp.mode === "demo") {
        els.dspStatusBadge.textContent = "Demo DSP Preview";
      } else {
        els.dspStatusBadge.textContent = "Config Ready (PipeWire)";
      }

      // Presets dropdown
      const presets = eq.presets || [];
      const presetKey = presets.map((p) => p.id).join("|") + "::" + eq.active_preset;
      if (els.presetSelect.dataset.key !== presetKey) {
        els.presetSelect.dataset.key = presetKey;
        els.presetSelect.innerHTML =
          `<option value="custom" ${eq.active_preset === "custom" ? "selected" : ""}>Custom Tuning</option>` +
          presets
            .map(
              (p) =>
                `<option value="${p.id}" ${eq.active_preset === p.id ? "selected" : ""}>${
                  p.builtin ? p.name : `★ ${p.name}`
                }</option>`
            )
            .join("");
      }
      const activePresetObj = presets.find((p) => p.id === eq.active_preset);
      els.presetDesc.textContent = activePresetObj
        ? activePresetObj.description
        : `Recommended headroom preamp: ${eq.recommended_preamp.toFixed(1)} dB`;
      els.deletePresetBtn.hidden = !(activePresetObj && !activePresetObj.builtin);

      // Preamp
      if (document.activeElement !== els.preampSlider) {
        els.preampSlider.value = String(eq.preamp);
      }
      els.preampReadout.textContent = `${eq.preamp > 0 ? "+" : ""}${Number(eq.preamp).toFixed(1)} dB`;
      els.autoPreampBtn.textContent = `Auto Preamp (${eq.recommended_preamp.toFixed(1)} dB)`;

      // APO export textarea (don't overwrite while user is typing/pasting)
      if (document.activeElement !== els.apoTextarea && eq.apo_text) {
        els.apoTextarea.value = eq.apo_text;
      }

      renderGraphicFaders();
      renderParametricBands();
      drawGraph();
    }

    // Event bindings
    els.bypassBtn.addEventListener("click", () => {
      if (!eq) return;
      immediateSync({ enabled: !eq.enabled }, !eq.enabled ? "DSP EQ enabled" : "DSP EQ bypassed (Flat)");
    });

    els.modeGraphicBtn.addEventListener("click", () => {
      if (!eq || eq.mode === "graphic") return;
      immediateSync({ mode: "graphic" }, "Switched to 10-Band Easy EQ");
    });

    els.modeParametricBtn.addEventListener("click", () => {
      if (!eq || eq.mode === "parametric") return;
      immediateSync({ mode: "parametric" }, "Switched to Parametric EQ");
    });

    els.presetSelect.addEventListener("change", async () => {
      const id = els.presetSelect.value;
      if (!id || id === "custom") return;
      try {
        const res = await api("/api/eq/preset", {
          method: "POST",
          body: JSON.stringify({ preset_id: id }),
        });
        if (res.state) onStateUpdate(res.state);
        showToast("Preset loaded");
      } catch (err) {
        showToast(err.message);
      }
    });

    els.resetFlatBtn.addEventListener("click", async () => {
      try {
        const res = await api("/api/eq/preset", {
          method: "POST",
          body: JSON.stringify({ preset_id: "flat" }),
        });
        if (res.state) onStateUpdate(res.state);
        showToast("Reset EQ to Flat (0.0 dB)");
      } catch (err) {
        showToast(err.message);
      }
    });

    els.savePresetBtn.addEventListener("click", async () => {
      const name = window.prompt("Name for your custom EQ preset (e.g. 'Eris Late Night'):");
      if (!name || !name.trim()) return;
      try {
        const res = await api("/api/eq/preset/save", {
          method: "POST",
          body: JSON.stringify({ name: name.trim() }),
        });
        if (res.state) onStateUpdate(res.state);
        showToast(`Saved preset "${name.trim()}"`);
      } catch (err) {
        showToast(err.message);
      }
    });

    els.deletePresetBtn.addEventListener("click", async () => {
      if (!eq || !eq.active_preset) return;
      try {
        const res = await api("/api/eq/preset/delete", {
          method: "POST",
          body: JSON.stringify({ preset_id: eq.active_preset }),
        });
        if (res.state) onStateUpdate(res.state);
        showToast("Deleted custom preset");
      } catch (err) {
        showToast(err.message);
      }
    });

    els.preampSlider.addEventListener("input", () => {
      if (!eq) return;
      eq.preamp = Number(els.preampSlider.value);
      els.preampReadout.textContent = `${eq.preamp > 0 ? "+" : ""}${eq.preamp.toFixed(1)} dB`;
      drawGraph();
      scheduleSync({ preamp: eq.preamp });
    });

    els.autoPreampBtn.addEventListener("click", () => {
      if (!eq) return;
      immediateSync({ auto_preamp: true }, "Applied Auto-Preamp headroom");
    });

    // Easy 10-band Graphic faders
    els.graphicGrid.addEventListener("input", (e) => {
      const input = e.target.closest("input[data-geq-idx]");
      if (!input || !eq) return;
      const idx = Number(input.dataset.geqIdx);
      eq.graphic_gains[idx] = Number(input.value);
      eq.active_preset = "custom";
      renderGraphicFaders();
      drawGraph();
      scheduleSync({ graphic_gains: eq.graphic_gains, active_preset: "custom" });
    });

    els.graphicGrid.addEventListener("dblclick", (e) => {
      const input = e.target.closest("input[data-geq-idx]");
      if (!input || !eq) return;
      const idx = Number(input.dataset.geqIdx);
      eq.graphic_gains[idx] = 0;
      input.value = "0";
      eq.active_preset = "custom";
      renderGraphicFaders();
      drawGraph();
      scheduleSync({ graphic_gains: eq.graphic_gains, active_preset: "custom" });
    });

    // Quick tone nudges in Easy EQ
    function applyToneDelta(deltas, label) {
      if (!eq) return;
      eq.graphic_gains = eq.graphic_gains.map((g, i) =>
        Math.max(-12, Math.min(12, Math.round((g + (deltas[i] || 0)) * 2) / 2))
      );
      eq.active_preset = "custom";
      renderGraphicFaders();
      drawGraph();
      immediateSync({ graphic_gains: eq.graphic_gains, auto_preamp: true, active_preset: "custom" }, label);
    }

    els.toneWarmBtn.addEventListener("click", () =>
      applyToneDelta([1.5, 1.0, 0.5, 0, 0, 0, 0, 0, 0, 0], "Added +Bass warmth")
    );
    els.toneAirBtn.addEventListener("click", () =>
      applyToneDelta([0, 0, 0, 0, 0, 0, 0.5, 1.0, 1.5, 1.5], "Added +Treble air")
    );
    els.toneSubCutBtn.addEventListener("click", () =>
      applyToneDelta([-2.0, -1.5, -0.5, 0, 0, 0, 0, 0, 0, 0], "Trimmed sub-bass rumble")
    );

    // Parametric band edits
    els.parametricList.addEventListener("change", (e) => {
      const el = e.target.closest("[data-peq-field]");
      if (!el || !eq) return;
      const idx = Number(el.dataset.idx);
      const field = el.dataset.peqField;
      const band = eq.parametric_bands[idx];
      if (!band) return;
      selectedBandIdx = idx;

      if (field === "enabled") band.enabled = el.checked;
      else if (field === "type") band.type = el.value;
      else if (field === "freq") band.freq = Math.max(20, Math.min(20000, Number(el.value) || 1000));
      else if (field === "gain") band.gain = Math.max(-12, Math.min(12, Number(el.value) || 0));
      else if (field === "q") band.q = Math.max(0.2, Math.min(12, Number(el.value) || 1.4));

      eq.active_preset = "custom";
      drawGraph();
      immediateSync({ parametric_bands: eq.parametric_bands, active_preset: "custom" });
    });

    els.parametricList.addEventListener("click", (e) => {
      const row = e.target.closest(".peq-row");
      if (!row) return;
      selectedBandIdx = Number(row.dataset.bandIdx);
      drawGraph();
    });

    // Interactive Canvas Dragging in PEQ mode
    function pointerPos(ev) {
      const rect = els.canvas.getBoundingClientRect();
      return {
        x: ev.clientX - rect.left,
        y: ev.clientY - rect.top,
        padL: 38,
        padR: 14,
        padT: 14,
        padB: 26,
        plotW: rect.width - 52,
        plotH: rect.height - 40,
      };
    }

    els.canvas.addEventListener("pointerdown", (ev) => {
      if (!eq || eq.mode !== "parametric") return;
      const p = pointerPos(ev);
      let closest = -1;
      let minDist = 20;
      eq.parametric_bands.forEach((b, idx) => {
        const bx = freqToX(b.freq, p.padL, p.plotW);
        const by = dbToY(b.type === "highpass" || b.type === "lowpass" || b.type === "notch" ? 0 : b.gain, p.padT, p.plotH);
        const dist = Math.hypot(p.x - bx, p.y - by);
        if (dist < minDist) {
          minDist = dist;
          closest = idx;
        }
      });
      if (closest !== -1) {
        dragBandIdx = closest;
        selectedBandIdx = closest;
        els.canvas.setPointerCapture(ev.pointerId);
        drawGraph();
      }
    });

    els.canvas.addEventListener("pointermove", (ev) => {
      if (dragBandIdx === -1 || !eq) return;
      const p = pointerPos(ev);
      const band = eq.parametric_bands[dragBandIdx];
      band.enabled = true;
      band.freq = Math.round(xToFreq(p.x, p.padL, p.plotW));
      if (band.type !== "highpass" && band.type !== "lowpass" && band.type !== "notch") {
        band.gain = Math.round(Math.max(-12, Math.min(12, yToDb(p.y, p.padT, p.plotH))) * 10) / 10;
      }
      eq.active_preset = "custom";
      drawGraph();
      scheduleSync({ parametric_bands: eq.parametric_bands, active_preset: "custom" });
    });

    function endDrag() {
      if (dragBandIdx === -1) return;
      dragBandIdx = -1;
      renderParametricBands();
    }
    els.canvas.addEventListener("pointerup", endDrag);
    els.canvas.addEventListener("pointercancel", endDrag);

    // AutoEQ / Equalizer APO import & copy
    els.apoImportBtn.addEventListener("click", async () => {
      const text = els.apoTextarea.value.trim();
      if (!text) return;
      try {
        const res = await api("/api/eq/import-apo", {
          method: "POST",
          body: JSON.stringify({ apo_text: text }),
        });
        if (res.state) onStateUpdate(res.state);
        showToast("Imported AutoEQ / APO parametric profile");
      } catch (err) {
        showToast(err.message);
      }
    });

    els.apoCopyBtn.addEventListener("click", async () => {
      if (!els.apoTextarea.value) return;
      try {
        await navigator.clipboard.writeText(els.apoTextarea.value);
        showToast("Copied Equalizer APO profile");
      } catch {
        els.apoTextarea.select();
        showToast("Selected APO text — press Ctrl+C to copy");
      }
    });

    window.addEventListener("resize", () => drawGraph());

    return { render, drawGraph };
  }

  window.createEQController = createEQController;
})();
