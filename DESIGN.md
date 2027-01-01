# Dota 2 patch tracker and item recommender: design

A local app. `python app.py` starts a server on 127.0.0.1 and opens the browser.
Python 3.13 standard library only, no packages, no build step, plain HTML/CSS/JS.

## Files

| File | Purpose |
|---|---|
| `app.py`, `dota/server.py` | start script, HTTP routes, static files |
| `dota/net.py` | `fetch_json(url, ttl, validate=...)`: disk cache, rate limits, stale fallback |
| `dota/gamedata.py` | hero, item and ability lookups by id |
| `dota/classify.py` | classifies one patch line |
| `dota/patches.py` | patch list, normalised patch notes, per-entity history |
| `dota/stats.py` | downloads pro matches and builds the item model |
| `dota/recommend.py` | ranking, counter reasons, draft win chance |
| `dota/stratz.py` | STRATZ requests with the user's token |
| `dota/ranked.py` | buy rates and matchups by rank, from STRATZ |
| `dota/data/*.json` | hand-checked hero traits and item counters; `tags.json` defines the tags |
| `web/*` | the page |
| `dota/website.py`, `website/*` | the website version: data files, and the ranking in the browser |
| `.github/workflows/website.yml` | builds and publishes the website twice a day |
| `tests/*` | offline tests, `python -m unittest` from the project root |

## Rules for all modules

- All remote data goes through `net.fetch_json`. It returns `Fetched(data, fetched_at, stale, error)`.
- Never guess: when data is missing, stale or thin, the result says so in a field the page can show.
- Never hardcode the current patch. It comes from Valve's patch list.
- Text from remote sources is plain text in our JSON: HTML stripped, entities decoded. The page inserts it as text, never as HTML.
- Dates are `YYYY-MM-DD` strings. Times fetched are Unix seconds.

## gamedata.py

```python
hero(id) -> dict | None      # {id, key: "antimage", name: "Anti-Mage", icon, icon_small, attr, attack, roles?}
heroes() -> list[dict]       # sorted by name, real heroes only
item(id) -> dict | None      # {id, key: "blink", name, icon, cost, neutral_tier: None | 1..5, is_recipe}
items() -> list[dict]
item_by_key(key) -> dict | None
ability(id) -> dict | None   # {id, key, name, icon}
```

`key` has the `npc_dota_hero_` / `item_` prefix removed. The Spirit Bear (hero id 1961) resolves in `hero()` but is not in `heroes()`.

## patches.py

```python
patch_list(force=False) -> dict
# {current: "7.42a", current_major: "7.42", active: ["7.42", "7.42a"],
#  patches: [{version, date, major, is_letter}], newest first,
#  fetched_at, stale, error}

patch(version) -> dict       # one normalised patch, raises KeyError for an unknown version
# {version, date, major, fetched_at, stale, error,
#  general: [Group], items: [Entity], neutral_items: [Entity], neutral_creeps: [Entity], heroes: [Entity],
#  map: [TopicChange], timings: [TopicChange],
#  counts: {heroes: {buff, nerf, mixed, rework, new, removed, change}, items: {...}, neutral_items: {...}, map: n, timings: n}}

history(kind, id, versions=None) -> list
# newest first: [{version, date, entity: Entity}]. kind: "hero" | "item" (item covers neutral items too)
# versions defaults to patch_list()["active"]
```

```
Entity = {kind: "hero"|"item"|"neutral_item"|"creep"|"header", id, key, name, icon,
          status: null|"new"|"returning"|"reworked"|"removed",
          verdict: "buff"|"nerf"|"mixed"|"rework"|"new"|"removed"|"change",
          counts: {buff, nerf, rework, new, removed, neutral},
          groups: [Group]}
Group  = {title: str|null, kind: "base"|"ability"|"talent"|"facet"|"general", icon: str|null, changes: [Change]}
Change = {text, cls: "buff"|"nerf"|"rework"|"new"|"removed"|"neutral", confidence: "high"|"low",
          tags: ["map"|"timing", ...], info: str|null, aghanims: null|"scepter"|"shard",
          subtitle: str|null, children: [Change]}
TopicChange = {source: "Map Objectives" | hero or item name, section: "general"|"items"|..., change: Change}
```

Verdict: `new`/`removed`/`rework` from the status when set; otherwise compare top-level buffs with nerfs:
only buffs is `buff`, only nerfs is `nerf`, both is `mixed`, neither is `change`.
`general` and `neutral_creeps` lines have no owner, so they are never buff or nerf.

## HTTP API (patch part)

| Route | Returns |
|---|---|
| `GET /api/patches[?refresh=1]` | `patch_list()` |
| `GET /api/patch/<version>` | `patch(version)` |
| `GET /api/history?kind=hero&id=1` | `{entries: history(...)}` |
| `GET /api/gamedata` | `{heroes, items}` |

