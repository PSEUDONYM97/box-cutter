// Console shell: browse, select, act.
//
// The server renders every panel; this file handles selection state, filtering
// of the already-rendered grid, the detail drawer, and the activity tray.

const state = {
  view: "broadcasts",
  selected: new Set(),
  lastIndex: null,
};

const $ = (sel) => document.querySelector(sel);
const surface = $("#surface");
const csrfToken = document.querySelector(
  'meta[name="box-cutter-csrf"]')?.content || "";

function post(url, body) {
  return fetch(url, {
    method: "POST",
    headers: { "X-Box-Cutter-CSRF": csrfToken },
    body,
  });
}

function rangeParams() {
  const data = new FormData($("#range-form"));
  return new URLSearchParams({
    start: data.get("start") || "",
    end: data.get("end") || "",
  });
}

// ---------------------------------------------------------------- loading

async function loadView(view) {
  state.view = view;
  state.selected.clear();
  state.lastIndex = null;
  syncActionBar();

  document.querySelectorAll(".nav-item").forEach((n) =>
    n.classList.toggle("is-active", n.dataset.view === view));
  $("#view-title").textContent = view === "channels" ? "Channels" : "Broadcasts";

  const url = (view === "channels" ? "/fragments/channels" : "/fragments/broadcasts")
    + "?" + rangeParams().toString();

  surface.innerHTML = '<div class="empty"><p class="big">Loading…</p></div>';
  try {
    const res = await fetch(url);
    surface.innerHTML = await res.text();
  } catch (err) {
    surface.innerHTML = '<div class="alert">' + err + "</div>";
    return;
  }
  const broadcastOnly = view === "broadcasts";
  document.querySelectorAll("[data-broadcast-filter]").forEach((el) => {
    el.hidden = !broadcastOnly;
  });
  if (broadcastOnly) populateVenues();
  applyFilters();
}

document.querySelectorAll(".nav-item").forEach((btn) =>
  btn.addEventListener("click", () => loadView(btn.dataset.view)));

$("#reload").addEventListener("click", () => loadView(state.view));

// ---------------------------------------------------------------- filtering

// Broadcast cards and channel rows are both "selectable" and share every
// selection gesture; only the export payload distinguishes them by data-kind.
function cards() {
  return Array.from(document.querySelectorAll(".selectable"));
}

function populateVenues() {
  const select = $("#venue-filter");
  const current = select.value;
  const venues = [...new Set(cards().map((c) => c.dataset.venue))].sort();
  select.innerHTML = '<option value="">All</option>' +
    venues.map((v) => `<option value="${v}">${v}</option>`).join("");
  select.value = venues.includes(current) ? current : "";
}

function applyFilters() {
  const q = $("#search").value.trim().toLowerCase();
  const venue = $("#venue-filter").value;
  const day = $("#day-filter").value;

  let shown = 0;
  cards().forEach((card) => {
    const isBroadcast = card.dataset.kind === "broadcast";
    let ok = true;
    if (q && !card.dataset.name.includes(q)) ok = false;
    // Venue and day are broadcast properties; channels have neither.
    if (isBroadcast) {
      if (venue && card.dataset.venue !== venue) ok = false;
      if (day === "Sun" && card.dataset.day !== "Sun") ok = false;
      if (day === "special" && card.dataset.special !== "1") ok = false;
    }
    card.hidden = !ok;
    if (ok) shown++;
  });

  const head = document.querySelector(".grid-head .count");
  if (head && !head.dataset.original) head.dataset.original = head.textContent;
  if (head) {
    head.textContent = (q || venue || day)
      ? `${shown} of ${cards().length} shown`
      : head.dataset.original;
  }
}

["#search", "#venue-filter", "#day-filter"].forEach((sel) => {
  const el = $(sel);
  el.addEventListener(sel === "#search" ? "input" : "change", applyFilters);
});

// ---------------------------------------------------------------- selection

function visibleCards() {
  return cards().filter((c) => !c.hidden);
}

function setSelected(card, on) {
  card.classList.toggle("is-selected", on);
  if (on) state.selected.add(card.dataset.id);
  else state.selected.delete(card.dataset.id);
}

