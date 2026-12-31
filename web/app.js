import { canRefresh, get, post } from "./api.js";
import { day, el, message, number } from "./dom.js";
import { createDraft } from "./draft.js";
import { createPatch } from "./patch.js";

const POLL_BUSY = 2500;
const POLL_IDLE = 60000;

const notice = document.getElementById("notice");
const freshness = document.getElementById("freshness");
const refresh = document.getElementById("refresh");
const panes = { draft: document.getElementById("view-draft"), patch: document.getElementById("view-patch") };
const links = { draft: document.getElementById("nav-draft"), patch: document.getElementById("nav-patch") };

const heroes = new Map();
const views = {};
let problems = {};
let listing = null;
let status = null;
let offline = null;
let refreshError = null;
let shownBuild;
let timer = null;
let checkingPatches = false;

// --- Address ---

/** The view links lead back to where each view was left, also after a reload. */
function remember(view, hash) {
  links[view].href = hash;
  sessionStorage.setItem(view, hash);
}

function route() {
  const [name, query = ""] = location.hash.slice(1).split("?");
  const view = name === "patch" ? "patch" : "draft";
  for (const key of Object.keys(panes)) {
    panes[key].hidden = key !== view;
    if (key === view) links[key].setAttribute("aria-current", "page");
    else links[key].removeAttribute("aria-current");
  }
  if (location.hash) remember(view, location.hash);
  views[view]?.open(new URLSearchParams(query));
  drawNotice();
}

function save(view, params, { replace = false } = {}) {
  const query = params.toString().replaceAll("%2C", ",");
  const hash = `#${view}${query ? `?${query}` : ""}`;
  remember(view, hash);
  if (hash !== location.hash) history[replace ? "replaceState" : "pushState"](null, "", hash);
}

const currentView = () => (panes.patch.hidden ? "draft" : "patch");

// --- Header and notices ---

function drawHeader() {
  const stats = status?.stats;
  const newest = listing?.patches[0];
  const matches = Object.values(stats?.matches ?? {}).reduce((sum, n) => sum + n, 0);
  const parts = [
    newest && [el("b", {}, `Patch ${listing.current}`), `, ${day(newest.date)}`],
    matches > 0 && stats?.through && [`${number(matches)} pro matches to ${day(stats.through)}`, stats.stale && el("b", { class: "warn" }, " Out of date")],
  ].filter(Boolean);
  freshness.replaceChildren(...parts.map((part) => el("span", {}, part)));
  const building = stats?.state === "building" || checkingPatches;
  refresh.setAttribute("aria-disabled", String(building));
  refresh.textContent = building ? "Refreshing\u2026" : "Refresh data";
}

function drawNotice() {
  const stats = status?.stats;
  const view = currentView();
  const notes = [];
  if (offline) {
    notes.push(message(offline, { kind: "bad", detail: "The page reconnects by itself.", action: { label: "Try again", run: poll } }));
    return showNotes(notes);
  }
  if (refreshError) notes.push(message("The refresh did not work.", { kind: "slim bad", detail: refreshError }));
  if (problems[view]) notes.push(message(problems[view].text, { detail: problems[view].detail, kind: "bad", action: { label: "Try again", run: start } }));
  if (stats?.state === "building") {
    notes.push(message(`Updating match data${stats.progress ? `: ${stats.progress}` : ""}.`, {
      kind: "slim", detail: stats.built_at ? "The page keeps using the older data until this is done." : null }));
  } else if (stats?.error && view === "draft") {
    notes.push(message("The last update of the match data failed.", { kind: "slim bad", detail: stats.error }));
  } else if (stats?.stale && view === "draft") {
    notes.push(message(`The match data ends on ${day(stats.through)} and is out of date.`, { kind: "slim",
      detail: canRefresh ? "Use \u201cRefresh data\u201d to update it." : "The website normally updates it every day." }));
  }
  if (status?.patch.stale) {
    notes.push(message("The patch list could not be checked, so a newer patch may be out.", { kind: "slim", detail: status.patch.error }));
  }
  showNotes(notes);
}

function showNotes(notes) {
  const text = notes.map((note) => note.textContent).join("|");
  if (notice.dataset.text === text) return;
  notice.dataset.text = text;
  notice.replaceChildren(...notes);
}

// --- Data ---

async function poll() {
  clearTimeout(timer);
  const wasOffline = offline !== null;
  try {
    status = await get("/api/status");
    offline = null;
    if (wasOffline) return start();
  } catch (error) {
    offline = error.message;
  }
  const stats = status?.stats;
  drawHeader();
  drawNotice();
  views.draft?.setStatus(stats, status?.ranked);
  if (!offline && (stats.state === "ready" || shownBuild === undefined)) {
    if (shownBuild !== undefined && stats.built_at !== shownBuild) views.draft?.reload();
    shownBuild = stats.built_at;
  }
  if (!offline && listing && status.patch.current && status.patch.current !== listing.current) {
    await loadPatches(false).catch(() => {}); // the next poll tries again
  }
  const busy = offline || (stats && ["building", "missing"].includes(stats.state));
  timer = setTimeout(poll, busy ? POLL_BUSY : POLL_IDLE);
}

async function loadPatches(force) {
  listing = await get(`/api/patches${force ? "?refresh=1" : ""}`);
  views.patch?.update(listing);
  if (currentView() === "patch") route();
  drawHeader();
}

refresh.hidden = !canRefresh;
refresh.addEventListener("click", async () => {
  if (refresh.getAttribute("aria-disabled") === "true") return;
  checkingPatches = true;
  refreshError = null;
  drawHeader();
  const [build, patches] = await Promise.allSettled([post("/api/refresh"), loadPatches(true)]);
  checkingPatches = false;
  refreshError = [build, patches].find((result) => result.status === "rejected")?.reason.message ?? null;
  await poll();
});

async function start() {
  problems = {};
  refreshError = null;
  poll();
  const [game, patches] = await Promise.allSettled([get("/api/gamedata"), get("/api/patches")]);
  if (game.status === "fulfilled") {
    const heroList = game.value.heroes;
    for (const hero of heroList) heroes.set(hero.id, hero);
    views.draft ??= createDraft({ heroList, heroes, save: (params, options) => save("draft", params, options) });
    views.draft.setStatus(status?.stats, status?.ranked);
    views.draft.forget();
  } else {
    problems.draft = { text: "The hero list could not be loaded.", detail: game.reason.message };
  }
  if (patches.status === "fulfilled") {
    listing = patches.value;
    views.patch ??= createPatch({ listing, heroes, save: (params, options) => save("patch", params, options) });
  } else {
    problems.patch = { text: "The patch list could not be loaded.", detail: patches.reason.message };
  }
  drawHeader();
  route();
}

for (const view of Object.keys(links)) {
  const hash = sessionStorage.getItem(view);
  if (hash?.startsWith(`#${view}`)) links[view].href = hash;
}
window.addEventListener("hashchange", route);
start();
