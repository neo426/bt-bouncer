/* Host Latverian Jukebox Console controller inside BT Bouncer (5th tab) */
(() => {
  "use strict";

  function esc(str) {
    return String(str ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function fmtTime(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  function createJukeboxHostController({ api, showToast, onStateUpdate }) {
    let lastQrUrl = "";

    const els = {
      navBadge: document.getElementById("nav-jb-badge"),
      partyModeBtn: document.getElementById("jb-party-mode-btn"),
      kioskLinkBtn: document.getElementById("jb-open-kiosk-btn"),
      qrBox: document.getElementById("jb-host-qr"),
      kioskUrl: document.getElementById("jb-host-kiosk-url"),
      npTitle: document.getElementById("jb-host-np-title"),
      npMeta: document.getElementById("jb-host-np-meta"),
      pauseBtn: document.getElementById("jb-host-pause-btn"),
      skipBtn: document.getElementById("jb-host-skip-btn"),
      rescanBtn: document.getElementById("jb-host-rescan-btn"),
      clearBtn: document.getElementById("jb-host-clear-btn"),
      sptSelect: document.getElementById("jb-rule-spt"),
      frozenToggle: document.getElementById("jb-rule-frozen"),
      autoqToggle: document.getElementById("jb-rule-autoq"),
      ytToggle: document.getElementById("jb-rule-yt"),
      musicDirInput: document.getElementById("jb-rule-dir"),
      saveDirBtn: document.getElementById("jb-rule-save-btn"),
      demoDropBtn: document.getElementById("jb-demo-drop-btn"),
      inboxList: document.getElementById("jb-host-inbox"),
      queueList: document.getElementById("jb-host-queue"),
    };

    if (!els.partyModeBtn) return { render() {} };

    function render(jb) {
      if (!jb) return;
      const s = jb.settings || {};
      const pl = jb.player || {};
      const lib = jb.library || {};
      const pending = jb.pending_request_count || 0;

      if (els.navBadge) {
        els.navBadge.textContent = String(pending);
        els.navBadge.hidden = pending === 0;
      }

      if (jb.kiosk_url && jb.kiosk_url !== lastQrUrl) {
        lastQrUrl = jb.kiosk_url;
        els.kioskUrl.textContent = jb.kiosk_url;
        if (typeof window.renderDoomBoxQR === "function") {
          els.qrBox.innerHTML = window.renderDoomBoxQR(jb.kiosk_url);
        }
      }

      const np = jb.now_playing;
      if (np && np.track) {
        els.npTitle.textContent = `${np.track.title} — ${np.track.artist}`;
        els.npMeta.textContent = `Queued by ${np.requester} · ${fmtTime(pl.elapsed_sec)} / ${fmtTime(pl.duration_sec)} · ${lib.total_tracks || 0} tracks indexed (${pl.backend || "ready"})`;
      } else {
        els.npTitle.textContent = "Jukebox Idle";
        els.npMeta.textContent = `${lib.total_tracks || 0} tracks indexed in ${lib.music_dir || "~/Music"} · Open Guest Kiosk to queue songs`;
      }
      els.pauseBtn.textContent = pl.paused ? "Resume ▶" : "Pause ❚❚";
      els.sptSelect.value = String(s.songs_per_turn || 2);
      els.frozenToggle.checked = Boolean(s.guest_queue_frozen);
      els.autoqToggle.checked = Boolean(s.auto_queue_fulfilled);
      if (els.ytToggle) els.ytToggle.checked = s.allow_youtube_guests !== false;
      if (document.activeElement !== els.musicDirInput) {
        els.musicDirInput.value = s.music_dir || "";
      }
      els.demoDropBtn.hidden = !jb.demo;

      const reqs = jb.missing_requests || [];
      els.inboxList.innerHTML = reqs.length
        ? reqs
            .map(
              (r) => `
              <div class="gaia-cap-row">
                <div>
                  <div class="enh-title">${esc(r.query)}</div>
                  <div class="muted-text">Requested by ${esc(r.requester)}${r.matched_label ? ` → Matched: ${esc(r.matched_label)}` : ""}</div>
                </div>
                <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                  <button type="button" class="btn btn-subtle btn-xs jb-ff-req" data-q="${esc(r.query)}">🦊 YT Music (Firefox)</button>
                  <button type="button" class="btn btn-secondary btn-xs jb-yt-req" data-rid="${esc(r.request_id)}" data-req="${esc(r.requester)}" data-q="${esc(r.query)}">+ Queue YT</button>
                  <span class="mini-badge ${r.status === "queued" || r.status === "ready" ? "verdict-pass" : "verdict-warn"}">${esc(r.status.toUpperCase())}</span>
                  <button type="button" class="btn btn-subtle btn-xs jb-dismiss-req" data-rid="${esc(r.request_id)}">✕</button>
                </div>
              </div>`
            )
            .join("")
        : `<div class="empty-state">No missing-song requests yet. When guests ask for a song not in your library, it pops up here!</div>`;

      const q = jb.queue || [];
      els.queueList.innerHTML = q.length
        ? q
            .map(
              (item, idx) => `
              <div class="gaia-cap-row">
                <div>
                  <div class="enh-title">${idx + 1}. ${esc(item.track.title)} — ${esc(item.track.artist)}</div>
                  <div class="muted-text">${item.priority ? "⚡ Host Priority" : `${esc(item.requester)} · Turn ${item.turn_slot}/${jb.songs_per_turn || 2}`}</div>
                </div>
                <div style="display:flex;gap:6px;">
                  ${!item.priority ? `<button type="button" class="btn btn-secondary btn-xs jb-promo-btn" data-qid="${esc(item.queue_id)}">⚡ Next</button>` : ""}
                  <button type="button" class="btn btn-danger-outline btn-xs jb-veto-btn" data-qid="${esc(item.queue_id)}">Veto</button>
                </div>
              </div>`
            )
            .join("")
        : `<div class="empty-state">Queue is empty. Share the QR code or open the Guest Kiosk to start turns!</div>`;
    }

    els.partyModeBtn.addEventListener("click", async () => {
      try {
        const res = await api("/api/jukebox/host/party-mode", { method: "POST", body: "{}" });
        if (res.state) onStateUpdate(res.state);
        showToast("Latverian Party Mode ENGAGED — Guests locked off BT, TouchTunes Jukebox OPEN!");
      } catch (err) {
        showToast(err.message);
      }
    });

    els.pauseBtn.addEventListener("click", async () => {
      const res = await api("/api/jukebox/host/pause", { method: "POST", body: "{}" });
      if (res.state) onStateUpdate(res.state);
    });
    els.skipBtn.addEventListener("click", async () => {
      const res = await api("/api/jukebox/host/skip", { method: "POST", body: "{}" });
      if (res.state) onStateUpdate(res.state);
      showToast("Skipped track");
    });
    els.rescanBtn.addEventListener("click", async () => {
      const res = await api("/api/jukebox/host/rescan", { method: "POST", body: "{}" });
      if (res.state) onStateUpdate(res.state);
      showToast(`Library rescanned: ${res.scan?.total || 0} tracks (+${res.scan?.added || 0} new)`);
    });
    els.clearBtn.addEventListener("click", async () => {
      const res = await api("/api/jukebox/host/clear-guests", { method: "POST", body: "{}" });
      if (res.state) onStateUpdate(res.state);
      showToast(`Cleared ${res.removed || 0} guest track(s)`);
    });

    const saveRules = async () => {
      const res = await api("/api/jukebox/host/settings", {
        method: "POST",
        body: JSON.stringify({
          songs_per_turn: Number(els.sptSelect.value),
          guest_queue_frozen: els.frozenToggle.checked,
          auto_queue_fulfilled: els.autoqToggle.checked,
          allow_youtube_guests: els.ytToggle ? els.ytToggle.checked : true,
          music_dir: els.musicDirInput.value.trim(),
        }),
      });
      if (res.state) onStateUpdate(res.state);
      showToast("Jukebox rules updated");
    };
    [els.sptSelect, els.frozenToggle, els.autoqToggle, els.ytToggle].filter(Boolean).forEach((el) => el.addEventListener("change", saveRules));
    els.saveDirBtn.addEventListener("click", saveRules);

    els.demoDropBtn.addEventListener("click", async () => {
      const res = await api("/api/jukebox/host/demo-drop", {
        method: "POST",
        body: JSON.stringify({ artist: "Black Sabbath", title: "War Pigs" }),
      });
      if (res.state) onStateUpdate(res.state);
      showToast("Simulated dropping Black Sabbath — War Pigs into ~/Music!");
    });

    els.inboxList.addEventListener("click", async (e) => {
      const ffBtn = e.target.closest(".jb-ff-req");
      if (ffBtn) {
        try {
          const res = await api("/api/jukebox/host/open-firefox", {
            method: "POST",
            body: JSON.stringify({ query: ffBtn.dataset.q || "" }),
          });
          if (res.state) onStateUpdate(res.state);
          showToast(`Opened "${ffBtn.dataset.q}" in Firefox on Hub!`);
        } catch (err) {
          showToast(err.message);
        }
        return;
      }
      const ytBtn = e.target.closest(".jb-yt-req");
      if (ytBtn) {
        const url = window.prompt(`Paste YouTube or YouTube Music link for "${ytBtn.dataset.q}" (${ytBtn.dataset.req}'s turn):`);
        if (!url) return;
        try {
          const res = await api("/api/jukebox/queue-youtube", {
            method: "POST",
            body: JSON.stringify({
              url: url.trim(),
              requester: ytBtn.dataset.req || "Guest",
              title: ytBtn.dataset.q || "",
              request_id: ytBtn.dataset.rid || "",
            }),
          });
          if (res.jukebox) render(res.jukebox);
          showToast(`Queued YouTube stream for ${ytBtn.dataset.req}!`);
        } catch (err) {
          showToast(err.message);
        }
        return;
      }
      const btn = e.target.closest(".jb-dismiss-req");
      if (!btn) return;
      const res = await api("/api/jukebox/host/dismiss-request", {
        method: "POST",
        body: JSON.stringify({ request_id: btn.dataset.rid }),
      });
      if (res.state) onStateUpdate(res.state);
    });

    els.queueList.addEventListener("click", async (e) => {
      const veto = e.target.closest(".jb-veto-btn");
      const promo = e.target.closest(".jb-promo-btn");
      if (veto) {
        const res = await api("/api/jukebox/host/veto", { method: "POST", body: JSON.stringify({ queue_id: veto.dataset.qid }) });
        if (res.state) onStateUpdate(res.state);
        showToast("Track vetoed");
      } else if (promo) {
        const res = await api("/api/jukebox/host/promote", { method: "POST", body: JSON.stringify({ queue_id: promo.dataset.qid }) });
        if (res.state) onStateUpdate(res.state);
        showToast("Promoted to Play Next");
      }
    });

    return { render };
  }

  window.createJukeboxHostController = createJukeboxHostController;
})();