function syncActionBar() {
  const bar = $("#actionbar");
  const n = state.selected.size;
  bar.hidden = n === 0;
  $("#sel-count").textContent = `${n} selected`;
  const all = $("#select-all");
  if (all) {
    const vis = visibleCards();
    all.checked = vis.length > 0 && vis.every((c) => state.selected.has(c.dataset.id));
  }
}

// File-manager semantics, the way Drive/Dropbox/Box behave:
//   click            select just this one
//   cmd/ctrl-click   add or remove one
//   shift-click      extend a range
//   double-click     open details
//   click empty space clear the selection
surface.addEventListener("click", (e) => {
  const card = e.target.closest(".selectable");

  if (!card) {
    if (state.selected.size) {
      cards().forEach((c) => setSelected(c, false));
      state.lastIndex = null;
      syncActionBar();
    }
    return;
  }

  // The explicit info affordance opens details without touching selection.
  if (e.target.closest(".info-btn")) {
    openDrawer(card.dataset.id);
    return;
  }

  const list = visibleCards();
  const index = list.indexOf(card);

  if (e.shiftKey && state.lastIndex !== null) {
    const [a, b] = [state.lastIndex, index].sort((x, y) => x - y);
    list.slice(a, b + 1).forEach((c) => setSelected(c, true));
  } else if (e.metaKey || e.ctrlKey) {
    setSelected(card, !card.classList.contains("is-selected"));
    state.lastIndex = index;
  } else {
    const wasOnlySelection =
      state.selected.size === 1 && state.selected.has(card.dataset.id);
    list.forEach((c) => setSelected(c, false));
    setSelected(card, !wasOnlySelection);
    state.lastIndex = index;
  }
  syncActionBar();
});

surface.addEventListener("change", (e) => {
  if (e.target.id !== "select-all") return;
  const on = e.target.checked;
  visibleCards().forEach((c) => setSelected(c, on));
  syncActionBar();
});

surface.addEventListener("dblclick", (e) => {
  const card = e.target.closest(".selectable");
  if (card?.dataset.kind === "broadcast") openDrawer(card.dataset.id);
});

$("#act-clear").addEventListener("click", () => {
  cards().forEach((c) => setSelected(c, false));
  state.lastIndex = null;
  syncActionBar();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!$("#drawer").hidden) closeDrawer();
    else $("#act-clear").click();
  }
});

// ---------------------------------------------------------------- drawer

async function openDrawer(id) {
  const drawer = $("#drawer");
  const body = $("#drawer-body");
  body.innerHTML = '<p class="empty">Loading…</p>';
  drawer.hidden = false;
  $("#scrim").hidden = false;
  const res = await fetch("/fragments/broadcasts/" + encodeURIComponent(id));
  body.innerHTML = await res.text();
}

function closeDrawer() {
  $("#drawer").hidden = true;
  $("#scrim").hidden = true;
}

$("#scrim").addEventListener("click", closeDrawer);
$("#drawer").addEventListener("click", (e) => {
  if (e.target.id === "drawer-close") closeDrawer();
});

// ---------------------------------------------------------------- settings

async function openSettings() {
  const drawer = $("#drawer");
  const body = $("#drawer-body");
  body.innerHTML = '<p class="empty">Loading…</p>';
  drawer.hidden = false;
  $("#scrim").hidden = false;
  const res = await fetch("/fragments/settings");
  body.innerHTML = await res.text();
}

$("#open-settings").addEventListener("click", openSettings);

async function showBrowser(path) {
  const box = $("#browser");
  if (!box) return;
  box.hidden = false;
  box.innerHTML = '<p class="placeholder">Loading…</p>';
  const res = await fetch("/fragments/browse?path=" + encodeURIComponent(path));
  box.innerHTML = await res.text();
}

