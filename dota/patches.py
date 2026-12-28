"""Patch list, normalised patch notes and per-hero or per-item history.

The source is Valve's own patch-notes feed. Its shape changes between patches, so
every section and field is treated as optional.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import quote

from . import gamedata, net
from .classify import classify

LIST_URL = "https://www.dota2.com/datafeed/patchnoteslist?language=english"
NOTES_URL = "https://www.dota2.com/datafeed/patchnotes?version={}&language=english"

LIST_TTL = 30 * net.MINUTE
NEWEST_TTL = net.HOUR  # Valve still edits the notes of the newest patch
RELEASED_TTL = 30 * net.DAY

SECTIONS = ("general", "items", "neutral_items", "neutral_creeps", "heroes")
CLASSES = ("buff", "nerf", "rework", "new", "removed", "neutral")
VERDICTS = ("buff", "nerf", "mixed", "rework", "new", "removed", "change")
STATUS_VERDICT = {"new": "new", "returning": "new", "reworked": "rework", "removed": "removed"}


# --- Patch list -----------------------------------------------------------

def _check_list(data) -> None:
    if not isinstance(data, dict) or not data.get("patches"):
        raise ValueError("no patches in the response")


def patch_list(force: bool = False) -> dict:
    fetched = net.fetch_json(LIST_URL, LIST_TTL, force=force, validate=_check_list)
    patches = []
    for row in fetched.data["patches"]:
        version = str(row.get("patch_number") or "").strip()
        parts = re.fullmatch(r"(\d+\.\d+)([a-z]*)", version)
        if not parts:
            continue
        # The timestamp is midnight Pacific time, which is the same day in UTC.
        day = datetime.fromtimestamp(row.get("patch_timestamp") or 0, timezone.utc)
        patches.append({"version": version, "date": day.strftime("%Y-%m-%d"),
                        "major": parts[1], "is_letter": bool(parts[2])})
    patches.reverse()  # Valve lists the oldest first
    patches.sort(key=lambda p: p["date"], reverse=True)
    major = patches[0]["major"] if patches else None
    return {
        "current": patches[0]["version"] if patches else None,
        "current_major": major,
        "active": [p["version"] for p in reversed(patches) if p["major"] == major],
        "patches": patches,
        "fetched_at": fetched.fetched_at, "stale": fetched.stale, "error": fetched.error,
    }


# --- Text -----------------------------------------------------------------

def _plain(text) -> str:
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", str(text or ""))
    return " ".join(html.unescape(text).split())


def _plain_lines(text) -> str | None:
    """Tooltips use <br> for lists: keep those as line breaks."""
    lines = [_plain(line) for line in re.split(r"<br\s*/?>|\n", str(text or ""))]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() or None


# --- Changes --------------------------------------------------------------

def _changes(notes, owned: bool = True) -> list[dict]:
    """Turn Valve's flat, indented list into nested changes."""
    top: list[dict] = []
    parents: list[tuple[int, dict]] = []
    subtitle = None
    for note in notes or []:
        raw = str(note.get("note") or "")
        text = _plain(raw)
        is_subtitle = re.search(r'class=["\']?Subtitle', raw)
        if is_subtitle or not text:  # a header, or a spacer that ends the section
            subtitle = text or None
            parents.clear()
            continue
        cls, confidence = classify(text, owned=owned)
        aghanims = note.get("aghanims")
        change = {
            "text": text, "cls": cls, "confidence": confidence, "tags": [],
            "info": _plain_lines(note.get("info")),
            "aghanims": aghanims if aghanims in ("scepter", "shard") else None,
            "subtitle": subtitle, "children": [],
        }
        level = note.get("indent_level") or 1
        while parents and parents[-1][0] >= level:
            parents.pop()
        (parents[-1][1]["children"] if parents else top).append(change)
        parents.append((level, change))
    return top


def _group(title, kind: str, icon, changes: list[dict]) -> dict:
    return {"title": title, "kind": kind, "icon": icon, "changes": changes}


# --- Map and timing tags --------------------------------------------------

def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.IGNORECASE)


_OBJECTIVE = (r"roshan|tormentor|twin gate|outpost|watcher|\blotus(es)?\b(?! orb)|\brunes?\b"
              r"|wisdom shrine|shrines? of wisdom")
_MAP_TITLE = _rx(_OBJECTIVE + r"|\bmap\b|terrain|waters|jungle|\b(top|mid|bottom|safe|off) ?lane\b"
                 r"|flooded camp")
