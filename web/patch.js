import { get } from "./api.js";
import { day, el, glyph, keepFocus, message, number, picture } from "./dom.js";
import { changeList, groupBlocks, marked, verdictTag } from "./changes.js";
import { isShortName } from "./heroes.js";

// "lines" sections list single changes; the others list heroes, items or creeps.
const SECTIONS = [
  { key: "heroes", name: "Heroes" },
  { key: "items", name: "Items" },
  { key: "neutral", name: "Neutral items", field: "neutral_items" },
  { key: "map", name: "Map", lines: true },
  { key: "timings", name: "Timings", lines: true },
  { key: "general", name: "General", lines: true },
  { key: "creeps", name: "Neutral creeps", field: "neutral_creeps" },
];
const FILTERS = [
  ["all", "All"], ["buff", "Buffed"], ["nerf", "Nerfed"], ["mixed", "Mixed"],
  ["rework", "Reworked"], ["new", "New"], ["removed", "Removed"],
];
// Subtitles that say nothing without the section they stand in.
const VAGUE = /^(misc|general|global|other)/i;
const SEARCH_DELAY = 120;
const COLUMN = 370;
const COLUMN_GAP = 32;
const MAX_COLUMNS = 4;

export function createPatch({ listing, heroes, save }) {
  const root = document.getElementById("view-patch");
  const cache = new Map();
  let patches = listing;
  let state = { group: null, version: "all", section: "heroes", show: "all", query: "" };
  let loaded = [];
  let failures = [];
  let loading = false;
  let run = 0;

  // --- State ---

  function read(params) {
    const known = (value, options, fallback) => (options.includes(value) ? value : fallback);
    const group = known(params.get("group"), patches.patches.map((p) => p.major), patches.current_major);
    return {
      group,
      version: known(params.get("v"), versionsOf(group), "all"),
      section: known(params.get("section"), SECTIONS.map((s) => s.key), "heroes"),
      show: known(params.get("show"), FILTERS.map(([key]) => key), "all"),
      query: params.get("q") ?? "",
    };
  }

  function write() {
    const params = new URLSearchParams();
    if (state.group !== patches.current_major) params.set("group", state.group);
    if (state.version !== "all") params.set("v", state.version);
    if (state.section !== "heroes") params.set("section", state.section);
    if (state.show !== "all") params.set("show", state.show);
    if (state.query.trim()) params.set("q", state.query.trim());
    return params;
  }

  function change(patch, { replace = false } = {}) {
    const regroup = "group" in patch && patch.group !== state.group;
    state = { ...state, ...patch };
    save(write(), { replace });
    if (regroup) load();
    else draw();
  }

  const versionsOf = (group) => patches.patches.filter((p) => p.major === group).map((p) => p.version);

  async function load() {
    const mine = ++run;
    const versions = versionsOf(state.group);
    [loaded, failures, loading] = [[], [], true];
    draw();
    const found = await Promise.allSettled(versions.map((version) => {
      if (!cache.has(version)) {
        const request = get(`/api/patch/${encodeURIComponent(version)}`);
        request.catch(() => cache.delete(version));
        cache.set(version, request);
      }
      return cache.get(version);
    }));
    if (mine !== run) return;
    loading = false;
    loaded = found.filter((f) => f.status === "fulfilled").map((f) => f.value);
    failures = found.flatMap((f, i) => (f.status === "rejected" ? [{ version: versions[i], text: f.reason.message }] : []));
    draw();
  }

  // --- What to show ---

  const shownPatches = () => loaded.filter((patch) => state.version === "all" || patch.version === state.version);

  /** One entry per hero or item, with its changes in each version, newest first. */
  function entities(section) {
    const entries = new Map();
    for (const patch of shownPatches()) {
      let heading = null;
      for (const entity of patch[section.field ?? section.key]) {
        const isHeader = entity.kind === "header";
        if (isHeader) heading = entity.name;
        if (isHeader && !entity.groups.length) continue;
        const key = `${entity.kind} ${isHeader ? entity.name : entity.key ?? entity.id ?? entity.name}`;
        if (!entries.has(key)) entries.set(key, { key, name: entity.name, icon: entity.icon, id: entity.id, isHeader, heading, parts: [] });
        entries.get(key).parts.push({ version: patch.version, entity });
      }
    }
    return [...entries.values()].sort((a, b) => b.isHeader - a.isHeader || a.name.localeCompare(b.name));
  }

  /** Blocks of single changes: one per section title, or one per map objective. */
  function blocks(section) {
    const out = [];
    for (const patch of shownPatches()) {
      if (section.key === "general") {
        for (const group of patch.general) {
          out.push({ subtitle: null, title: group.title ?? "General", source: "", icon: null, version: patch.version, changes: group.changes });
        }
        continue;
      }
      let current = null;
      for (const { source, section: from, change } of patch[section.key]) {
        const { subtitle } = change;
        if (!current || current.subtitle !== subtitle || current.origin !== source) {
          const names = [subtitle, source, SECTIONS.find((s) => (s.field ?? s.key) === from && from !== "general")?.name].filter(Boolean);
          if (VAGUE.test(names[0]) && names.length > 1) names.reverse();
          current = {
            subtitle, origin: source, title: names[0], source: names.slice(1).join(", "),
            icon: iconFor(patch, from, source), version: patch.version, changes: [],
          };
          out.push(current);
        }
        current.changes.push(change);
      }
    }
    return out;
  }

  function iconFor(patch, field, name) {
    return field === "general" ? null : patch[field]?.find((entity) => entity.name === name)?.icon ?? null;
  }

  const has = (text, query) => Boolean(text) && text.toLowerCase().includes(query);
  const changeHas = (change, query) => has(change.text, query) || has(change.info, query) || has(change.subtitle, query)
    || change.children.some((child) => changeHas(child, query));
  const changeIs = (change, show) => change.cls === show || change.children.some((child) => changeIs(child, show));

  function entityRank(entry, query) {
    if (!query) return 0;
    const hero = heroes.get(entry.id);
    if (entry.parts[0].entity.kind === "hero" && hero && isShortName(hero, query)) return 0;
    if (has(entry.name, query)) return 1;
    const inside = entry.parts.some(({ entity }) => entity.groups.some((group) => has(group.title, query)
      || group.changes.some((change) => changeHas(change, query))));
    return inside ? 2 : -1;
  }

  function entityIs(entry, show) {
    if (show === "all") return true;
    return entry.parts.some(({ entity }) => (!entry.isHeader && entity.verdict === show)
      || (["rework", "new", "removed"].includes(show) && entity.counts[show] > 0));
  }

  /** Everything in a section that fits the search, before the buff/nerf filter. */
  function searched(section, query) {
    if (section.lines) {
      return blocks(section).map((block) => ({
        ...block,
        changes: has(block.title, query) || has(block.source, query) ? block.changes
          : block.changes.filter((change) => changeHas(change, query)),
      })).filter((block) => block.changes.length);
    }
    return entities(section).map((entry) => ({ entry, rank: entityRank(entry, query) }))
      .filter((found) => found.rank >= 0).sort((a, b) => a.rank - b.rank).map((found) => found.entry);
  }

  function filtered(section, found, show) {
    if (!section.lines) return found.filter((entry) => entityIs(entry, show));
    if (show === "all") return found;
    return found.map((block) => ({ ...block, changes: block.changes.filter((change) => changeIs(change, show)) }))
      .filter((block) => block.changes.length);
  }

  const count = (section, found) => (section.lines
    ? found.reduce((sum, block) => sum + block.changes.length, 0)
    : found.filter((entry) => !entry.isHeader).length);

  // --- Page ---

  let searchTimer = null;
  const search = el("input", {
    type: "search", id: "patch-search", autocomplete: "off", spellcheck: "false",
    placeholder: "Hero, item or text", "aria-label": "Search the patch notes",
    oninput: () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => change({ query: search.value }, { replace: true }), SEARCH_DELAY);
    },
  });
  const picker = el("select", { id: "patch-group", onchange: () => change({ group: picker.value, version: "all" }) });
  const heading = el("div", { class: "patch-title" });
  const versionBox = el("div", { class: "segments", role: "group", "aria-label": "Version" });
  const sectionBox = el("nav", { class: "sections", "aria-label": "Patch sections" });
  const filterBox = el("div", { class: "filters", role: "group", "aria-label": "Show" });
  const list = el("div", { class: "patch-list" });
  const cardBox = el("div", { class: "cards" });
  let cards = [];
  let columnCount = 0;
  const controls = el("div", { class: "patch-controls" }, sectionBox, el("div", { class: "patch-tools" }, search, filterBox));
  root.append(el("div", { class: "patch-head" }, heading,
    el("div", { class: "patch-pickers" }, versionBox, el("label", { for: "patch-group" }, "Patch"), picker)), controls, list);

  const option = (key, isOn, onclick, ...content) => el("button", {
    type: "button", data: { focus: key }, "aria-pressed": String(isOn), onclick }, content);

  function draw() {
    keepFocus(root, () => {
      drawPickers();
      const query = state.query.trim().toLowerCase();
      if (search.value.trim() !== state.query.trim()) search.value = state.query;
      const found = new Map(SECTIONS.map((section) => [section.key, searched(section, query)]));
      const section = SECTIONS.find((s) => s.key === state.section);

      sectionBox.replaceChildren(...SECTIONS.map((s) => option(`section-${s.key}`, s === section, () => change({ section: s.key }),
        s.name, loaded.length > 0 && el("span", { class: "count" }, number(count(s, filtered(s, found.get(s.key), state.show)))))));

      filterBox.replaceChildren(...FILTERS.map(([key, name]) => {
        const n = count(section, filtered(section, found.get(section.key), key));
        const button = option(`filter-${key}`, state.show === key, () => change({ show: key }),
          key !== "all" && glyph(key), name, el("span", { class: "count" }, number(n)));
        button.classList.toggle("none", n === 0);
        return button;
      }));
      drawList(section, filtered(section, found.get(section.key), state.show), query);
    });
    document.title = `Patch ${state.group} - Dota 2 draft tool`;
  }

  function drawPickers() {
    const versions = versionsOf(state.group);
    const dates = patches.patches.filter((p) => p.major === state.group);
    const isCurrent = state.group === patches.current_major;
    heading.replaceChildren(
      el("h2", {}, versions.length > 1 ? `Patch ${versions.at(-1)} to ${versions[0]}` : `Patch ${state.group}`),
      el("p", { class: "quiet" }, isCurrent ? "Current patch. " : "Older patch. ",
        [...dates].reverse().map((p) => `${p.version}: ${day(p.date)}`).join(", ")));
    versionBox.replaceChildren(...(versions.length > 1 ? ["all", ...[...versions].reverse()] : []).map((version) =>
      option(`version-${version}`, state.version === version, () => change({ version }), version === "all" ? "All" : version)));
    const groups = [...new Set(patches.patches.map((p) => p.major))];
    if (picker.options.length !== groups.length) {
      picker.replaceChildren(...groups.map((group) => el("option", { value: group },
        group === patches.current_major ? `${group} (current)` : group)));
    }
    picker.value = state.group;
  }

  function drawList(section, found, query) {
    const problems = [
      ...failures.map((f) => message(`The notes of ${f.version} could not be loaded.`, {
        detail: f.text, action: { label: "Try again", run: load }, kind: "bad" })),
      ...shownPatches().filter((patch) => patch.error || patch.stale).map((patch) => message(
        patch.stale ? `The notes of ${patch.version} could not be checked for updates.` : `The notes of ${patch.version} are incomplete.`,
        { detail: patch.error })),
    ];
    if (loading) return list.replaceChildren(message("Loading patch notes\u2026", { kind: "calm" }));
    if (!loaded.length) return list.replaceChildren(...problems);
    if (!found.length) {
      const narrowed = query || state.show !== "all";
      problems.push(message(narrowed ? `Nothing in ${section.name.toLowerCase()} fits this search and filter.`
        : `This patch changed nothing in ${section.name.toLowerCase()}.`, {
        action: narrowed ? { label: "Show everything", run: () => change({ query: "", show: "all" }) } : null }));
    }
    const several = shownPatches().length > 1;
    cards = found.map((entry) => (section.lines ? blockCard(entry, query, several) : entityCard(entry, query, several)));
    list.replaceChildren(...problems, cardBox);
    arrange();
  }

  /** Deal the cards out so that reading across the columns keeps their order. */
  function arrange() {
    columnCount = columnsThatFit();
    const columns = Array.from({ length: columnCount }, () => ({ height: 0, cards: [] }));
    for (const card of cards) {
      const shortest = columns.reduce((a, b) => (b.height < a.height ? b : a));
      shortest.cards.push(card);
      shortest.height += 4 + card.querySelectorAll(".line, h4").length + card.textContent.length / 60;
    }
    cardBox.replaceChildren(...columns.map((column) => el("div", {}, column.cards)));
  }

  const columnsThatFit = () => Math.min(MAX_COLUMNS, Math.max(1, Math.floor((list.clientWidth + COLUMN_GAP) / (COLUMN + COLUMN_GAP))));
  new ResizeObserver(() => { if (list.clientWidth && columnsThatFit() !== columnCount) arrange(); }).observe(list);

  function entityCard(entry, query, several) {
    const kind = entry.parts[0].entity.kind;
    return el("article", { class: `card is-${kind}` },
      el("header", {},
        entry.icon ? picture(entry.icon, entry.name, kind === "hero" ? "wide" : "item", { lazy: true }) : null,
        el("div", { class: "card-title" }, el("h3", {}, marked(entry.name, query)),
          entry.heading && !entry.isHeader && el("p", { class: "quiet" }, entry.heading)),
        el("div", { class: "card-verdicts" }, entry.parts.map(({ version, entity }) => el("span", { class: "version-verdict" },
          several && el("span", { class: "version" }, version), !entry.isHeader && kind !== "creep" && verdictTag(entity))))),
      entry.parts.map(({ version, entity }) => el("div", { class: "version-part" },
        entry.parts.length > 1 && el("p", { class: "version-name" }, version), groupBlocks(entity.groups, query))));
  }

  function blockCard(block, query, several) {
    return el("article", { class: "card is-lines" },
      el("header", {},
        block.icon && picture(block.icon, block.title, "item", { lazy: true }),
        el("div", { class: "card-title" }, el("h3", {}, marked(block.title, query)),
          block.source && el("p", { class: "quiet" }, marked(block.source, query))),
        several && el("div", { class: "card-verdicts" }, el("span", { class: "version" }, block.version))),
      changeList(block.changes, query, block.subtitle));
  }

  return {
    open(params) {
      const next = read(params);
      const reload = next.group !== state.group;
      state = next;
      if (reload) load();
      else draw();
    },
    /** Take a new patch list. The notes are loaded again when the view is next opened. */
    update(newListing) {
      patches = newListing;
      cache.clear();
      picker.replaceChildren();
      state.group = null;
    },
  };
}
