"use strict";

const $ = (id) => document.getElementById(id);
const show = (id, on) => { $(id).hidden = !on; };
const fmtHours = (h) => `${Math.floor(h)}:${String(Math.round((h % 1) * 60)).padStart(2, "0")} h`;

let state = { book: null, plan: null, startChapter: null, job: null, poll: null };

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (res.status === 401) { show("view-login", true); showOnly("view-login"); throw new Error("Sign in first."); }
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try { detail = (await res.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  return res.status === 204 ? null : res.json();
}

function showOnly(id) {
  for (const v of ["view-login", "view-settings", "view-books", "view-plan", "view-job"]) show(v, v === id);
}

// Writing straight to the player needs the File System Access API, which is
// Chrome-only and needs a secure context - a plain http:// LAN address will
// not do. The ZIP download is always offered as the way round that.
const canWriteDirect = () => window.isSecureContext && typeof window.showDirectoryPicker === "function";

// ------------------------------------------------------------------ boot

async function boot() {
  try {
    const auth = await (await fetch("/api/auth")).json();
    const status = await api("/api/status");
    if (!status.configured) { showOnly("view-settings"); setupSettings(status); return; }
    $("hours").value = status.hours;
    $("hours-out").textContent = fmtHours(status.hours);
    state.defaults = status;
    showOnly("view-books");
    loadBooks("");
  } catch (err) {
    if (String(err.message).includes("Sign in")) showOnly("view-login");
    else { showOnly("view-settings"); $("settings-error").textContent = err.message; }
  }
}

$("btn-login").onclick = async () => {
  $("login-error").textContent = "";
  try {
    await api("/api/login", { method: "POST", body: JSON.stringify({ password: $("password").value }) });
    boot();
  } catch (err) { $("login-error").textContent = err.message; }
};

function setupSettings(status) {
  $("settings-env").hidden = !status.env_configured;
  $("settings-form").hidden = status.env_configured;
  $("server-url").value = status.server_url || "";
}

$("btn-settings").onclick = async () => {
  try { setupSettings(await api("/api/status")); } catch (_) {}
  showOnly("view-settings");
};
$("btn-close-settings").onclick = () => boot();

$("btn-save-settings").onclick = async () => {
  $("settings-error").textContent = "";
  try {
    await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({ server_url: $("server-url").value, api_key: $("api-key").value }),
    });
    boot();
  } catch (err) { $("settings-error").textContent = err.message; }
};

// ----------------------------------------------------------------- books

