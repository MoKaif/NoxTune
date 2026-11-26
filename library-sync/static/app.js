let activeState = "needs_review";
let spotifyManualMode = false;
const candidateStore = new Map();

const $ = (selector) => document.querySelector(selector);
const esc = (value = "") => String(value).replace(/[&<>'"]/g, c => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;"
}[c]));

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `Request failed (${response.status})`);
  return body;
}

function notice(message, error = false) {
  const element = $("#notice");
  element.textContent = message;
  element.className = `notice${error ? " error" : ""}`;
  element.hidden = false;
  clearTimeout(notice.timer);
  notice.timer = setTimeout(() => element.hidden = true, 7000);
}

function formatTime(value) {
  return value ? new Date(value).toLocaleString() : "Never";
}

function renderStats(counts, playlistCounts) {
  const cards = [
    ["Library", counts.total, 100],
    ["YouTube playlist", playlistCounts.youtube, counts.total ? playlistCounts.youtube / counts.total * 100 : 0],
    ["Spotify playlist", playlistCounts.spotify ?? "—", counts.total && playlistCounts.spotify ? playlistCounts.spotify / counts.total * 100 : 0],
    ["Playlist pairs", playlistCounts.paired, playlistCounts.youtube ? playlistCounts.paired / playlistCounts.youtube * 100 : 0],
    ["Spotify review", counts.needs_review, counts.youtube ? counts.needs_review / counts.youtube * 100 : 0],
    ["Spotify unavailable", counts.unavailable, counts.youtube ? counts.unavailable / counts.youtube * 100 : 0]
  ];
  $("#stats").innerHTML = cards.map(([label, value, percent]) => `
    <div class="stat"><strong>${value}</strong><span>${label}</span>
      <div class="progress"><i style="width:${Math.min(100, percent)}%"></i></div>
    </div>`).join("");
}

function renderReviews(rows) {
  const root = $("#reviews");
  if (!rows.length) {
    root.innerHTML = `<div class="empty">Nothing in this view.</div>`;
    return;
  }
  root.innerHTML = rows.map(track => {
    const youtube = track.video_id ? `
      <div class="source"><i class="dot"></i><span>${esc(track.youtube_title)}</span>
      <a href="https://youtu.be/${encodeURIComponent(track.video_id)}" target="_blank" rel="noreferrer">Open</a>
      <span class="score">${Math.round((track.match_score || 0) * 100)}% match</span></div>` : "";
    const searchUrl = `https://open.spotify.com/search/${encodeURIComponent(`${track.title} ${track.artist}`)}`;
    const reviewAction = spotifyManualMode ? `
      <div class="candidate-actions">
        <a class="button" href="${searchUrl}" target="_blank" rel="noreferrer">Search Spotify</a>
        <button class="spotify" data-manual-added="${track.id}">I added it</button>
        <button class="danger" data-unavailable="${track.id}">Unavailable</button>
      </div>` : `<button class="spotify" data-find="${track.id}">Find on Spotify</button>`;
    const statusLabel = {
      already_present: "Already present", manual_added: "Manually added",
      added: "Added", unavailable: "Unavailable"
    }[track.spotify_status] || track.spotify_status;
    const action = activeState === "needs_review" ? reviewAction :
      `<span class="badge">${esc(statusLabel)}</span>`;
    return `<article class="track" id="track-${track.id}">
      <div class="track-top"><div><h3>${esc(track.title)}</h3>
        <p class="meta">${esc(track.artist)} · ${esc(track.album || "No album")} · ${esc(track.year || "—")} · ${track.duration}s</p>
        ${youtube}</div>${action}</div>
      <div class="spotify-results" id="results-${track.id}"></div>
    </article>`;
  }).join("");
  root.querySelectorAll("[data-find]").forEach(button => {
    button.addEventListener("click", () => loadCandidates(Number(button.dataset.find), button));
  });
  root.querySelectorAll("[data-manual-added]").forEach(button => {
    button.addEventListener("click", () => markManualAdded(Number(button.dataset.manualAdded), button));
  });
  root.querySelectorAll("[data-unavailable]").forEach(button => {
    button.addEventListener("click", () => markUnavailable(Number(button.dataset.unavailable)));
  });
}