# Places count anywhere in a general line, buildings and objectives only as its subject.
_PLACE = _rx(r"twin gate|outpost|\bwatchers?\b|lotus pool|wisdom shrine|shrines? of wisdom"
             r"|defender'?s gate|\bcamps?\b|jungle|terrain|\b(safe|off|mid) ?lane\b|out of lane")
_SUBJECT = _rx(_OBJECTIVE + r"|\btowers?\b|\bbuildings?\b|\bbarracks\b|fountain|\bcurrents?\b"
               r"|\bstreams?\b|\btrees?\b|\bcliffs?\b|\bramps?\b|\briver\b|\bmap aura\b")
_SUBJECT_END = _rx(r"\b(now|no longer|from|by|when|that|which|with|to|is|are|has|have|can|will"
                   r"|increased|decreased|reduced|rescaled|changed|if)\b|:")

_TIMING_TITLE = _rx(r"spawn interval|\bglyph\b|day/night|\btimings?\b")
_CLOCK_EVENT = _rx(_OBJECTIVE + r"|siege|flagbearer|(melee|ranged|lane|mega) creep|creep wave"
                   r"|\bcamps?\b|neutral|madstone|\btiers?\b|glyph|aegis|\bstreams?\b|\bpits?\b")
_CLOCK = _rx(r"\b\d{1,2}:\d{2}\b|\bminutes?\b|\b(re)?spawn (time|timer|interval)"
             r"|\bspawns?\b.*\bafter\b|\bavailability time|\bstart of the game\b"
             r"|\bpull tim(er|ing)s?\b|\bcreep timing\b|^glyph\b")
# "+2 per minute" is scaling, and a time in brackets only explains the line.
_NOT_A_TIME = _rx(r"\bper (\d+ )?minutes?\b( of game time)?|\([^)]*\)")
_DAY_NIGHT = _rx(r"day(time)?( and |/| and the )night(time)? cycle|during (the )?(day|night)(time)?\b")
_EXACT_TIME = _rx(r"\b\d{1,2}:\d{2}\b|\b\d+ minutes?\b")
_SCHEDULED = _rx(_OBJECTIVE + r"|\bavailab")
_DROPPED = _rx(r"\bdrop(s|ped)? (from|by) (roshan|tormentor)|\b(roshan|tormentor)\b.*\bdrops?\b")


def _general_tags(text: str, context: str) -> set[str]:
    """Tags for a line about the game itself. context: section titles and parent lines."""
    tags = set()
    subject = _SUBJECT_END.split(text, maxsplit=1)[0]
    if len(text.split()) > 2:  # shorter lines are entries in a list of names
        if _PLACE.search(text) or _SUBJECT.search(subject) or _DROPPED.search(text):
            tags.add("map")
    clock = _CLOCK.search(_NOT_A_TIME.sub("", text))
    if _DAY_NIGHT.search(text) or (clock and _CLOCK_EVENT.search(f"{context} {text}")):
        tags.add("timing")
    return tags


def _entity_tags(text: str) -> set[str]:
    """Tags for a hero, item or creep line. Merely mentioning trees or camps is no map change."""
    tags = set()
    if _DROPPED.search(text):
        tags.add("map")
    if _EXACT_TIME.search(_NOT_A_TIME.sub("", text)) and _SCHEDULED.search(text):
        tags.add("timing")
    return tags


def _tag(change: dict, find, inherited: set[str], context: str = "") -> set[str]:
    """Tag a change and everything under it; a parent carries its children's tags."""
    tags = set(inherited) | find(change["text"], context)
    for child in change["children"]:
        tags |= _tag(child, find, inherited, f"{context} {change['text']}")
    change["tags"] = [t for t in ("map", "timing") if t in tags]
    return tags


def _tag_group(group: dict, general: bool, map_topic: bool = True) -> None:
    title = group["title"] or ""
    for change in group["changes"]:
        if not general:
            _tag(change, lambda text, context: _entity_tags(text), set())
            continue
        heading = f"{title} {change['subtitle'] or ''}"
        inherited = set()
        if _MAP_TITLE.search(heading) and map_topic:
            inherited.add("map")
        if _TIMING_TITLE.search(heading):
            inherited.add("timing")
        find = _general_tags if map_topic else (lambda t, c: _general_tags(t, c) - {"map"})
        _tag(change, find, inherited, heading)


def _topic(patch: dict, tag: str) -> list[dict]:
    found = [{"source": group["title"] or "General", "section": "general", "change": change}
             for group in patch["general"] for change in group["changes"] if tag in change["tags"]]
    for section in SECTIONS[1:]:
        found += [{"source": entity["name"], "section": section, "change": change}
                  for entity in patch[section] for group in entity["groups"]
                  for change in group["changes"] if tag in change["tags"]]
    return found


