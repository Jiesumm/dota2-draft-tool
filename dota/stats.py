"""Item statistics from professional matches: download, bias correction, saved model.

Raw item win rates flatter whatever rich teams buy. So every purchase is compared
with the win chance the buyer's team already had from its gold lead at that minute;
what is left over is the item's "win effect".
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import traceback
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import NamedTuple
from urllib.parse import quote

from . import gamedata, net, patches

DATA_DIR = Path(__file__).resolve().parent / "data"
MODEL_NAME = "item_model.json"
FORMAT = 2  # raise it when the model layout changes, so an old file is rebuilt
MODEL_MAX_AGE = net.DAY

EXPLORER = "https://api.opendota.com/api/explorer?sql="
# One query costs 10 of the 60 units allowed per minute, so 4 a minute leaves some to spare.
EXPLORER_CALLS, EXPLORER_WINDOW = 4, 61.0
PAGE = 2000          # matches per query: about 6 MB, well inside the 15 s query limit
_RETRYABLE = re.compile(r"\b(429|500|502|503|504)\b|URLError|Timeout|timed out|Connection", re.I)


class BuildError(RuntimeError):
    """The model could not be built; the message is a plain sentence."""


def load_data(name: str) -> dict:
    with open(DATA_DIR / name, encoding="utf-8") as fh:
        return json.load(fh)


# --- Download -------------------------------------------------------------

_slot_lock = threading.Lock()
_slots: deque[float] = deque(maxlen=EXPLORER_CALLS)  # start times of the last queries


def _wait_for_slot() -> None:
    """Queue behind other queries without holding the lock while sleeping."""
    with _slot_lock:
        now = time.monotonic()
        full = len(_slots) == EXPLORER_CALLS
        slot = max(now, _slots[0] + EXPLORER_WINDOW) if full else now
        _slots.append(slot)
    time.sleep(slot - now)


def _is_cached(url: str, ttl: float) -> bool:
    try:
        return time.time() - net.cache_path(url).stat().st_mtime < ttl
    except OSError:
        return False


def _check_rows(data) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        raise ValueError((data.get("err") if isinstance(data, dict) else None) or "no rows")


def explorer_url(sql: str) -> str:
    return EXPLORER + quote(" ".join(sql.split()))


def explorer(sql: str, ttl: float, attempts: int = 4) -> net.Fetched:
    """Run one OpenDota query. The result is stale when only an old copy was available."""
    url = explorer_url(sql)
    for attempt in range(attempts):
        if attempt:
            time.sleep(20 * 2 ** (attempt - 1))
        if not _is_cached(url, ttl):
            _wait_for_slot()
        last = attempt == attempts - 1
        try:
            fetched = net.fetch_json(url, ttl, timeout=60, retries=0, validate=_check_rows)
            if not fetched.stale or last or not _RETRYABLE.search(fetched.error or ""):
                return fetched
        except net.FetchError as exc:
            if last or not _RETRYABLE.search(str(exc)):
                raise
    raise AssertionError("unreachable")


# One row per player: purchases as "item:second", and the gold curve on slot 0 only.
PURCHASES_SQL = """
WITH ms AS (
 SELECT m.match_id, m.radiant_win, m.start_time, m.radiant_gold_adv AS adv
 FROM matches m JOIN match_patch mp USING (match_id)
 WHERE mp.patch='{patch}' AND m.version IS NOT NULL AND m.radiant_gold_adv IS NOT NULL
  AND m.match_id > {after}
 ORDER BY m.match_id LIMIT {limit}
), b AS (
 SELECT ms.match_id, pm.player_slot, e->>'key' AS k, min((e->>'time')::int) AS t
 FROM ms JOIN player_matches pm USING (match_id) CROSS JOIN LATERAL unnest(pm.purchase_log) AS e
 LEFT JOIN items i ON i.name = 'item_' || (e->>'key')
 WHERE (i.cost >= 1300 OR i.id IS NULL OR e->>'key' IN ({cheap})) AND e->>'key' NOT LIKE 'recipe%'
 GROUP BY 1,2,3
), bb AS (
 SELECT match_id, player_slot, string_agg(k || ':' || t, ',' ORDER BY t) AS buys FROM b GROUP BY 1,2
)
SELECT ms.match_id AS m, pm.hero_id AS h, (pm.player_slot<128)::int AS r, ms.radiant_win::int AS w,
 ms.start_time AS s, pm.net_worth AS n, bb.buys AS b,
 CASE WHEN pm.player_slot=0 THEN array_to_string(ms.adv,',') END AS a