Errors: HTTP 4xx/5xx with `{"error": "plain sentence"}`.

## Recommender: what the data supports

Measured on 9,900 pro matches (OpenDota, 7.41 and 7.42). These findings are the reason for the design:

- Raw win rate by final item is misleading, because winning teams are richer. We use the corrected win effect:
  how much more often teams won after buying the item than their gold lead at that minute predicted.
- A win rate per hero + item + enemy is noise (about 9 games each). Never compute or show one.
- What pros buy changes strongly with the enemy draft. That is how the draft enters the ranking.
- Following the draft-specific buys showed no measurable win gain by itself. The page must not claim one.

So each item carries separate numbers, never blended into one fake percentage:
win effect with its interval, how much more often pros buy it into this draft, and the counter reasons.

## stats.py

```python
status() -> dict     # {state: "ready"|"building"|"missing"|"error", progress: str|None, built_at, patches: ["7.42","7.41"],
                     #  matches: {"7.42": n, "7.41": n}, through: "YYYY-MM-DD", stale: bool, error: str|None}
refresh() -> None    # starts a background build if none is running, returns at once
```

Uses the current and previous major patch from `patches.patch_list()`. Nothing about versions is hardcoded.
The model is saved under `cache/`, so a restart is instant and an old model keeps serving while a new one builds.
Samples from before the current patch are not used for items that were new, returning or reworked in it.

## recommend.py

```python
recommend(hero: int, allies: list[int], enemies: list[int], role: "any"|"core"|"support" = "any") -> dict
draft_chance(hero: int, allies: list[int], enemies: list[int]) -> dict
class NotReady(Exception)   # no model yet
# ValueError with a plain sentence for bad input (unknown hero, duplicates, more than 4 allies or 5 enemies)
```

Partial drafts work: any 0-4 allies and 0-5 enemies.

```
recommend() = {
  hero, allies: [hero], enemies: [hero], role,
  data: {patches, matches, hero_games, hero_games_current, through, stale, notes: [str]},
  stages: [{key: "early"|"mid"|"late", title, from_min: int, to_min: int|null, items: [Rec],     # ranked inside each stage
            most_bought: int|null}],                   # id of the listed item pros buy most into this draft
  build: [{id, upgrades: [id]}],          # up to 6 listed items that fit together, in buying order
  talents: {games, patch, previous, levels: [{level, choices, left: {name, pct}, right: {name, pct},   # pct: what pros usually take
            pick: "left"|"right"|null, by: "draft"|"usual", reasons: [as in Rec]}]} | null,
  neutrals: {games, patch, offered: int|null, tiers: [{tier, from, artifacts: [{item, pct}], enchantments: [{item, pct}]}]} | null,
  situational: [Rec]      # answers this enemy draft, but too rarely bought on this hero to rank by data
}
Rec = {
  item: {id, key, name, icon, cost}, rank,
  effect: {pts, lo, hi, games, games_current, hero_games} | null,     # percentage points, 95% interval
  raw_win_pct: float|null,
  buy: {hero_pct, draft_pct, lift} | null,        # normal buy rate, rate into this draft, ratio
  median_minute: float|null,
  drivers: [{hero_id, hero_name, lift, games}],   # enemies that push pros towards this item, strongest first
  reasons: [{text, kind: "counter"|"synergy", hero_id: int|null, hero_name, ability}],
  patch_changes: [{version, verdict}],            # active patches only
  confidence: "high"|"medium"|"low", confidence_note: str
}

draft_chance() = {win_pct, lo, hi, games, pairs: [{hero_id, side: "ally"|"enemy", win_pct, games}],
                  source: str, fetched_at, stale} | {unavailable: str}
```

`draft_chance` is the hero's ranked public win rate with these allies and against these enemies, before items.

## HTTP API (recommender part)

| Route | Returns |
|---|---|
| `GET /api/status` | `{stats: stats.status(), patch: {current, stale, error}, ranked: {ready, problem, ranks}}` |
| `GET /api/recommend?hero=1&allies=2,3&enemies=4,5&role=any` | `recommend()`; 503 `{error, status}` while there is no model |
| `GET /api/draft?hero=1&allies=2,3&enemies=4,5&rank=legend` | `draft_chance()`, plus `rank_name` and `note`; may take several seconds the first time |
| `GET /api/ranked?hero=1&rank=legend&role=core` | `ranked.items()`: `{rank_name, games, days, mixed, stale, items: {id: {pct, minute, win_pct, games}}}` or `{unavailable}` |
| `POST /api/refresh` | starts `stats.refresh()`, returns `status()` |