# --- Heroes, items and creeps ---------------------------------------------

_STATUS_LINES = (
    ("removed", _rx(r"^(item )?(cycled out|removed)( from the game)?$")),
    ("returning", _rx(r"^returning (as a |ancient |melee |ranged )")),
    ("new", _rx(r"^new (level \d|tier \d|basic .*\bitem\b|guaranteed tier)")),
    ("reworked", _rx(r"^item reworked\b")),
)


def _status(title: str, groups: list[dict]) -> str | None:
    """Valve marks new and reworked entries in the title, or in the first line."""
    title = title.lower()
    for word, status in (("rework", "reworked"), ("returning", "returning"),
                         ("removed", "removed"), ("new", "new")):
        if word in title:
            return status
    for group in groups:
        for change in group["changes"]:
            for status, pattern in _STATUS_LINES:
                if pattern.search(change["text"]):
                    return status
    return None


def _entity(kind: str, id, key, name: str, icon, groups: list[dict], status=None) -> dict:
    groups = [g for g in groups if g["changes"]]
    # Only top-level lines count: nested ones repeat or explain the line above them.
    found = Counter(change["cls"] for group in groups for change in group["changes"])
    if status:
        verdict = STATUS_VERDICT[status]
    elif found["buff"] and found["nerf"]:
        verdict = "mixed"
    else:
        verdict = "buff" if found["buff"] else "nerf" if found["nerf"] else "change"
    return {"kind": kind, "id": id, "key": key, "name": name, "icon": icon, "status": status,
            "verdict": verdict, "counts": {cls: found[cls] for cls in CLASSES}, "groups": groups}


class _Names:
    """gamedata lookups that never fail: an unknown id gets a readable stand-in."""

    def __init__(self):
        self.error = None

    def _find(self, lookup, id, label: str) -> dict:
        try:
            found = lookup(id)
        except net.FetchError as exc:
            self.error = f"Some names could not be loaded ({exc})"
            found = None
        return found or {"key": None, "name": f"Unknown {label} {id}", "icon": None}

    def hero(self, id):
        return self._find(gamedata.hero, id, "hero")

    def item(self, id):
        return self._find(gamedata.item, id, "item")

    def ability(self, id):
        return self._find(gamedata.ability, id, "ability")


def _item(row: dict, kind: str, names: _Names) -> dict:
    id, title = row.get("ability_id"), _plain(row.get("title"))
    if id == -1 or row.get("is_general_note"):  # a section header, sometimes with general notes
        group = _group(None, "general", None, _changes(row.get("ability_notes"), owned=False))
        _tag_group({**group, "title": title}, general=True, map_topic=False)
        return _entity("header", -1, None, title or "General changes", None, [group])
    group = _group(None, "base", None, _changes(row.get("ability_notes")))
    _tag_group(group, general=False)
    found = names.item(id)
    return _entity(kind, id, found["key"], found["name"], found["icon"], [group],
                   _status(title, [group]))


def _creep(row: dict) -> dict:
    raw = str(row.get("name") or "")
    header = bool(row.get("is_general_note"))
    key = None if header else raw.removeprefix("npc_dota_").removeprefix("neutral_") or None
    name = _plain(row.get("localized_name")) or (key or "General changes").replace("_", " ").title()
    group = _group(None, "general" if header else "base", None,
                   _changes(row.get("neutral_creep_notes"), owned=False))
    _tag_group({**group, "title": name} if header else group, general=header)
    return _entity("header" if header else "creep", -1 if header else None, key, name, None,
                   [group], None if header else _status("", [group]))


def _ability_groups(rows, kind: str, names: _Names, prefix: str = "") -> list[dict]:
    groups = []
    for row in rows or []:
        found = names.ability(row.get("ability_id"))
        groups.append(_group(prefix + found["name"], kind, found["icon"],
                             _changes(row.get("ability_notes"))))
    return groups


