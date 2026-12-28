"""Decide whether one patch-note line is a buff, a nerf or something else.

The point of view is the owner of the hero or item. Number changes are reliable.
"Now ..." and "no longer ..." lines are guesses, so they come back with "low"
confidence and the page can mark them as such.
"""

from __future__ import annotations

import html
import re

HIGH, LOW = "high", "low"

_TAG = re.compile(r"</?[a-zA-Z][^>]*>")
_PLAIN = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
                        "\u2212": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.IGNORECASE)


_REMOVED = _rx(r"^item cycled out|^(item )?removed$|^item removed"
               r"|^removed .*\b(ability|innate|facet|talent|upgrade)\s*($|[.(])"
               r"|\bcamp removed$|\bremoved from the game$")
_NEW = _rx(r"^(new|added|returning)\b(?!:)|^upgraded with aghanim")  # "NEW:" only heads a before/after list
_REWORK = _rx(r"\breworked\b|\breplaced (with|by)\b")
_IMPROVED = _rx(r"\b(improved|worsened) from\b")
_TOTAL_COST = _rx(r"total cost (increased|decreased|reduced|unchanged)")
_VERB = _rx(r"\b(increased|decreased|reduced|lowered) (from|by)\b")
_FROM_TO = _rx(r"^\s*(?P<old>.+?) to (?P<new>.+)$")
_BY_AMOUNT = _rx(r"^\s*[\d.]+\s*%?s?\s*(\(.*)?$")
_RESCALED = _rx(r"^(?P<subject>.*?)\b(rescaled|changed) from (?P<old>.+?) to (?P<new>.+)$")
_FORMULA = _rx(r"\bper\b|\*")
_NOT_A_VALUE = _rx(r"\btiers?\b|availability|damage type")

_LOWER_IS_BETTER = _rx(
    r"cooldown|\bcosts?\b|manacost|cast point|attack time|channel(ing)? (time|duration)"
    r"|(restore|restoration|replenish|restock|respawn|recharge) (time|duration)"
    r"|\b(fade|cast|activation|formation|gain) time|\btime (to|until)\b"
    r"|\binterval\b|\bdelay\b|penalty|damage taken|incoming damage|\brequire(d|ments?)\b"
    r"|loss on death|\blost\b")
_REDUCTION = _rx(r"\breduction\b")
_EITHER_WAY = _rx(r"\b(threshold|loss|self[- ](damage|slow))\b|(?<!over )\btime(?= *(\(|$))")

_NO_LONGER = _rx(r"\bno longer\b(?P<rest>.*)$")
_NO_LONGER_NEUTRAL = _rx(r"^ (levels with|upgraded with|requires? an?\b|increases max|has a separate)")
_NO_LONGER_BUFF = _rx(
    r"^ (breaks?|cancels?|interrupts?|costs?|requires?|slows? (himself|herself|self)"
    r"|(have|has|suffers?) (a|an|reduced|increased)?.*(penalty|cooldown|mana cost|damage taken|self debuff)"
    r"|has (\d+% )?(decreased|reduced)|restricts?|be (dispelled|disabled|interrupted)"
    r"|dispellable|prevents? (him|her|it)|reveals?|ends? (on|when)|consumes?|reduced|stopped"
    r"|blocked|limited)")

_NOW_NEUTRAL = _rx(r"now requires|visual effect|on-screen|can now be seen"
                   r"|(modified|affected) by item potency|now has \d+% item potency|^recipe changed")
_NOW_UNDISPELLABLE = _rx(r"cannot be dispelled|now undispellable")
_NOW_DRAWBACK = _rx(
    r"\bnow (has|have) an? .*(cooldown|mana cost|health cost)|\bnow costs?\b"
    r"|now (fully |partially )?disabled by break|now .*fully disarmed"
    r"|\b(can only|now only|only (works|triggers|applies)|now (works|triggers|applies|affects) only"
    r"|(can now|now can) be (dispelled|disabled|interrupted)|is now dispellable|not affected by)\b")
_NOW_BENEFIT = _rx(
    r"\b(now also|also now|can now|now can|now (provides?|grants?|pierces?|applies|increases|deals"
    r"|works|has|allows|reduces|is refreshed|creates|triggers))\b")
_NOW_ALSO = _rx(r"\b(now also|also now)\b")
_SWAP = _rx(r"\binstead of\b")  # one thing traded for another: could be better or worse


def _numbers(text: str) -> list[float]:
    text = re.sub(r"(?<=\d)-(?=\d)", " ", text)  # "46-50" is a range, not a negative number
    return [float(n) for n in re.findall(r"[-+]?\d+(?:\.\d+)?", text)]


