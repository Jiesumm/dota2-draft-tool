/** Compare two answers value by value. Used by parity.mjs, and usable in a browser too. */

const IGNORED = new Set(["stale", "fetched_at"]);
/** exp and log differ in the last bit between Python and browsers. On a rounding edge that
 *  moves the last shown digit of a computed number, and only of those listed here. */
const LAST_DIGIT = { pts: 0.1, lo: 0.1, hi: 0.1, win_pct: 0.1, draft_pct: 0.1, lift: 0.01 };

const almost = (a, b, key) => typeof a === "number" && typeof b === "number" && Math.abs(a - b) < 1.01 * (LAST_DIGIT[key] ?? 0);

function compare(python, script, path, found, name = "") {
  if (python !== null && typeof python === "object" && script !== null && typeof script === "object") {
    for (const key of new Set([...Object.keys(python), ...Object.keys(script)])) {
      if (!IGNORED.has(key)) compare(python[key], script[key], `${path}.${key}`, found, key);
    }
  } else if (python !== script && !almost(python, script, name)) {
    found.push(`${path}: Python ${JSON.stringify(python)}, website ${JSON.stringify(script)}`);
  }
}

export function differences(advisor, drafts) {
  const found = [];
  for (const { draft, role, rows, advice, chance } of drafts) {
    const name = `${JSON.stringify(draft)} ${role}`;
    compare(advice, advisor.recommend(...draft, role), `${name} items`, found);
    compare(chance, advisor.draftChance(...draft, rows), `${name} chance`, found);
  }
  return found;
}
