/* Sandboxed TouchTunes Guest Kiosk controller for BT Bouncer (/jukebox) */
(() => {
  "use strict";

  const USER_COLORS = [
    ["#e3a76d", "rgba(227, 167, 109, 0.16)"],
    ["#6cc3a4", "rgba(108, 195, 164, 0.16)"],
    ["#8ab4f8", "rgba(138, 180, 248, 0.16)"],
    ["#f28b82", "rgba(242, 139, 130, 0.16)"],
    ["#c58af9", "rgba(197, 138, 249, 0.16)"],
    ["#fdd663", "rgba(253, 214, 99, 0.16)"],
  ];

  const state = { data: null, tracks: [], artists: [], selectedArtist: "", query: "", lastQrUrl: "", toastTimer: null, searchTimer: null };

  const els = {
    title: document.getElementById("jukebox-title"),
    subtitle: document.getElementById("library-subtitle"),
    turnRulePill: document.getElementById("turn-rule-pill"),
    npArtFallback: document.getElementById("np-art-fallback"),
    npArtImg: document.getElementById("np-art-img"),
    npStatusPill: document.getElementById("np-status-pill"),
    npQualityPill: document.getElementById("np-quality-pill"),
    npTurnPill: document.getElementById("np-turn-pill"),
    npTitle: document.getElementById("np-title"),
    npArtist: document.getElementById("np-artist"),
    npProgressFill: document.getElementById("np-progress-fill"),
    npElapsed: document.getElementById("np-elapsed"),
    npDuration: document.getElementById("np-duration"),
    qrContainer: document.getElementById("qr-container"),
    kioskUrlText: document.getElementById("kiosk-url-text"),
    guestNameInput: document.getElementById("guest-name-input"),
    searchInput: document.getElementById("search-input"),
    clearSearchBtn: document.getElementById("clear-search-btn"),
    artistChips: document.getElementById("artist-chips"),
    catalogCount: document.getElementById("catalog-count"),
    frozenBanner: document.getElementById("frozen-banner"),
    trackList: document.getElementById("track-list"),
    missingCard: document.getElementById("missing-card"),
    missingQueryLabel: document.getElementById("missing-query-label"),
    requestMissingBtn: document.getElementById("request-missing-btn"),
    turnSummary: document.getElementById("turn-summary"),
    participantsStrip: document.getElementById("participants-strip"),
    queueList: document.getElementById("queue-list"),
    historyList: document.getElementById("history-list"),
    toast: document.getElementById("toast"),
  };

  function esc(str) {
    return String(str ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function fmtTime(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }
  function userColor(name) {
    let h = 0;
    const str = String(name || "Guest").toLowerCase();
    for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
    return USER_COLORS[h % USER_COLORS.length];
  }
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.hidden = false;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => { els.toast.hidden = true; }, 3200);
  }
  async function api(path, options = {}) {
    const res = await fetch(path, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(payload.error || `Request failed (${res.status})`);
    return payload;
  }

  async function refreshState() {
    const jb = await api("/api/jukebox/state");
    renderState(jb);
  }

  async function refreshLibrary() {
    const p = new URLSearchParams();
    if (state.query) p.set("q", state.query);
    if (state.selectedArtist) p.set("artist", state.selectedArtist);
    p.set("limit", "100");
    const res = await api(`/api/jukebox/library?${p.toString()}`);
    state.tracks = res.tracks || [];
    state.artists = res.artists || [];
    renderArtists();
    renderCatalog();
  }

  function renderState(jb) {
    const prevTotal = state.data?.library?.total_tracks;
    state.data = jb;
    const s = jb.settings || {};
    const lib = jb.library || {};
    const pl = jb.player || {};

    els.title.textContent = s.jukebox_name || "Latveria TouchTunes Jukebox";
    els.subtitle.textContent = `${lib.total_tracks || 0} tracks · ${lib.hires_tracks || 0} Hi-Res · PipeWire DSP → iFi GO blu`;
    els.turnRulePill.textContent = `${jb.songs_per_turn || 2} songs / turn`;
    els.frozenBanner.hidden = !s.guest_queue_frozen;

    if (jb.kiosk_url && jb.kiosk_url !== state.lastQrUrl) {
      state.lastQrUrl = jb.kiosk_url;
      els.kioskUrlText.textContent = jb.kiosk_url;
      if (typeof window.renderDoomBoxQR === "function") {
        els.qrContainer.innerHTML = window.renderDoomBoxQR(jb.kiosk_url);
      }
    }

    const np = jb.now_playing;
    if (np && np.track) {
      const tr = np.track;
      els.npTitle.textContent = tr.title;
      els.npArtist.textContent = `${tr.artist} · ${tr.album}`;
      els.npStatusPill.textContent = pl.paused ? "PAUSED" : "NOW PLAYING";
      els.npStatusPill.className = `pill ${pl.paused ? "warn-pill" : "ok-pill"}`;
      els.npQualityPill.textContent = tr.quality_badge || "AUDIO";
      els.npQualityPill.hidden = false;
      els.npTurnPill.textContent = np.priority
        ? `⚡ Host Priority (${np.requester})`
        : `${np.requester} · Turn ${np.turn_slot || 1}/${jb.songs_per_turn || 2}`;
      els.npTurnPill.hidden = false;
      if (tr.has_art) {
        els.npArtImg.src = `/api/jukebox/art/${encodeURIComponent(tr.track_id)}`;
        els.npArtImg.hidden = false;
        els.npArtFallback.hidden = true;
      } else {
        els.npArtImg.hidden = true;
        els.npArtFallback.hidden = false;
        els.npArtFallback.textContent = (tr.artist || "DB").slice(0, 2).toUpperCase();
      }
    } else {
      els.npTitle.textContent = "Queue a song to start the jukebox";
      els.npArtist.textContent = "Pick any track below — fair round-robin turns apply automatically";
      els.npStatusPill.textContent = "IDLE";
      els.npStatusPill.className = "pill";
      els.npQualityPill.hidden = true;
      els.npTurnPill.hidden = true;
      els.npArtImg.hidden = true;
      els.npArtFallback.hidden = false;
      els.npArtFallback.textContent = "DB";
    }

    const dur = pl.duration_sec || 0;
    const elapsed = pl.elapsed_sec || 0;
    els.npProgressFill.style.width = `${dur > 0 ? Math.min(100, (elapsed / dur) * 100).toFixed(1) : 0}%`;
    els.npElapsed.textContent = fmtTime(elapsed);
    els.npDuration.textContent = fmtTime(dur);

    const parts = jb.participants || [];
    els.participantsStrip.innerHTML = parts
      .map((p) => {
        const [fg, bg] = userColor(p.name);
        return `<span class="pill" style="color:${fg};background:${bg};border-color:${fg}55">${esc(p.name)} (${p.queued_count})${p.is_current_turn ? " ★" : ""}</span>`;
      })
      .join("");

    const q = jb.queue || [];
    els.turnSummary.textContent = q.length ? `${q.length} queued · ${jb.songs_per_turn || 2} songs / guest turn` : "Queue is empty — pick a song!";
    els.queueList.innerHTML = q.length
      ? q
          .map((item, idx) => {
            const [fg, bg] = userColor(item.requester);
            const tag = item.priority ? `⚡ Host Priority` : `${item.requester} · Turn ${item.turn_slot}/${jb.songs_per_turn || 2}`;
            return `
              <div class="queue-row ${item.priority ? "priority-row" : ""}">
                <div class="queue-pos">${idx + 1}</div>
                <div class="queue-meta">
                  <div class="track-title">${esc(item.track.title)}</div>
                  <div class="muted">${esc(item.track.artist)} · ${fmtTime(item.track.duration_sec)}</div>
                  <span class="queue-user-tag" style="color:${fg};background:${bg}">${esc(tag)}</span>
                </div>
              </div>`;
          })
          .join("")
      : `<div class="muted" style="padding:14px 4px;">No upcoming tracks queued yet.</div>`;

    const hist = jb.history || [];
    els.historyList.innerHTML = hist.length
      ? hist.slice(0, 12).map((h) => `<li>${esc(h.played_at)} · <strong>${esc(h.title)}</strong> — ${esc(h.artist)} (${esc(h.requester)})</li>`).join("")
      : `<li>No tracks played yet.</li>`;

    if (prevTotal !== undefined && prevTotal !== lib.total_tracks) refreshLibrary().catch(() => {});
  }

  function renderArtists() {
    const chips = [`<button type="button" class="chip ${!state.selectedArtist ? "active" : ""}" data-artist="">All Artists</button>`];
    for (const a of state.artists.slice(0, 24)) {
      chips.push(`<button type="button" class="chip ${state.selectedArtist === a.artist ? "active" : ""}" data-artist="${esc(a.artist)}">${esc(a.artist)} (${a.count})</button>`);
    }
    els.artistChips.innerHTML = chips.join("");
  }

  function renderCatalog() {
    els.catalogCount.textContent = `${state.tracks.length} track${state.tracks.length === 1 ? "" : "s"} shown`;
    els.trackList.innerHTML = state.tracks.length
      ? state.tracks
          .map(
            (t) => `
            <div class="track-row">
              <div class="track-info">
                <div class="track-title">${esc(t.title)}</div>
                <div class="track-sub">
                  <span>${esc(t.artist)}</span><span>·</span><span>${esc(t.album)}</span>
                  <span class="pill mono">${esc(t.quality_badge)}</span>
                  <span class="mono">${fmtTime(t.duration_sec)}</span>
                </div>
              </div>
              <button type="button" class="btn btn-primary btn-xs queue-add-btn" data-id="${esc(t.track_id)}">+ Queue</button>
            </div>`
          )
          .join("")
      : `<div class="muted" style="padding:18px 6px;">No matching songs in the library yet.</div>`;

    const q = state.query.trim();
    els.missingCard.hidden = q.length < 2;
    if (q.length >= 2) els.missingQueryLabel.textContent = q;
  }

  els.guestNameInput.value = localStorage.getItem("doombox_guest_name") || "";
  els.guestNameInput.addEventListener("input", () => localStorage.setItem("doombox_guest_name", els.guestNameInput.value.trim()));
  els.searchInput.addEventListener("input", () => {
    state.query = els.searchInput.value;
    els.clearSearchBtn.hidden = !state.query;
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => refreshLibrary().catch(() => {}), 140);
  });
  els.clearSearchBtn.addEventListener("click", () => {
    state.query = "";
    els.searchInput.value = "";
    els.clearSearchBtn.hidden = true;
    refreshLibrary().catch(() => {});
  });
  els.artistChips.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    state.selectedArtist = chip.dataset.artist || "";
    refreshLibrary().catch(() => {});
  });
  els.trackList.addEventListener("click", async (e) => {
    const btn = e.target.closest(".queue-add-btn");
    if (!btn) return;
    const requester = (els.guestNameInput.value || "").trim() || "Guest";
    try {
      const res = await api("/api/jukebox/queue", {
        method: "POST",
        body: JSON.stringify({ track_id: btn.dataset.id, requester }),
      });
      renderState(res.jukebox);
      showToast(`Queued for ${requester}!`);
    } catch (err) {
      showToast(err.message);
    }
  });
  els.requestMissingBtn.addEventListener("click", async () => {
    const q = state.query.trim();
    if (!q) return;
    const requester = (els.guestNameInput.value || "").trim() || "Guest";
    try {
      const res = await api("/api/jukebox/request-missing", {
        method: "POST",
        body: JSON.stringify({ requester, query: q }),
      });
      renderState(res.jukebox);
      showToast(`Sent request "${q}" to Host for your next round!`);
    } catch (err) {
      showToast(err.message);
    }
  });

  refreshState().then(refreshLibrary).catch((err) => showToast(err.message));
  setInterval(() => { if (!document.hidden) refreshState().catch(() => {}); }, 2000);
})();
