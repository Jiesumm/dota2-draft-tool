# Dota 2 draft tool

Shows which items to buy for your hero in a draft, and everything the current patch changed.

**Open it in your browser: https://jiesumm.github.io/dota2-draft-tool/**

The website needs nothing installed and works on any device. GitHub rebuilds it twice a day, so new
patches and matches show up by themselves. It has everything except the numbers for your own rank.

## Run it on your own computer

This version also has the numbers for your own rank. It needs Python 3.13 and an internet connection.

```powershell
python app.py
```

Run it in this folder. It opens http://127.0.0.1:8742/ in your browser. The first start downloads
the match data, so the item list takes a few minutes to appear. Press Ctrl+C in the console to stop it.

## How to read the item list

- **The six items:** the best-ranked items that at least 10% of pros buy on your hero, in the order they
  buy them. There is one pair of boots, at most two early items when there are enough others, and never
  an item next to one it is built into. In matches the tool had not seen, these items did about 0.7
  points better each than the gold lead predicted. What pros buy most did 0.1. Press "Why" under an item for the reasons.
- **Situational items:** strong answers to these enemies that pros rarely buy on your hero.
- **Other items:** everything else that was ranked, per stage of the game.
- **Win effect:** how much more often pro teams won after buying the item than their gold lead at
  that minute predicted, in percentage points, with a 95% interval. It sets the order. If the
  interval includes zero, the item may be no better than average.
- **Bought more often:** what pros do against these enemies compared with normal. It is a sign of
  what fits, not proof that it wins more.
- **Pros also buy these in most games:** common items that did not make the six, such as Black King Bar,
  which the win effect ranks too low because it is bought under pressure.
- **Reasons:** which enemy ability the item answers. These are written by hand, not measured.
- **Talents:** gold is the talent that fits the draft: what it does is compared with what the enemies and
  your allies do. Magic resistance counts more against magic damage, for example. The rules are written
  by hand. Pros lean the same way in their games, but only slightly, and no effect on winning could be
  measured. Against what pros usually take it needs a clear counter, and a talent that fewer than 1 in 5
  pros take is never picked. A dashed line is only the usual talent: it counters nobody in this draft.
- **Neutral items:** every artifact and enchantment per tier, ranked by how often pros take it on your
  hero. A game offers only 4 of the 12 artifacts in a tier, so take the highest one you are offered.
  Win rates are not used here: in the matches so far they are off by about 2 points, more than most
  artifacts differ.
- **Win chance before items:** from ranked games. With a STRATZ token it follows the rank you pick
  and covers up to four weeks of the current patch. Without one it covers all ranks for about a day.
- **Your rank:** how often and when players at the rank you pick buy the item (needs a STRATZ token).

## Numbers for your own rank

These come from STRATZ and need a free token:

1. Open https://stratz.com/api and log in with Steam.
2. Copy your token from "My Tokens".
3. Paste it into a text file called `stratz_token.txt`, next to `app.py`, and save. Git ignores
   this file, so it is never uploaded.

`python -m dota.stratz` checks it. The token is a password: do not share the file. The tool sends
it to STRATZ only. A token lasts about a year; after that, copy a new one.

## Limits

- The item order comes from pro matches. Ranked win rates per item are shown in the details only:
  without gold leads they cannot be corrected for teams that were already ahead, and a test on pro
  matches showed errors of 2 to 4 points while real differences are about 1.
- STRATZ does not count Bottle, Aghanim's Shard, Ghost Scepter, Essence Distiller, Consecrated
  Wraps, wards, dust and gems reliably, so those have no ranked numbers.
- There is no win rate per item against one enemy: about 9 games each is far too few.
- Most differences between good items are small, often below 1 point.
- Buff and nerf labels marked "best guess" can be wrong.

## Staying current

While it runs, the tool looks for a new patch every 30 minutes and rebuilds the match data once a
day or after a new patch. "Refresh data" does it at once. After a new major patch, the reasons in
`dota/data/` need a check by hand; the page says so until `REASONS_PATCH` in `dota/recommend.py`
is raised.

Data: Valve's patch notes, OpenDota and, with a token, STRATZ. Nothing about you is sent, apart from
the token to STRATZ.

## If the website stops updating

GitHub pauses the automatic rebuild when nothing in this repository has changed for 60 days. Open the
Actions tab, choose Website, and turn it on again.

## For developers

`DESIGN.md` describes the modules and the API. Run the tests with `python -m unittest`.

`python -m dota.website _site` builds the website. `website/recommend.js` is the ranking of
`dota/recommend.py` in JavaScript: change both together. `tests/parity.mjs` compares them on 400 drafts,
and GitHub does not publish the site when they differ.
