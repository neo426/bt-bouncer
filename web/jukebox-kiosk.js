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

  const IS_LOCAL_AUDIO_HOST =
    location.hostname === "127.0.0.1" ||
    location.hostname === "localhost" ||
    location.hostname === "[::1]" ||
    localStorage.getItem("doombox_audio_host") === "1";

  const state = {
    data: null,
    isHost: false,
    audioHost: IS_LOCAL_AUDIO_HOST,
    tracks: [],
    totalMatches: 0,
    hiddenLiveCount: 0,
    artists: [],
    albums: [],
    selectedArtist: "",
    selectedAlbum: "",
    query: "",
    hideLive: true,
    limit: 250,
    lastQrUrl: "",
    toastTimer: null,
    searchTimer: null,
    activeYtQueueId: "",
    activeYtVideoId: "",
    activeYtAlts: [],
    ytPlayer: null,
    ytApiLoading: false,
    ytPendingVideoId: "",
    ytAutoplayCheckTimer: null,
    ytErrored: false,
    ytFallbackOpenedQid: "",
    ytTracks: [],
    ytSearching: false,
    ytLastQuery: "",
    ytSearchTimer: null,
  };

  const els = {
    title: document.getElementById("jukebox-title"),
    subtitle: document.getElementById("library-subtitle"),
    turnRulePill: document.getElementById("turn-rule-pill"),
    hostUnlockBtn: document.getElementById("host-unlock-btn"),
    rescanBtn: document.getElementById("kiosk-rescan-btn"),
    npHostControls: document.getElementById("np-host-controls"),
    pauseBtn: document.getElementById("kiosk-pause-btn"),
    ejectBtn: document.getElementById("kiosk-eject-btn"),
    ytPlayerWrap: document.getElementById("yt-player-wrap"),
    ytPlayerMount: document.getElementById("yt-player-mount"),
    ytFirefoxNowBtn: document.getElementById("yt-firefox-now-btn"),
    ytOpenLink: document.getElementById("yt-open-link"),
    ytAudioNote: document.getElementById("yt-audio-note"),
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
    albumChips: document.getElementById("album-chips"),
    hideLiveToggle: document.getElementById("hide-live-toggle"),
    showAllBtn: document.getElementById("show-all-btn"),
    catalogCount: document.getElementById("catalog-count"),
    frozenBanner: document.getElementById("frozen-banner"),
    trackList: document.getElementById("track-list"),
    missingCard: document.getElementById("missing-card"),
    missingHeading: document.getElementById("missing-heading"),
    ytResultsStatus: document.getElementById("yt-results-status"),
    ytSearchBtn: document.getElementById("yt-search-btn"),
    ytFirefoxSearchBtn: document.getElementById("yt-firefox-search-btn"),
    ytResultsList: document.getElementById("yt-results-list"),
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

  function destroyYouTubePlayer() {
    clearTimeout(state.ytAutoplayCheckTimer);
    if (state.ytPlayer) {
      try { state.ytPlayer.destroy(); } catch (_) {}
      state.ytPlayer = null;
    }
    state.activeYtQueueId = "";
    state.activeYtVideoId = "";
    state.activeYtAlts = [];
    state.ytPendingVideoId = "";
    if (els.ytPlayerMount) els.ytPlayerMount.innerHTML = "";
    if (els.ytPlayerWrap) els.ytPlayerWrap.hidden = true;
  }

  function finishYouTubeTrack(qid) {
    if (!qid) return;
    api("/api/jukebox/youtube-ended", {
      method: "POST",
      body: JSON.stringify({ queue_id: qid }),
    })
      .then((res) => { if (res.jukebox) renderState(res.jukebox); })
      .catch(() => {});
  }

  function ensureYouTubeApiLoaded() {
    if (window.YT && window.YT.Player) return true;
    if (!state.ytApiLoading) {
      state.ytApiLoading = true;
      window.onYouTubeIframeAPIReady = () => {
        if (state.ytPendingVideoId) {
          const vid = state.ytPendingVideoId;
          state.ytPendingVideoId = "";
          mountYouTubePlayer(vid);
        }
      };
      const tag = document.createElement("script");
      tag.src = "https://www.youtube.com/iframe_api";
      document.head.appendChild(tag);
    }
    return false;
  }

  function triggerFirefoxAutoFallback(qid) {
    if (!qid || state.ytFallbackOpenedQid === qid) return;
    state.ytFallbackOpenedQid = qid;
    if (els.ytAudioNote) {
      els.ytAudioNote.textContent = "Label blocked inline embed on all matches — opening automatically on YouTube Music in Firefox…";
    }
    api("/api/jukebox/youtube-fallback-firefox", {
      method: "POST",
      body: JSON.stringify({ queue_id: qid }),
    })
      .then((res) => {
        if (res.jukebox) renderState(res.jukebox);
        if (els.ytAudioNote) {
          els.ytAudioNote.textContent = res.ok
            ? "Playing 1 song in Firefox — Jukebox takes back control automatically when it ends (or hit Eject)."
            : `Could not auto-open Firefox (${res.error || "use YT Music ↗"}).`;
        }
      })
      .catch((err) => {
        if (els.ytAudioNote) {
          els.ytAudioNote.textContent = `Label blocked embeds — click YT Music ↗ (${err.message}).`;
        }
      });
  }

  function scheduleAutoplayCheck(player) {
    clearTimeout(state.ytAutoplayCheckTimer);
    state.ytAutoplayCheckTimer = setTimeout(() => {
      if (state.ytErrored) return;
      try {
        const st = player.getPlayerState();
        if (st === -1 || st === 5) {
          if (els.ytAudioNote) {
            els.ytAudioNote.textContent =
              "Autoplay paused by Firefox — in Firefox Settings → Privacy & Security → Autoplay, choose Allow Audio and Video once.";
          }
        }
      } catch (_) {}
    }, 2800);
  }

  function mountYouTubePlayer(videoId) {
    if (!els.ytPlayerMount) return;
    clearTimeout(state.ytAutoplayCheckTimer);
    state.ytErrored = false;
    if (!ensureYouTubeApiLoaded()) {
      state.ytPendingVideoId = videoId;
      if (els.ytAudioNote) els.ytAudioNote.textContent = "Loading YouTube player…";
      return;
    }
    if (state.ytPlayer) {
      try { state.ytPlayer.destroy(); } catch (_) {}
      state.ytPlayer = null;
    }
    const holder = document.createElement("div");
    holder.id = "yt-iframe-host";
    els.ytPlayerMount.innerHTML = "";
    els.ytPlayerMount.appendChild(holder);
    state.ytPlayer = new window.YT.Player(holder, {
      width: "384",
      height: "216",
      videoId,
      playerVars: {
        autoplay: 1,
        rel: 0,
        playsinline: 1,
        origin: location.origin,
      },
      events: {
        onReady: (ev) => {
          try {
            const ifr = ev.target.getIframe();
            if (ifr) {
              ifr.setAttribute("referrerpolicy", "strict-origin-when-cross-origin");
              ifr.setAttribute("allow", "autoplay; encrypted-media; picture-in-picture; fullscreen");
            }
          } catch (_) {}
          try { ev.target.unMute(); ev.target.setVolume(100); ev.target.playVideo(); } catch (_) {}
          scheduleAutoplayCheck(ev.target);
        },
        onStateChange: (ev) => {
          if (ev.data === window.YT.PlayerState.PLAYING) {
            state.ytErrored = false;
            clearTimeout(state.ytAutoplayCheckTimer);
            if (els.ytAudioNote) els.ytAudioNote.textContent = "Playing YouTube stream → iFi DAC";
          } else if (ev.data === window.YT.PlayerState.ENDED && state.activeYtQueueId) {
            finishYouTubeTrack(state.activeYtQueueId);
          }
        },
        onError: (ev) => {
          state.ytErrored = true;
          clearTimeout(state.ytAutoplayCheckTimer);
          const code = Number(ev?.data || 0);
          if (code === 153) {
            if (els.ytAudioNote) {
              els.ytAudioNote.textContent = "YouTube Error 153 (Referer stripped) — opening in Firefox automatically…";
            }
            triggerFirefoxAutoFallback(state.activeYtQueueId);
            return;
          }
          // Auto-fallback to alternate embeddable video IDs when a label blocks embedding (Error 100/101/150)
          if (state.activeYtAlts.length > 0 && (code === 100 || code === 101 || code === 150)) {
            const nextVid = state.activeYtAlts.shift();
            state.activeYtVideoId = nextVid;
            if (els.ytAudioNote) {
              els.ytAudioNote.textContent = `Label blocked embed (Error ${code}) — trying next studio match (${state.activeYtAlts.length} left)…`;
            }
            mountYouTubePlayer(nextVid);
            return;
          }
          // Every embed candidate was blocked by the record label — auto-open official YouTube Music in Firefox!
          triggerFirefoxAutoFallback(state.activeYtQueueId);
        },
      },
    });
  }

  function syncYouTubePlayback(np, pl) {
    const ytId = np?.track?.youtube_id || "";
    if (!ytId) {
      if (state.activeYtVideoId || state.ytPlayer) destroyYouTubePlayer();
      return;
    }
    if (els.ytPlayerWrap) els.ytPlayerWrap.hidden = false;
    if (els.ytOpenLink) els.ytOpenLink.href = np.track.youtube_url || `https://music.youtube.com/watch?v=${ytId}`;

    if (pl && pl.firefox_handoff) {
      clearTimeout(state.ytAutoplayCheckTimer);
      if (state.ytPlayer) {
        try { state.ytPlayer.destroy(); } catch (_) {}
        state.ytPlayer = null;
      }
      if (els.ytPlayerMount) els.ytPlayerMount.innerHTML = "";
      state.activeYtQueueId = np.queue_id;
      state.activeYtVideoId = ytId;
      state.ytFallbackOpenedQid = np.queue_id;
      if (els.ytAudioNote) {
        els.ytAudioNote.textContent = "Playing 1 song in Firefox — Jukebox automatically closes it & takes back control when it ends (or hit Eject).";
      }
      return;
    }

    if (!state.audioHost) {
      if (els.ytAudioNote) {
        els.ytAudioNote.innerHTML = `Playing on the Hub laptop speakers · <button type="button" id="enable-audio-host-btn" class="btn btn-subtle btn-xs" style="padding:2px 6px;">Play on THIS browser instead</button>`;
        const btn = document.getElementById("enable-audio-host-btn");
        if (btn) {
          btn.onclick = () => {
            localStorage.setItem("doombox_audio_host", "1");
            state.audioHost = true;
            state.activeYtQueueId = "";
            syncYouTubePlayback(np, pl);
          };
        }
      }
      if (els.ytPlayerMount) els.ytPlayerMount.innerHTML = "";
      return;
    }

    if (els.ytAudioNote && !els.ytAudioNote.textContent) {
      els.ytAudioNote.textContent = "Loading YouTube stream → iFi DAC…";
    }
    if (state.activeYtQueueId === np.queue_id && state.activeYtVideoId) {
      if (state.ytPlayer && typeof state.ytPlayer.getPlayerState === "function") {
        try {
          const st = state.ytPlayer.getPlayerState();
          if (pl.paused && st === window.YT.PlayerState.PLAYING) state.ytPlayer.pauseVideo();
          if (!pl.paused && st === window.YT.PlayerState.PAUSED) state.ytPlayer.playVideo();
        } catch (_) {}
      }
      return;
    }

    state.activeYtQueueId = np.queue_id;
    state.activeYtVideoId = ytId;
    state.activeYtAlts = Array.isArray(np.track.alt_video_ids) ? [...np.track.alt_video_ids] : [];
    mountYouTubePlayer(ytId);
  }

  async function refreshState() {
    const jb = await api("/api/jukebox/state");
    renderState(jb);
  }

  async function refreshLibrary() {
    const p = new URLSearchParams();
    if (state.query) p.set("q", state.query);
    if (state.selectedArtist) p.set("artist", state.selectedArtist);
    if (state.selectedAlbum) p.set("album", state.selectedAlbum);
    p.set("hide_live", state.hideLive ? "1" : "0");
    const uncapped = Boolean(state.query.trim() || state.selectedArtist || state.selectedAlbum || state.limit === 0);
    p.set("limit", uncapped ? "0" : String(state.limit));
    const res = await api(`/api/jukebox/library?${p.toString()}`);
    state.tracks = res.tracks || [];
    state.totalMatches = res.total_matches ?? state.tracks.length;
    state.hiddenLiveCount = res.hidden_live_count || 0;
    state.artists = res.artists || [];
    state.albums = res.albums || [];
    renderArtists();
    renderAlbums();
    renderCatalog();
  }

  function renderState(jb) {
    const prevTotal = state.data?.library?.total_tracks;
    state.data = jb;
    const s = jb.settings || {};
    const lib = jb.library || {};
    const pl = jb.player || {};

    els.title.textContent = s.jukebox_name || "Latveria TouchTunes Jukebox";
    const depthInfo = lib.folders_scanned ? ` · ${lib.folders_scanned} folders (depth ${lib.max_depth || 0})` : "";
    els.subtitle.textContent = `${lib.total_tracks || 0} tracks · ${lib.hires_tracks || 0} Hi-Res${depthInfo}`;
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
        els.npArtFallback.textContent = tr.youtube_id ? "YT" : (tr.artist || "DB").slice(0, 2).toUpperCase();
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
    syncYouTubePlayback(np, pl);

    if (els.hostUnlockBtn) {
      els.hostUnlockBtn.textContent = state.isHost ? "🔓 Host Mode (Lock)" : "🔒 Host Controls";
    }
    if (els.rescanBtn) {
      els.rescanBtn.hidden = !state.isHost;
    }
    if (els.ytFirefoxNowBtn) {
      els.ytFirefoxNowBtn.hidden = !(state.isHost && np && np.track && np.track.youtube_id);
    }
    if (els.ytFirefoxSearchBtn) {
      els.ytFirefoxSearchBtn.hidden = !state.isHost;
    }
    if (els.npHostControls) {
      els.npHostControls.hidden = !(state.isHost && np && np.track);
    }
    if (els.pauseBtn) {
      els.pauseBtn.textContent = pl.paused ? "▶ Resume" : "❚❚ Pause";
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
            const hostBtns = state.isHost
              ? `<div style="display:flex;gap:4px;margin-left:auto;align-items:center;flex-shrink:0;">
                   ${!item.priority ? `<button type="button" class="btn btn-subtle btn-xs q-promo-btn" data-qid="${esc(item.queue_id)}" title="Play Next">⚡</button>` : ""}
                   <button type="button" class="btn btn-subtle btn-xs q-del-btn" data-qid="${esc(item.queue_id)}" title="Remove from queue" style="color:#f28b82;border-color:rgba(242,139,130,0.4);">✕</button>
                 </div>`
              : "";
            return `
              <div class="queue-row ${item.priority ? "priority-row" : ""}">
                <div class="queue-pos">${idx + 1}</div>
                <div class="queue-meta">
                  <div class="track-title">${esc(item.track.title)}</div>
                  <div class="muted">${esc(item.track.artist)} · ${fmtTime(item.track.duration_sec)}</div>
                  <span class="queue-user-tag" style="color:${fg};background:${bg}">${esc(tag)}</span>
                </div>
                ${hostBtns}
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
    for (const a of state.artists.slice(0, 60)) {
      chips.push(`<button type="button" class="chip ${state.selectedArtist === a.artist ? "active" : ""}" data-artist="${esc(a.artist)}">${esc(a.artist)} (${a.count})</button>`);
    }
    els.artistChips.innerHTML = chips.join("");
  }

  function renderAlbums() {
    if (!els.albumChips) return;
    const showAlbums = Boolean(state.selectedArtist || state.query.trim()) && state.albums.length > 1;
    els.albumChips.hidden = !showAlbums;
    if (!showAlbums) return;
    const chips = [`<button type="button" class="chip ${!state.selectedAlbum ? "active" : ""}" data-album="">All Albums (${state.albums.length})</button>`];
    for (const al of state.albums.slice(0, 60)) {
      chips.push(`<button type="button" class="chip ${state.selectedAlbum === al.album ? "active" : ""}" data-album="${esc(al.album)}">${esc(al.album)} (${al.count})</button>`);
    }
    els.albumChips.innerHTML = chips.join("");
  }

  function renderCatalog() {
    const shown = state.tracks.length;
    const total = state.totalMatches || shown;
    const liveNote = state.hideLive && state.hiddenLiveCount > 0 ? ` · ${state.hiddenLiveCount} live hidden` : "";
    els.catalogCount.textContent =
      total > shown
        ? `Showing ${shown} of ${total} tracks${liveNote}`
        : `${shown} track${shown === 1 ? "" : "s"}${liveNote}`;
    if (els.showAllBtn) {
      els.showAllBtn.hidden = total <= shown;
      els.showAllBtn.textContent = `Show All ${total} Matching Tracks`;
    }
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
      : `<div class="muted" style="padding:18px 6px;">No matching studio songs in the library yet.</div>`;

    const q = state.query.trim();
    els.missingCard.hidden = q.length < 2;
    if (q.length < 2) {
      state.ytTracks = [];
      state.ytLastQuery = "";
      if (els.ytResultsList) els.ytResultsList.hidden = true;
      return;
    }

    if (els.missingHeading) {
      els.missingHeading.textContent = state.tracks.length === 0
        ? `Not in local library — streaming "${q}" from YouTube Music`
        : `Want another version of "${q}"? Stream from YouTube Music`;
    }
    if (els.ytSearchBtn) {
      els.ytSearchBtn.textContent = state.ytSearching ? "Searching YouTube…" : "🔍 Search YouTube Music";
      els.ytSearchBtn.disabled = state.ytSearching;
    }

    // Set-it-and-forget-it: automatically search YouTube Music when 0 local matches!
    const ytKey = `${q.toLowerCase()}|${state.hideLive ? 1 : 0}`;
    if (state.tracks.length === 0 && state.ytLastQuery !== ytKey && !state.ytSearching) {
      clearTimeout(state.ytSearchTimer);
      state.ytSearchTimer = setTimeout(() => runYouTubeSearch(q), 260);
    } else if (state.ytLastQuery !== ytKey) {
      state.ytTracks = [];
      if (els.ytResultsList) els.ytResultsList.hidden = true;
      if (els.ytResultsStatus) {
        els.ytResultsStatus.textContent = "Click Search YouTube Music to stream a version not in your local files (1-tap queue).";
      }
    } else {
      renderYouTubeResults();
    }
  }

  function renderYouTubeResults() {
    if (!els.ytResultsList) return;
    if (state.ytSearching) {
      els.ytResultsList.hidden = false;
      els.ytResultsList.innerHTML = `<div class="muted" style="padding:14px 6px;">Searching YouTube Music for studio tracks…</div>`;
      return;
    }
    if (!state.ytTracks.length) {
      els.ytResultsList.hidden = true;
      return;
    }
    if (els.ytResultsStatus) {
      els.ytResultsStatus.textContent = `${state.ytTracks.length} studio YouTube Music tracks ready — tap + Queue to play automatically in your turn.`;
    }
    els.ytResultsList.hidden = false;
    els.ytResultsList.innerHTML = state.ytTracks
      .map(
        (t) => `
        <div class="track-row">
          <div class="track-info">
            <div class="track-title">${esc(t.title)}</div>
            <div class="track-sub">
              <span>${esc(t.artist)}</span>
              <span class="pill mono" style="border-color:rgba(227,167,109,0.5);color:#e3a76d;">${esc(t.quality_badge || "YT MUSIC")}</span>
              ${t.duration_sec ? `<span class="mono">${fmtTime(t.duration_sec)}</span>` : ""}
            </div>
          </div>
          <button type="button" class="btn btn-primary btn-xs yt-queue-row-btn" data-vid="${esc(t.video_id)}" data-title="${esc(t.title)}" data-artist="${esc(t.artist)}">+ Queue</button>
        </div>`
      )
      .join("");
  }

  async function runYouTubeSearch(query) {
    const cleanQ = (query || "").trim();
    if (cleanQ.length < 2) return;
    const ytKey = `${cleanQ.toLowerCase()}|${state.hideLive ? 1 : 0}`;
    state.ytSearching = true;
    state.ytLastQuery = ytKey;
    if (els.ytSearchBtn) {
      els.ytSearchBtn.disabled = true;
      els.ytSearchBtn.textContent = "Searching YouTube…";
    }
    renderYouTubeResults();
    try {
      const p = new URLSearchParams({ q: cleanQ, hide_live: state.hideLive ? "1" : "0", limit: "6" });
      const res = await api(`/api/jukebox/youtube-search?${p.toString()}`);
      if (state.query.trim().toLowerCase() !== cleanQ.toLowerCase()) return;
      state.ytTracks = res.tracks || [];
      if (!state.ytTracks.length && els.ytResultsStatus) {
        els.ytResultsStatus.textContent = `No YouTube Music results returned for "${cleanQ}" — try another spelling or Save to Host Inbox.`;
      }
    } catch (err) {
      state.ytTracks = [];
      if (els.ytResultsStatus) els.ytResultsStatus.textContent = `YouTube search unavailable (${err.message}).`;
    } finally {
      state.ytSearching = false;
      if (els.ytSearchBtn) {
        els.ytSearchBtn.disabled = false;
        els.ytSearchBtn.textContent = "🔍 Search YouTube Music";
      }
      renderYouTubeResults();
    }
  }

  els.guestNameInput.value = localStorage.getItem("doombox_guest_name") || "";
  els.guestNameInput.addEventListener("input", () => localStorage.setItem("doombox_guest_name", els.guestNameInput.value.trim()));
  if (els.hideLiveToggle) {
    const saved = localStorage.getItem("doombox_hide_live");
    state.hideLive = saved === null ? true : saved === "1";
    els.hideLiveToggle.checked = state.hideLive;
    els.hideLiveToggle.addEventListener("change", () => {
      state.hideLive = els.hideLiveToggle.checked;
      localStorage.setItem("doombox_hide_live", state.hideLive ? "1" : "0");
      state.selectedAlbum = "";
      state.limit = 250;
      state.ytLastQuery = "";
      refreshLibrary().catch(() => {});
    });
  }
  els.searchInput.addEventListener("input", () => {
    state.query = els.searchInput.value;
    state.selectedAlbum = "";
    state.limit = 250;
    els.clearSearchBtn.hidden = !state.query;
    clearTimeout(state.searchTimer);
    clearTimeout(state.ytSearchTimer);
    state.searchTimer = setTimeout(() => refreshLibrary().catch(() => {}), 180);
  });
  els.clearSearchBtn.addEventListener("click", () => {
    state.query = "";
    state.selectedAlbum = "";
    state.limit = 250;
    state.ytTracks = [];
    state.ytLastQuery = "";
    els.searchInput.value = "";
    els.clearSearchBtn.hidden = true;
    refreshLibrary().catch(() => {});
  });
  els.artistChips.addEventListener("click", (e) => {
    const chip = e.target.closest(".chip");
    if (!chip) return;
    state.selectedArtist = chip.dataset.artist || "";
    state.selectedAlbum = "";
    state.limit = 500;
    refreshLibrary().catch(() => {});
  });
  if (els.albumChips) {
    els.albumChips.addEventListener("click", (e) => {
      const chip = e.target.closest(".chip");
      if (!chip) return;
      state.selectedAlbum = chip.dataset.album || "";
      state.limit = 500;
      refreshLibrary().catch(() => {});
    });
  }
  if (els.showAllBtn) {
    els.showAllBtn.addEventListener("click", () => {
      state.limit = 0;
      refreshLibrary().catch(() => {});
    });
  }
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
  if (els.ytSearchBtn) {
    els.ytSearchBtn.addEventListener("click", () => runYouTubeSearch(state.query));
  }
  if (els.ytResultsList) {
    els.ytResultsList.addEventListener("click", async (e) => {
      const btn = e.target.closest(".yt-queue-row-btn");
      if (!btn) return;
      const requester = (els.guestNameInput.value || "").trim() || "Guest";
      btn.disabled = true;
      const clickedTrack = state.ytTracks.find((t) => t.video_id === btn.dataset.vid);
      const altIds = state.ytTracks
        .map((t) => t.video_id)
        .filter((v) => v && v !== btn.dataset.vid)
        .slice(0, 6);
      try {
        const res = await api("/api/jukebox/queue-youtube", {
          method: "POST",
          body: JSON.stringify({
            video_id: btn.dataset.vid,
            alt_video_ids: altIds,
            duration_sec: clickedTrack?.duration_sec || 0,
            title: btn.dataset.title || "",
            artist: btn.dataset.artist || "",
            requester,
          }),
        });
        renderState(res.jukebox);
        showToast(`Queued YouTube Music track for ${requester}!`);
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });
  }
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
      showToast(`Saved "${q}" to Host Inbox!`);
    } catch (err) {
      showToast(err.message);
    }
  });

  if (els.ytFirefoxNowBtn) {
    els.ytFirefoxNowBtn.addEventListener("click", async () => {
      const ytUrl = state.data?.now_playing?.track?.youtube_url || "";
      try {
        await api("/api/jukebox/host/open-firefox", { method: "POST", body: JSON.stringify({ url: ytUrl }) });
        showToast("Opened YouTube Music in Firefox on the Hub!");
      } catch (err) {
        showToast(err.message);
      }
    });
  }
  if (els.ytFirefoxSearchBtn) {
    els.ytFirefoxSearchBtn.addEventListener("click", async () => {
      const q = (state.query || "").trim();
      try {
        await api("/api/jukebox/host/open-firefox", {
          method: "POST",
          body: JSON.stringify({ query: q }),
        });
        showToast(q ? `Opened "${q}" on YouTube Music in Firefox!` : "Opened YouTube Music in Firefox!");
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  if (els.hostUnlockBtn) {
    els.hostUnlockBtn.addEventListener("click", async () => {
      if (state.isHost) {
        await api("/api/auth/logout", { method: "POST", body: "{}" }).catch(() => {});
        state.isHost = false;
        if (state.data) renderState(state.data);
        showToast("Host controls locked (Guest Kiosk mode)");
        return;
      }
      const pin = window.prompt("Enter Host PIN to unlock Eject, Delete & Rescan:");
      if (!pin) return;
      try {
        await api("/api/auth/login", { method: "POST", body: JSON.stringify({ pin: pin.trim() }) });
        state.isHost = true;
        await refreshState();
        showToast("Host controls unlocked — Eject, Delete & Rescan ready!");
      } catch (err) {
        showToast(err.message);
      }
    });
  }
  if (els.rescanBtn) {
    els.rescanBtn.addEventListener("click", async () => {
      els.rescanBtn.disabled = true;
      els.rescanBtn.textContent = "Scanning…";
      try {
        const res = await api("/api/jukebox/host/rescan", { method: "POST", body: "{}" });
        if (res.state?.jukebox) renderState(res.state.jukebox);
        await refreshLibrary();
        showToast(`Rescanned ~/Music: ${res.scan?.total || 0} tracks (+${res.scan?.added || 0} new)`);
      } catch (err) {
        showToast(err.message);
      } finally {
        els.rescanBtn.disabled = false;
        els.rescanBtn.textContent = "↻ Rescan Music";
      }
    });
  }
  if (els.pauseBtn) {
    els.pauseBtn.addEventListener("click", async () => {
      try {
        const res = await api("/api/jukebox/host/pause", { method: "POST", body: "{}" });
        if (res.state?.jukebox) renderState(res.state.jukebox);
      } catch (err) {
        showToast(err.message);
      }
    });
  }
  if (els.ejectBtn) {
    els.ejectBtn.addEventListener("click", async () => {
      try {
        const res = await api("/api/jukebox/host/skip", { method: "POST", body: "{}" });
        if (res.state?.jukebox) renderState(res.state.jukebox);
        showToast("Track ejected");
      } catch (err) {
        showToast(err.message);
      }
    });
  }
  els.queueList.addEventListener("click", async (e) => {
    const del = e.target.closest(".q-del-btn");
    const promo = e.target.closest(".q-promo-btn");
    try {
      if (del) {
        const res = await api("/api/jukebox/host/veto", { method: "POST", body: JSON.stringify({ queue_id: del.dataset.qid }) });
        if (res.state?.jukebox) renderState(res.state.jukebox);
        showToast("Removed from queue");
      } else if (promo) {
        const res = await api("/api/jukebox/host/promote", { method: "POST", body: JSON.stringify({ queue_id: promo.dataset.qid }) });
        if (res.state?.jukebox) renderState(res.state.jukebox);
        showToast("Promoted to Play Next");
      }
    } catch (err) {
      showToast(err.message);
    }
  });

  if (state.audioHost) ensureYouTubeApiLoaded();
  api("/api/auth/status")
    .then((a) => { state.isHost = Boolean(a.authenticated); })
    .catch(() => {})
    .finally(() => {
      refreshState().then(refreshLibrary).catch((err) => showToast(err.message));
    });
  setInterval(() => { if (!document.hidden) refreshState().catch(() => {}); }, 2000);
})();