function candidateKey(trackId, index) { return `${trackId}:${index}`; }

async function loadCandidates(trackId, button) {
  button.disabled = true;
  button.textContent = "Searching…";
  try {
    const data = await api(`/api/tracks/${trackId}/spotify-candidates`);
    const root = $(`#results-${trackId}`);
    if (!data.candidates.length) {
      root.innerHTML = `<div class="empty">No Spotify candidates found.</div>`;
    } else {
      root.innerHTML = data.candidates.slice(0, 5).map((candidate, index) => {
        candidateStore.set(candidateKey(trackId, index), candidate);
        return `<div class="candidate">
          ${candidate.image ? `<img src="${esc(candidate.image)}" alt="">` : `<div class="cover-placeholder"></div>`}
          <div><strong>${esc(candidate.name)}</strong>
            <span>${esc(candidate.artists.join(", "))} · ${esc(candidate.album)} · ${candidate.duration}s · ${Math.round(candidate.score * 100)}%</span></div>
          <div class="candidate-actions"><a href="${esc(candidate.url)}" target="_blank" rel="noreferrer">Open</a>
            <button class="spotify" data-add="${candidateKey(trackId, index)}">Add</button></div>
        </div>`;
      }).join("");
      root.querySelectorAll("[data-add]").forEach(add => add.addEventListener("click", () => addSpotify(trackId, add.dataset.add, add)));
    }
    root.insertAdjacentHTML("beforeend", `<button class="danger" data-unavailable="${trackId}">Mark unavailable</button>`);
    root.querySelector("[data-unavailable]").addEventListener("click", () => markUnavailable(trackId));
    button.remove();
  } catch (error) {
    button.disabled = false;
    button.textContent = "Find on Spotify";
    notice(error.message, true);
  }
}

async function addSpotify(trackId, key, button) {
  const candidate = candidateStore.get(key);
  if (!candidate) return;
  button.disabled = true;
  button.textContent = "Adding…";
  try {
    const result = await api(`/api/tracks/${trackId}/spotify-add`, {
      method: "POST",
      body: JSON.stringify({
        uri: candidate.uri, name: candidate.name, artists: candidate.artists,
        album: candidate.album, duration: candidate.duration
      })
    });
    notice(result.status === "added" ? "Added to Spotify." : "Already in the Spotify playlist.");
    await loadDashboard();
  } catch (error) {
    button.disabled = false;
    button.textContent = "Add";
    notice(error.message, true);
  }
}

async function markUnavailable(trackId) {
  try {
    await api(`/api/tracks/${trackId}/spotify-unavailable`, { method: "POST" });
    notice("Marked unavailable on Spotify.");
    await loadDashboard();
  } catch (error) { notice(error.message, true); }
}

async function markManualAdded(trackId, button) {
  button.disabled = true;
  button.textContent = "Saving…";
  try {
    await api(`/api/tracks/${trackId}/spotify-manual-added`, { method: "POST" });
    notice("Recorded as added to Spotify.");
    await loadDashboard();
  } catch (error) {
    button.disabled = false;
    button.textContent = "I added it";
    notice(error.message, true);
  }
}

function renderUnmatched(rows) {
  const section = $("#unmatched-section");
  section.hidden = !rows.length;
  $("#unmatched").innerHTML = rows.map(item => `<article class="track" id="video-${esc(item.video_id)}">
    <div><h3>${esc(item.title)}</h3><p class="meta">YouTube item could not be matched confidently.</p></div>
    <div class="search-row"><input data-search-input="${esc(item.video_id)}" value="${esc(item.title)}" aria-label="Search CSV tracks">
      <button data-search="${esc(item.video_id)}">Search CSV</button></div>
    <div class="search-results" id="search-${esc(item.video_id)}"></div>
  </article>`).join("");
  section.querySelectorAll("[data-search]").forEach(button => button.addEventListener("click", () => searchCsv(button.dataset.search)));
}

