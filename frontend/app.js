(() => {
  "use strict";

  const makeThreadId = () =>
    "session-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 8);

  const state = {
    threadId: makeThreadId(),
    picks: [],
    lockedTitles: [],
    isBusy: false,
    watchedTitles: new Set(),
  };

  // DOM Elements
  const chatLog = document.getElementById("chat-log");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const sendBtn = document.getElementById("send-btn");
  const cardsGrid = document.getElementById("cards-grid");
  const constraintsText = document.getElementById("constraints-text");
  const resetSessionBtn = document.getElementById("reset-session-btn");
  const toastEl = document.getElementById("toast");

  // Modal elements
  const modal = document.getElementById("watchlist-modal");
  const openWatchlistBtn = document.getElementById("open-watchlist-btn");
  const closeModalBtn = document.getElementById("close-modal-btn");
  const cancelModalBtn = document.getElementById("cancel-modal-btn");
  const watchlistForm = document.getElementById("watchlist-form");
  const watchlistCounts = document.getElementById("watchlist-counts");
  const watchlistPreview = document.getElementById("watchlist-preview");

  let toastTimer = null;

  function showToast(message) {
    toastEl.textContent = message;
    toastEl.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.add("hidden"), 3000);
  }

  function escapeHtml(value) {
    const div = document.createElement("div");
    div.textContent = value == null ? "" : String(value);
    return div.innerHTML;
  }

  function appendMessage(role, text, isTyping = false) {
    const el = document.createElement("div");
    el.className = `msg msg-${role}${isTyping ? " msg-typing" : ""}`;
    el.textContent = text;
    chatLog.appendChild(el);
    chatLog.scrollTop = chatLog.scrollHeight;
    return el;
  }

  function setBusy(busy) {
    state.isBusy = busy;
    sendBtn.disabled = busy;
    chatInput.disabled = busy;
    document.querySelectorAll(".chip, .starter-btn, .ef-apply-btn, .card-actions .btn").forEach((btn) => {
      btn.disabled = busy;
    });
  }

  function renderLoadingSkeletons() {
    cardsGrid.innerHTML = `
      <div class="skeleton-card" aria-label="Loading Option A"></div>
      <div class="skeleton-card" aria-label="Loading Option B"></div>
    `;
  }

  function renderEmptyState() {
    cardsGrid.innerHTML = `
      <div class="empty-state filter-panel-state" id="empty-state">
        <div class="empty-icon">✦</div>
        <h2>Strictly 2 options. Zero scrolling.</h2>
        <p>
          Set your preferences below or chat on the left.
          Every pick is verified live on OMDb for runtime and IMDb rating.
        </p>
        <form class="empty-filters-form" id="empty-filters-form">
          <div class="empty-filters-grid">
            <label class="ef-field">
              <span>Language</span>
              <select id="ef-language">
                <option value="">Any</option>
                <option value="Hindi">Hindi</option>
                <option value="English">English</option>
                <option value="Tamil">Tamil</option>
                <option value="Telugu">Telugu</option>
                <option value="Malayalam">Malayalam</option>
                <option value="Korean">Korean</option>
                <option value="Japanese">Japanese</option>
              </select>
            </label>

            <label class="ef-field">
              <span>Duration</span>
              <select id="ef-duration">
                <option value="120">Under 120m</option>
                <option value="35">Under 35m</option>
                <option value="45">Under 45m</option>
                <option value="60">Under 60m</option>
                <option value="90">Under 90m</option>
                <option value="150">Under 150m</option>
                <option value="180">Under 180m</option>
              </select>
            </label>

            <label class="ef-field">
              <span>Genre</span>
              <select id="ef-genre">
                <option value="">Any</option>
                <option value="Comedy">Comedy</option>
                <option value="Thriller">Thriller</option>
                <option value="Crime">Crime</option>
                <option value="Sci-Fi">Sci-Fi</option>
                <option value="Drama">Drama</option>
                <option value="Action">Action</option>
                <option value="Mystery">Mystery</option>
                <option value="Romance">Romance</option>
                <option value="Horror">Horror</option>
                <option value="Documentary">Documentary</option>
              </select>
            </label>

            <label class="ef-field">
              <span>Platform</span>
              <select id="ef-platform">
                <option value="">Any</option>
                <option value="Netflix">Netflix</option>
                <option value="Amazon Prime Video">Prime Video</option>
                <option value="JioHotstar">JioHotstar</option>
                <option value="SonyLIV">SonyLIV</option>
                <option value="ZEE5">ZEE5</option>
                <option value="Apple TV+">Apple TV+</option>
                <option value="MUBI">MUBI</option>
              </select>
            </label>

            <label class="ef-field ef-field-wide">
              <span>Format</span>
              <select id="ef-format">
                <option value="">Any (Movie / Web Series / TV Show)</option>
                <option value="Movie">Movie</option>
                <option value="Web Series">Web Series</option>
                <option value="TV Show">TV Show</option>
              </select>
            </label>
          </div>

          <button class="btn btn-primary ef-apply-btn" type="submit">
            Apply Filters &amp; Pitch 2
          </button>
        </form>
      </div>
    `;
  }

  function renderCards(picks, lockedTitles = []) {
    state.picks = Array.isArray(picks) ? picks.slice(0, 2) : [];
    state.lockedTitles = Array.isArray(lockedTitles) ? lockedTitles : [];

    if (state.picks.length === 0) {
      renderEmptyState();
      return;
    }

    const lockedSet = new Set(state.lockedTitles.map((t) => t.toLowerCase()));
    const labels = ["Option A", "Option B"];

    cardsGrid.innerHTML = state.picks
      .map((pick, idx) => {
        const title = pick.title || "Untitled";
        const isLocked = lockedSet.has(title.toLowerCase());
        const isWatched = state.watchedTitles.has(title.toLowerCase());
        const ottList = Array.isArray(pick.ott_platforms_in) ? pick.ott_platforms_in : [];
        const ottLabel = ottList.length ? ottList.slice(0, 2).join(" • ") : "OMDb Verified";
        const runtime = pick.runtime_mins ? `${pick.runtime_mins}m` : "Runtime TBD";
        const typeLabel = pick.media_type === "tv" ? "Series ep" : "Movie";
        const sourceLabel = pick.source === "watchlist" ? "Watchlist" : "Wildcard";
        const lang = pick.language ? pick.language.toUpperCase() : "";
        const year = pick.release_year || "";
        const hook =
          pick.hook ||
          "Verified on OMDb for your current constraints. Ready to hit play tonight.";

        const posterMarkup = pick.poster_url
          ? `<img class="card-poster" src="${escapeHtml(pick.poster_url)}" alt="${escapeHtml(title)} poster" />`
          : `<div class="poster-fallback">${escapeHtml(title)}</div>`;

        return `
          <article class="option-card ${isLocked ? "is-locked" : ""} ${isWatched ? "is-watched" : ""}" data-index="${idx}">
            <div class="card-poster-wrap">
              ${posterMarkup}
              <div class="poster-overlay"></div>
              <div class="card-top-badges">
                <span class="badge badge-option">${labels[idx] || "Pick"}</span>
                ${
                  isLocked
                    ? `<span class="badge badge-locked">🔒 Kept</span>`
                    : `<span class="badge badge-source">${escapeHtml(sourceLabel)}</span>`
                }
              </div>
            </div>

            <div class="card-body">
              <div class="card-title-row">
                <h2 class="card-title">${escapeHtml(title)}</h2>
                <span class="card-year">${escapeHtml(year)}</span>
              </div>

              <div class="card-meta-badges">
                <span class="badge badge-ott">★ ${escapeHtml(ottLabel)}</span>
                <span class="badge badge-runtime">${escapeHtml(runtime)} · ${escapeHtml(typeLabel)}</span>
                ${lang ? `<span class="badge badge-runtime">${escapeHtml(lang)}</span>` : ""}
              </div>

              <p class="card-hook">${escapeHtml(hook)}</p>

              <div class="card-actions">
                <button
                  class="btn btn-lock-in ${isWatched ? "done" : ""}"
                  type="button"
                  data-action="watched"
                  data-title="${escapeHtml(title)}"
                  ${isWatched ? "disabled" : ""}
                >
                  ${isWatched ? "✓ Locked In & Marked Watched" : "▶ Lock In & Mark Watched"}
                </button>
                <button
                  class="btn btn-keep"
                  type="button"
                  data-action="keep"
                  data-title="${escapeHtml(title)}"
                >
                  🔒 Keep This
                </button>
                <button
                  class="btn btn-swap"
                  type="button"
                  data-action="swap"
                  data-title="${escapeHtml(title)}"
                  data-index="${idx}"
                >
                  ✕ Swap Out
                </button>
              </div>
            </div>
          </article>
        `;
      })
      .join("");
  }

  async function sendChat(message, filters = null) {
    const clean = (message || "").trim();
    if (!clean || state.isBusy) return;

    appendMessage("user", clean);
    chatInput.value = "";
    const typingEl = appendMessage("assistant", "Checking OMDb with strict filters…", true);
    renderLoadingSkeletons();
    setBusy(true);

    try {
      const bodyPayload = {
        thread_id: state.threadId,
        message: clean,
      };
      if (filters) {
        bodyPayload.filters = filters;
      }
      const resp = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(bodyPayload),
      });

      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || "Server error");
      }

      typingEl.remove();
      appendMessage("assistant", data.reply || "Here are your two verified picks.");
      constraintsText.textContent =
        data.constraints || `Under ${data.max_mins || 120}m`;
      renderCards(data.picks || [], data.locked_titles || []);
    } catch (err) {
      typingEl.remove();
      appendMessage(
        "assistant",
        `Couldn't reach the server right now: ${err.message}. Check your .env keys and try again.`
      );
      renderCards(state.picks, state.lockedTitles);
      showToast("Request failed — check server logs");
    } finally {
      setBusy(false);
      chatInput.focus();
    }
  }

  async function markWatched(title) {
    if (!title) return;
    try {
      const resp = await fetch("/api/watched", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || "Failed to mark watched");
      }
      state.watchedTitles.add(title.toLowerCase());
      renderCards(state.picks, state.lockedTitles);
      showToast(`Locked in "${title}" and moved to watched!`);
      appendMessage(
        "assistant",
        `Locked in "${title}" — enjoy the watch! I moved it to your watched list.`
      );
    } catch (err) {
      showToast(err.message);
    }
  }

  function resetSession() {
    state.threadId = makeThreadId();
    state.picks = [];
    state.lockedTitles = [];
    state.watchedTitles.clear();
    chatLog.innerHTML = "";
    constraintsText.textContent = "No active filters yet";
    renderEmptyState();
    appendMessage(
      "assistant",
      "Fresh session started. Tell me your time limit, mood, or language and I'll pitch strictly 2 verified OMDb picks."
    );
    showToast("Session reset");
  }

  // Watchlist Modal helpers
  async function refreshWatchlistPreview() {
    try {
      const resp = await fetch("/api/watchlist");
      const data = await resp.json();
      const toWatch = data.to_watch || [];
      const watched = data.watched || [];
      watchlistCounts.textContent = `${toWatch.length} to watch · ${watched.length} watched`;
      watchlistPreview.innerHTML = [
        ...toWatch.map((item) => `<span class="wl-tag">${escapeHtml(item.title)}</span>`),
        ...watched.map((item) => `<span class="wl-tag watched">${escapeHtml(item.title)}</span>`),
      ].join("");
    } catch {
      watchlistCounts.textContent = "Could not load watchlist";
    }
  }

  function openModal() {
    modal.classList.remove("hidden");
    refreshWatchlistPreview();
    document.getElementById("wl-title").focus();
  }

  function closeModal() {
    modal.classList.add("hidden");
  }

  // Event Listeners
  chatForm.addEventListener("submit", (e) => {
    e.preventDefault();
    sendChat(chatInput.value);
  });

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      sendChat(chip.dataset.chip || chip.textContent);
    });
  });

  cardsGrid.addEventListener("submit", (e) => {
    const form = e.target.closest("#empty-filters-form");
    if (!form) return;
    e.preventDefault();
    if (state.isBusy) return;

    const language = (form.querySelector("#ef-language")?.value || "").trim();
    const duration = (form.querySelector("#ef-duration")?.value || "120").trim();
    const genre = (form.querySelector("#ef-genre")?.value || "").trim();
    const platform = (form.querySelector("#ef-platform")?.value || "").trim();
    const format = (form.querySelector("#ef-format")?.value || "").trim();

    const parts = [];
    if (format) parts.push(format);
    else parts.push("2 contrasting picks");
    if (genre) parts.push(`${genre} genre`);
    if (language) parts.push(`${language} language`);
    if (duration) parts.push(`under ${duration} minutes`);
    if (platform) parts.push(`preferred on ${platform}`);

    sendChat(`Recommend ${parts.join(", ")}.`, {
      language: language || null,
      max_mins: Number(duration) || 120,
      genre: genre || null,
      platform: platform || null,
      format: format || null,
    });
  });

  cardsGrid.addEventListener("click", (e) => {
    const starterBtn = e.target.closest(".starter-btn");
    if (starterBtn) {
      sendChat(starterBtn.dataset.starter || "");
      return;
    }

    const actionBtn = e.target.closest("[data-action]");
    if (!actionBtn || state.isBusy) return;

    const action = actionBtn.dataset.action;
    const title = actionBtn.dataset.title || "";

    if (action === "watched") {
      markWatched(title);
    } else if (action === "keep") {
      sendChat(`Keep "${title}" locked in.`);
    } else if (action === "swap") {
      const idx = Number(actionBtn.dataset.index);
      const other = state.picks.find((_, i) => i !== idx);
      if (other && other.title) {
        sendChat(`Keep "${other.title}" and swap out "${title}" for a fresh contrasting pick.`);
      } else {
        sendChat(`Swap out "${title}" for a fresh contrasting pick.`);
      }
    }
  });

  resetSessionBtn.addEventListener("click", resetSession);
  openWatchlistBtn.addEventListener("click", openModal);
  closeModalBtn.addEventListener("click", closeModal);
  cancelModalBtn.addEventListener("click", closeModal);

  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  watchlistForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const title = document.getElementById("wl-title").value.trim();
    const media_type = document.getElementById("wl-type").value || null;
    const language = document.getElementById("wl-lang").value.trim() || null;
    const genre = document.getElementById("wl-genre").value.trim() || null;
    const notes = document.getElementById("wl-notes").value.trim() || null;

    if (!title) return;

    try {
      const resp = await fetch("/api/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title, media_type, language, genre, notes }),
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.detail || "Failed to add title");
      watchlistForm.reset();
      await refreshWatchlistPreview();
      showToast(data.added ? `Added "${title}" to watchlist` : `"${title}" is already in watchlist`);
    } catch (err) {
      showToast(err.message);
    }
  });

  // Initial welcome message
  appendMessage(
    "assistant",
    "Welcome to Next Watch. Give me your time limit, mood, or language and I'll pitch strictly 2 contrasting picks verified via OMDb."
  );
})();