def _subsection_groups(section: dict, hero_key: str | None, names: _Names) -> list[dict]:
    """Facets, and in 7.36 the first innate abilities."""
    style = str(section.get("style") or "")
    if style.startswith("innate"):
        icon = f"{gamedata.IMAGES}/icons/innate_icon.png"
        return [
            _group("Innate Ability", "ability", icon, _changes(section.get("general_notes"))),
            *_ability_groups(section.get("abilities"), "ability", names),
            _group("Innate Ability: Talents", "talent", icon, _changes(section.get("talent_notes"))),
        ]
    title = _plain(section.get("title"))
    if title in ("", "NO FACET TITLE"):  # Valve left some 7.36 titles unfilled
        key = str(section.get("facet") or "facet").removeprefix(f"{hero_key}_")
        title = key.replace("_", " ").title()
    if "NewFacet" in style:
        title += " (new facet)"
    elif "ReworkedFacet" in style:
        title += " (reworked facet)"
    image = section.get("facet_icon")
    icon = f"{gamedata.IMAGES}/icons/facets/{quote(str(image))}.png" if image else None
    return [
        _group(title, "facet", icon, _changes(section.get("general_notes"))),
        *_ability_groups(section.get("abilities"), "facet", names, f"{title}: "),
        _group(f"{title}: Talents", "facet", icon, _changes(section.get("talent_notes"))),
    ]


def _hero(row: dict, names: _Names) -> dict:
    id = row.get("hero_id")
    found = names.hero(id)
    groups = [_group(None, "base", None, _changes(row.get("hero_notes")))]
    groups += _ability_groups(row.get("abilities"), "ability", names)
    for section in row.get("subsections") or []:
        groups += _subsection_groups(section, found["key"], names)
    groups.append(_group("Talents", "talent", f"{gamedata.IMAGES}/icons/talents.svg",
                         _changes(row.get("talent_notes"))))
    for group in groups:
        _tag_group(group, general=False)
    return _entity("hero", id, found["key"], found["name"], found["icon"], groups,
                   _status(_plain(row.get("title")), []))


# --- One patch ------------------------------------------------------------

def _check_notes(data) -> None:
    if not isinstance(data, dict) or not data.get("success"):
        message = data.get("message") if isinstance(data, dict) else None
        raise ValueError(message or "not a patch notes response")


def _count(entities: list[dict]) -> dict:
    found = Counter(e["verdict"] for e in entities if e["kind"] != "header")
    return {verdict: found[verdict] for verdict in VERDICTS}


def _normalise(notes: dict, info: dict, fetched: net.Fetched) -> dict:
    names = _Names()
    general = [_group(_plain(row.get("title")) or None, "general", None,
                      _changes(row.get("generic"), owned=False))
               for row in notes.get("general_notes") or []]
    for group in general:
        _tag_group(group, general=True)
    result = {
        "version": info["version"], "date": info["date"], "major": info["major"],
        "fetched_at": fetched.fetched_at, "stale": fetched.stale, "error": None,
        "general": general,
        "items": [_item(row, "item", names) for row in notes.get("items") or []],
        "neutral_items": [_item(row, "neutral_item", names)
                          for row in notes.get("neutral_items") or []],
        "neutral_creeps": [_creep(row) for row in notes.get("neutral_creeps") or []],
        "heroes": [_hero(row, names) for row in notes.get("heroes") or []],
    }
    if not any(result[section] for section in SECTIONS):
        names.error = "Valve's feed has no notes for this patch"
    result["error"] = fetched.error or names.error
    result["map"] = _topic(result, "map")
    result["timings"] = _topic(result, "timing")
    result["counts"] = {section: _count(result[section])
                        for section in ("heroes", "items", "neutral_items")}
    result["counts"] |= {"map": len(result["map"]), "timings": len(result["timings"])}
    return result


def patch(version: str) -> dict:
    """One normalised patch. Raises KeyError when Valve does not list the version."""
    known = patch_list()
    wanted = str(version).strip().lower()
    info = next((p for p in known["patches"] if p["version"] == wanted), None)
    if info is None:
        raise KeyError(version)
    ttl = NEWEST_TTL if wanted == known["current"] else RELEASED_TTL
    fetched = net.fetch_json(NOTES_URL.format(quote(wanted)), ttl, validate=_check_notes)
    return _normalise(fetched.data, info, fetched)


def history(kind: str, id: int, versions: list[str] | None = None) -> list[dict]:
    """What each patch changed about one hero or item, newest first."""
    sections = {"hero": ("heroes",), "item": ("items", "neutral_items")}.get(kind)
    if sections is None:
        raise ValueError(f"kind must be hero or item, not {kind!r}")
    known = patch_list()
    wanted = set(known["active"] if versions is None else versions)
    if unknown := wanted - {p["version"] for p in known["patches"]}:
        raise KeyError(", ".join(sorted(unknown)))
    entries = []
    for info in known["patches"]:
        if info["version"] not in wanted:
            continue
        notes = patch(info["version"])
        entries += [{"version": info["version"], "date": info["date"], "entity": entity}
                    for section in sections for entity in notes[section]
                    if entity["id"] == id and entity["kind"] != "header"]
    return entries
