import { createAdvisor } from "./recommend.js";

/** The website has no server: it reads data files, ranks the items here and asks OpenDota for win rates. */
export const canRefresh = false;

export async function post() {
  throw new Error("The website cannot refresh its data.");
}

const EXPLORER = "https://api.opendota.com/api/explorer?sql=";
const HOUR = 3600;
const STALE_AFTER = 3 * 24 * HOUR;
const KEEP_CHANCE = 24 * HOUR;
const now = () => Date.now() / 1000;

let build = null;
let advisor = null;

async function load(url, options, problem) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Error(`${problem} Check your internet connection.`);
  }
  if (!response.ok) throw new Error(`${problem} (${response.status})`);
  return response.json();
}

/** Data files belong to one build. The build in the address keeps files of two builds from mixing. */
const file = async (name, signal) => load(new URL(`data/${name}?v=${build ?? (await status()).stats.built_at}`, import.meta.url),
  { signal }, "The website could not load its data.");

async function status(signal) {
  const found = await load(new URL("data/status.json", import.meta.url), { signal, cache: "no-cache" },
    "The website could not load its data.");
  if (found.stats.built_at !== build) [build, advisor] = [found.stats.built_at, null];
  found.stats.stale = now() - build > STALE_AFTER;
  return found;
}

function getAdvisor() {
  advisor ??= Promise.all([file("advice.json"), file("gamedata.json")]).then(([advice, game]) => ({ advice, ...createAdvisor(advice, game) }));
  advisor.catch(() => { advisor = null; });
  return advisor;
}

function remembered(hero) {
  try {
    const kept = JSON.parse(localStorage.getItem(`chance-${hero}`));
    return kept && now() - kept.at < KEEP_CHANCE ? kept : null;
  } catch {
    return null;
  }
}

async function publicRows(hero, sql, signal) {
  const kept = remembered(hero);
  if (kept) return kept;
  const answer = await load(EXPLORER + encodeURIComponent(sql.replaceAll("{hero}", hero)), { signal }, "Public win rates could not be loaded.");
  if (!Array.isArray(answer.rows)) throw new Error("Public win rates could not be loaded.");
  const found = { at: now(), rows: answer.rows };
  try {
    localStorage.setItem(`chance-${hero}`, JSON.stringify(found));
  } catch { /* storage is full or off: ask again next time */ }
  return found;
}

const ids = (query, name) => (query.get(name) ?? "").split(",").filter(Boolean).map(Number);

async function answer(path, query, signal) {
  if (path === "/api/status") return status(signal);
  if (path === "/api/patches" || path === "/api/gamedata") return file(`${path.slice(5)}.json`, signal);
  if (path.startsWith("/api/patch/")) return file(`patch/${path.slice(11)}.json`, signal);
  if (path === "/api/history") return file(`history/${Number(query.get("id"))}.json`, signal);
  const draft = [Number(query.get("hero")), ids(query, "allies"), ids(query, "enemies")];
  const { advice, recommend, draftChance } = await getAdvisor();
  if (path === "/api/recommend") return recommend(...draft, query.get("role") ?? "any");
  if (path === "/api/draft") {
    const { at, rows } = await publicRows(draft[0], advice.config.PUBLIC_SQL, signal);
    return { ...draftChance(...draft, rows), fetched_at: at, stale: false };
  }
  throw new Error("Unknown address.");
}

export async function get(address, signal) {
  const { pathname, searchParams } = new URL(address, "https://site.invalid");
  const found = await answer(decodeURIComponent(pathname), searchParams, signal);
  signal?.throwIfAborted();
  return found;
}
