"""Write random drafts with the answers of dota/recommend.py, for tests/parity.mjs.

    python -m tests.parity_cases cases.json [count]
"""

import json
import random
import sys
import time
from unittest import mock

from dota import gamedata, net, ranked, recommend, stats


def public_rows(rng: random.Random, hero: int, heroes: list[int]) -> list[dict]:
    """Made-up win rates in the shape OpenDota returns. Some pairs are rare or missing."""
    rows = []
    for other in heroes:
        for side, share in (("enemy", 5), ("ally", 4)):
            games = rng.choice((0, 3, 40, 300, 900)) * share // 4
            if other != hero and games:
                rows.append({"other": other, "side": side, "g": str(games), "w": str(rng.randint(games * 2 // 5, games * 3 // 5)),
                             "oldest": 1798300000, "newest": 1798390000})
    return rows


def main() -> None:
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 300
    rng, heroes, cases = random.Random(2026), [hero["id"] for hero in gamedata.heroes()], []
    with mock.patch.object(ranked, "status", return_value={"ready": False}):
        for number in range(count):
            hero, *others = rng.sample(heroes, 10)
            hero = heroes[number] if number < len(heroes) else hero  # every hero at least once
            others = [other for other in others if other != hero]
            allies, enemies = others[:rng.randint(0, 4)], others[4:4 + rng.randint(0, 5)]
            role, rows = rng.choice(stats.ROLES), public_rows(rng, hero, heroes)
            with mock.patch.object(stats, "explorer", return_value=net.Fetched({"rows": rows}, time.time())):
                chance = recommend.draft_chance(hero, allies, enemies)
            cases.append({"draft": [hero, allies, enemies], "role": role, "rows": rows, "chance": chance,
                          "advice": recommend.recommend(hero, allies, enemies, role)})
    with open(sys.argv[1], "w", encoding="utf-8") as fh:
        json.dump(cases, fh)
    print(f"{len(cases)} drafts written")


if __name__ == "__main__":
    main()