async function searchCsv(videoId) {
  const input = document.querySelector(`[data-search-input="${CSS.escape(videoId)}"]`);
  const root = document.getElementById(`search-${videoId}`);
  try {
    const rows = await api(`/api/tracks/search?q=${encodeURIComponent(input.value)}`);
    root.innerHTML = rows.map(track => `<div class="search-result"><span><strong>${esc(track.title)}</strong><br><small>${esc(track.artist)} · ${esc(track.album)} · ${track.duration}s</small></span>
      <button data-link="${track.id}">Use this track</button></div>`).join("") || `<p class="muted">No CSV matches.</p>`;
    root.querySelectorAll("[data-link]").forEach(button => button.addEventListener("click", () => linkTrack(videoId, Number(button.dataset.link))));
  } catch (error) { notice(error.message, true); }
}

async function linkTrack(videoId, trackId) {
  try {
    await api(`/api/youtube/${encodeURIComponent(videoId)}/link`, { method: "POST", body: JSON.stringify({ track_id: trackId }) });
    notice("YouTube entry linked to the CSV track.");
    await loadDashboard();
  } catch (error) { notice(error.message, true); }
}

async function loadDashboard() {
  try {
    const data = await api(`/api/dashboard?state=${encodeURIComponent(activeState)}`);
    spotifyManualMode = data.spotify_mode === "manual";
    renderStats(data.counts, data.playlist_counts);
    renderReviews(data.reviews);
    renderUnmatched(data.unmatched);
    $("#spotify-connect").hidden = spotifyManualMode;
    $("#spotify-sync").hidden = false;
    $("#spotify-sync").textContent = spotifyManualMode ? "Check Spotify" : "Refresh Spotify";
    $("#spotify-connect").textContent = data.spotify_connected ? "Reconnect Spotify" : "Connect Spotify";
    $("#sync-time").textContent = `YouTube: ${formatTime(data.youtube_last_sync)} · Spotify: ${formatTime(data.spotify_last_sync)}`;
    const parity = data.playlist_counts;
    $("#playlist-parity").textContent = parity.spotify == null
      ? "Check Spotify to compare live playlist counts."
      : parity.count_aligned
        ? `Counts aligned: ${parity.youtube} on each playlist · ${parity.paired} confirmed pairs · ${parity.pending} pending.`
        : `Count mismatch: YouTube ${parity.youtube}, Spotify ${parity.spotify}.`;
  } catch (error) { notice(error.message, true); }
}

async function sync(kind, button) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = "Refreshing…";
  try {
    const result = await api(`/api/${kind}/sync`, { method: "POST" });
    notice(kind === "youtube"
      ? `YouTube refreshed: ${result.playlist_items} items, ${result.new_items} new.`
      : result.read_only
        ? `Spotify count refreshed: ${result.playlist_items} items (read-only).`
        : `Spotify refreshed: ${result.playlist_items} items, ${result.matched_csv_tracks} matched.`);
    await loadDashboard();
  } catch (error) { notice(error.message, true); }
  finally { button.disabled = false; button.textContent = original; }
}

$("#youtube-sync").addEventListener("click", event => sync("youtube", event.currentTarget));
$("#spotify-sync").addEventListener("click", event => sync("spotify", event.currentTarget));
$("#filters").querySelectorAll("button").forEach(button => button.addEventListener("click", async () => {
  $("#filters .active")?.classList.remove("active");
  button.classList.add("active");
  activeState = button.dataset.state;
  await loadDashboard();
}));

if (new URLSearchParams(location.search).get("spotify") === "connected") {
  history.replaceState({}, "", "/");
  notice("Spotify connected. Refresh the Spotify playlist to build the initial progress view.");
}
loadDashboard();
