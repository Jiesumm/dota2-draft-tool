import { announce, el, glyph, keepFocus, percent, picture } from "./dom.js";
import { ATTRIBUTES, searchHeroes } from "./heroes.js";
import { createResults } from "./results.js";

const SIZE = 5;
const ROLES = ["any", "core", "support"];
const finePointer = matchMedia("(pointer: fine)");

const emptyTeam = () => Array(SIZE).fill(null);
const emptyDraft = () => ({ team: emptyTeam(), enemy: emptyTeam(), me: 0, role: "any" });

export function createDraft({ heroList, heroes, save }) {
  const view = document.getElementById("view-draft");
  const board = document.getElementById("board");
  const picker = document.getElementById("picker");
  let draft = emptyDraft();
  let active = { side: "team", index: 0 };
  let chance = null;

  const results = createResults({
    heroes,
    onRole: (role) => change({ role }),
    onRank: () => draw(),
    onChance: (found) => { chance = found; drawBoard(); },
  });

  // --- State ---

  function read(params) {
    const seen = new Set();
    const team = (name) => {
      const ids = (params.get(name) ?? "").split(",").map(Number);
      return emptyTeam().map((_, i) => {
        if (!heroes.has(ids[i]) || seen.has(ids[i])) return null;
        seen.add(ids[i]);
        return ids[i];
      });
    };
    const me = Number(params.get("me"));
    return {
      team: team("team"), enemy: team("enemy"),
      me: Number.isInteger(me) && me >= 0 && me < SIZE ? me : 0,
      role: ROLES.includes(params.get("role")) ? params.get("role") : "any",
    };
  }

  function write() {
    const params = new URLSearchParams();
    for (const side of ["team", "enemy"]) {
      const ids = draft[side].map((id) => id ?? 0).join(",").replace(/(,0)+$/, "");
      if (ids !== "0") params.set(side, ids);
    }
    if (draft.me) params.set("me", draft.me);
    if (draft.role !== "any") params.set("role", draft.role);
    return params;
  }

  /** The next slot to fill: my own first, or the rest of the team that was just picked for. */
  function nextEmpty(from = null) {
    const slots = (side) => draft[side].map((id, index) => ({ side, index, id })).filter((s) => s.id === null);
    const mine = slots("team").sort((a, b) => (b.index === draft.me) - (a.index === draft.me));
    if (!from) return mine[0] ?? slots("enemy")[0] ?? null;
    const same = slots(from.side);
    return same.find((s) => s.index > from.index) ?? same[0] ?? (from.side === "team" ? slots("enemy") : mine)[0] ?? null;
  }

  function change(patch, nextActive = active) {
    draft = { ...draft, ...patch };
    active = nextActive;
    save(write());
    draw();
  }

  const used = () => new Set([...draft.team, ...draft.enemy].filter((id) => id !== null));

  function label(side, index) {
    if (side === "enemy") return `Enemy ${index + 1}`;
    if (index === draft.me) return "Your hero";
    return `Ally ${index < draft.me ? index + 1 : index}`;
  }

  function pick(id) {
    if (!active) return announce("All slots are filled. Select a slot to change it.");
    if (used().has(id)) return announce(`${heroes.get(id).name} is already in this draft.`);
    const { side, index } = active;
    const team = [...draft[side]];
    team[index] = id;
    const where = label(side, index);
    draft = { ...draft, [side]: team };
    if (search.value) {
      search.value = "";
      if (finePointer.matches) search.focus({ preventScroll: true });
    }
    change({}, nextEmpty(active));
    announce(`${heroes.get(id).name} is ${where.toLowerCase()}. `
      + (active ? `Now picking ${label(active.side, active.index).toLowerCase()}.` : "All slots are filled."));
  }

  function clearSlot(side, index) {
    const team = [...draft[side]];
    announce(`${heroes.get(team[index]).name} cleared.`);
    team[index] = null;
    change({ [side]: team }, { side, index });
  }

  function select(side, index) {
    active = { side, index };
    draw();
    if (finePointer.matches) search.focus({ preventScroll: true });
    else picker.scrollIntoView({ block: "nearest" });
  }

  // --- Board ---

  function slot(side, index) {
    const id = draft[side][index];
    const hero = heroes.get(id);
    const isMe = side === "team" && index === draft.me;
    const isActive = active?.side === side && active.index === index;
    const name = label(side, index);
    const key = `${side}${index}`;
    const pair = hero && !isMe && chance?.pairs?.find((p) => p.hero_id === id);
    const pairText = pair && `${side === "enemy" ? "Against" : "With"} ${hero.name}: ${pair.win_pct.toFixed(1)}% wins in ${pair.games.toLocaleString("en-US")} ranked games`;
    const classes = ["slot", isMe && "me", isActive && "active", !hero && "empty"].filter(Boolean).join(" ");

    return el("li", { class: classes },
      el("button", {
        type: "button", class: "slot-pick", data: { focus: key }, "aria-pressed": String(isActive),
        "aria-label": hero ? `${name}: ${hero.name}. Change this pick` : `${name}: empty. Pick a hero`,
        title: hero ? `${hero.name}: click to change` : null,
        onclick: () => select(side, index),
        onkeydown: (event) => {
          if (hero && (event.key === "Delete" || event.key === "Backspace")) {
            event.preventDefault();
            clearSlot(side, index);
          }
        },
      }, hero ? picture(hero.icon, hero.name, "wide") : el("span", { class: "pic wide blank" }, name)),
      hero && el("div", { class: "slot-info" },
        el("span", { class: "slot-name" }, hero.name),
        el("button", {
          type: "button", class: "icon-btn", data: { focus: `${key}/clear` }, title: `Clear ${hero.name}`,
          "aria-label": `Clear ${hero.name}`, onclick: () => clearSlot(side, index),
        }, glyph("close")),
        isMe && el("span", { class: "slot-note you" }, "You"),
        pair && el("span", { class: "slot-note", title: pairText }, `${pair.win_pct.toFixed(1)}%`, el("span", { class: "sr" }, ` ${pairText}`)),
        side === "team" && !isMe && el("button", {
          type: "button", class: "link slot-make", data: { focus: `${key}/me` }, "aria-label": `Make ${hero.name} my hero`,
          onclick: () => change({ me: index }),
        }, "Make me")));
  }

  function chancePanel() {
    const me = heroes.get(draft.team[draft.me]);
    const box = (...content) => el("div", { class: "chance", role: "group", "aria-label": "Draft win chance" }, content);
    const clear = used().size > 0 && el("button", {
      type: "button", class: "btn small", data: { focus: "clear" },
      onclick: () => { change(emptyDraft(), { side: "team", index: 0 }); announce("Draft cleared."); },
    }, "Clear draft");
    const title = el("p", { class: "chance-title" }, "Win chance before items");
    if (!me) return box(title, el("p", { class: "quiet" }, "Pick your hero first."), clear);
    if (!chance) return box(title, el("p", { class: "quiet" }, "Checking ranked games\u2026"), clear);
    if (chance.unavailable) return box(title, el("p", { class: "quiet" }, chance.unavailable), clear);
    return box(title,
      el("p", { class: "chance-value" }, `${chance.win_pct.toFixed(1)}%`,
        el("span", { class: "quiet" }, ` ${chance.lo.toFixed(0)} to ${chance.hi.toFixed(0)}%`)),
      el("p", { class: "quiet", title: chance.source },
        `${chance.games.toLocaleString("en-US")} ranked public games of ${me.name}, ${chance.rank_name}${chance.stale ? ", out of date" : ""}.`,
        chance.pairs.length > 0 && ` The numbers under heroes are ${me.name}'s win rate with or against them.`,
        chance.note && ` ${chance.note}`),
      clear);
  }

  function drawBoard() {
    keepFocus(board, () => {
      const team = (side, title) => el("section", { class: `team ${side}`, "aria-label": title },
        el("h2", {}, title), el("ul", {}, draft[side].map((_, i) => slot(side, i))));
      board.replaceChildren(team("team", "Your team"), chancePanel(), team("enemy", "Enemies"));
    });
  }

  // --- Picker ---

  const title = el("h2", { id: "picker-title" });
  const readout = el("p", { class: "readout", "aria-hidden": "true" });
  const search = el("input", {
    type: "search", id: "hero-search", autocomplete: "off", spellcheck: "false", enterkeyhint: "done",
    placeholder: "Type a hero, e.g. am, qop, wd", "aria-label": "Search heroes", "aria-describedby": "picker-help",
    oninput: drawGrid,
    onkeydown: (event) => {
      if (event.key === "Enter") {
        const best = searchHeroes(heroList, search.value).find((hero) => !used().has(hero.id));
        if (best) pick(best.id);
      } else if (event.key === "ArrowDown") {
        event.preventDefault();
        tiles()[0]?.focus();
      } else if (event.key === "Escape") {
        search.value = "";
        drawGrid();
      }
    },
  });
  const matches = el("div", { class: "matches", role: "group", "aria-label": "Matches" });
  const allTiles = new Map(heroList.map((hero) => [hero.id, tile(hero)]));
  const allHeroes = el("div", { class: "all-heroes" }, ATTRIBUTES.map(([attr, name]) => {
    const group = heroList.filter((hero) => (hero.attr ?? null) === attr);
    return group.length > 0 && el("div", { role: "group", "aria-label": name },
      el("h3", {}, name), el("div", { class: "tiles" }, group.map((hero) => allTiles.get(hero.id))));
  }));
  const grid = el("div", { class: "hero-grid", onkeydown: moveInGrid }, matches, allHeroes);
  let showIcons = localStorage.getItem("hero-icons") !== "hidden";
  const iconsToggle = el("button", {
    type: "button", class: "btn small icons-toggle",
    onclick: () => {
      showIcons = !showIcons;
      localStorage.setItem("hero-icons", showIcons ? "shown" : "hidden");
      drawGrid();
    },
  }, el("span"), glyph("chevron"));
  const done = el("button", {
    type: "button", class: "btn small only-narrow",
    onclick: () => { active = null; draw(); document.getElementById("results").scrollIntoView({ block: "start" }); },
  }, "Done, show items");
  picker.append(el("div", { class: "picker-head" }, title, search, iconsToggle, readout, done),
    el("p", { id: "picker-help", class: "sr" }, "Enter picks the first match. Arrow down moves into the hero grid."), grid);

  const tiles = () => [...(allHeroes.hidden ? matches : allHeroes).querySelectorAll("button")];

  function tile(hero) {
    const show = () => { readout.textContent = used().has(hero.id) ? `${hero.name} (picked)` : hero.name; };
    const hide = () => { readout.textContent = ""; };
    return el("button", {
      type: "button", class: "tile", tabindex: "-1", onclick: () => pick(hero.id),
      onpointerenter: show, onpointerleave: hide, onfocus: show, onblur: hide,
    }, picture(hero.icon, hero.name, "wide"));
  }

  function markTaken(button, hero, taken) {
    button.classList.toggle("taken", taken);
    button.setAttribute("aria-disabled", String(taken));
    button.setAttribute("aria-label", taken ? `${hero.name}, already picked` : hero.name);
  }

  function drawGrid() {
    const query = search.value.trim();
    const taken = used();
    allHeroes.hidden = query !== "" || !showIcons;
    iconsToggle.setAttribute("aria-expanded", String(showIcons));
    iconsToggle.firstChild.textContent = showIcons ? "Hide hero icons" : "Show hero icons";
    for (const hero of heroList) markTaken(allTiles.get(hero.id), hero, taken.has(hero.id));
    const found = searchHeroes(heroList, query);
    const best = found.find((hero) => !taken.has(hero.id));
    matches.replaceChildren(...found.map((hero) => {
      const button = tile(hero);
      markTaken(button, hero, taken.has(hero.id));
      button.append(el("span", { class: "tile-name" }, hero.name), hero === best ? el("kbd", {}, "Enter") : "");
      return button;
    }));
    if (query && !found.length) matches.append(el("p", { class: "quiet" }, `No hero matches "${query}".`));
    const all = tiles();
    if (all.length && !all.some((button) => button.tabIndex === 0)) all[0].tabIndex = 0;
  }
  function moveInGrid(event) {
    const all = tiles();
    const from = all.indexOf(event.target);
    if (from < 0) return;
    let to = null;
    if (event.key === "ArrowRight") to = all[from + 1];
    else if (event.key === "ArrowLeft") to = all[from - 1];
    else if (event.key === "Home") to = all[0];
    else if (event.key === "End") to = all.at(-1);
    else if (event.key === "ArrowDown") to = nearestRow(all, event.target, 1);
    else if (event.key === "ArrowUp") to = nearestRow(all, event.target, -1) ?? search;
    else if (event.key === "Escape") to = search;
    else return;
    event.preventDefault();
    if (!to) return;
    if (to !== search) {
      event.target.tabIndex = -1;
      to.tabIndex = 0;
    }
    to.focus();
  }

  function nearestRow(all, from, direction) {
    const start = from.getBoundingClientRect();
    let best = null;
    let bestScore = Infinity;
    for (const other of all) {
      const box = other.getBoundingClientRect();
      const rows = (box.top - start.top) * direction;
      const score = rows * 100 + Math.abs(box.left - start.left);
      if (rows > 4 && score < bestScore) [best, bestScore] = [other, score];
    }
    return best;
  }

  function drawPicker() {
    picker.classList.toggle("closed", !active);
    title.textContent = active
      ? `Picking: ${label(active.side, active.index).toLowerCase()}`
      : "All set. Select a hero above to change it.";
    drawGrid();
  }

  // Typing anywhere in the draft view goes to the hero search.
  document.addEventListener("keydown", (event) => {
    if (view.hidden || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.target.closest("input, select, textarea") || !/^[a-z0-9/]$/i.test(event.key)) return;
    if (event.key === "/") event.preventDefault();
    if (!active) return;
    search.focus();
  });

  function draw() {
    const id = draft.team[draft.me];
    chance = results.load({
      hero: id, role: draft.role,
      allies: draft.team.filter((ally, i) => ally !== null && i !== draft.me),
      enemies: draft.enemy.filter((enemy) => enemy !== null),
    });
    drawBoard();
    drawPicker();
    if (!view.hidden) document.title = `${id === null ? "Draft" : `${heroes.get(id).name} items`} - Dota 2 draft tool`;
  }

  return {
    open(params) {
      draft = read(params);
      active = nextEmpty();
      draw();
    },
    forget: results.forget,
    reload() {
      results.forget();
      draw();
    },
    setStatus: results.setStatus,
  };
}
