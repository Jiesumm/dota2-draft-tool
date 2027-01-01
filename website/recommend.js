/** dota/recommend.py for the browser. tests/parity.mjs checks that both give the same answers. */

const sum = (values) => values.reduce((total, value) => total + value, 0);
const sigmoid = (x) => 1 / (1 + Math.exp(-Math.max(-30, Math.min(30, x))));
const clamp = (p) => Math.min(0.999, Math.max(0.001, p));
const logit = (p) => Math.log(clamp(p) / (1 - clamp(p)));
const thousands = (n) => n.toLocaleString("en-US");

/** Round like Python: an exact half goes to the even digit. */
export function round(x, digits) {
  const halves = Math.abs(x) * 2 ** (digits + 1);
  if (!Number.isInteger(halves) || halves % 2 === 0) return Number(x.toFixed(digits));
  const below = Math.floor(Math.abs(x) * 10 ** digits);
  return Math.sign(x) * (below % 2 ? below + 1 : below) / 10 ** digits;
}

/** One item on one hero in one role, as stats.Row. */
function toRow([games, gamesCurrent, buys, buysCurrent, wins, rate, minute]) {
  return { games, gamesCurrent, buys, buysCurrent, wins, rate, minute };
}

export function createAdvisor({ config, model, counters, traits, verdicts, effects }, { heroes, items }) {
  const heroById = new Map(heroes.map((hero) => [hero.id, hero]));
  const itemByKey = new Map(items.map((item) => [item.key, item]));
  const noReasons = new Set(config.NO_REASONS);
  const heroName = (id) => heroById.get(id)?.name ?? `hero ${id}`;

  // --- Score ---

  function lift(side, key, hero) {
    const cell = model.lifts[side][key]?.[hero];
    if (!cell) return null;
    const [seen, expected] = cell;
    return { ratio: (seen + config.LIFT_PRIOR) / (expected + config.LIFT_PRIOR), seen, expected };
  }

  function rank(hero, role, allies, enemies) {
    const entry = model.heroes[hero];
    if (!entry) return [];
    const picks = Object.entries(entry.rows[role]).map(([key, values]) => {
      const row = toRow(values);
      const logs = [["enemy", enemies, 1], ["ally", allies, config.ALLY_SHARE]].flatMap(([side, others, share]) =>
        others.map((other) => lift(side, key, other)).filter(Boolean).map((found) => share * Math.log(found.ratio)));
      const [effect, error] = entry.effects[key];
      const pull = sum(logs.map((value) => Math.max(-config.ONE_HERO_CAP, Math.min(config.ONE_HERO_CAP, value))));
      return {
        key, row, effect, error, draftRate: sigmoid(logit(row.rate) + sum(logs)),
        score: 100 * effect + config.DRAFT_WEIGHT * pull,
      };
    });
    return picks.sort((a, b) => b.score - a.score);
  }

  function shown(hero, picks) {
    const steps = new Set(model.heroes[hero]?.steps);
    return picks.filter(({ key, row, draftRate }) => !steps.has(key) && draftRate >= config.MIN_DRAFT_RATE
      && row.buys >= (row.rate >= config.COMMON_RATE ? config.MIN_BUYS : config.ENOUGH_BUYS)
      && counters[key]?.category !== "consumable");
  }

  function componentsFirst(picks) {
    const waiting = new Map(picks.map((pick) => [pick.key, pick]));
    const ordered = [];
    const place = (key) => {
      const pick = waiting.get(key);
      if (!pick) return;
      waiting.delete(key);
      model.items[key].parts.forEach(place);
      ordered.push(pick);
    };
    for (const pick of picks) place(pick.key);
    return ordered;
  }

  // --- Six items to build ---

  const madeOf = (key) => new Set([key, ...model.items[key].parts.flatMap((part) => [...madeOf(part)])]);

  function build(listed) {
    const all = Object.values(listed).flat();
    const parts = new Map(all.map(({ key }) => [key, madeOf(key)]));
    const early = new Set(listed.early.map(({ key }) => key));
    const isBoots = (key) => [...parts.get(key)].some((part) => counters[part]?.category === "boots");
    const pool = all.filter(({ key }) => !config.NO_SLOT.includes(key)).sort((a, b) => b.score - a.score);
    const common = componentsFirst(pool.filter((pick) => pick.draftRate >= config.BUILD_RATE));
    const rare = pool.filter((pick) => pick.draftRate < config.BUILD_RATE).sort((a, b) => b.draftRate - a.draftRate);
    const ordered = [...common, ...rare];
    const chosen = [];
    const add = (pick, anyTime) => {
      const keys = chosen.map(({ key }) => key);
      if (chosen.length < config.BUILD_SIZE && !(isBoots(pick.key) && keys.some(isBoots))
        && !keys.some((key) => parts.get(key).has(pick.key) || parts.get(pick.key).has(key))
        && (anyTime || !early.has(pick.key) || keys.filter((key) => early.has(key)).length < config.MAX_EARLY)) chosen.push(pick);
    };
    ordered.filter(({ key }) => isBoots(key)).slice(0, 1).forEach((pick) => add(pick, true));
    ordered.forEach((pick) => add(pick, false));
    ordered.forEach((pick) => add(pick, true));
    return chosen.sort((a, b) => a.row.minute - b.row.minute).map((pick) => ({
      id: itemByKey.get(pick.key).id,
      upgrades: common.filter((other) => other !== pick && parts.get(other.key).has(pick.key)).map(({ key }) => itemByKey.get(key).id),
    }));
  }

  // --- Counter reasons ---

  const rarity = {};
  const allTraits = Object.values(traits);
  for (const hero of allTraits) {
    for (const tag of new Set(hero.tags.map((trait) => trait.tag))) rarity[tag] = (rarity[tag] ?? 0) + 1;
  }
  for (const tag of Object.keys(rarity)) rarity[tag] = Math.log(allTraits.length / rarity[tag]);

  const strongTraits = (hero) => (traits[hero]?.tags ?? [])
    .filter((trait) => trait.strength >= 2 && trait.confidence !== "low" && !trait.requires);

  /** The best match per hero, strongest first. */
  function matches(properties, ids) {
    const best = new Map();
    for (const hero of ids) {
      for (const trait of strongTraits(hero)) {
        for (const entry of properties) {
          if (entry.tag !== trait.tag || entry.weight < 2) continue;
          const value = entry.weight * trait.strength * rarity[trait.tag];
          if (!best.has(hero) || value > best.get(hero).value) best.set(hero, { value, hero, trait, reason: entry.reason });
        }
      }
    }
    return [...best.values()].sort((a, b) => b.value - a.value);
  }

  const toReason = ({ hero: id, trait, reason: text }, kind, opening) => ({
    text: `${opening} ${heroName(id)}'s ${trait.ability_name || (config.TRAIT_WORDS[trait.tag] ?? trait.tag.replaceAll("_", " "))}: ${text}`,
    kind, hero_id: id, hero_name: heroName(id), ability: trait.ability_name,
  });

  function reasons(key, hero, allies, enemies) {
    const found = [];
    const entry = counters[key];
    if (entry && !noReasons.has(key)) {
      found.push(...matches(entry.answers, enemies).slice(0, 3).map((match) => toReason(match, "counter", "Against")));
      for (const [targets, ids, opening] of [["self", [hero], "Suits"], ["ally", allies, "Helps"]]) {
        const fitting = entry.synergy.filter((s) => s.applies_to === targets || s.applies_to === "either");
        found.push(...matches(fitting, ids).slice(0, 1).map((match) => toReason(match, "synergy", opening)));
      }
    }
    for (const ally of allies) {
      const ratio = lift("ally", key, ally)?.ratio;
      if (ratio >= 1.25) {
        found.push({
          text: `Pros buy it ${round(ratio, 1).toFixed(1)} times as often with ${heroName(ally)} on the team.`,
          kind: "synergy", hero_id: ally, hero_name: heroName(ally), ability: null,
        });
      }
    }
    return found;
  }

  // --- Situational items ---

  function mainRoles(hero, role) {
    if (role !== "any") return [role];
    const games = model.heroes[hero]?.games;
    if (!games || !games.any[0]) return [traits[hero]?.roles?.includes("Support") ? "support" : "core"];
    const share = games.core[0] / games.any[0];
    return share >= 0.7 ? ["core"] : share <= 0.3 ? ["support"] : ["core", "support"];
  }

  function suitsBuyer(entry, hero, roles) {
    const { buyers } = entry;
    const attack = hero.attack || traits[hero.id]?.attack_type;
    if (roles.length === 1 && roles[0] === "support" && entry.cost >= config.SUPPORT_BUDGET) return false;
    return roles.some((role) => buyers.roles.includes(role)) && (buyers.attack === "any" || buyers.attack === attack)
      && (buyers.attributes.includes("any") || buyers.attributes.includes(hero.attr))
      && !entry.excluded_hero_ids.includes(hero.id);
  }

  function situational(hero, role, dataRole, enemies, ranked, picks) {
    const entry = model.heroes[hero.id] ?? { games: { [dataRole]: [0, 0] }, steps: [] };
    const roles = mainRoles(hero.id, role);
    const [games, recent] = entry.games[dataRole];
    const suits = (key) => key in model.items && !ranked.has(key) && !entry.steps.includes(key)
      && !noReasons.has(key) && suitsBuyer(counters[key], hero, roles);
    const tried = (key) => {
      const chances = model.items[key].since ? recent : games;
      return chances < 100 || (picks.has(key) && picks.get(key).row.buys >= config.MIN_SITUATIONAL_RATE * chances);
    };
    const mustHave = [];
    const scores = new Map();
    for (const enemy of enemies) {
      for (const trait of strongTraits(enemy)) {
        const answers = Object.keys(counters).filter((key) =>
          counters[key].answers.some((a) => a.tag === trait.tag && a.weight >= config.STRONG));
        if (trait.tag === "invisibility") {
          mustHave.push(...["dust", "ward_sentry", "gem"].filter((key) => answers.includes(key) && suits(key)
            && (key !== "gem" || picks.get(key)?.draftRate >= config.MIN_DRAFT_RATE)));
          continue;
        }
        if (answers.some((key) => ranked.has(key))) continue;
        let best = null;
        for (const key of answers) {
          const found = lift("enemy", key, enemy);
          if (!suits(key) || !tried(key) || (found && found.expected >= 20 && found.ratio < 1.1)) continue;
          const ratio = found ? found.ratio : 1;
          if (!best || ratio > best.ratio || (ratio === best.ratio && key > best.key)) best = { ratio, key };
        }
        if (best) scores.set(best.key, Math.max(scores.get(best.key) ?? 0, trait.strength * rarity[trait.tag]));
      }
    }
    const others = [...scores.keys()].sort((a, b) => scores.get(b) - scores.get(a));
    return [...new Set([...mustHave, ...others])].slice(0, config.MAX_SITUATIONAL);
  }

  // --- Neutral items ---

  function neutrals(hero, role) {
    const data = model.neutrals;
    const found = data?.heroes[hero.id]?.[role];
    if (!found) return null;
    const rankedList = (keys, shares) => keys.map((key, i) => ({ found: itemByKey.get(key), pct: shares[i] }))
      .filter((row) => row.found).sort((a, b) => b.pct - a.pct)
      .map(({ found: { id, key, name, icon }, pct }) => ({ item: { id, key, name, icon }, pct }));
    return {
      games: found.games, patch: model.patches[0], offered: data.offered,
      tiers: data.tiers.map((tier, i) => ({
        tier: tier.tier, from: tier.from, artifacts: rankedList(tier.artifacts, found.artifacts[i]),
        enchantments: rankedList(tier.enchantments[hero.attr || "all"], found.enchantments[i]),
      })),
    };
  }

  // --- Talents ---

  const effectProperties = (names, side) => names.flatMap((name) => Object.entries(effects[name][side] ?? {})
    .map(([tag, [weight, reason]]) => ({ tag, weight, reason })));

  const everyone = Object.keys(traits).map(Number);
  const usualFits = new Map();
  function usualFit(names, side) {
    const key = `${side} ${names}`;
    if (!usualFits.has(key)) usualFits.set(key, sum(matches(effectProperties(names, side), everyone).map(({ value }) => value)) / everyone.length);
    return usualFits.get(key);
  }

  function talentFit(names, allies, enemies) {
    let total = 0;
    const found = [];
    for (const [side, others, share, kind, opening] of [["answers", enemies, 1, "counter", "Against"],
      ["helps", allies, config.TALENT_ALLY, "synergy", "Helps"]]) {
      const fitting = matches(effectProperties(names, side), others);
      total += share * (sum(fitting.map(({ value }) => value)) - others.length * usualFit(names, side));
      found.push(...fitting.map((match) => ({ value: share * match.value, reason: toReason(match, kind, opening) })));
    }
    return { fit: total, why: found.sort((a, b) => b.value - a.value).slice(0, config.TALENT_REASONS).map(({ reason }) => reason) };
  }

  function talents(hero, role, allies, enemies) {
    const found = model.talents[hero.id];
    if (!found) return null;
    const { games, left: shares } = found.roles[role];
    return {
      games, patch: model.patches[0], previous: model.patches[1],
      levels: found.names.map(([left, right], n) => {
        const usual = shares[n];
        const [a, b] = found.effects[n].map((names) => talentFit(names, allies, enemies));
        const better = a.fit - b.fit;
        const [share, why] = better > 0 ? [usual, a.why] : [100 - usual, b.why];
        const clear = Math.abs(better) >= config.TALENT_CLEAR + config.TALENT_DOUBT * Math.max(0, 50 - share)
          && share >= config.TALENT_RARE && why.length > 0;
        const lean = clear || (usual === 50 && why.length > 0) ? better : usual - 50;
        const fitting = lean > 0 ? a.why : lean < 0 ? b.why : [];
        return {
          level: 10 + 5 * n, choices: found.choices[n],
          left: { name: left, pct: usual }, right: { name: right, pct: 100 - usual },
          pick: lean > 0 ? "left" : lean < 0 ? "right" : null,
          by: fitting.length ? "draft" : "usual", reasons: fitting,
        };
      }),
    };
  }

  // --- Output ---

  function confidence(pick, hero) {
    const current = model.patches[0];
    if (!pick) return ["low", `Pros have almost never bought it on ${hero.name}, so there is no data to rank it by.`];
    const { row, effect, error, key } = pick;
    const [low, high] = [effect - 1.96 * error, effect + 1.96 * error];
    const clear = low > 0 || high < 0;
    const notes = [`Bought in ${thousands(row.buys)} ${hero.name} games, ${thousands(row.buysCurrent)} of them on ${current}.`];
    if (model.items[key].since) notes.push(`New or reworked in ${current}, so older games do not count.`);
    notes.push(clear ? `Teams won ${low > 0 ? "more" : "less"} often than their gold lead predicted, and the interval excludes zero.`
      : "The interval includes zero, so this could be no better than average.");
    const level = row.buys < 50 || row.buysCurrent < 5 ? "low"
      : clear && row.buys >= 200 && row.buysCurrent >= 20 ? "high" : "medium";
    return [level, notes.join(" ")];
  }

  function toRec(key, place, pick, hero, allies, enemies) {
    const { id, name, icon, cost } = itemByKey.get(key);
    const totals = model.items[key];
    const drivers = enemies.map((enemy) => ({ enemy, ...lift("enemy", key, enemy) }))
      .filter((d) => d.ratio >= 1.15 && d.seen - d.expected >= 2 * Math.sqrt(d.expected))
      .sort((a, b) => b.ratio - a.ratio || b.seen - a.seen || b.expected - a.expected || b.enemy - a.enemy);
    const [level, note] = confidence(pick, hero);
    return {
      item: { id, key, name, icon, cost }, rank: place,
      effect: pick ? {
        pts: round(100 * pick.effect, 1), lo: round(100 * (pick.effect - 1.96 * pick.error), 1),
        hi: round(100 * (pick.effect + 1.96 * pick.error), 1),
        games: totals.buys, games_current: totals.buys_current, hero_games: pick.row.buys,
      } : null,
      raw_win_pct: pick && pick.row.buys >= config.MIN_BUYS ? round(100 * pick.row.wins / pick.row.buys, 1) : null,
      buy: pick ? {
        hero_pct: round(100 * pick.row.rate, 1), draft_pct: round(100 * pick.draftRate, 1),
        lift: pick.row.rate ? round(pick.draftRate / pick.row.rate, 2) : 1,
      } : null,
      median_minute: pick ? Math.max(0, pick.row.minute) : null,
      drivers: drivers.map((d) => ({ hero_id: d.enemy, hero_name: heroName(d.enemy), lift: round(d.ratio, 2), games: d.seen })),
      reasons: reasons(key, hero.id, allies, enemies),
      patch_changes: verdicts[id] ?? [], confidence: level, confidence_note: note,
    };
  }

  function recommend(hero, allies, enemies, role = "any") {
    const me = heroById.get(hero);
    const current = model.patches[0];
    const games = model.heroes[hero]?.games ?? { any: [0, 0], core: [0, 0], support: [0, 0] };
    const notes = [];
    let usedRole = role;
    if (role !== "any" && games[role][0] < config.MIN_ROLE_GAMES) {
      usedRole = "any";
      if (games.any[0]) notes.push(`Pros played ${me.name} as ${role} in only ${games[role][0]} games, so games in every role are used.`);
    }
    const [total, recent] = games[usedRole];
    if (!total) notes.push(`There are no professional games with ${me.name} in the data, so items cannot be ranked.`);
    else if (recent < 50) notes.push(`Only ${recent} ${me.name} games are from ${current}, so most of the evidence is from the patch before.`);
    notes.push("The win effect compares similar games and does not prove the item caused the wins. Items bought under pressure, such as Black King Bar, can look worse than they are.");
    notes.push("Counter reasons are written by hand from ability and item texts. They are not measured."
      + (current === config.REASONS_PATCH ? "" : ` They were written for ${config.REASONS_PATCH}, so some may be wrong in ${current}.`));

    const everything = rank(hero, usedRole, allies, enemies);
    const picks = new Map(everything.map((pick) => [pick.key, pick]));
    const chosen = shown(hero, everything);
    const listed = {};
    const stages = config.STAGES.map(([key, start, end], index) => {
      const next = config.STAGES[index + 1]?.[1] ?? Infinity;
      const inside = componentsFirst(chosen.filter(({ row }) => (index === 0 || row.minute >= start) && row.minute < next));
      const usual = inside.reduce((best, pick) => (best && best.draftRate >= pick.draftRate ? best : pick), null);
      const places = inside.map((pick, i) => [pick, i + 1]).filter(([pick, place]) => place <= config.PER_STAGE || pick === usual);
      listed[key] = places.map(([pick]) => pick);
      return {
        key, title: config.TITLES[key], from_min: start, to_min: end,
        items: places.map(([pick, place]) => toRec(pick.key, place, pick, me, allies, enemies)),
        most_bought: usual && itemByKey.get(usual.key).id,
      };
    });
    const extra = situational(me, role, usedRole, enemies, new Set(chosen.map((pick) => pick.key)), picks);
    return {
      hero: me, allies: allies.map((id) => heroById.get(id)), enemies: enemies.map((id) => heroById.get(id)), role,
      data: {
        patches: model.patches, matches: model.matches, hero_games: total, hero_games_current: recent,
        through: model.through, stale: false, notes,
      },
      stages,
      build: build(listed),
      talents: talents(me, usedRole, allies, enemies),
      neutrals: neutrals(me, usedRole),
      situational: extra.map((key, i) => toRec(key, i + 1, picks.get(key) ?? null, me, allies, enemies)),
    };
  }

  // --- Draft chance ---

  function pairShifts(cells, base) {
    const raw = [...cells].map(([other, [games, wins]]) => {
      const chance = (wins + 0.5) / (games + 1);
      return { other, shift: logit(chance) - base, noise: 1 / (games * chance * (1 - chance)) };
    });
    const weight = sum(raw.map(({ noise }) => 1 / noise));
    const spread = Math.max(0.0004, raw.length ? sum(raw.map(({ shift, noise }) => (shift ** 2 - noise) / noise)) / weight : 0);
    const shifts = new Map(raw.map(({ other, shift, noise }) =>
      [other, [shift * spread / (spread + noise), spread * noise / (spread + noise)]]));
    return { shifts, spread };
  }

  /** The win chance from OpenDota's rows: the hero with and against every other hero. */
  function draftChance(hero, allies, enemies, rows) {
    const sides = { ally: new Map(), enemy: new Map() };
    for (const row of rows) {
      const [other, games, wins] = [Number(row.other), Number(row.g), Number(row.w)];
      if (other && other !== hero && games) sides[row.side].set(other, [games, wins]);
    }
    const [games, wins] = [0, 1].map((i) => Math.round(sum([...sides.enemy.values()].map((cell) => cell[i])) / 5));
    if (games < config.MIN_PUBLIC_GAMES) return { unavailable: `Only ${games} recent ranked games with ${heroName(hero)} were found.` };
    const base = logit(wins / games);
    let total = base;
    let variance = 1 / (games * (wins / games) * (1 - wins / games));
    const pairs = [];
    for (const [side, others] of [["ally", allies], ["enemy", enemies]]) {
      const { shifts, spread } = pairShifts(sides[side], base);
      for (const other of others) {
        const [shift, uncertain] = shifts.get(other) ?? [0, spread];
        total += shift;
        variance += uncertain;
        pairs.push({ hero_id: other, side, win_pct: round(100 * sigmoid(base + shift), 1), games: sides[side].get(other)?.[0] ?? 0 });
      }
    }
    const margin = 1.96 * Math.sqrt(variance);
    const day = (pick, name) => new Date(1000 * pick(...rows.map((row) => Number(row[name])))).toISOString().slice(0, 10);
    return {
      win_pct: round(100 * sigmoid(total), 1), lo: round(100 * sigmoid(total - margin), 1),
      hi: round(100 * sigmoid(total + margin), 1), games, pairs, rank_name: "All ranks", note: null,
      source: `OpenDota, public ranked All Pick, All ranks, ${day(Math.min, "oldest")} to ${day(Math.max, "newest")}`,
    };
  }

  return { recommend, draftChance };
}
