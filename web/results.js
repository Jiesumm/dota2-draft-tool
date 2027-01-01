import { get } from "./api.js";
import { VERDICTS, day, el, glyph, keepFocus, message, number, percent, picture, plural, signed } from "./dom.js";
import { groupBlocks, verdictTag } from "./changes.js";

const ROLES = [["any", "Any role"], ["core", "Core"], ["support", "Support"]];
const SHOWN = 5;
const SCALE_LIMIT = 10;
const CHANCE_DELAY = 250;
const CONFIDENCE = { high: "High confidence", medium: "Medium confidence", low: "Low confidence" };

/** Items, win chance and patch changes for one draft. Answers to an older draft are dropped. */
export function createResults({ heroes, onRole, onRank, onChance }) {
  const root = document.getElementById("results");
  const histories = new Map();
  let wanted = { hero: null };
  let itemsKey = null;
  let chanceKey = null;
  let itemsRequest = null;
  let chanceRequest = null;
  let chance = null;
  let advice = null;
  let adviceHero = null;
  let failure = null;
  let loading = false;
  let status = null;
  let ranks = null;
  let rank = localStorage.getItem("rank") ?? "all";
  let rankedKey = null;
  let rankedRequest = null;
  let ranked = null;
  const open = new Set();
  const rankPicker = el("select", {
    data: { focus: "rank" },
    onchange: () => {
      rank = rankPicker.value;
      localStorage.setItem("rank", rank);
      onRank();
    },
  });

  const heroName = (id) => heroes.get(id)?.name ?? "Unknown hero";
  const smallHero = (id, label = heroName(id)) => picture(heroes.get(id)?.icon_small, heroName(id), "mini", { label });

  function load(draft) {
    wanted = draft;
    if (draft.hero === null) {
      itemsRequest?.abort();
      chanceRequest?.abort();
      rankedRequest?.abort();
      [itemsKey, chanceKey, chance, advice, failure, loading] = [null, null, null, null, null, false];
      [rankedKey, ranked] = [null, null];
      render();
      return null;
    }
    const query = new URLSearchParams({ hero: draft.hero, allies: draft.allies.join(), enemies: draft.enemies.join() });
    const key = query.toString().replaceAll("%2C", ",");
    if (`${key}&rank=${rank}` !== chanceKey) loadChance(`${key}&rank=${rank}`);
    const own = ranks?.ready ? `hero=${draft.hero}&rank=${rank}&role=${draft.role}` : null;
    if (own !== rankedKey) loadRanked(own);
    if (`${key}&role=${draft.role}` !== itemsKey) loadItems(`${key}&role=${draft.role}`);
    return chance;
  }

  async function loadItems(key) {
    itemsKey = key;
    itemsRequest?.abort();
    const request = itemsRequest = new AbortController();
    if (adviceHero !== wanted.hero) {
      advice = null;
      open.clear();
    }
    [failure, loading, adviceHero] = [null, true, wanted.hero];
    render();
    let found = null;
    let problem = null;
    try {
      found = await get(`/api/recommend?${key}`, request.signal);
    } catch (error) {
      problem = error;
    }
    if (request.signal.aborted) return;
    loading = false;
    [advice, failure] = problem ? [null, problem] : [found, null];
    render();
  }

  async function loadRanked(key) {
    rankedKey = key;
    ranked = null;
    rankedRequest?.abort();
    if (!key) return;
    const request = rankedRequest = new AbortController();
    let found;
    try {
      found = await get(`/api/ranked?${key}`, request.signal);
    } catch (error) {
      found = { unavailable: error.message };
    }
    if (request.signal.aborted) return;
    ranked = found;
    render();
  }

  async function loadChance(key) {
    chanceKey = key;
    chance = null;
    chanceRequest?.abort();
    const request = chanceRequest = new AbortController();
    await new Promise((resolve) => setTimeout(resolve, CHANCE_DELAY));
    if (request.signal.aborted) return;
    let found;
    try {
      found = await get(`/api/draft?${key}`, request.signal);
    } catch (error) {
      found = { unavailable: error.message };
    }
    if (request.signal.aborted) return;
    chance = found;
    onChance(chance);
  }

  function history(id) {
    if (!histories.has(id)) {
      const request = get(`/api/history?kind=hero&id=${id}`).then((body) => body.entries);
      request.catch(() => histories.delete(id));
      histories.set(id, request);
    }
    return histories.get(id);
  }

  // --- Page ---

  function render() {
    keepFocus(root, () => {
      root.setAttribute("aria-busy", String(loading));
      root.replaceChildren(...content().flat().filter(Boolean));
    });
  }

  function content() {
    if (wanted.hero === null) {
      return [message("Pick your hero to see which items to buy.", {
        detail: "Add enemies for the biggest effect on the list. You can start with a partial draft.",
      })];
    }
    const head = heading();
    if (failure) return [head, failed()];
    if (!advice) return [head, message("Loading items\u2026", { kind: "calm" })];

    const all = [...advice.stages.flatMap((stage) => stage.items), ...advice.situational];
    const scale = makeScale(all);
    const hasRanking = advice.stages.some((stage) => stage.items.length > 0);
    return [
      head,
      hasRanking ? el("div", { class: "leads" }, advice.stages.map(lead))
        : message(`There is not enough pro data to rank items for ${advice.hero.name}.`, {
          detail: advice.data.notes.join(" ") || null }),
      heroChanges(),
      hasRanking && el("p", { class: "explain" },
        "Win effect: how much more often pro teams won after buying the item than their gold lead at that minute predicted, in percentage points. "
        + "\u201cBought more often\u201d shows what pros do against these heroes; it has not been shown to raise the win rate by itself."),
      hasRanking && advice.stages.map((stage) => stageList(stage, scale)),
      advice.situational.length > 0 && el("section", { class: "stage" },
        el("div", { class: "stage-head plain" }, el("h3", {}, "Situational answers"),
          el("p", { class: "quiet" }, advice.data.hero_games
            ? `More answers to this enemy draft. They are not ranked: pros rarely buy them on ${advice.hero.name} or, like dust and wards, buy them against almost anyone.`
            : `They answer this enemy draft, but there are no pro games on ${advice.hero.name}, so there is no ranking.`)),
        el("ul", { class: "situational" }, advice.situational.map(situational))),
      talentSection(advice.talents),
      neutralSection(advice.neutrals),
      hasRanking && advice.data.notes.length > 0 && el("div", { class: "notes" }, advice.data.notes.map((note) => el("p", {}, note))),
      ranked?.items && el("p", { class: "notes" },
        "Ranked numbers show what players at that rank buy. They do not change the order: without gold leads, ranked win rates cannot be corrected for teams that were already ahead. ",
        el("a", { href: "https://stratz.com", target: "_blank", rel: "noreferrer" }, "Powered by STRATZ")),
    ];
  }

  function heading() {
    const data = advice?.data;
    return el("div", { class: "results-head" },
      el("h2", {}, `Items for ${heroName(wanted.hero)}`),
      el("fieldset", { class: "segments" }, el("legend", { class: "sr" }, "Role"),
        ROLES.map(([key, name]) => el("label", {},
          el("input", {
            type: "radio", name: "role", value: key, checked: wanted.role === key, data: { focus: `role-${key}` },
            onchange: () => onRole(key),
          }), el("span", {}, name)))),
      ranks?.ready && el("label", { class: "rank-pick" }, "Ranked numbers ", rankPicker),
      advice?.talents && el("button", {
        type: "button", class: "link", data: { focus: "to-talents" },
        onclick: () => document.getElementById("talents").scrollIntoView({ block: "start" }),
      }, "Talents"),
      advice?.neutrals && el("button", {
        type: "button", class: "link", data: { focus: "to-neutrals" },
        onclick: () => document.getElementById("neutrals").scrollIntoView({ block: "start" }),
      }, "Neutral items"),
      el("p", { class: "quiet" }, loading && advice ? "Updating for this draft\u2026"
        : data && `${plural(data.hero_games, "pro game")} on this hero, ${number(data.hero_games_current)} in ${data.patches[0]}. `
          + `Data to ${day(data.through)}${data.stale ? " (out of date)" : ""}.`),
      el("p", { class: "quiet" }, rankedState()));
  }

  function rankedState() {
    if (!ranks) return null;
    if (!ranks.ready) return `To see your own rank: ${ranks.problem} The README explains how.`;
    if (!ranked) return "Loading ranked numbers\u2026";
    if (ranked.unavailable) return `No ranked numbers. ${ranked.unavailable}`;
    return `${number(ranked.games)} ranked games on this hero, ${ranked.rank_name}, ${day(ranked.days[0])} to ${day(ranked.days[1])}`
      + `${ranked.stale ? " (out of date)" : ""}.${ranked.mixed ? " Some are from the patch before." : ""}`;
  }

  const ownRank = (rec) => ranked?.items?.[rec.item.id];
  const rankWord = () => (rank === "all" ? "Ranked" : "Your rank");
  const ownText = (own) => `${rankWord()}: ${percent(own.pct)} buy it, around ${own.minute} min`;

  function failed() {
    const retry = { label: "Try again", run: () => { itemsKey = null; load(wanted); } };
    if (failure.status !== 503) return message("The items could not be loaded.", { detail: failure.message, action: retry, kind: "bad" });
    const stats = status ?? failure.body?.status;
    if (stats?.state === "error") {
      return message("There is no match data yet, because the last attempt to load it failed.", {
        detail: `${stats.error ?? ""} Use \u201cRefresh data\u201d to try again.`.trim(), kind: "bad" });
    }
    if (stats?.state === "missing") {
      return message("There is no match data yet.", { detail: "Use \u201cRefresh data\u201d to download it. This takes a few minutes the first time." });
    }
    return message("Match data is being prepared. The items appear here as soon as it is ready.", {
      detail: stats?.progress ? `Progress: ${stats.progress}.` : "This takes a few minutes the first time.", kind: "calm" });
  }

  const stageTime = (stage) => (stage.to_min === null ? `after ${stage.from_min} min` : `${stage.from_min} to ${stage.to_min} min`);

  function lead(stage) {
    const best = stage.items[0];
    const head = el("p", { class: "lead-when" }, el("b", {}, stage.title), ` ${stageTime(stage)}`);
    if (!best) return el("div", { class: "lead" }, head, el("p", { class: "quiet" }, "Not enough pro games to name an item."));
    const cause = best.reasons.find((reason) => reason.kind === "counter");
    return el("div", { class: "lead" }, head,
      el("div", { class: "lead-item" }, picture(best.item.icon, best.item.name, "item large"),
        el("div", {}, el("p", { class: "lead-name" }, best.item.name), cost(best.item.cost))),
      el("p", { class: "lead-facts" },
        best.effect ? [el("b", {}, signed(best.effect.pts)), " pts win effect"] : "No win effect yet",
        best.buy && ` \u00b7 bought ${buyText(best.buy)}`),
      ownRank(best) && el("p", { class: "lead-facts" }, ownText(ownRank(best))),
      best.confidence === "low" ? el("p", { class: "quiet" }, "Low confidence: few games.")
        : best.effect?.lo <= 0 && el("p", { class: "quiet" }, "Close call: it may be no better than the next items."),
      cause && el("p", { class: "lead-why" }, cause.hero_id && smallHero(cause.hero_id), " ", cause.text),
      usualPick(stage, best));
  }

  function usualPick(stage, best) {
    const usual = stage.items.find((rec) => rec.item.id === stage.most_bought);
    return el("p", { class: "quiet lead-usual" }, usual === best ? "Also what pros buy most at this stage."
      : usual && ["Pros buy most: ", el("b", {}, usual.item.name), ` (${percent(usual.buy.draft_pct)} of games)`]);
  }

  const cost = (gold) => el("span", { class: "cost" }, gold === null || gold === undefined ? "Cost unknown" : `${number(gold)} gold`);

  function buyText(buy) {
    if (!wanted.enemies.length) return `in ${percent(buy.hero_pct)} of games`;
    if (buy.lift >= 1.15) return `${buy.lift.toFixed(1)}x more often`;
    if (buy.lift > 0.87) return "as often as usual";
    return `${buy.lift.toFixed(1)}x, less often`;
  }

  // --- Ranked list ---

  function makeScale(recs) {
    let lo = 0;
    let hi = 0;
    for (const { effect } of recs) {
      if (effect) [lo, hi] = [Math.min(lo, effect.lo), Math.max(hi, effect.hi)];
    }
    [lo, hi] = [Math.max(lo, -SCALE_LIMIT), Math.min(hi, SCALE_LIMIT)];
    const step = hi - lo > 10 ? 5 : hi - lo > 4 ? 2 : 1;
    [lo, hi] = [Math.floor(lo / step) * step, Math.max(step, Math.ceil(hi / step) * step)];
    const ticks = [];
    for (let tick = lo; tick <= hi; tick += step) ticks.push(tick);
    return { ticks, at: (value) => Math.min(100, Math.max(0, (value - lo) / (hi - lo) * 100)), lo, hi };
  }

  function place(node, left, width = null) {
    node.style.left = `${left}%`;
    if (width !== null) node.style.width = `${width}%`;
    return node;
  }

  function axis(scale) {
    return el("div", { class: "axis", "aria-hidden": "true" }, scale.ticks.map((tick) =>
      place(el("span", {}, tick === 0 ? "0" : signed(tick).replace(".0", "")), scale.at(tick))));
  }

  function plot(effect, scale) {
    const side = effect.lo > 0 ? "above" : effect.hi < 0 ? "below" : "unclear";
    const bar = place(el("span", { class: `range ${side}` }), scale.at(effect.lo), scale.at(effect.hi) - scale.at(effect.lo));
    if (effect.lo < scale.lo) bar.classList.add("cut-left");
    if (effect.hi > scale.hi) bar.classList.add("cut-right");
    return el("div", { class: "plot", "aria-hidden": "true", title: `95% interval: ${interval(effect)} points` },
      scale.ticks.map((tick) => place(el("i", { class: tick === 0 ? "zero" : "" }), scale.at(tick))),
      bar, place(el("span", { class: `dot ${side}` }), scale.at(effect.pts)));
  }

  const interval = (effect) => `${signed(effect.lo)} to ${signed(effect.hi)}`;

  function stageList(stage, scale) {
    const key = `all-${stage.key}`;
    const items = open.has(key) ? stage.items : stage.items.slice(0, SHOWN);
    return el("section", { class: "stage" },
      el("div", { class: "stage-head" },
        el("h3", {}, stage.title, el("span", { class: "quiet" }, ` ${stageTime(stage)}`)),
        stage.items.length > 0 && [el("p", { class: "col-effect" }, "Win effect, points"), axis(scale),
          el("p", { class: "col-buy" }, "How often bought"), el("p", { class: "col-why" }, "Why")]),
      stage.items.length === 0
        ? el("p", { class: "quiet empty-stage" }, `Not enough pro games on ${advice.hero.name} to rank items for this stage.`)
        : el("ol", { class: "recs" }, items.map((rec) => row(rec, scale))),
      stage.items.length > SHOWN && toggle(key, `Show all ${stage.items.length} ${stage.title.toLowerCase()} items`, `Show the top ${SHOWN} only`));
  }

  function toggle(key, more, less) {
    return el("button", {
      type: "button", class: "link more", data: { focus: key }, "aria-expanded": String(open.has(key)),
      onclick: () => flip(key),
    }, open.has(key) ? less : more);
  }

  function flip(key) {
    if (!open.delete(key)) open.add(key);
    render();
  }

  function row(rec, scale) {
    const key = `item-${rec.item.id}`;
    const isOpen = open.has(key);
    const { effect, buy } = rec;
    return el("li", { class: `rec${isOpen ? " is-open" : ""}` },
      el("span", { class: "rank" }, el("span", { class: "sr" }, "Rank "), rec.rank),
      picture(rec.item.icon, rec.item.name, "item"),
      el("div", { class: "rec-name" }, el("h4", {}, rec.item.name),
        el("p", { class: "quiet facts" }, cost(rec.item.cost), rec.median_minute !== null && el("span", {}, `usually at ${Math.round(rec.median_minute)} min`)),
        rec.patch_changes.length > 0 && el("p", { class: "patch-marks" }, rec.patch_changes.map(patchMark))),
      effect ? el("div", { class: "rec-effect" }, el("b", {}, signed(effect.pts), el("span", { class: "sr" }, " points win effect,")),
        el("span", { class: "quiet" }, interval(effect)))
        : el("div", { class: "rec-effect none" }, el("span", { class: "quiet" }, "Not enough games")),
      effect ? plot(effect, scale) : el("div", { class: "plot none", "aria-hidden": "true" }),
      el("div", { class: "rec-buy" }, buy ? [
        el("p", { class: `buy-text${buy.lift >= 1.15 && wanted.enemies.length ? " strong" : ""}` }, el("span", { class: "buy-word" }, "Bought "), buyText(buy)),
        wanted.enemies.length > 0 && el("p", { class: "quiet" }, `Pros: ${percent(buy.hero_pct)} \u2192 ${percent(buy.draft_pct)}`),
      ] : el("p", { class: "quiet" }, "No pro buy rate"),
        ownRank(rec) && el("p", { class: "quiet" }, `${rankWord()}: ${percent(ownRank(rec).pct)}, ~${ownRank(rec).minute}\u00a0min`)),
      el("div", { class: "rec-why" },
        rec.drivers.length > 0 && el("p", { class: "drivers" }, "Bought more into ",
          rec.drivers.slice(0, 5).map((driver) => smallHero(driver.hero_id, `${driver.hero_name}, ${driver.lift.toFixed(1)}x`))),
        mainReasons(rec.reasons).map(reasonLine),
        el("p", { class: `confidence is-${rec.confidence}` }, bars(rec.confidence),
          el("b", {}, `${CONFIDENCE[rec.confidence] ?? "Confidence unknown"}. `), rec.confidence_note)),
      el("button", {
        type: "button", class: "icon-btn expand", data: { focus: key }, "aria-expanded": String(isOpen),
        "aria-label": `Details for ${rec.item.name}`, onclick: () => flip(key),
      }, glyph("chevron")),
      isOpen && details(rec));
  }

  const patchMark = (change) => el("span", { class: `patch-mark is-${change.verdict}` },
    glyph(change.verdict), `${VERDICTS[change.verdict] ?? "Changed"} in ${change.version}`);

  function bars(confidence) {
    const level = { high: 3, medium: 2, low: 1 }[confidence] ?? 0;
    return el("span", { class: "bars", "aria-hidden": "true" }, [1, 2, 3].map((n) => el("i", { class: n <= level ? "on" : "" })));
  }

  /** The same reason often fits several enemies: show it once with all of them. */
  function reasonGroups(reasons) {
    const groups = new Map();
    for (const reason of reasons) {
      const key = `${reason.kind} ${reason.text}`;
      if (!groups.has(key)) groups.set(key, { ...reason, causes: [] });
      if (reason.hero_name) groups.get(key).causes.push(reason);
    }
    return [...groups.values()];
  }

  /** The row shows two counters. What merely fits the hero is only shown when there is no counter. */
  function mainReasons(reasons) {
    const groups = reasonGroups(reasons);
    const counters = groups.filter((group) => group.kind === "counter").slice(0, 2);
    return counters.length ? counters : groups.slice(0, 1);
  }

  function reasonLine(group) {
    return el("p", { class: "reason" }, group.causes.length > 0
      ? group.causes.map((cause) => smallHero(cause.hero_id, cause.ability ? `${cause.hero_name}: ${cause.ability}` : cause.hero_name))
      : el("span", { class: "tag" }, group.kind === "synergy" ? "Fits your hero" : "Counter"),
    " ", group.text);
  }

  function details(rec) {
    const { effect, buy } = rec;
    const own = ownRank(rec);
    const facts = [
      effect && ["Win effect", `${signed(effect.pts)} points, 95% interval ${interval(effect)}`],
      effect && ["Pro games", `${number(effect.games)} with this item on any hero, ${number(effect.games_current)} in the current patch, ${number(effect.hero_games)} on ${advice.hero.name}`],
      buy && ["Pro buys", `${percent(buy.hero_pct)} of games normally, ${percent(buy.draft_pct)} into this draft (${buy.lift.toFixed(2)}x)`],
      own && [ranked.rank_name, `Bought in ${percent(own.pct)} of ranked games, usually around ${own.minute} min`],
      (own || rec.raw_win_pct !== null) && ["Raw win rate", [rec.raw_win_pct !== null && `${rec.raw_win_pct.toFixed(1)}% for pros`,
        own && `${own.win_pct.toFixed(1)}% in ${ranked.rank_name === "All ranks" ? "ranked games" : ranked.rank_name}`].filter(Boolean).join(", ")
        + ". Misleading on its own: teams that are already winning can afford more items."],
    ].filter(Boolean);
    return el("div", { class: "rec-details" },
      el("dl", {}, facts.map(([name, text]) => [el("dt", {}, name), el("dd", {}, text)])),
      rec.drivers.length > 0 && el("div", {}, el("h5", {}, "Enemies that make pros buy it"),
        el("ul", {}, rec.drivers.map((driver) => el("li", {}, smallHero(driver.hero_id, ""), ` ${driver.hero_name}: `
          + `${driver.lift.toFixed(1)}x as often, ${plural(driver.games, "game")}`)))),
      rec.reasons.length > 0 && el("div", {}, el("h5", {}, "All reasons"),
        el("ul", {}, reasonGroups(rec.reasons).map((group) => el("li", {}, group.text)))));
  }

  function situational(rec) {
    return el("li", {}, picture(rec.item.icon, rec.item.name, "item"),
      el("div", {}, el("h4", {}, rec.item.name, " ", cost(rec.item.cost)),
        reasonGroups(rec.reasons).slice(0, 3).map(reasonLine),
        rec.patch_changes.length > 0 && el("p", { class: "patch-marks" }, rec.patch_changes.map(patchMark)),
        ownRank(rec) && el("p", { class: "quiet" }, `${ownText(ownRank(rec))}.`),
        el("p", { class: "quiet" }, rec.confidence_note)));
  }

  // --- Talents ---

  function talentSection(data) {
    if (!data) return null;
    const side = (talent, other, place) => el("span", { class: `talent ${place}${talent.pct > other.pct ? " take" : ""}` },
      el("span", {}, talent.name), el("b", {}, `${talent.pct}%`));
    return el("section", { class: "stage", id: "talents" },
      el("div", { class: "stage-head plain" }, el("h3", {}, "Talents"),
        el("p", { class: "quiet" }, `The highlighted talent is the one pros take more often on ${advice.hero.name}. Left and right are the same as in the game.`)),
      el("ul", { class: "talent-tree" }, [...data.levels].reverse().map(({ level, left, right, choices }) => el("li", {},
        side(left, right, "left"),
        el("span", { class: "talent-level" }, el("span", { class: "sr" }, "Level "), level,
          choices < 10 ? el("small", {}, "Few games") : Math.max(left.pct, right.pct) < 55 && el("small", {}, "Close call")),
        side(right, left, "right")))),
      el("p", { class: "quiet" }, `The number shows how often pros take that talent first, from ${plural(data.games, "game")} on ${data.patch}. `
        + `Talents that ${data.patch} did not change also count games on ${data.previous}. `
        + "Win rates are not used here, because they are still too uncertain to tell two talents apart."));
  }

  // --- Neutral items ---

  function neutralSection(data) {
    if (!data) return null;
    const count = data.tiers[0].artifacts.length;
    return el("section", { class: "stage", id: "neutrals" },
      el("div", { class: "stage-head plain" }, el("h3", {}, "Neutral items"),
        el("p", { class: "quiet" }, data.offered
          ? `Each game offers you ${count / data.offered} of the ${count} artifacts in a tier. Take the one that is highest in this list. The enchantments are the same every game.`
          : "Not every artifact is offered in every game. Take the one that is highest in this list.")),
      el("div", { class: "neutral-tiers" }, data.tiers.map((tier) => el("div", {},
        el("h4", {}, `Tier ${tier.tier}`, tier.from && el("span", { class: "quiet" }, ` from ${tier.from}`)),
        neutralList(tier.artifacts), el("h5", {}, "Enchantments"), neutralList(tier.enchantments)))),
      el("p", { class: "quiet" }, `The number shows how often pros take it on ${advice.hero.name}${data.offered ? " when it is offered" : ""}, `
        + `from ${plural(data.games, "game")} on ${data.patch}. When a hero has few games, similar heroes count more. `
        + "Win rates are not used here, because they are still too uncertain to tell artifacts apart."));
  }

  const neutralList = (rows) => el("ol", { class: "neutral-list" }, rows.map(({ item, pct }, i) => {
    const bar = el("span", { class: "share", "aria-hidden": "true" });
    bar.style.width = `${pct}%`;
    return el("li", {}, bar, el("span", { class: "neutral-rank" }, i + 1), picture(item.icon, item.name, "item neutral-icon"),
      el("span", { class: "neutral-name" }, item.name), el("b", {}, `${pct}%`));
  }));

  // --- Patch changes of the heroes in this draft ---

  function heroChanges() {
    const ids = [wanted.hero, ...wanted.allies, ...wanted.enemies];
    const summary = el("summary", { data: { focus: "hero-changes" } }, "Patch changes for these heroes");
    const body = el("div", { class: "hero-changes-body" }, el("p", { class: "quiet" }, "Loading\u2026"));
    const box = el("details", {
      class: "hero-changes", open: open.has("hero-changes"),
      ontoggle: () => (box.open ? open.add("hero-changes") : open.delete("hero-changes")),
    }, summary, body);
    Promise.allSettled(ids.map(history)).then((found) => {
      const versions = new Set(found.flatMap((f) => (f.value ?? []).map((entry) => entry.version)));
      const changed = found.filter((f) => f.value?.length).length;
      const failedCount = found.filter((f) => f.status === "rejected").length;
      if (versions.size) {
        summary.replaceChildren(`Patch ${[...versions].sort().join(" and ")} changes for these heroes `,
          el("span", { class: "quiet" }, `${changed} of ${ids.length} changed`));
      }
      body.replaceChildren(...[
        failedCount > 0 && el("p", { class: "quiet" }, `The changes of ${plural(failedCount, "hero", "heroes")} could not be loaded.`),
        ...found.map((f, i) => heroChange(ids[i], f.value)),
      ].filter(Boolean));
    });
    return box;
  }

  function heroChange(id, entries) {
    if (!entries) return null;
    if (!entries.length) return el("p", { class: "unchanged" }, smallHero(id, ""), ` ${heroName(id)} `, el("span", { class: "quiet" }, "No changes"));
    return el("details", { class: "hero-change" },
      el("summary", {}, smallHero(id, ""), ` ${heroName(id)} `,
        entries.map((entry) => el("span", { class: "version-verdict" }, `${entry.version} `, verdictTag(entry.entity)))),
      entries.map((entry) => el("div", { class: "version-part" },
        entries.length > 1 && el("p", { class: "version-name" }, entry.version), groupBlocks(entry.entity.groups))));
  }

  return {
    load,
    /** Ask for everything again at the next load, because the data behind it changed. */
    forget() {
      [itemsKey, chanceKey, rankedKey] = [null, null, undefined];
      histories.clear();
    },
    setStatus(stats, found = null) {
      status = stats;
      const before = ranks;
      if (found) ranks = found;
      if (ranks && !rankPicker.options.length) {
        rankPicker.append(...ranks.ranks.map(({ key, name }) => el("option", { value: key }, name)));
        if (!ranks.ranks.some(({ key }) => key === rank)) rank = "all";
        rankPicker.value = rank;
      }
      if (ranks?.ready !== before?.ready) onRank();
      else if (failure?.status === 503) render();
    },
  };
}