FROM ms JOIN player_matches pm USING (match_id)
 LEFT JOIN bb ON bb.match_id=pm.match_id AND bb.player_slot=pm.player_slot
ORDER BY ms.match_id, pm.player_slot"""


def _is_tracked(entry: dict) -> bool:
    """Wards and smoke are bought in every game, so they say nothing about a draft."""
    return entry["category"] != "consumable" or any(
        a["tag"] == "invisibility" for a in entry["answers"])


def _purchases_sql(patch: str, after: int) -> str:
    if not re.fullmatch(r"\d+\.\d+", patch):
        raise BuildError(f"Unexpected patch name {patch!r}.")
    cheap = sorted(key for key, entry in load_data("item_counters.json").items()
                   if entry["cost"] < 1300 and _is_tracked(entry))
    return PURCHASES_SQL.format(patch=patch, after=after, limit=PAGE,
                                cheap=",".join(f"'{key}'" for key in cheap))


@dataclass(slots=True)
class Player:
    hero: int
    radiant: bool
    core: bool                    # farm rank 1-3 in the team, by final net worth
    buys: list[tuple[str, int]]   # (item key, second), in order


@dataclass(slots=True)
class Match:
    id: int
    start: int
    current: bool                 # played on the current major patch
    radiant_win: bool
    lead: list[int]               # Radiant gold lead per minute
    players: list[Player]


def _parse_matches(rows: list[dict], current: bool) -> list[Match]:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["m"]].append(row)
    matches = []
    for match_id, group in grouped.items():
        curve = next((row["a"] for row in group if row.get("a")), None)
        if len(group) != 10 or not curve or any(not row["h"] for row in group):
            continue
        rank = {}
        for side in (0, 1):
            team = sorted((r for r in group if r["r"] == side), key=lambda r: -(r["n"] or 0))
            rank |= {r["h"]: place for place, r in enumerate(team)}
        players = []
        for row in group:
            buys = [entry.rsplit(":", 1) for entry in (row["b"] or "").split(",") if entry]
            players.append(Player(row["h"], bool(row["r"]), rank[row["h"]] < 3,
                                  [(key, int(second)) for key, second in buys]))
        first = group[0]
        matches.append(Match(int(match_id), int(first["s"]), current, bool(first["w"]),
                             [int(x) for x in curve.split(",")], players))
    return matches


def _download(patch: str, full_ttl: float, last_ttl: float, current: bool, progress
              ) -> tuple[list[Match], list[str]]:
    """All matches of one major patch, page by page. Complete pages stay cached for long."""
    matches, urls, after = [], [], 0
    while True:
        progress(f"Downloading {patch} matches ({len(matches):,} so far)")
        sql = _purchases_sql(patch, after)
        page = explorer(sql, full_ttl)
        ids = {row["m"] for row in page.data["rows"]}
        if len(ids) < PAGE and page.age > last_ttl:  # the last page is still growing
            page = explorer(sql, last_ttl)
            ids = {row["m"] for row in page.data["rows"]}
        if page.stale:
            raise BuildError(f"OpenDota did not answer ({page.error}).")
        urls.append(explorer_url(sql))
        matches += _parse_matches(page.data["rows"], current)
        if len(ids) < PAGE:
            return matches, urls
        after = max(int(i) for i in ids)


# --- What can be bought ---------------------------------------------------

@dataclass(slots=True)
class Item:
    key: str
    cost: int
    parts: list[str] = field(default_factory=list)
    known: bool = False           # listed in item_counters.json
    since: int | None = None      # only matches from this time on count (new or reworked item)
    removed: bool = False
    base: str = ""                # counts as this item: Dagon 2-5 count as Dagon

    def __post_init__(self):
        self.base = self.base or self.key


def _timestamp(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def _parts() -> dict[str, list[str]]:
    """Components by item key. Valve stores them on the recipe entry."""
    rows = net.fetch_json(gamedata.VALVE.format("itemlist"), net.DAY).data
    rows = rows["result"]["data"]["itemabilities"]
    names = {row["id"]: row["name"].removeprefix("item_") for row in rows}
    return {row["name"].removeprefix("item_recipe_"):
            [names[i] for i in row["recipes"][0]["items"] if i in names]
            for row in rows if row["name"].startswith("item_recipe_") and row.get("recipes")}


def _catalog(active: list[str]) -> dict[str, Item]:
    """Every item with a price, plus what the active patches did to its availability."""
    known = {key for key, entry in load_data("item_counters.json").items() if _is_tracked(entry)}
    parts = _parts()
    items = {}
    for row in gamedata.items():
        if not row["is_recipe"] and row["neutral_tier"] is None:
            items[row["key"]] = Item(row["key"], row["cost"] or 0, parts.get(row["key"], []),
                                     row["key"] in known)
    for version in active:
        notes = patches.patch(version)
        for entity in notes["items"]:
            item = items.get(entity["key"])
            if item and entity["status"]:
                item.removed = entity["status"] == "removed"
                item.since = _timestamp(notes["date"])
    for key, item in items.items():
        level_one = re.sub(r"_\d$", "", key)
        if level_one in known and not item.known:
            item.base = level_one
    return items


def _goal_items(items: dict[str, Item], matches: list[Match]) -> set[str]:
    """Items worth recommending: known ones, plus finished items a new patch added.

    The item list still holds removed items with prices, so an item must also have
    been bought on the current patch once there are enough matches to tell.
    """
    old, new = Counter(), Counter()
    played = Counter(match.current for match in matches)
    for match in matches:
        for player in match.players:
            keys = {items[key].base for key, _ in player.buys if key in items}
            (new if match.current else old).update(keys)
    used_in_others = {part for item in items.values() for part in item.parts}
    goals = set()
    for key, item in items.items():
        if item.removed or not (old[key] or new[key]):
            continue
        finished = (item.parts and key not in used_in_others and item.since and new[key] >= 5
                    and (item.cost >= 1300 or not item.cost))
        expected = old[key] * played[True] / played[False] if played[False] else 0
        vanished = not new[key] and (expected >= 5 or not old[key])
        if (item.known or finished) and not vanished:
            goals.add(key)
    return goals


# --- Win chance from the gold lead ----------------------------------------

LAST_MINUTE = 65


def sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-max(-30.0, min(30.0, x))))


def logit(p: float) -> float:
    p = min(0.999, max(0.001, p))
    return math.log(p / (1 - p))


def _fit_line(points: list[tuple[float, float, int]]) -> tuple[float, float]:
    """Logistic regression y ~ sigmoid(offset + c + b * x) by Newton steps."""
    c = b = 0.0
    for _ in range(20):
        g0 = g1 = h01 = 0.0
        h00 = h11 = 1e-6
        for offset, x, y in points:
            p = sigmoid(offset + c + b * x)
            error, weight = y - p, p * (1 - p)
            g0 += error
            g1 += error * x
            h00 += weight
            h01 += weight * x
            h11 += weight * x * x
        det = h00 * h11 - h01 * h01
        if det < 1e-9:
            break
        dc, db = (h11 * g0 - h01 * g1) / det, (h00 * g1 - h01 * g0) / det
        c, b = c + dc, b + db
        if abs(dc) + abs(db) < 1e-6:
            break
    return c, b


def fit_win_curve(matches: list[Match]) -> list[tuple[float, float]]:
    """P(Radiant wins) per minute from its gold lead in thousands, pooled over 3 minutes."""
    curve = [(0.0, 0.0)]
    for minute in range(LAST_MINUTE + 1):
        points = [(0.0, match.lead[m] / 1000, int(match.radiant_win)) for match in matches
                  for m in (minute - 1, minute, minute + 1) if 0 <= m < len(match.lead)]
        curve.append(_fit_line(points) if len(points) >= 600 else curve[-1])
    return curve[1:]


# --- Purchases ------------------------------------------------------------

# Items bought at different times cannot be compared fairly, so all ranking is per stage.
STAGES = (("early", 0, 15), ("mid", 15, 28), ("late", 28, None))


def stage_of(minute: float) -> str:
    return next(key for key, _, end in STAGES if end is None or minute < end)


@dataclass(slots=True)
class Buy:
    match: Match
    player: Player
    key: str
    second: int
    expected: float               # log-odds of winning at that moment
    wealth: float                 # value of the buyer's items so far, in thousands
    residual: float               # won (1 or 0), then minus the expected chance

    @property
    def group(self) -> tuple[bool, int]:
        minute = self.second // 60
        return self.player.core, min(minute // 5, 6) if minute < 35 else 7

    @property
    def phase(self) -> tuple[int, str]:
        return self.player.hero, stage_of(self.second / 60)


def _counts(item: Item, match: Match) -> bool:
    return item.since is None or (match.current and match.start >= item.since)


def _all_buys(matches, items, goals, curve, strength) -> list[Buy]:
    """First purchase of every goal item, with the win chance the team had before it."""
    buys = []
    for match in matches:
        draft = sum(strength[p.hero] * (1 if p.radiant else -1) for p in match.players)
        for player in match.players:
            owned, wealth, seen = set(), 0.0, set()
            won = match.radiant_win == player.radiant
            sign = 1 if player.radiant else -1
            for key, second in player.buys:
                item = items.get(key)
                if item is None:
                    continue
                used = [items[part].cost for part in set(item.parts) if part in owned]
                wealth += (item.cost - sum(used)) / 1000
                owned.add(key)
                base = item.base
                if base not in goals or base in seen or not _counts(items[base], match):
                    continue
                seen.add(base)
                minute = max(0, second // 60)
                c, b = curve[min(minute, LAST_MINUTE)]
                lead = match.lead[min(minute, len(match.lead) - 1)] / 1000
                buys.append(Buy(match, player, base, max(0, second),
                                sign * (c + b * lead + draft), wealth, float(won)))
    return buys


def _wealth_cell(buy: Buy) -> tuple[bool, int]:
    return buy.player.core, min(30, buy.second // 120)


def _set_residuals(buys: list[Buy]) -> None:
    """Replace won/lost with won minus expected.

    The expectation also covers the buyer's own wealth against others with the same
    role and minute, and is levelled per role and time: without that, late items look
    good only because teams still buying things late tend to win.
    """
    totals = defaultdict(lambda: [0, 0.0])
    for buy in buys:
        total = totals[_wealth_cell(buy)]
        total[0] += 1
        total[1] += buy.wealth
    groups = defaultdict(list)
    for buy in buys:
        count, wealth = totals[_wealth_cell(buy)]
        buy.wealth -= wealth / count
        groups[buy.group].append(buy)
    for group in groups.values():
        c, b = _fit_line([(buy.expected, buy.wealth, int(buy.residual)) for buy in group])
        for buy in group:
            buy.residual -= sigmoid(buy.expected + c + b * buy.wealth)


def _hero_strengths(matches: list[Match], curve) -> dict[int, float]:
    """How much each hero wins beyond its team's gold lead, in log-odds.

    Some drafts simply win more from even gold. Leaving that out would credit or blame
    the items those heroes happen to buy. Every match counts once in the ridge fit.
    """
    offsets, results, weights, heroes = [], [], [], defaultdict(list)
    for match in matches:
        minutes = list(range(10, len(match.lead), 5)) or [len(match.lead) - 1]
        for minute in minutes:
            c, b = curve[min(minute, LAST_MINUTE)]
            for player in match.players:
                heroes[player.hero].append((len(offsets), 1 if player.radiant else -1))
            offsets.append(c + b * match.lead[minute] / 1000)
            results.append(int(match.radiant_win))
            weights.append(1 / len(minutes))
    strength = dict.fromkeys(heroes, 0.0)
    for _ in range(8):
        for hero, points in heroes.items():
            slope, curvature = -STRENGTH_RIDGE * strength[hero], STRENGTH_RIDGE
            for i, sign in points:
                p = sigmoid(offsets[i])
                slope += weights[i] * sign * (results[i] - p)
                curvature += weights[i] * p * (1 - p)
            step = slope / curvature
            strength[hero] += step
            for i, sign in points:
                offsets[i] += sign * step
    return strength


# --- The model ------------------------------------------------------------

# Measured on 9,866 matches of 7.41 and 7.42. Pseudo-counts for shrinking and the noise per
# purchase: chosen so that effects learned on one half of the matches, or on 7.41, predict
# the other half, or 7.42, with a slope near 1.
ITEM_PRIOR, ITEM_NOISE = 1500, 0.105
HERO_ITEM_PRIOR, HERO_ITEM_NOISE = 700, 0.184
STAGE_PRIOR = 1000
STRENGTH_RIDGE = 80.0
# A new patch changes what pros buy so much that the old buy rate is worth only 10 games.
RATE_PRIOR = 10
LIFT_PRIOR = 60    # pseudo-purchases for "bought more often against this hero"
STEP_SECONDS = 480  # an item merged into a bigger one within 8 minutes was a component

ROLES = ("any", "core", "support")


class Row(NamedTuple):
    """One item on one hero in one role."""
    games: int            # matches in which the item was available in its current form
    games_current: int
    buys: int
    buys_current: int
    wins: int             # among buys
    rate: float           # expected buy rate on the current patch
    minute: float         # median purchase minute


def _roles(player: Player) -> tuple[str, str]:
    return "any", "core" if player.core else "support"


def _steps(matches, items, goals) -> dict[int, list[str]]:
    """Items that are only a component for each hero: most buys soon become something bigger."""
    builds_into = defaultdict(list)
    for key, item in items.items():
        for part in item.parts:
            builds_into[part].append(key)
    parts = [key for key in goals if builds_into[key]]
    total, merged = Counter(), Counter()
    for match in matches:
        for player in match.players:
            bought = dict(reversed(player.buys))  # first purchase of each item
            for key in parts:
                if (second := bought.get(key)) is None:
                    continue
                soon = any(second <= bought.get(bigger, -1) <= second + STEP_SECONDS
                           for bigger in builds_into[key])
                for hero in (player.hero, None):
                    total[(hero, key, match.current)] += 1
                    merged[(hero, key, match.current)] += soon

    steps = defaultdict(list)
    for key in parts:
        old, new = ((total[(None, key, current)], merged[(None, key, current)])
                    for current in (False, True))
        # Only current recipes are known. A jump in the share means that the recipe changed.
        changed = old[0] and new[0] >= 50 and abs(old[1] / old[0] - new[1] / new[0]) > 0.1
        used = (True,) if changed else (False, True)
        usual = sum(merged[(None, key, c)] for c in used) / (sum(total[(None, key, c)] for c in used) or 1)
        for hero in {hero for hero, item, _ in total if item == key and hero is not None}:
            count, hits = (sum(table[(hero, key, c)] for c in used) for table in (total, merged))
            if (hits + 10 * usual) / (count + 10) >= 0.5:
                steps[hero].append(key)
    return steps


class _Rates:
    """Buy counts per hero, role and item, separately for the old and the current patch."""

    def __init__(self, matches, items, goals):
        self.items, self.goals = items, goals
        self.games, self.buys, self.wins = Counter(), Counter(), Counter()
        self.minutes = defaultdict(list)
        restricted = [key for key in goals if items[key].since]
        for match in matches:
            for player in match.players:
                bought = self.bought(player)
                won = match.radiant_win == player.radiant
                for role in _roles(player):
                    for who in (player.hero, None):  # None: all heroes together
                        cell = (who, role, match.current)
                        self.games[cell] += 1
                        for key in restricted:
                            self.games[cell + (key,)] += _counts(items[key], match)
                        for key, second in bought.items():
                            if _counts(items[key], match):
                                self.buys[cell + (key,)] += 1
                                self.wins[cell + (key,)] += won
                                self.minutes[(who, role, key)].append(second)

    def bought(self, player: Player) -> dict[str, int]:
        found = {}
        for key, second in player.buys:
            if key in self.items and self.items[key].base in self.goals:
                found.setdefault(self.items[key].base, second)
        return found

    def available(self, who, role: str, current: bool, key: str) -> int:
        cell = (who, role, current)
        return self.games[cell + (key,)] if self.items[key].since else self.games[cell]

    def rate(self, hero: int, role: str, current: bool, key: str) -> float:
        """Buy rate, leaning on the other patch or on all heroes where data is thin."""
        def share(who, patch, fallback, weight):
            games = self.available(who, role, patch, key)
            buys = self.buys[(who, role, patch, key)]
            return (buys + weight * fallback) / (games + weight) if games + weight else 0.0

        overall = share(None, False, 0.0, 0) or share(None, True, 0.0, 0)
        old = share(hero, False, overall, 2)
        return share(hero, True, old, RATE_PRIOR) if current else old

    def row(self, hero: int, role: str, key: str) -> Row | None:
        old, new = self.buys[(hero, role, False, key)], self.buys[(hero, role, True, key)]
        if old + new < 3:
            return None
        minutes = self.minutes[(hero, role, key)]
        if len(minutes) < 10:
            minutes = self.minutes[(None, role, key)]
        current = self.available(hero, role, True, key)
        return Row(self.available(hero, role, False, key) + current, current, old + new, new,
                   self.wins[(hero, role, False, key)] + self.wins[(hero, role, True, key)],
                   round(self.rate(hero, role, True, key), 4), round(median(minutes) / 60, 1))


def _lifts(matches, rates: _Rates) -> dict[str, dict[str, dict[int, list[float]]]]:
    """Purchases seen and expected, per item and other hero on the enemy or own team.

    Expected is the sum of the buyers' normal buy rates, so the ratio is not distorted by
    which heroes happen to meet each other.
    """
    normal = {}
    for hero in {who for who, *_ in rates.games if who is not None}:
        for role in ROLES[1:]:
            for current in (False, True):
                if rates.games[(hero, role, current)]:
                    found = {key: rates.rate(hero, role, current, key) for key in rates.goals}
                    normal[(hero, role, current)] = [(k, q) for k, q in found.items() if q >= 0.02]
    cells = {side: defaultdict(lambda: defaultdict(lambda: [0, 0.0])) for side in ("enemy", "ally")}
    for match in matches:
        for player in match.players:
            bought = rates.bought(player)
            others = [("ally" if other.radiant == player.radiant else "enemy", other.hero)
                      for other in match.players if other is not player]
            for key, rate in normal[(player.hero, _roles(player)[1], match.current)]:
                if not _counts(rates.items[key], match):
                    continue
                hit = key in bought
                for side, other in others:
                    cell = cells[side][key][other]
                    cell[0] += hit
                    cell[1] += rate
    return {side: {key: {hero: [cell[0], round(_expected_one_sided(cell, cells[other][key].get(hero)), 1)]
                         for hero, cell in heroes.items() if cell[1] >= 5}
                   for key, heroes in found.items()}
            for (side, found), other in zip(cells.items(), ("ally", "enemy"))}


def _expected_one_sided(cell: list[float], other: list[float] | None) -> float:
    """Expected purchases, corrected for what both teams do in games with this hero.

    Some heroes are picked in shorter or lower-level games, where everyone buys fewer big
    items. That is no reaction to the hero, so the part of the lift that both the hero's team
    and the other team show is moved into the expectation. Measured: this predicts better
    which of the two teams in an unseen match buys an item.
    """
    seen, expected = cell
    if not other:
        return expected
    mine, theirs = (math.log((s + LIFT_PRIOR) / (e + LIFT_PRIOR)) for s, e in (cell, other))
    shared = min(mine, theirs, key=abs) if mine * theirs > 0 else 0.0
    return (expected + LIFT_PRIOR) * math.exp(shared) - LIFT_PRIOR


def _shrunken_means(buys, key_of, prior, baseline=lambda buy: 0.0) -> tuple[dict, Counter]:
    """Mean residual above the baseline per key, pulled towards zero where data is thin."""
    count, total = Counter(), defaultdict(float)
    for buy in buys:
        key = key_of(buy)
        count[key] += 1
        total[key] += buy.residual - baseline(buy)
    return {key: total[key] / (n + prior) for key, n in count.items()}, count


def fit(matches: list[Match], items: dict[str, Item], progress=lambda text: None) -> dict:
    """Everything the recommender needs, from parsed matches and the item catalog."""
    goals = _goal_items(items, matches)
    progress("Fitting the win chance from the gold lead")
    curve = fit_win_curve(matches)
    strength = _hero_strengths(matches, curve)
    progress("Measuring item effects")
    buys = _all_buys(matches, items, goals, curve, strength)
    _set_residuals(buys)
    effect, _ = _shrunken_means(buys, lambda buy: buy.key, ITEM_PRIOR)
    # A hero can do better or worse than its gold lead suggests for a whole stage of the
    # game. That is no merit of the items, so it comes out before items are compared.
    stage, _ = _shrunken_means(buys, lambda buy: buy.phase, STAGE_PRIOR, lambda buy: effect[buy.key])
    for buy in buys:
        buy.residual -= stage[buy.phase]
    effect, count = _shrunken_means(buys, lambda buy: buy.key, ITEM_PRIOR)
    on_hero, hero_count = _shrunken_means(buys, lambda buy: (buy.player.hero, buy.key),
                                          HERO_ITEM_PRIOR, lambda buy: effect[buy.key])
    recent = Counter(buy.key for buy in buys if buy.match.current)

    progress("Counting what pros buy in which draft")
    rates = _Rates(matches, items, goals)
    steps = _steps(matches, items, goals)
    heroes = {}
    for hero in sorted({player.hero for match in matches for player in match.players}):
        entry = heroes[hero] = {"games": {}, "rows": {}, "effects": {}, "steps": sorted(steps[hero])}
        for role in ROLES:
            old, new = (rates.games[(hero, role, current)] for current in (False, True))
            entry["games"][role] = [old + new, new]
            rows = {key: rates.row(hero, role, key) for key in sorted(goals)}
            entry["rows"][role] = {key: row for key, row in rows.items() if row}
        for key in entry["rows"]["any"]:
            variance = (ITEM_NOISE / (count[key] + ITEM_PRIOR)
                        + HERO_ITEM_NOISE / (hero_count[(hero, key)] + HERO_ITEM_PRIOR))
            entry["effects"][key] = [round(effect[key] + on_hero[(hero, key)], 5),
                                     round(math.sqrt(variance), 5)]
    return {
        "items": {key: {"buys": count[key], "buys_current": recent[key],
                        "parts": [part for part in items[key].parts if part in goals],
                        "since": items[key].since}
                  for key in sorted(goals)},
        "heroes": heroes,
        "lifts": _lifts(matches, rates),
    }


# --- Build, save, load ----------------------------------------------------

_lock = threading.Lock()
_model: dict | None = None
_model_checked = False
_building = False
_progress: str | None = None
_error: str | None = None


def _model_path() -> Path:
    return net.CACHE_DIR / MODEL_NAME


def _set_progress(text: str | None) -> None:
    global _progress
    _progress = text


def two_majors(listing: dict) -> tuple[str, str, int]:
    """Current and previous major patch, and the release time of the current one."""
    current = listing["current_major"]
    previous = next((p["major"] for p in listing["patches"] if p["major"] != current), None)
    if not current or not previous:
        raise BuildError("The patch list is empty, so the current patch is unknown.")
    released = min(_timestamp(p["date"]) for p in listing["patches"] if p["major"] == current)
    return current, previous, released


def build() -> dict:
    """Download what is missing, fit the model and save it. Raises on any failure."""
    listing = patches.patch_list()
    current, previous, released = two_majors(listing)
    items = _catalog(listing["active"])
    # Pages of the old patch are final once fetched two days after it ended.
    settled = max(6 * net.HOUR, time.time() - released - 2 * net.DAY)
    new, new_urls = _download(current, 7 * net.DAY, net.HOUR, True, _set_progress)
    old, old_urls = _download(previous, min(30 * net.DAY, settled), min(30 * net.DAY, settled),
                              False, _set_progress)
    matches = new + old
    if len(matches) < 500:
        raise BuildError(f"Only {len(matches)} matches were found, too few for a useful model.")
    model = fit(matches, items, _set_progress)
    model |= {
        "format": FORMAT, "built_at": time.time(), "patches": [current, previous],
        "active": listing["active"],
        "matches": {current: len(new), previous: len(old)},
        "through": datetime.fromtimestamp(max(m.start for m in matches), timezone.utc)
        .strftime("%Y-%m-%d"),
        "pages": new_urls + old_urls,
    }
    model = json.loads(json.dumps(model))  # the same shape as after loading it from disk
    _save(model)
    return model


def _save(model: dict) -> None:
    path = _model_path()
    try:
        old_pages = set(json.loads(path.read_text("utf-8"))["pages"])
    except (OSError, ValueError, KeyError, TypeError):
        old_pages = set()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(model, fh, separators=(",", ":"))
    os.replace(tmp, path)
    for url in old_pages - set(model["pages"]):  # downloads that nothing uses any more
        net.cache_path(url).unlink(missing_ok=True)


def model() -> dict | None:
    """The model in use, or None before the first build."""
    global _model, _model_checked
    with _lock:
        if not _model_checked:
            _model_checked = True
            try:
                with open(_model_path(), encoding="utf-8") as fh:
                    saved = json.load(fh)
                _model = saved if saved["format"] == FORMAT else None
            except (OSError, ValueError, KeyError, TypeError):
                _model = None  # missing or damaged: a build replaces it
        return _model


def _run_build() -> None:
    global _model, _building, _error
    try:
        built, error = build(), None
    except (BuildError, net.FetchError) as exc:
        built, error = None, str(exc)
    except Exception as exc:  # the thread must always report back
        traceback.print_exc()
        built, error = None, f"The statistics could not be built ({type(exc).__name__}: {exc})."
    with _lock:
        _model, _error = built or _model, error
        _building = False
        _set_progress(None)


def refresh() -> None:
    """Start a background build unless one is running."""
    global _building
    model()  # an old model keeps serving while the new one is built
    with _lock:
        if _building:
            return
        _building = True
        _set_progress("Starting")
    threading.Thread(target=_run_build, daemon=True, name="stats-build").start()


def status() -> dict:
    found = model()
    state = "building" if _building else "ready" if found else "error" if _error else "missing"
    stale = True
    if found:
        stale = time.time() - found["built_at"] > MODEL_MAX_AGE
        try:
            stale = stale or patches.patch_list()["active"] != found["active"]
        except net.FetchError:
            pass  # no patch list right now: judge by age only
    return {
        "state": state, "progress": _progress, "built_at": found and found["built_at"],
        "patches": found["patches"] if found else [], "matches": found["matches"] if found else {},
        "through": found and found["through"], "stale": stale, "error": _error,
    }