def _direction(old: str, new: str) -> str:
    """Compare two value lists: up, down, same, mixed or unknown (not comparable)."""
    if ("%" in old) != ("%" in new):
        return "unknown"
    a, b = _numbers(old), _numbers(new)
    if not a or not b:
        return "unknown"
    if max(a + b) < 0:  # "Armor increased from -3 to -4": the size of the bonus counts
        a, b = [-x for x in a], [-y for y in b]
    if len(a) == 1:
        a *= len(b)
    elif len(b) == 1:
        b *= len(a)
    if len(a) != len(b):
        return "unknown"
    up = any(y > x for x, y in zip(a, b))
    down = any(y < x for x, y in zip(a, b))
    if up and down:
        return "mixed"
    return "up" if up else "down" if down else "same"


def _new_value(text: str) -> str:
    """Drop whatever follows the new value: another sentence, a bracket, a note."""
    return re.split(r"\. |, |\(|;", text, maxsplit=1)[0]


def _judge(subject: str, direction: str, old: str = "") -> tuple[str, str]:
    more_is_better = old.startswith(("+", "-")) or _REDUCTION.search(subject)  # signed: a bonus
    flip = not more_is_better and _LOWER_IS_BETTER.search(subject)
    unsure = not more_is_better and not flip and _EITHER_WAY.search(subject)
    return ("buff" if (direction == "up") != bool(flip) else "nerf"), LOW if unsure else HIGH


def _number_change(text: str, match: re.Match) -> tuple[str, str]:
    subject, rest = text[:match.start()], text[match.end():]
    direction = "up" if match[1].lower() == "increased" else "down"
    confidence, old = HIGH, ""
    if match[2].lower() == "from":
        if values := _FROM_TO.match(rest):
            old = values["old"]
            found = _direction(old, _new_value(values["new"]))
            if found == "unknown" or (_FORMULA.search(rest) and found != direction):
                confidence = LOW  # only the verb to go by
            elif found == "mixed":
                return "neutral", HIGH
            elif found != direction:
                return "neutral", LOW  # Valve sometimes writes the wrong verb
    elif not _BY_AMOUNT.match(rest):
        return "neutral", LOW  # "increased by 5% for each ..." inside a description
    if len(subject) > 90:
        return "neutral", LOW
    cls, sure = _judge(subject, direction, old)
    if (second := _VERB.search(rest)) and _number_change(rest, second)[0] != cls:
        return "neutral", LOW  # several changes in one line that pull both ways
    return cls, LOW if LOW in (sure, confidence) else HIGH


def _owned(text: str) -> tuple[str, str]:
    if match := _IMPROVED.search(text):
        return ("buff" if match[1].lower() == "improved" else "nerf"), HIGH

    if match := _TOTAL_COST.search(text):
        word = match[1].lower()
        return {"increased": "nerf", "unchanged": "neutral"}.get(word, "buff"), HIGH

    if match := _VERB.search(text):
        return _number_change(text, match)

    if match := _RESCALED.match(text):
        if _NOT_A_VALUE.search(match["subject"]):
            return "neutral", HIGH
        if _FORMULA.search(match["old"] + match["new"]):
            return "neutral", LOW
        found = _direction(match["old"], _new_value(match["new"]))
        if found in ("up", "down"):
            return _judge(match["subject"], found, match["old"])
        return "neutral", HIGH if found == "mixed" else LOW

    if match := _NO_LONGER.search(text):
        if _NO_LONGER_NEUTRAL.match(match["rest"]):
            return "neutral", LOW
        return ("buff" if _NO_LONGER_BUFF.match(match["rest"]) else "nerf"), LOW

    if _NOW_NEUTRAL.search(text):
        return "neutral", LOW
    if _NOW_UNDISPELLABLE.search(text):
        return "buff", LOW
    if _NOW_DRAWBACK.search(text):
        return "nerf", LOW
    if _SWAP.search(text) and not _NOW_ALSO.search(text):
        return "neutral", LOW
    if _NOW_BENEFIT.search(text):
        return "buff", LOW
    return "neutral", LOW


def classify(text: str, *, owned: bool = True) -> tuple[str, str]:
    """Return (cls, confidence) for one line.

    cls is buff, nerf, rework, new, removed or neutral. Pass owned=False for lines
    without an owner (general notes, neutral creeps): those are never buff or nerf.
    """
    line = html.unescape(_TAG.sub(" ", text)).translate(_PLAIN)
    line = " ".join(line.split())
    if not line:
        return "neutral", HIGH
    if _REMOVED.search(line):
        return "removed", HIGH
    if _NEW.search(line):
        return "new", HIGH
    if _REWORK.search(line):
        return "rework", HIGH
    if not owned:
        return "neutral", HIGH
    if re.search(r"\brenamed to\b", line, re.IGNORECASE) and " from " not in line:
        return "neutral", HIGH
    return _owned(line)
