(() => {
  "use strict";

  const state = {
    authenticated: false,
    data: null,
    pollTimer: null,
    volumeDebounce: null,
    toastTimer: null,
  };

  const els = {
    authScreen: document.getElementById("auth-screen"),
    authHubTitle: document.getElementById("auth-hub-title"),
    pinForm: document.getElementById("pin-form"),
    pinInput: document.getElementById("pin-input"),
    authError: document.getElementById("auth-error"),
    demoPinHint: document.getElementById("demo-pin-hint"),

    consoleApp: document.getElementById("console-app"),
    hubName: document.getElementById("hub-name"),
    adapterLed: document.getElementById("adapter-led"),
    adapterStatusText: document.getElementById("adapter-status-text"),
    modeTag: document.getElementById("mode-tag"),
    refreshBtn: document.getElementById("refresh-btn"),
    settingsOpenBtn: document.getElementById("settings-open-btn"),
    logoutBtn: document.getElementById("logout-btn"),
    navBouncerBtn: document.getElementById("nav-bouncer-btn"),
    navJukeboxBtn: document.getElementById("nav-jukebox-btn"),
    navStudioBtn: document.getElementById("nav-studio-btn"),
    navEqBtn: document.getElementById("nav-eq-btn"),
    navAnalyzerBtn: document.getElementById("nav-analyzer-btn"),
    bouncerView: document.getElementById("bouncer-view"),
    jukeboxView: document.getElementById("jukebox-view"),
    studioView: document.getElementById("studio-view"),
    eqView: document.getElementById("eq-view"),
    analyzerView: document.getElementById("analyzer-view"),

    activeStreamSummary: document.getElementById("active-stream-summary"),
    guestCountIndicator: document.getElementById("guest-count-indicator"),
    takeoverBtn: document.getElementById("takeover-btn"),
    hostLockToggle: document.getElementById("host-lock-toggle"),
    hostLockDesc: document.getElementById("host-lock-desc"),
    bumpAllBtn: document.getElementById("bump-all-btn"),
    pairingBtn: document.getElementById("pairing-btn"),
    pairingBtnLabel: document.getElementById("pairing-btn-label"),
    demoHijackBtn: document.getElementById("demo-hijack-btn"),

    guestDevicesList: document.getElementById("guest-devices-list"),
    protectedDevicesList: document.getElementById("protected-devices-list"),

    sinkSelect: document.getElementById("sink-select"),
    volumeSlider: document.getElementById("volume-slider"),
    volumeReadout: document.getElementById("volume-readout"),
    muteBtn: document.getElementById("mute-btn"),
    trackTitle: document.getElementById("track-title"),
    trackArtist: document.getElementById("track-artist"),
    mediaPrevBtn: document.getElementById("media-prev-btn"),
    mediaPlayBtn: document.getElementById("media-play-btn"),
    mediaPlayIcon: document.getElementById("media-play-icon"),
    mediaNextBtn: document.getElementById("media-next-btn"),

    eventList: document.getElementById("event-list"),
    lanUrlDisplay: document.getElementById("lan-url-display"),

    settingsDialog: document.getElementById("settings-dialog"),
    settingsCloseBtn: document.getElementById("settings-close-btn"),
    settingsForm: document.getElementById("settings-form"),
    settingHubName: document.getElementById("setting-hub-name"),
    settingPreferredVip: document.getElementById("setting-preferred-vip"),
    settingMaxVol: document.getElementById("setting-max-vol"),
    settingBlockOnTakeover: document.getElementById("setting-block-on-takeover"),
    settingResumeLocal: document.getElementById("setting-resume-local"),
    changePinForm: document.getElementById("change-pin-form"),
    currentPinInput: document.getElementById("current-pin-input"),
    newPinInput: document.getElementById("new-pin-input"),
    pinChangeMsg: document.getElementById("pin-change-msg"),

    toast: document.getElementById("toast"),
  };

  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 3200);
  }

  async function api(path, options = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {}),
      },
      ...options,
    });
    const payload = await res.json().catch(() => ({}));
    if (res.status === 401 && path !== "/api/auth/login") {
      setLockedView();
      throw new Error("Session expired — please unlock with Host PIN.");
    }
    if (!res.ok) {
      throw new Error(payload.error || `Request failed (${res.status})`);
    }
    return payload;
  }

  function setLockedView() {
    state.authenticated = false;
    clearInterval(state.pollTimer);
    state.pollTimer = null;
    els.consoleApp.hidden = true;
    els.authScreen.hidden = false;
    els.pinInput.value = "";
    els.pinInput.focus();
  }

  function setUnlockedView() {
    state.authenticated = true;
    els.authScreen.hidden = true;
    els.consoleApp.hidden = false;
    startPolling();
  }

  function startPolling() {
    clearInterval(state.pollTimer);
    state.pollTimer = setInterval(() => {
      if (state.authenticated && !document.hidden) {
        fetchState().catch(() => {});
      }
    }, 3000);
  }

  async function init() {
    try {
      const auth = await api("/api/auth/status");
      if (auth.hub_name) {
        els.authHubTitle.textContent = auth.hub_name;
      }
      if (auth.demo) {
        els.demoPinHint.hidden = false;
      }
      if (auth.authenticated) {
        setUnlockedView();
        await fetchState();
      } else {
        setLockedView();
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  async function fetchState() {
    const data = await api("/api/state");
    render(data);
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatTime(iso) {
    try {
      const d = new Date(iso);
      return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch {
      return "";
    }
  }

  function render(data) {
    state.data = data;
    const { adapter, devices, audio, settings, events, mode, lan_ip } = data;

    // Header
    els.hubName.textContent = settings.hub_name || "Living Room Hi-Fi";
    els.modeTag.hidden = !mode.demo;
    els.demoHijackBtn.hidden = !mode.demo;

    if (!adapter.available) {
      els.adapterLed.className = "led led-off";
      els.adapterStatusText.textContent = "Bluetooth adapter unavailable";
    } else if (settings.host_lock) {
      els.adapterLed.className = "led led-warn";
      els.adapterStatusText.textContent = `Host Lock ON · ${adapter.alias}`;
    } else {
      els.adapterLed.className = "led led-ok";
      els.adapterStatusText.textContent = `Hub ready · ${adapter.alias}`;
    }

    // Guest summary & Host Lock
    const connectedGuests = devices.filter((d) => d.role === "guest" && d.connected);
    const connectedVips = devices.filter((d) => d.role === "vip" && d.connected);

    if (connectedGuests.length > 0) {
      const names = connectedGuests.map((d) => d.name).join(", ");
      els.activeStreamSummary.textContent = `Guest currently connected: ${names}`;
      els.guestCountIndicator.textContent = `${connectedGuests.length} guest${connectedGuests.length > 1 ? "s" : ""} live`;
      els.guestCountIndicator.className = "status-readout has-guests";
    } else if (settings.host_lock) {
      els.activeStreamSummary.textContent =
        connectedVips.length > 0
          ? `You have the speakers (${connectedVips.map((d) => d.name).join(", ")})`
          : "Guests locked out — ready for your music";
      els.guestCountIndicator.textContent = "HOST LOCKED";
      els.guestCountIndicator.className = "status-readout locked";
    } else {
      els.activeStreamSummary.textContent =
        connectedVips.length > 0
          ? `Connected: ${connectedVips.map((d) => d.name).join(", ")}`
          : "No guests connected — clear for takeover";
      els.guestCountIndicator.textContent = "0 guests live";
      els.guestCountIndicator.className = "status-readout";
    }

    els.hostLockToggle.checked = Boolean(settings.host_lock);
    els.hostLockDesc.textContent = settings.host_lock
      ? "Active — guest reconnects are bounced immediately"
      : "Off — guests can reconnect freely";

    // Pairing button
    if (adapter.discoverable) {
      const rem = adapter.pairing_remaining > 0 ? ` (${adapter.pairing_remaining}s)` : "";
      els.pairingBtnLabel.textContent = `Close Pairing Window${rem}`;
      els.pairingBtn.classList.add("active-pairing");
    } else {
      els.pairingBtnLabel.textContent = "Open Guest Pairing (60s)";
      els.pairingBtn.classList.remove("active-pairing");
    }

    // Devices lists
    const guests = devices.filter((d) => d.role === "guest");
    const protectedDevs = devices.filter((d) => d.role !== "guest");
    renderDeviceList(els.guestDevicesList, guests, "No guest devices paired yet.");
    renderDeviceList(els.protectedDevicesList, protectedDevs, "Mark your phone, HiBy R4, or DAC as VIP/Output.");

    // Audio sinks & volume
    renderAudio(audio, settings);

    // DSP Equalizer & iFi Studio
    if (eqController && data.eq) {
      eqController.render(data.eq);
    }
    if (studioController) {
      studioController.render(data.ifi, data.eq, data.analyzer);
    }
    if (gaiaController) {
      gaiaController.render(data.ifi);
    }
    if (jukeboxHostController) {
      jukeboxHostController.render(data.jukebox);
    }

    // LAN info & Activity feed
    const port = window.location.port ? `:${window.location.port}` : "";
    els.lanUrlDisplay.textContent = `Wi-Fi Remote: http://${lan_ip}${port}`;
    renderEvents(events);
  }

  function renderDeviceList(container, list, emptyText) {
    if (!list.length) {
      container.innerHTML = `<div class="empty-state">${escapeHtml(emptyText)}</div>`;
      return;
    }

    container.innerHTML = list
      .map((dev) => {
        const ledClass = dev.connected ? "led-ok" : "led-off";
        const roleBadge =
          dev.role === "vip"
            ? `<span class="role-badge role-vip">VIP</span>`
            : dev.role === "output"
              ? `<span class="role-badge role-output">DAC OUTPUT</span>`
              : `<span class="role-badge role-guest">GUEST</span>`;
        const blockedBadge = dev.blocked ? `<span class="role-badge role-blocked">BLOCKED</span>` : "";
        const batt = dev.battery != null ? ` · ${dev.battery}%` : "";
        const connLabel = dev.connected ? "Connected" : "Idle";

        const actions = [];
        if (dev.role === "guest") {
          if (dev.connected) {
            actions.push(
              `<button type="button" class="btn btn-xs btn-danger-outline" data-action="disconnect" data-mac="${dev.mac}">Bump</button>`
            );
          }
          actions.push(
            dev.blocked
              ? `<button type="button" class="btn btn-xs btn-secondary" data-action="unblock" data-mac="${dev.mac}">Unblock</button>`
              : `<button type="button" class="btn btn-xs btn-subtle" data-action="block" data-mac="${dev.mac}">Block</button>`
          );
          actions.push(
            `<button type="button" class="btn btn-xs btn-subtle" data-action="make-vip" data-mac="${dev.mac}" title="Protect this device from bumps">Make VIP</button>`
          );
        } else {
          if (dev.connected) {
            actions.push(
              `<button type="button" class="btn btn-xs btn-subtle" data-action="disconnect" data-mac="${dev.mac}">Disconnect</button>`
            );
          } else {
            actions.push(
              `<button type="button" class="btn btn-xs btn-secondary" data-action="connect" data-mac="${dev.mac}">Connect</button>`
            );
          }
          actions.push(
            `<button type="button" class="btn btn-xs btn-subtle" data-action="make-guest" data-mac="${dev.mac}">Demote</button>`
          );
        }

        return `
          <div class="device-row ${dev.connected ? "connected" : ""}">
            <div class="device-info">
              <span class="led ${ledClass}" aria-hidden="true"></span>
              <div class="device-name-wrap">
                <div class="device-name">
                  <span>${escapeHtml(dev.name)}</span>
                  ${roleBadge}
                  ${blockedBadge}
                </div>
                <div class="device-sub">${escapeHtml(connLabel)} · ${escapeHtml(dev.mac)}${escapeHtml(batt)}</div>
              </div>
            </div>
            <div class="device-actions">${actions.join("")}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderAudio(audio, settings) {
    const maxVol = settings.max_volume || 100;
    els.volumeSlider.max = String(maxVol);

    // Update sink dropdown only if options changed to avoid interrupting open select menus
    const currentKey = audio.sinks.map((s) => `${s.name}:${s.is_default}`).join("|");
    if (els.sinkSelect.dataset.key !== currentKey) {
      els.sinkSelect.dataset.key = currentKey;
      if (!audio.sinks.length) {
        els.sinkSelect.innerHTML = `<option value="">No PipeWire / PulseAudio sinks detected</option>`;
      } else {
        els.sinkSelect.innerHTML = audio.sinks
          .map((s) => {
            const tag = s.transport === "usb" ? "[USB] " : s.transport === "bluetooth" ? "[BT] " : "";
            return `<option value="${escapeHtml(s.name)}" ${s.is_default ? "selected" : ""}>${escapeHtml(
              tag + s.description
            )}</option>`;
          })
          .join("");
      }
    }

    if (document.activeElement !== els.volumeSlider) {
      els.volumeSlider.value = String(audio.volume);
    }
    els.volumeReadout.textContent = audio.muted ? "MUTED" : `${audio.volume}%`;
    els.muteBtn.classList.toggle("is-muted", Boolean(audio.muted));
    els.muteBtn.setAttribute("aria-pressed", String(Boolean(audio.muted)));
    els.muteBtn.textContent = audio.muted ? "Unmute" : "Mute";

    const np = audio.now_playing || {};
    if (np.title) {
      els.trackTitle.textContent = np.title;
      els.trackArtist.textContent = [np.artist, np.player, np.status].filter(Boolean).join(" · ");
    } else {
      els.trackTitle.textContent = np.status === "Playing" ? "Playing on Linux PC" : "No local player active";
      els.trackArtist.textContent = np.available ? "Linux PC media transport ready" : "Install playerctl for transport controls";
    }

    const isPlaying = np.status === "Playing";
    els.mediaPlayIcon.innerHTML = isPlaying
      ? `<path d="M6 5h4v14H6zm8 0h4v14h-4z"/>`
      : `<path d="M8 5v14l11-7z"/>`;
  }

  function renderEvents(events) {
    if (!events || !events.length) {
      els.eventList.innerHTML = `<li class="event-item"><span>No activity logged yet.</span></li>`;
      return;
    }
    els.eventList.innerHTML = events
      .slice(0, 15)
      .map(
        (ev) => `
        <li class="event-item level-${escapeHtml(ev.level || "info")}">
          <span class="event-time">${escapeHtml(formatTime(ev.ts))}</span>
          <span>${escapeHtml(ev.message)}</span>
        </li>
      `
      )
      .join("");
  }

  function populateSettingsDialog() {
    if (!state.data) return;
    const { settings, devices } = state.data;
    els.settingHubName.value = settings.hub_name || "";
    els.settingMaxVol.value = String(settings.max_volume || 100);
    els.settingBlockOnTakeover.checked = Boolean(settings.block_on_takeover);
    els.settingResumeLocal.checked = Boolean(settings.resume_local_on_takeover);

    const vips = devices.filter((d) => d.role === "vip");
    els.settingPreferredVip.innerHTML =
      `<option value="">None (play from Linux PC / wired HiBy R4)</option>` +
      vips
        .map(
          (d) =>
            `<option value="${escapeHtml(d.mac)}" ${
              settings.preferred_vip_mac === d.mac ? "selected" : ""
            }>${escapeHtml(d.name)} (${escapeHtml(d.mac)})</option>`
        )
        .join("");
    els.pinChangeMsg.hidden = true;
    els.currentPinInput.value = "";
    els.newPinInput.value = "";
  }

  // Event Listeners
  els.pinForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.authError.hidden = true;
    try {
      await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ pin: els.pinInput.value }),
      });
      setUnlockedView();
      await fetchState();
      showToast("Console unlocked");
    } catch (err) {
      els.authError.textContent = err.message;
      els.authError.hidden = false;
      els.pinInput.select();
    }
  });

  els.logoutBtn.addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" }).catch(() => {});
    setLockedView();
    showToast("Console locked");
  });

  els.refreshBtn.addEventListener("click", () => {
    fetchState().then(() => showToast("Refreshed")).catch((err) => showToast(err.message));
  });

  els.takeoverBtn.addEventListener("click", async () => {
    els.takeoverBtn.disabled = true;
    try {
      const res = await api("/api/takeover", {
        method: "POST",
        body: JSON.stringify({ engage_lock: true, connect_vip: true }),
      });
      render(res.state);
      const count = res.result.kicked.length;
      showToast(
        count > 0
          ? `Takeover complete — bumped ${count} guest${count > 1 ? "s" : ""} & locked speakers`
          : "Speakers locked to Host"
      );
    } catch (err) {
      showToast(err.message);
    } finally {
      els.takeoverBtn.disabled = false;
    }
  });

  els.bumpAllBtn.addEventListener("click", async () => {
    try {
      const res = await api("/api/bump-all", {
        method: "POST",
        body: JSON.stringify({ block: false }),
      });
      render(res.state);
      showToast(
        res.kicked.length > 0
          ? `Bumped ${res.kicked.map((k) => k.name).join(", ")}`
          : "No guests currently connected"
      );
    } catch (err) {
      showToast(err.message);
    }
  });

  els.hostLockToggle.addEventListener("change", async () => {
    const locked = els.hostLockToggle.checked;
    try {
      const res = await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({ host_lock: locked }),
      });
      render(res.state);
      showToast(locked ? "Host Lock ON — guests will be auto-bounced" : "Host Lock OFF");
    } catch (err) {
      els.hostLockToggle.checked = !locked;
      showToast(err.message);
    }
  });

  els.pairingBtn.addEventListener("click", async () => {
    const isOpen = Boolean(state.data?.adapter?.discoverable);
    try {
      const res = await api("/api/pairing", {
        method: "POST",
        body: JSON.stringify({ enabled: !isOpen, timeout_sec: 60 }),
      });
      render(res.state);
      showToast(!isOpen ? "Pairing open for 60 seconds" : "Pairing closed");
    } catch (err) {
      showToast(err.message);
    }
  });

  els.demoHijackBtn.addEventListener("click", async () => {
    try {
      const res = await api("/api/demo/simulate-guest", {
        method: "POST",
        body: JSON.stringify({ mac: "DC:56:E7:44:2B:90" }),
      });
      render(res.state);
      showToast(
        state.data?.settings?.host_lock
          ? "Maya's Pixel tried to connect — Host Lock bounced it!"
          : "Maya's Pixel 10 connected to hub"
      );
    } catch (err) {
      showToast(err.message);
    }
  });

  document.querySelector(".devices-panel").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const action = btn.dataset.action;
    const mac = btn.dataset.mac;
    btn.disabled = true;
    try {
      let res;
      if (action === "disconnect") {
        res = await api("/api/device/disconnect", { method: "POST", body: JSON.stringify({ mac }) });
        showToast("Device bumped");
      } else if (action === "connect") {
        res = await api("/api/device/connect", { method: "POST", body: JSON.stringify({ mac }) });
        showToast(res.ok ? "Device connected" : "Could not connect device");
      } else if (action === "block") {
        res = await api("/api/device/block", { method: "POST", body: JSON.stringify({ mac, blocked: true }) });
        showToast("Guest blocked from reconnecting");
      } else if (action === "unblock") {
        res = await api("/api/device/block", { method: "POST", body: JSON.stringify({ mac, blocked: false }) });
        showToast("Guest unblocked");
      } else if (action === "make-vip") {
        res = await api("/api/device/role", { method: "POST", body: JSON.stringify({ mac, role: "vip" }) });
        showToast("Marked as VIP (protected)");
      } else if (action === "make-guest") {
        res = await api("/api/device/role", { method: "POST", body: JSON.stringify({ mac, role: "guest" }) });
        showToast("Moved to Guest list");
      }
      if (res?.state) render(res.state);
    } catch (err) {
      showToast(err.message);
    } finally {
      btn.disabled = false;
    }
  });

  els.sinkSelect.addEventListener("change", async () => {
    const sink = els.sinkSelect.value;
    if (!sink) return;
    try {
      const res = await api("/api/audio/sink", {
        method: "POST",
        body: JSON.stringify({ sink, save_preferred: true }),
      });
      render(res.state);
      showToast("Switched active DAC output");
    } catch (err) {
      showToast(err.message);
    }
  });

  els.volumeSlider.addEventListener("input", () => {
    const val = Number(els.volumeSlider.value);
    els.volumeReadout.textContent = `${val}%`;
    clearTimeout(state.volumeDebounce);
    state.volumeDebounce = setTimeout(async () => {
      try {
        const res = await api("/api/audio/volume", {
          method: "POST",
          body: JSON.stringify({ volume: val }),
        });
        render(res.state);
      } catch (err) {
        showToast(err.message);
      }
    }, 90);
  });

  els.muteBtn.addEventListener("click", async () => {
    const nextMuted = !Boolean(state.data?.audio?.muted);
    try {
      const res = await api("/api/audio/mute", {
        method: "POST",
        body: JSON.stringify({ muted: nextMuted }),
      });
      render(res.state);
    } catch (err) {
      showToast(err.message);
    }
  });

  els.mediaPrevBtn.addEventListener("click", () => sendMedia("previous"));
  els.mediaPlayBtn.addEventListener("click", () => sendMedia("play-pause"));
  els.mediaNextBtn.addEventListener("click", () => sendMedia("next"));

  async function sendMedia(action) {
    try {
      const res = await api("/api/audio/media", {
        method: "POST",
        body: JSON.stringify({ action }),
      });
      render(res.state);
    } catch (err) {
      showToast(err.message);
    }
  }

  // Settings Modal
  els.settingsOpenBtn.addEventListener("click", () => {
    populateSettingsDialog();
    els.settingsDialog.showModal();
  });

  els.settingsCloseBtn.addEventListener("click", () => {
    els.settingsDialog.close();
  });

  els.settingsForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          hub_name: els.settingHubName.value,
          preferred_vip_mac: els.settingPreferredVip.value,
          max_volume: Number(els.settingMaxVol.value),
          block_on_takeover: els.settingBlockOnTakeover.checked,
          resume_local_on_takeover: els.settingResumeLocal.checked,
        }),
      });
      render(res.state);
      els.settingsDialog.close();
      showToast("Settings saved");
    } catch (err) {
      showToast(err.message);
    }
  });

  els.changePinForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    els.pinChangeMsg.hidden = true;
    try {
      await api("/api/auth/change-pin", {
        method: "POST",
        body: JSON.stringify({
          current_pin: els.currentPinInput.value,
          new_pin: els.newPinInput.value,
        }),
      });
      els.currentPinInput.value = "";
      els.newPinInput.value = "";
      els.pinChangeMsg.textContent = "Host PIN updated successfully.";
      els.pinChangeMsg.hidden = false;
      showToast("Host PIN updated");
    } catch (err) {
      els.pinChangeMsg.textContent = err.message;
      els.pinChangeMsg.hidden = false;
    }
  });

  const eqController =
    typeof window.createEQController === "function"
      ? window.createEQController({
          api,
          showToast,
          onStateUpdate: render,
        })
      : null;

  const studioController =
    typeof window.createStudioController === "function"
      ? window.createStudioController({
          api,
          showToast,
          onStateUpdate: render,
        })
      : null;

  const gaiaController =
    typeof window.createGaiaController === "function"
      ? window.createGaiaController({
          api,
          showToast,
          onStateUpdate: render,
        })
      : null;

  const jukeboxHostController =
    typeof window.createJukeboxHostController === "function"
      ? window.createJukeboxHostController({
          api,
          showToast,
          onStateUpdate: render,
        })
      : null;

  function setActiveTab(tab) {
    const tabs = {
      bouncer: [els.navBouncerBtn, els.bouncerView],
      jukebox: [els.navJukeboxBtn, els.jukeboxView],
      studio: [els.navStudioBtn, els.studioView],
      eq: [els.navEqBtn, els.eqView],
      analyzer: [els.navAnalyzerBtn, els.analyzerView],
    };
    Object.entries(tabs).forEach(([key, [btn, view]]) => {
      const active = key === tab;
      if (btn) btn.classList.toggle("active", active);
      if (view) view.hidden = !active;
    });
    if (tab === "eq" && eqController) {
      requestAnimationFrame(() => eqController.drawGraph());
    } else if (tab === "analyzer" && studioController) {
      requestAnimationFrame(() => studioController.redraw());
    }
  }

  els.navBouncerBtn.addEventListener("click", () => setActiveTab("bouncer"));
  if (els.navJukeboxBtn) els.navJukeboxBtn.addEventListener("click", () => setActiveTab("jukebox"));
  els.navStudioBtn.addEventListener("click", () => setActiveTab("studio"));
  els.navEqBtn.addEventListener("click", () => setActiveTab("eq"));
  els.navAnalyzerBtn.addEventListener("click", () => setActiveTab("analyzer"));

  init();
})();
