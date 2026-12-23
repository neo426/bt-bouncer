/* Direct Web Bluetooth + Linux BLE Qualcomm GAIA Bridge for iFi GO blu (`LE-GO blu`) */
(() => {
  "use strict";

  const GAIA_SERVICE_UUID = "00001100-d102-11e1-9b23-00025b00a5a5";
  const GAIA_COMMAND_UUID = "00001101-d102-11e1-9b23-00025b00a5a5";
  const GAIA_RESPONSE_UUID = "00001102-d102-11e1-9b23-00025b00a5a5";

  const V2_STATUS = {
    0x00: "SUCCESS",
    0x01: "NOT_SUPPORTED",
    0x02: "NOT_AUTHENTICATED",
    0x03: "INSUFFICIENT_RESOURCES",
    0x04: "AUTHENTICATING",
    0x05: "INVALID_PARAMETER",
    0x06: "INCORRECT_STATE",
    0x07: "IN_PROGRESS",
  };

  const V3_ERRORS = {
    0x00: "FEATURE_NOT_SUPPORTED",
    0x01: "COMMAND_NOT_SUPPORTED",
    0x02: "NOT_AUTHENTICATED",
    0x03: "INSUFFICIENT_RESOURCES",
    0x04: "AUTHENTICATING",
    0x05: "INVALID_PARAMETER",
    0x06: "INCORRECT_STATE",
    0x07: "IN_PROGRESS",
  };

  const V3_FEATURES = {
    0x00: "Core",
    0x01: "Earbud",
    0x02: "ANC (Legacy)",
    0x03: "Voice UI",
    0x04: "Music Processing (EQ)",
    0x05: "Upgrade (OTA)",
    0x06: "Debug",
    0x07: "Audio Curation",
    0x08: "Earbud Fit",
    0x09: "Handset Service",
    0x0a: "Statistics",
    0x0b: "Battery",
  };

  // Strictly read-only GET probes — never touches OTA / data endpoint 00001103
  const SAFE_PROBES = [
    { key: "v2_api_version", label: "GAIA v2 API Version", protocol: "v2", vendor: 0x000a, cmd: 0x0300, payload: [] },
    { key: "v2_battery_mv", label: "Battery Voltage", protocol: "v2", vendor: 0x000a, cmd: 0x0302, payload: [] },
    { key: "v2_app_version", label: "Firmware Version", protocol: "v2", vendor: 0x000a, cmd: 0x0304, payload: [] },
    { key: "v2_rssi", label: "BLE/BT Signal RSSI", protocol: "v2", vendor: 0x000a, cmd: 0x0301, payload: [] },
    { key: "v2_module_id", label: "Qualcomm Module ID", protocol: "v2", vendor: 0x000a, cmd: 0x0303, payload: [] },
    { key: "v2_led_control", label: "Hardware LED Control", protocol: "v2", vendor: 0x000a, cmd: 0x0280, payload: [], setter: 0x0200 },
    { key: "v2_tone_control", label: "Voice / Tone Prompts", protocol: "v2", vendor: 0x000a, cmd: 0x0282, payload: [], setter: 0x0202 },
    { key: "v2_default_volume", label: "Default Volume Levels", protocol: "v2", vendor: 0x000a, cmd: 0x0284, payload: [] },
    { key: "v2_bass_boost", label: "Onboard Bass Boost", protocol: "v2", vendor: 0x000a, cmd: 0x0290, payload: [], setter: 0x0210 },
    { key: "v2_3d_enhance", label: "Onboard 3D / XSpace", protocol: "v2", vendor: 0x000a, cmd: 0x0291, payload: [], setter: 0x0211 },
    { key: "v2_eq_preset", label: "Onboard EQ Preset", protocol: "v2", vendor: 0x000a, cmd: 0x0292, payload: [], setter: 0x0212 },
    { key: "v2_user_eq", label: "Onboard User EQ Switch", protocol: "v2", vendor: 0x000a, cmd: 0x0293, payload: [], setter: 0x0213 },
    { key: "v2_user_eq_param", label: "Onboard User PEQ Bank", protocol: "v2", vendor: 0x000a, cmd: 0x029a, payload: [0x01, 0x00] },
    { key: "v2_audio_source", label: "Active Audio Source", protocol: "v2", vendor: 0x000a, cmd: 0x029f, payload: [] },
    { key: "v3_api_version", label: "GAIA v3 API Version", protocol: "v3", vendor: 0x001d, cmd: 0x0000, payload: [] },
    { key: "v3_features", label: "GAIA v3 Supported Features", protocol: "v3", vendor: 0x001d, cmd: 0x0001, payload: [] },
    { key: "v3_variant", label: "Hardware Variant Name", protocol: "v3", vendor: 0x001d, cmd: 0x0004, payload: [] },
    { key: "v3_app_version", label: "GAIA v3 Firmware Version", protocol: "v3", vendor: 0x001d, cmd: 0x0005, payload: [] },
    { key: "v3_eq_state", label: "GAIA v3 EQ State", protocol: "v3", vendor: 0x001d, cmd: 0x0800, payload: [] },
    { key: "v3_eq_presets", label: "GAIA v3 EQ Presets", protocol: "v3", vendor: 0x001d, cmd: 0x0801, payload: [] },
    { key: "v3_eq_bands", label: "GAIA v3 User EQ Bands", protocol: "v3", vendor: 0x001d, cmd: 0x0804, payload: [] },
    { key: "v3_batteries", label: "GAIA v3 Battery List", protocol: "v3", vendor: 0x001d, cmd: 0x1600, payload: [] },
  ];

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toHex(bytes) {
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
  }

  function encodePacket(vendor, cmd, payload = []) {
    const out = new Uint8Array(4 + payload.length);
    out[0] = (vendor >> 8) & 0xff;
    out[1] = vendor & 0xff;
    out[2] = (cmd >> 8) & 0xff;
    out[3] = cmd & 0xff;
    for (let i = 0; i < payload.length; i++) out[4 + i] = payload[i] & 0xff;
    return out;
  }

  function batteryMvToPercent(mv) {
    const curve = [
      [3300, 0],
      [3550, 5],
      [3650, 15],
      [3740, 30],
      [3820, 50],
      [3920, 70],
      [4030, 85],
      [4130, 96],
      [4180, 100],
    ];
    if (mv <= curve[0][0]) return 0;
    if (mv >= curve[curve.length - 1][0]) return 100;
    for (let i = 0; i < curve.length - 1; i++) {
      const [v0, p0] = curve[i];
      const [v1, p1] = curve[i + 1];
      if (mv >= v0 && mv <= v1) {
        return Math.round(p0 + ((mv - v0) / Math.max(1, v1 - v0)) * (p1 - p0));
      }
    }
    return 50;
  }

  function cleanAscii(bytes) {
    let end = bytes.length;
    while (end > 0 && bytes[end - 1] === 0) end--;
    try {
      return new TextDecoder("utf-8").decode(bytes.slice(0, end)).trim();
    } catch {
      return "";
    }
  }

  function decodePacket(uint8, protocolHint = "auto") {
    const rawHex = toHex(uint8);
    if (uint8.length < 4) {
      return { valid: false, ok: false, status: "SHORT_PACKET", raw_hex: rawHex };
    }
    const vendor = (uint8[0] << 8) | uint8[1];
    const cmd = (uint8[2] << 8) | uint8[3];
    const payload = uint8.slice(4);
    const isV3 = protocolHint === "v3" || (protocolHint === "auto" && vendor === 0x001d);

    if (isV3) {
      const featureId = (cmd >> 9) & 0x7f;
      const pduType = (cmd >> 7) & 0x03;
      const specificId = cmd & 0x7f;
      const isErr = pduType === 3;
      const statusCode = isErr && payload.length ? payload[0] : 0;
      const status = isErr ? V3_ERRORS[statusCode] || `ERROR_0x${statusCode.toString(16).toUpperCase()}` : "SUCCESS";
      const body = isErr ? payload.slice(1) : payload;
      const ok = !isErr && pduType === 2;
      const decoded = {};
      if (ok) {
        if (featureId === 0x00 && specificId === 0x00 && body.length >= 2) {
          decoded.api_version = `${body[0]}.${body[1]}`;
        } else if (featureId === 0x00 && specificId === 0x01 && body.length >= 1) {
          const features = [];
          let idx = body.length % 2 === 1 ? 1 : 0;
          while (idx + 1 < body.length) {
            const fid = body[idx];
            const fver = body[idx + 1];
            features.push({ id: fid, version: fver, name: V3_FEATURES[fid] || `0x${fid.toString(16).toUpperCase()}` });
            idx += 2;
          }
          decoded.supported_features = features;
        } else if (featureId === 0x00 && (specificId === 0x03 || specificId === 0x04 || specificId === 0x05)) {
          decoded.text = cleanAscii(body);
        } else if (featureId === 0x04 && specificId === 0x00 && body.length >= 1) {
          decoded.eq_present = Boolean(body[0]);
        } else if (featureId === 0x04 && specificId === 0x04 && body.length >= 1) {
          decoded.user_eq_bands = body[0];
        } else if (body.length) {
          decoded.bytes = Array.from(body);
        }
      }
      return {
        valid: true,
        protocol: "v3",
        vendor_id: vendor,
        command_id: cmd,
        ok,
        status,
        payload_hex: toHex(body),
        raw_hex: rawHex,
        decoded,
      };
    }

    const isAck = Boolean(cmd & 0x8000);
    const baseCmd = cmd & 0x7fff;
    const statusCode = isAck && payload.length ? payload[0] : null;
    const status =
      statusCode !== null ? V2_STATUS[statusCode] || `STATUS_0x${statusCode.toString(16).toUpperCase()}` : "NO_STATUS";
    const body = isAck && payload.length ? payload.slice(1) : payload;
    const ok = Boolean(isAck && statusCode === 0x00);
    const decoded = {};
    if (ok) {
      if (baseCmd === 0x0300 && body.length >= 3) {
        decoded.api_version = `${body[0]}.${body[1]}.${body[2]}`;
      } else if (baseCmd === 0x0301 && body.length >= 1) {
        decoded.rssi_dbm = body[0] > 127 ? body[0] - 256 : body[0];
      } else if (baseCmd === 0x0302 && body.length >= 2) {
        const mv = (body[0] << 8) | body[1];
        decoded.battery_mv = mv;
        decoded.battery_volts = Math.round(mv) / 1000;
        decoded.battery_percent = batteryMvToPercent(mv);
      } else if (baseCmd === 0x0303 && body.length >= 4) {
        const mod = ((body[0] << 24) | (body[1] << 16) | (body[2] << 8) | body[3]) >>> 0;
        decoded.module_id = `0x${mod.toString(16).padStart(8, "0").toUpperCase()}`;
      } else if (baseCmd === 0x0304) {
        decoded.firmware_version = cleanAscii(body);
      } else if ([0x0280, 0x0282, 0x0290, 0x0291, 0x0293].includes(baseCmd) && body.length >= 1) {
        decoded.enabled = Boolean(body[0]);
        decoded.value = body[0];
      } else if (baseCmd === 0x0292 && body.length >= 1) {
        decoded.eq_preset = body[0];
      } else if (baseCmd === 0x0284 && body.length >= 3) {
        decoded.tones_vol = body[0];
        decoded.audio_vol = body[1];
        decoded.voice_vol = body[2];
      } else if (baseCmd === 0x029f && body.length >= 1) {
        decoded.audio_source_id = body[0];
      } else if (body.length) {
        decoded.bytes = Array.from(body);
        decoded.text = cleanAscii(body);
      }
    }
    return {
      valid: true,
      protocol: "v2",
      vendor_id: vendor,
      command_id: cmd,
      base_command_id: baseCmd,
      is_ack: isAck,
      ok,
      status,
      payload_hex: toHex(body),
      raw_hex: rawHex,
      decoded,
    };
  }

  function summarizeReport(deviceName, deviceAddress, results) {
    const summary = {
      firmware_version: null,
      api_version: null,
      protocol_detected: null,
      battery_mv: null,
      battery_volts: null,
      battery_percent: null,
      rssi_dbm: null,
      module_id: null,
      variant: null,
      supported_v3_features: [],
      capabilities: {},
      responded_count: 0,
      supported_count: 0,
    };

    for (const item of results) {
      const r = item.reply;
      if (!r || !r.valid) continue;
      summary.responded_count += 1;
      if (!r.ok) continue;
      summary.supported_count += 1;
      if (!summary.protocol_detected) summary.protocol_detected = `GAIA ${r.protocol || "v2"}`;
      const d = r.decoded || {};
      if (item.key === "v2_api_version" && d.api_version) summary.api_version = `v2 (${d.api_version})`;
      else if (item.key === "v3_api_version" && d.api_version) summary.api_version = `v3 (${d.api_version})`;
      else if (item.key === "v2_app_version" && d.firmware_version) summary.firmware_version = d.firmware_version;
      else if (item.key === "v3_app_version" && d.text && !summary.firmware_version) summary.firmware_version = d.text;
      else if (item.key === "v3_variant" && d.text) summary.variant = d.text;
      else if (item.key === "v2_battery_mv" && d.battery_mv != null) {
        summary.battery_mv = d.battery_mv;
        summary.battery_volts = d.battery_volts;
        summary.battery_percent = d.battery_percent;
      } else if (item.key === "v2_rssi" && d.rssi_dbm != null) summary.rssi_dbm = d.rssi_dbm;
      else if (item.key === "v2_module_id" && d.module_id) summary.module_id = d.module_id;
      else if (item.key === "v3_features" && d.supported_features) summary.supported_v3_features = d.supported_features;
      else if (
        ["v2_bass_boost", "v2_3d_enhance", "v2_eq_preset", "v2_user_eq", "v2_led_control", "v2_tone_control"].includes(
          item.key
        )
      ) {
        summary.capabilities[item.key] = {
          label: item.label,
          setter_hex: item.setter_command_id ? `0x${item.setter_command_id.toString(16).padStart(4, "0").toUpperCase()}` : null,
          current: d,
        };
      }
    }

    return {
      device_name: deviceName || "LE-GO blu",
      device_address: deviceAddress || "Web Bluetooth",
      source: "web-bluetooth",
      timestamp: new Date().toISOString(),
      service_uuid: GAIA_SERVICE_UUID,
      summary,
      probes: results,
    };
  }

  function createGaiaController({ api, showToast, onStateUpdate }) {
    let bleDevice = null;
    let cmdChar = null;
    let respChar = null;
    let pendingResolver = null;
    let currentReport = null;
    let busy = false;

    const els = {
      statusBadge: document.getElementById("gaia-status-badge"),
      webBleBtn: document.getElementById("gaia-webble-btn"),
      linuxBleBtn: document.getElementById("gaia-linux-btn"),
      copyReportBtn: document.getElementById("gaia-copy-btn"),
      statusMsg: document.getElementById("gaia-status-msg"),
      fwVal: document.getElementById("gaia-fw-val"),
      battVal: document.getElementById("gaia-batt-val"),
      protoVal: document.getElementById("gaia-proto-val"),
      capsWrap: document.getElementById("gaia-caps-wrap"),
      capsList: document.getElementById("gaia-caps-list"),
      logDetails: document.getElementById("gaia-log-details"),
      logTbody: document.getElementById("gaia-log-tbody"),
    };

    if (!els.webBleBtn) return { render() {} };

    function setBusy(flag, msg = "") {
      busy = flag;
      els.webBleBtn.disabled = flag;
      els.linuxBleBtn.disabled = flag;
      if (msg) {
        els.statusMsg.textContent = msg;
        els.statusMsg.hidden = false;
      }
    }

    function onNotify(event) {
      const dv = event.target.value;
      const bytes = new Uint8Array(dv.buffer, dv.byteOffset, dv.byteLength);
      if (pendingResolver) {
        const resolve = pendingResolver;
        pendingResolver = null;
        resolve(bytes);
      }
    }

    async function sendAndWait(pkt, timeoutMs = 1200) {
      if (!cmdChar) throw new Error("Not connected to LE-GO blu over Web Bluetooth.");
      const replyPromise = new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          if (pendingResolver === onDone) pendingResolver = null;
          reject(new Error("TIMEOUT"));
        }, timeoutMs);
        function onDone(bytes) {
          clearTimeout(timer);
          resolve(bytes);
        }
        pendingResolver = onDone;
      });
      await cmdChar.writeValueWithResponse(pkt);
      return replyPromise;
    }

    function formatDecoded(decoded) {
      if (!decoded || typeof decoded !== "object") return "—";
      const entries = Object.entries(decoded).filter(([, v]) => v !== null && v !== undefined && v !== "");
      if (!entries.length) return "—";
      return entries
        .map(([k, v]) => {
          if (Array.isArray(v)) {
            if (v.length && typeof v[0] === "object" && v[0].name) {
              return v.map((f) => f.name).join(", ");
            }
            return `${k}=[${v.join(",")}]`;
          }
          return `${k}: ${v}`;
        })
        .join(" · ");
    }

    function renderReport(report) {
      currentReport = report || null;
      if (!report) {
        els.copyReportBtn.hidden = true;
        return;
      }

      const s = report.summary || {};
      els.copyReportBtn.hidden = false;

      const connectedLive = Boolean(bleDevice && bleDevice.gatt && bleDevice.gatt.connected);
      els.statusBadge.textContent = connectedLive
        ? "BLE LIVE"
        : s.supported_count > 0
          ? `${s.supported_count} PROBES OK`
          : s.responded_count > 0
            ? "GAIA REPLIED"
            : "PROBED";
      els.statusBadge.className = `status-readout ${connectedLive || s.supported_count > 0 ? "" : "locked"}`;

      els.fwVal.textContent = s.firmware_version || s.variant || "Not exposed";
      els.battVal.textContent =
        s.battery_mv != null
          ? `${s.battery_percent}% (${Number(s.battery_volts).toFixed(2)} V)`
          : "Not exposed";
      els.protoVal.textContent =
        s.api_version || s.protocol_detected || (s.responded_count > 0 ? "Responded (Locked)" : "No GAIA reply");

      const sourceLabel = report.source === "web-bluetooth" ? "Web Bluetooth" : report.source || "BLE";
      els.statusMsg.textContent = `${report.device_name || "LE-GO blu"} via ${sourceLabel} · ${s.responded_count || 0} replies, ${s.supported_count || 0} supported command(s).`;
      els.statusMsg.hidden = false;

      // Unlocked hardware controls (only if GO blu confirmed SUCCESS on GET_*)
      const caps = Object.entries(s.capabilities || {});
      if (caps.length > 0) {
        els.capsWrap.hidden = false;
        els.capsList.innerHTML = caps
          .map(([key, cap]) => {
            const isBool = typeof cap.current?.enabled === "boolean";
            const stateTxt = isBool
              ? cap.current.enabled
                ? "ON"
                : "OFF"
              : cap.current?.eq_preset != null
                ? `Preset #${cap.current.eq_preset}`
                : "Supported";
            const canToggle = connectedLive && isBool && cap.setter_hex;
            return `
              <div class="gaia-cap-row">
                <div>
                  <div class="enh-title">${escapeHtml(cap.label)}</div>
                  <div class="muted-text mono-small">Current: ${escapeHtml(stateTxt)}${cap.setter_hex ? ` · CMD ${escapeHtml(cap.setter_hex)}` : ""}</div>
                </div>
                ${
                  canToggle
                    ? `<button type="button" class="btn btn-secondary btn-xs gaia-toggle-btn" data-key="${escapeHtml(key)}" data-setter="${escapeHtml(cap.setter_hex)}" data-next="${cap.current.enabled ? "0" : "1"}">${cap.current.enabled ? "Turn Off" : "Turn On"}</button>`
                    : `<span class="status-readout">${escapeHtml(stateTxt)}</span>`
                }
              </div>`;
          })
          .join("");
      } else {
        els.capsWrap.hidden = true;
      }

      // Raw probe log table
      const probes = report.probes || [];
      if (probes.length > 0) {
        els.logDetails.hidden = false;
        els.logTbody.innerHTML = probes
          .map((p) => {
            const r = p.reply || {};
            const cls = r.ok ? "verdict-pass" : r.status === "TIMEOUT" ? "verdict-warn" : "";
            return `
              <tr>
                <td>${escapeHtml(p.label || p.key)}</td>
                <td class="mono-small">${escapeHtml(p.tx_hex || "")}</td>
                <td class="mono-small">${escapeHtml(r.raw_hex || "—")}</td>
                <td><span class="mini-badge ${cls}">${escapeHtml(r.status || "—")}</span></td>
                <td class="mono-small">${escapeHtml(formatDecoded(r.decoded))}</td>
              </tr>`;
          })
          .join("");
      }
    }

    async function runWebBluetoothProbe() {
      if (busy) return;
      if (!navigator.bluetooth) {
        showToast("Web Bluetooth requires Chrome/Chromium/Edge on localhost or HTTPS. Use 'Auto-Probe from Linux PC' instead.");
        els.statusMsg.textContent =
          "This browser does not expose Web Bluetooth (or isn't on localhost/HTTPS). Try Chrome on http://127.0.0.1:8765 or click 'Auto-Probe from Linux PC'.";
        els.statusMsg.hidden = false;
        return;
      }

      setBusy(true, "Opening Bluetooth chooser — select 'LE-GO blu'…");
      try {
        bleDevice = await navigator.bluetooth.requestDevice({
          filters: [
            { namePrefix: "LE-GO" },
            { namePrefix: "GO blu" },
            { namePrefix: "iFi" },
            { services: [GAIA_SERVICE_UUID] },
          ],
          optionalServices: [GAIA_SERVICE_UUID],
        });

        els.statusMsg.textContent = `Connecting to ${bleDevice.name || "LE-GO blu"}…`;
        const server = await bleDevice.gatt.connect();
        const service = await server.getPrimaryService(GAIA_SERVICE_UUID);
        cmdChar = await service.getCharacteristic(GAIA_COMMAND_UUID);
        respChar = await service.getCharacteristic(GAIA_RESPONSE_UUID);

        respChar.addEventListener("characteristicvaluechanged", onNotify);
        await respChar.startNotifications();

        const results = [];
        for (let i = 0; i < SAFE_PROBES.length; i++) {
          const spec = SAFE_PROBES[i];
          els.statusMsg.textContent = `Probing (${i + 1}/${SAFE_PROBES.length}): ${spec.label}…`;
          const pkt = encodePacket(spec.vendor, spec.cmd, spec.payload);
          const entry = {
            key: spec.key,
            label: spec.label,
            protocol: spec.protocol,
            tx_hex: toHex(pkt),
            setter_command_id: spec.setter || null,
            reply: null,
          };
          try {
            const raw = await sendAndWait(pkt, 1100);
            entry.reply = decodePacket(raw, spec.protocol);
          } catch (err) {
            entry.reply = {
              valid: false,
              ok: false,
              status: err.message === "TIMEOUT" ? "TIMEOUT" : `ERROR: ${err.message}`,
            };
          }
          results.push(entry);
          await new Promise((r) => setTimeout(r, 50));
        }

        const report = summarizeReport(bleDevice.name || "LE-GO blu", bleDevice.id || "Web Bluetooth", results);
        renderReport(report);

        // Save report to backend so it persists and syncs across phone + Linux PC
        try {
          const saved = await api("/api/ifi/gaia/report", {
            method: "POST",
            body: JSON.stringify({ report }),
          });
          if (saved.state) onStateUpdate(saved.state);
        } catch {
          // Non-fatal; report is already rendered locally
        }

        showToast(
          report.summary.supported_count > 0
            ? `LE-GO blu probed — ${report.summary.supported_count} GAIA command(s) unlocked!`
            : `LE-GO blu probed (${report.summary.responded_count} replies received).`
        );
      } catch (err) {
        if (err && err.name === "NotFoundError") {
          els.statusMsg.textContent = "Bluetooth chooser cancelled.";
        } else {
          els.statusMsg.textContent = `BLE probe error: ${err.message}`;
          showToast(err.message);
        }
        els.statusMsg.hidden = false;
      } finally {
        setBusy(false);
      }
    }

    async function runLinuxHostProbe() {
      if (busy) return;
      setBusy(true, "Scanning for LE-GO blu (5C:FE:2C:AE:0F:DE) from Linux PC…");
      try {
        const res = await api("/api/ifi/gaia/probe", {
          method: "POST",
          body: JSON.stringify({}),
        });
        if (res.report) renderReport(res.report);
        if (res.state) onStateUpdate(res.state);
        showToast("Linux BLE GAIA probe complete");
      } catch (err) {
        els.statusMsg.textContent = err.message;
        els.statusMsg.hidden = false;
        showToast(err.message);
      } finally {
        setBusy(false);
      }
    }

    els.webBleBtn.addEventListener("click", runWebBluetoothProbe);
    els.linuxBleBtn.addEventListener("click", runLinuxHostProbe);

    els.copyReportBtn.addEventListener("click", async () => {
      if (!currentReport) return;
      try {
        await navigator.clipboard.writeText(JSON.stringify(currentReport, null, 2));
        showToast("GAIA probe report JSON copied");
      } catch {
        showToast("Could not copy automatically");
      }
    });

    els.capsList.addEventListener("click", async (e) => {
      const btn = e.target.closest(".gaia-toggle-btn");
      if (!btn || !cmdChar) return;
      const setter = parseInt(btn.dataset.setter, 16);
      const nextVal = parseInt(btn.dataset.next, 10);
      const key = btn.dataset.key;
      try {
        const pkt = encodePacket(0x000a, setter, [nextVal]);
        const raw = await sendAndWait(pkt, 1200);
        const reply = decodePacket(raw, "v2");
        if (reply.ok) {
          if (currentReport?.summary?.capabilities?.[key]) {
            currentReport.summary.capabilities[key].current.enabled = Boolean(nextVal);
            renderReport(currentReport);
          }
          showToast(`Updated hardware setting (${nextVal ? "ON" : "OFF"})`);
        } else {
          showToast(`Hardware rejected toggle: ${reply.status}`);
        }
      } catch (err) {
        showToast(`BLE write error: ${err.message}`);
      }
    });

    function render(ifi) {
      if (!ifi) return;
      if (ifi.gaia_report && !busy) {
        renderReport(ifi.gaia_report);
      }
      if (els.linuxBleBtn && ifi.bleak_available === false) {
        els.linuxBleBtn.title = "Install Python bleak (`pip install bleak`) on Linux PC to enable host-side BLE probing";
      }
    }

    return { render };
  }

  window.createGaiaController = createGaiaController;
})();