// The settings panel is re-rendered by the server, so its controls are bound
// by delegation rather than direct listeners.
$("#drawer").addEventListener("click", async (e) => {
  const dir = e.target.closest(".dir");
  if (dir) return showBrowser(dir.dataset.path);

  const root = e.target.closest(".rootlink");
  if (root) { e.preventDefault(); return showBrowser(root.dataset.path); }

  if (e.target.id === "browse-open") {
    return showBrowser($("#outdir-input").value || "/");
  }

  // The OS folder dialog opens on the machine running the server, which for a
  // localhost tool is this machine. The browser's own picker cannot be used:
  // it withholds the absolute path the exporter needs.
  if (e.target.id === "pick-native") {
    const btn = e.target;
    const note = $("#pick-note");
    btn.disabled = true;
    note.textContent = "Waiting for the folder dialog…";
    try {
      const body = new URLSearchParams({ start: $("#outdir-input").value || "" });
      const res = await post("/pick-directory", body);
      const data = await res.json();
      if (data.path) {
        $("#outdir-input").value = data.path;
        note.textContent = "Selected. Press Save to apply.";
        $("#browser").hidden = true;
      } else if (data.cancelled) {
        note.textContent = "Cancelled.";
      } else {
        btn.hidden = true;
        note.textContent = data.error || "No folder dialog available here.";
      }
    } catch (err) {
      note.textContent = String(err);
    } finally {
      btn.disabled = false;
    }
    return;
  }

  const use = e.target.closest(".use-dir");
  if (use) {
    $("#outdir-input").value = use.dataset.path;
    $("#browser").hidden = true;
  }
});

$("#drawer").addEventListener("submit", async (e) => {
  if (e.target.id !== "outdir-form") return;
  e.preventDefault();
  const res = await post("/settings/output-dir", new FormData(e.target));
  const html = await res.text();
  if (res.ok) {
    $("#drawer-body").innerHTML = html;
    const p = $("#drawer-body").querySelector("#outdir-input").value;
    $("#outdir-path").textContent = p;
    $("#open-settings").title = p;
  } else {
    let err = $("#outdir-form").querySelector(".alert");
    if (err) err.remove();
    $("#outdir-form").insertAdjacentHTML("afterend", html);
  }
});

// ---------------------------------------------------------------- jobs

$("#act-export").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  btn.disabled = true;
  const body = rangeParams();
  cards().forEach((card) => {
    if (!state.selected.has(card.dataset.id)) return;
    body.append(card.dataset.kind === "channel" ? "channel_ids" : "ids",
                card.dataset.id);
  });
  try {
    const res = await post("/exports", body);
    addJob(await res.text());
    $("#act-clear").click();
  } finally {
    btn.disabled = false;
  }
});

// Range export covers every broadcast AND every channel, so it is deliberately
// behind a confirm -- a stray click here can kick off hundreds of API calls.
$("#export-range").addEventListener("click", async (e) => {
  const p = rangeParams();
  const loaded = cards().length;
  const scale = loaded ? `${loaded} loaded broadcasts` : "every broadcast in the range";
  if (!confirm(
      `Export analytics for ${scale} plus all account channels?\n\n` +
      `${p.get("start")} to ${p.get("end")}\n\n` +
      `This writes one JSON per item into the output directory.`)) return;

  const btn = e.currentTarget;
  btn.disabled = true;
  try {
    const res = await post("/exports", p);
    addJob(await res.text());
  } finally {
    btn.disabled = false;
  }
});

function addJob(html) {
  const tray = $("#tray");
  tray.hidden = false;
  tray.classList.remove("is-collapsed");
  const wrapper = document.createElement("div");
  wrapper.innerHTML = html;
  const node = wrapper.firstElementChild;
  $("#tray-body").prepend(node);
  if (node.classList.contains("job")) watchJob(node);
}

function watchJob(panel) {
  const jobId = panel.dataset.jobId;
  if (!jobId || panel.dataset.watching === "1") return;
  panel.dataset.watching = "1";

  const source = new EventSource("/jobs/" + jobId + "/events");
  source.onmessage = async (event) => {
    const job = JSON.parse(event.data);
    const fill = panel.querySelector(".bar-fill");
    const line = panel.querySelector(".job-line");
    if (fill) fill.style.width = job.percent + "%";
    if (line && job.state === "running") {
      line.textContent = `${job.completed} / ${job.total} · ${job.label || job.scope}`;
    }
    if (job.state !== "running") {
      source.close();
      const res = await fetch("/jobs/" + jobId + "/panel");
      const wrapper = document.createElement("div");
      wrapper.innerHTML = await res.text();
      panel.replaceWith(wrapper.firstElementChild);
    }
  };
  source.onerror = () => source.close();
}

document.querySelectorAll('.job[data-state="running"]').forEach(watchJob);

$("#tray-toggle").addEventListener("click", (e) => {
  const tray = $("#tray");
  tray.classList.toggle("is-collapsed");
  e.currentTarget.textContent = tray.classList.contains("is-collapsed") ? "show" : "hide";
});
