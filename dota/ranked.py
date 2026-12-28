"""What ranked players buy and how heroes match up, by rank, from STRATZ.

There is no win effect here on purpose. STRATZ gives totals without gold leads, and on pro
matches, where the answer is known, totals miss an item's effect by 2 to 4 points while
items differ by about 1. So ranked numbers never change the order of the item list.
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict

from . import gamedata, net, patches, stats, stratz

RANKS = {
    "all": ("All ranks", None),
    "herald": ("Herald\u2013Guardian", "HERALD_GUARDIAN"),
    "crusader": ("Crusader\u2013Archon", "CRUSADER_ARCHON"),
    "legend": ("Legend\u2013Ancient", "LEGEND_ANCIENT"),
    "divine": ("Divine\u2013Immortal", "DIVINE_IMMORTAL"),
}
POSITIONS = {"core": "[POSITION_1, POSITION_2, POSITION_3]", "support": "[POSITION_4, POSITION_5]"}
FIELDS = "itemId instance time matchCount winCount"
WEEK = 7 * net.DAY
MAX_WEEKS = 4
TTL = 12 * net.HOUR
MIN_GAMES = 200
# STRATZ misses half or more of these purchases, compared with OpenDota's own counts and with
# what pros buy (Bottle: with pros only). Wards, dust and gems are not in its data at all.
NOT_COUNTED = {"bottle", "aghanims_shard", "ghost", "essence_distiller", "consecrated_wraps"}


def status() -> dict:
    """Whether a token is there (not whether STRATZ accepts it), and the ranks to choose from."""
    problem = stratz.problem()
    return {"ready": problem is None, "problem": problem,
            "ranks": [{"key": key, "name": name} for key, (name, _) in RANKS.items()]}


def _weeks() -> tuple[list[int], bool]:
    """Start times of the weeks to use, newest first, and whether they hold older-patch games."""
    released = stats.two_majors(patches.patch_list())[2]
    newest = int(time.time()) // WEEK * WEEK
    whole = [start for start in range(newest, newest - MAX_WEEKS * WEEK, -WEEK) if start >= released]
    return whole or [newest], not whole


def _run(parts: list[str]) -> net.Fetched:
    return stratz.query("{ heroStats { %s } }" % " ".join(parts), ttl=TTL)


def _filter(start: int, rank: str, role: str = "any") -> str:
    found = f"week: {start}"
    if bracket := RANKS[rank][1]:
        found += f", bracketBasicIds: [{bracket}]"
    if role in POSITIONS:
        found += f", positionIds: {POSITIONS[role]}"
    return found


def matchups(hero: int, rank: str) -> dict:
    """Games and wins of the hero with and against every other hero.

    {games, wins, sides: {"ally"|"enemy": {hero: (games, wins)}}, days, fetched_at, stale, mixed}
    """
    weeks, mixed = _weeks()
    fetched = _run([f"w{start}: matchUp(heroId: {hero}, {_filter(start, rank)}, take: 200, matchLimit: 0) "
                    "{ vs { heroId2 matchCount winCount } with { heroId2 matchCount winCount } }"
                    for start in weeks])
    sides = {"ally": defaultdict(lambda: [0, 0]), "enemy": defaultdict(lambda: [0, 0])}
    for week in fetched.data["heroStats"].values():
        for entry in week or []:
            for side, name in (("enemy", "vs"), ("ally", "with")):
                for row in entry[name] or []:
                    cell = sides[side][row["heroId2"]]
                    cell[0] += row["matchCount"]
                    cell[1] += row["winCount"]
    games, wins = (round(sum(cell[i] for cell in sides["enemy"].values()) / 5) for i in (0, 1))
    end = min(weeks[0] + WEEK, fetched.fetched_at)
    return {"games": games, "wins": wins, "mixed": mixed,
            "sides": {side: {other: tuple(cell) for other, cell in cells.items() if cell[0]}
                      for side, cells in sides.items()},
            "days": [time.strftime("%Y-%m-%d", time.gmtime(t)) for t in (weeks[-1], end)],
            "fetched_at": fetched.fetched_at, "stale": fetched.stale}


def items(hero: int, rank: str, role: str) -> dict:
    """How often and when players at this rank buy each item on this hero.

    {rank_name, games, days, mixed, stale, items: {item id: {pct, minute, win_pct, games}}}
    or {unavailable: sentence}
    """
    try:
        return _items(hero, rank, role)
    except stratz.TokenError as exc:
        return {"unavailable": str(exc)}
    except net.FetchError as exc:
        return {"unavailable": f"Ranked numbers could not be loaded ({exc})."}


def forget_old() -> None:
    """One answer can take a megabyte, so heroes nobody looked up lately are dropped."""
    net.prune("api.stratz.com", 3 * net.DAY)


def _items(hero: int, rank: str, role: str) -> dict:
    name = RANKS[rank][0]
    # Item counts belong to the same games as the matchup counts, not to those of "stats".
    # "stats" covers fewer games, but it is the only one that tells the roles apart.
    all_games = matchups(hero, rank)
    weeks, _ = _weeks()
    parts = []
    for start in weeks:
        where = f"heroId: {hero}, {_filter(start, rank, role)}"
        parts += [f"i{start}: itemFullPurchase({where}, matchLimit: 0) {{ {FIELDS} }}",
                  f"b{start}: itemBootPurchase({where}) {{ {FIELDS} }}"]
        if role in POSITIONS:
            parts += [f"r{start}: stats(heroIds: [{hero}], {_filter(start, rank, role)}) {{ matchCount }}",
                      f"t{start}: stats(heroIds: [{hero}], {_filter(start, rank)}) {{ matchCount }}"]
    fetched = _run(parts)
    found = fetched.data["heroStats"]

    def total(prefix: str) -> int:
        return sum(row["matchCount"] or 0 for start in weeks for row in found[f"{prefix}{start}"] or [])

    games = all_games["games"]
    if role in POSITIONS:
        games = round(games * total("r") / total("t")) if total("t") else 0
    if games < MIN_GAMES:
        as_role = f" as {role}" if role in POSITIONS else ""
        return {"unavailable": f"There are only {games} recent {name} games of this hero{as_role}."}

    def rows(prefix: str):
        for start in weeks:
            for row in found[f"{prefix}{start}"] or []:
                if row["instance"] == 0 and row["time"] is not None and row["matchCount"]:  # the first one bought
                    yield row

    bought, won, minutes = Counter(), Counter(), defaultdict(Counter)
    for row in (*rows("i"), *rows("b")):
        bought[row["itemId"]] += row["matchCount"]
        won[row["itemId"]] += row["winCount"]
    for row in rows("i"):  # one row per minute
        minutes[row["itemId"]][row["time"]] += row["matchCount"]
    seconds = Counter()
    for row in rows("b"):  # one row per week, with the seconds of all its games added up
        seconds[row["itemId"]] += row["time"]
    result = {}
    for item, count in bought.items():
        if (gamedata.item(item) or {"key": None})["key"] in NOT_COUNTED:
            continue
        minute = _median(minutes[item]) if item in minutes else round(seconds[item] / count / 60)
        result[item] = {"pct": round(min(100.0, 100 * count / games), 1), "minute": minute,
                        "win_pct": round(100 * won[item] / count, 1), "games": count}
    return {"rank_name": name, "games": games, "days": all_games["days"], "mixed": all_games["mixed"],
            "stale": fetched.stale or all_games["stale"], "items": result}


def _median(minutes: Counter) -> int:
    half, seen = sum(minutes.values()) / 2, 0
    for minute in sorted(minutes):
        seen += minutes[minute]
        if seen >= half:
            return minute
    raise ValueError("no purchases")