async function loadBooks(query) {
  const list = $("books");
  list.innerHTML = "<li class='muted'>Loading…</li>";
  try {
    const { books } = await api(`/api/books?q=${encodeURIComponent(query)}`);
    list.innerHTML = "";
    if (!books.length) { list.innerHTML = "<li class='muted'>Nothing found.</li>"; return; }
    for (const book of books) {
      const li = document.createElement("li");
      const btn = document.createElement("button");
      btn.innerHTML = `<span><span class="title">${esc(book.title)}</span><br>
        <span class="sub">${esc(book.author)}${book.percent != null ? " · " + book.percent + "%" : ""}</span></span>`;
      btn.onclick = () => openBook(book);
      li.appendChild(btn); list.appendChild(li);
    }
  } catch (err) { list.innerHTML = `<li class="error">${esc(err.message)}</li>`; }
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

$("btn-search").onclick = () => loadBooks($("search").value);
$("search").addEventListener("keydown", (e) => { if (e.key === "Enter") loadBooks($("search").value); });
$("btn-back").onclick = () => { showOnly("view-books"); };

// ------------------------------------------------------------------ plan

async function openBook(book) {
  state.book = book; state.startChapter = null;
  $("plan-title").textContent = book.title;
  $("plan-author").textContent = book.author || "";
  showOnly("view-plan");
  await refreshPlan();
}

async function refreshPlan() {
  $("plan-error").textContent = "";
  $("plan-summary").textContent = "Working out the chapters…";
  $("plan-chapters").innerHTML = "";
  const hours = parseFloat($("hours").value);
  let url = `/api/books/${encodeURIComponent(state.book.id)}/plan?hours=${hours}`;
  if (state.startChapter !== null) url += `&start_chapter=${state.startChapter}`;
  try {
    const plan = await api(url);
    state.plan = plan;
    $("btn-start-chapter").textContent =
      (plan.all_chapters[plan.start_chapter_index] || {}).title || "Chapter 1";
    $("start-note").textContent = plan.start_is_manual
      ? "Your choice — overrides the position on the server."
      : `From your Audiobookshelf progress (${plan.current_time_text}).`;
    $("plan-summary").innerHTML =
      `<strong>${plan.chapters.length} chapters · ${esc(plan.duration_text)}</strong><br>` +
      `${esc(plan.download_text)} to fetch · chapter ${plan.start_chapter_index + 1} of ${plan.total_chapters}`;
    $("plan-chapters").innerHTML = plan.chapters.map((c) =>
      `<li><div class="entry"><span class="num">${c.number}</span>
        <span>${esc(c.title)}</span><span class="len">${esc(c.duration_text)}</span></div></li>`).join("");
    renderChapterPicker(plan);
  } catch (err) {
    $("plan-summary").textContent = "";
    $("plan-error").textContent = err.message;
  }
}

function renderChapterPicker(plan) {
  $("all-chapters").innerHTML = plan.all_chapters.map((c) =>
    `<li><button role="option" data-index="${c.index}" aria-selected="${c.index === plan.start_chapter_index}">
      <span><span class="title">${esc(c.title)}</span><br><span class="sub">at ${esc(c.start_text)}</span></span>
    </button></li>`).join("");
  for (const btn of $("all-chapters").querySelectorAll("button")) {
    btn.onclick = () => { state.startChapter = Number(btn.dataset.index); show("chapter-picker", false); refreshPlan(); };
  }
}

$("btn-start-chapter").onclick = () => show("chapter-picker", $("chapter-picker").hidden);
$("btn-use-progress").onclick = () => { state.startChapter = null; show("chapter-picker", false); refreshPlan(); };
$("hours").addEventListener("input", () => { $("hours-out").textContent = fmtHours(parseFloat($("hours").value)); });
$("hours").addEventListener("change", refreshPlan);

// ------------------------------------------------------------------- job

$("btn-prepare").onclick = async () => {
  $("plan-error").textContent = "";
  try {
    const job = await api("/api/jobs", {
      method: "POST",
      body: JSON.stringify({
        item_id: state.book.id,
        hours: parseFloat($("hours").value),
        start_chapter: state.startChapter,
      }),
    });
    state.job = job;
    $("job-title").textContent = job.title;
    $("job-error").textContent = "";
    show("job-done", false); show("btn-cancel", true); show("btn-another", false);
    showOnly("view-job");
    pollJob();
  } catch (err) { $("plan-error").textContent = err.message; }
};

function pollJob() {
  clearInterval(state.poll);
  state.poll = setInterval(async () => {
    try {
      const job = await api(`/api/jobs/${state.job.id}`);
      state.job = job;
      $("job-progress").value = job.progress;
      $("job-status").textContent = job.status;
      $("job-log").textContent = job.log.join("\n");
      if (job.state !== "running") {
        clearInterval(state.poll);
        show("btn-cancel", false); show("btn-another", true);
        if (job.state === "done") finishJob(job);
        else $("job-error").textContent = job.error || job.status;
      }
    } catch (err) { clearInterval(state.poll); $("job-error").textContent = err.message; }
  }, 1000);
}

function finishJob(job) {
  show("job-done", true);
  $("btn-zip").href = `/api/jobs/${job.id}/zip`;
  $("btn-write").disabled = !canWriteDirect();
  $("write-note").textContent = canWriteDirect()
    ? "Pick the player's drive. Files are written one at a time, in order."
    : "Writing straight to the player needs Chrome on Android over https. Use the ZIP instead, then extract it onto the player.";
}

$("btn-cancel").onclick = async () => {
  try { await api(`/api/jobs/${state.job.id}/cancel`, { method: "POST" }); } catch (_) {}
};
$("btn-another").onclick = () => { showOnly("view-books"); loadBooks($("search").value); };

$("btn-write").onclick = async () => {
  const job = state.job;
  $("job-error").textContent = "";
  let dir;
  try {
    dir = await window.showDirectoryPicker({ mode: "readwrite" });
  } catch (err) { return; }           // the user dismissed the picker
  $("btn-write").disabled = true;
  try {
    let done = 0;
    for (const file of job.files) {
      $("job-status").textContent = `Writing ${++done}/${job.files.length}: ${file.name}`;
      $("job-progress").value = done / job.files.length;
      const res = await fetch(`/api/jobs/${job.id}/files/${encodeURIComponent(file.name)}`);
      if (!res.ok) throw new Error(`Could not fetch ${file.name}`);
      const handle = await dir.getFileHandle(file.name, { create: true });
      const writable = await handle.createWritable();
      await writable.write(await res.blob());
      await writable.close();         // one at a time, so the order on the player is ours
    }
    $("job-status").textContent = `Done — ${job.files.length} chapters on the player. Eject it before unplugging.`;
  } catch (err) {
    $("job-error").textContent = err.message;
    $("btn-write").disabled = false;
  }
};

boot();
