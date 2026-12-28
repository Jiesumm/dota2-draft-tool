// Short names players type. Initials such as "cm" or "wd" are derived from the name.
const SHORT_NAMES = {
  antimage: "am magina", abaddon: "aba", alchemist: "alch", ancient_apparition: "aa", arc_warden: "aw zet",
  beastmaster: "bm", bex: "bb bogg", bloodseeker: "bs", bounty_hunter: "bh gondar", brewmaster: "brew panda",
  bristleback: "bb", broodmother: "brood", centaur: "cent", chaos_knight: "ck", rattletrap: "clock cw",
  crystal_maiden: "cm rylai", dark_seer: "ds", dark_willow: "dw", dawnbreaker: "dawn db", death_prophet: "dp",
  disruptor: "thrall", dragon_knight: "dk", drow_ranger: "drow", earthshaker: "es shaker", elder_titan: "et",
  ember_spirit: "ember", enchantress: "ench", faceless_void: "fv void", grimstroke: "gs", gyrocopter: "gyro",
  hoodwink: "hw", invoker: "invo voker", wisp: "io wisp", jakiro: "jak thd", juggernaut: "jugg jug",
  keeper_of_the_light: "kotl", kunkka: "kk", legion_commander: "lc", leshrac: "lesh", life_stealer: "ls naix",
  lone_druid: "ld", magnataur: "mag", medusa: "dusa", mirana: "potm", monkey_king: "mk", morphling: "morph",
  naga_siren: "naga", furion: "np furion", necrolyte: "necro", night_stalker: "ns", nyx_assassin: "nyx",
  ogre_magi: "ogre", omniknight: "omni", obsidian_destroyer: "od", pangolier: "pango", phantom_assassin: "pa mortred",
  phantom_lancer: "pl", primal_beast: "pb", queenofpain: "qop", sand_king: "sk", shadow_demon: "sd",
  nevermore: "sf", shadow_shaman: "ss rhasta", skywrath_mage: "sky", spectre: "spec", spirit_breaker: "sb bara",
  storm_spirit: "storm", templar_assassin: "ta", terrorblade: "tb", tidehunter: "tide", shredder: "timber",
  treant: "tree tp", troll_warlord: "troll", abyssal_underlord: "ul pitlord", undying: "ud", vengefulspirit: "vs venge",
  venomancer: "veno", void_spirit: "vs", warlock: "wl", windrunner: "wr wind", winter_wyvern: "ww",
  witch_doctor: "wd", skeleton_king: "wk", zuus: "zeus",
};

const words = (text) => text.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);

function rank(hero, query) {
  const name = words(hero.name);
  const typed = words(query);
  const joined = typed.join("");
  const short = (SHORT_NAMES[hero.key] ?? "").split(" ");
  if (short.includes(joined)) return 0;
  if (name.length > 1 && name.map((w) => w[0]).join("") === joined) return 1;
  if (name.join("").startsWith(joined)) return 2;
  if (typed.every((t) => name.some((w) => w.startsWith(t)))) return 3;
  if (short.some((s) => s.startsWith(joined))) return 4;
  if (joined.length > 2 && (name.join("").includes(joined) || hero.key.replaceAll("_", "").includes(joined))) return 5;
  return -1;
}

export function searchHeroes(heroes, query) {
  if (!words(query).length) return [];
  return heroes.map((hero) => ({ hero, rank: rank(hero, query) }))
    .filter((found) => found.rank >= 0)
    .sort((a, b) => a.rank - b.rank)
    .map((found) => found.hero);
}

export const isShortName = (hero, query) => rank(hero, query) === 0 || rank(hero, query) === 1;

export const ATTRIBUTES = [
  ["str", "Strength"], ["agi", "Agility"], ["int", "Intelligence"], ["all", "Universal"], [null, "Other"],
];
