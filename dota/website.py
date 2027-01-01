"""Build the website version: the same page, with data files instead of the local server.

    python -m dota.website _site

web/ is copied, website/ replaces the parts that talk to the server, and data/ holds what the
server would answer. It never uses STRATZ: its rules do not allow showing the data on a public
site with a personal token.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from . import gamedata, net, patches, recommend, stats, talent_effects

WEB = net.ROOT / "web"
OVERRIDES = net.ROOT / "website"
CSP = ("default-src 'self'; img-src 'self' data: https://cdn.cloudflare.steamstatic.com; "
       "connect-src 'self' https://api.opendota.com; base-uri 'none'; form-action 'none'")
HEAD = '<meta charset="utf-8">\n'


def config() -> dict:
    """The settings of recommend.py, so that the JavaScript version cannot use other values."""
    names = ("TITLES", "PER_STAGE", "DRAFT_WEIGHT", "ALLY_SHARE", "ONE_HERO_CAP", "MIN_DRAFT_RATE", "MIN_BUYS",
             "ENOUGH_BUYS", "COMMON_RATE", "MIN_ROLE_GAMES", "REASONS_PATCH", "TRAIT_WORDS", "STRONG",
             "SUPPORT_BUDGET", "MAX_SITUATIONAL", "MIN_SITUATIONAL_RATE", "MIN_PUBLIC_GAMES",
             "BUILD_SIZE", "BUILD_RATE", "MAX_EARLY",
             "TALENT_CLEAR", "TALENT_DOUBT", "TALENT_RARE", "TALENT_ALLY", "TALENT_REASONS")
    return {name: getattr(recommend, name) for name in names} | {
        "NO_REASONS": sorted(recommend.NO_REASONS), "NO_SLOT": sorted(recommend.NO_SLOT), "STAGES": stats.STAGES,
        "LIFT_PRIOR": stats.LIFT_PRIOR, "PUBLIC_SQL": " ".join(recommend.PUBLIC_SQL.split())}


def advice_data(model: dict) -> dict:
    """Everything the item ranking needs, for one download."""
    return {"config": config(), "model": {key: value for key, value in model.items() if key != "pages"},
            "counters": stats.load_data("item_counters.json"), "traits": stats.load_data("hero_traits.json"),
            "verdicts": recommend._verdicts(), "effects": talent_effects.EFFECTS}


def build(out: Path) -> None:
    """Write the whole site to out. Raises when a source fails, so a broken site is never published."""
    status = stats.status()
    model = stats.build() if status["stale"] or status["state"] != "ready" else stats.model()
    if len(model["talents"]) < 0.9 * len(gamedata.heroes()):
        raise RuntimeError(f"Only {len(model['talents'])} heroes have talents.")
    listing = patches.patch_list()
    if listing["stale"]:
        raise net.FetchError(f"The patch list is out of date ({listing['error']}).")

    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(WEB, out)
    shutil.copytree(OVERRIDES, out, dirs_exist_ok=True)
    page = (out / "index.html").read_text("utf-8")
    if HEAD not in page:
        raise RuntimeError("index.html has changed: there is no place for the security policy.")
    policy = f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
    (out / "index.html").write_text(page.replace(HEAD, HEAD + policy), "utf-8", newline="\n")

    def write(name: str, data) -> None:
        path = out / "data" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        path.write_text(text, "utf-8", newline="\n")

    write("status.json", {
        "stats": {"state": "ready", "progress": None, "built_at": model["built_at"], "patches": model["patches"],
                  "matches": model["matches"], "through": model["through"], "stale": False, "error": None},
        "patch": {"current": listing["current"], "stale": False, "error": None}})
    write("gamedata.json", {"heroes": gamedata.heroes(), "items": gamedata.items()})
    write("patches.json", listing)
    for entry in listing["patches"]:
        write(f"patch/{entry['version']}.json", patches.patch(entry["version"]))
    for hero in gamedata.heroes():
        write(f"history/{hero['id']}.json", {"entries": patches.history("hero", hero["id"])})
    write("advice.json", advice_data(model))


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the website version")
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out.resolve()
    if out in (net.ROOT, *net.ROOT.parents) or (out.exists() and not (out / "data" / "status.json").exists()):
        parser.exit(1, f"{out} is not an earlier build, so it will not be replaced.\n")
    build(out)
    size = sum(path.stat().st_size for path in out.rglob("*") if path.is_file())
    print(f"Built {out}: {size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
