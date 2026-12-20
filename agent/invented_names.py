#!/usr/bin/env python3
"""Drop a name stage 1 copied from its prompt rather than read in the sentence.

Asked "Which symphonies did Beethoven write?", stage 1 returned name
"Symphony 5" beside subject "symphony" and Beethoven as creator - the work
of the prompt's own example, "When did Beethoven write Symphony 5?". A name
picks one entity out, so the composer dropped the subject and answered
"1 work: Symphony No. 5 (1807)" to a question about all of them.

A name with a number the sentence does not have - neither as digits ("5",
"5th") nor as a word ("five", "Fifth") - was not taken from the sentence,
and is cleared here, right after stage 1. What is left is what the sentence
asked: here, Beethoven's symphonies.

    python invented_names.py       # self-check, no model and no database
"""

import json
import re
import sys

_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen"
          " fourteen fifteen sixteen seventeen eighteen nineteen twenty").split()
_ORDINALS = ("zeroth first second third fourth fifth sixth seventh eighth ninth tenth"
             " eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth"
             " eighteenth nineteenth twentieth").split()
NUMBER_WORDS = {**{w: n for n, w in enumerate(_UNITS)}, **{w: n for n, w in enumerate(_ORDINALS)}}


def _numbers(sentence: str) -> set:
    """Every number the sentence states, in digits or in words."""
    found = {int(d) for d in re.findall(r"\d+", sentence)}
    found |= {NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", sentence.lower())
              if w in NUMBER_WORDS}
    return found


def invented(name: str, sentence: str):
    """The first number in `name` the sentence does not state, or None."""
    stated = _numbers(sentence)
    for digits in re.findall(r"\d+", name):
        if int(digits) not in stated:
            return digits
    return None


def fill(intent_text: str, sentence: str) -> tuple:
    """Returns (intent_text, notes); the same string back when nothing changed."""
    try:
        intent = json.loads(intent_text)
    except (json.JSONDecodeError, TypeError):
        return intent_text, []
    filters = intent.get("filters") if isinstance(intent, dict) else None
    if not isinstance(filters, dict) or not isinstance(filters.get("name"), str):
        return intent_text, []
    name = filters["name"]
    number = invented(name, sentence)
    if number is None:
        return intent_text, []
    filters["name"] = None
    return json.dumps(intent, indent=2, ensure_ascii=False), [
        f"name {name!r} dropped - the sentence says nothing about {number}"]


def _self_check() -> int:
    def intent(name, target="work"):
        return json.dumps({"target_type": target, "answer_field": "time", "filters": {
            "name": name, "occupation": None, "subject": "symphony", "location": None,
            "domain": "music", "time_constraint": None,
            "related_entity": {"relation": "creates", "entity_mention": "Beethoven"},
            "compare_entities": None}})

    cases = [
        #(sentence, name stage 1 gave, dropped?)
        ("Which symphonies did Beethoven write?", "Symphony 5", True),
        ("When did Beethoven write Symphony 5?", "Symphony 5", False),
        ("When was Beethoven's Fifth composed?", "Symphony No. 5", False),
        ("When did Beethoven write his 9th symphony?", "9th symphony", False),
        ("When did the second world war start?", "World War 2", False),
        ("When did WW2 start?", "World War 2", False),
        ("Who won the 1998 World Cup?", "1998 FIFA World Cup", False),
        ("When was Henry VIII born?", "Henry VIII", False),
        ("Who painted the Mona Lisa?", "Mona Lisa", False),
        ("When did the first world war start?", "World War 2", True),
        ("Who won the World Cup?", "2018 FIFA World Cup", True),
    ]
    failures = 0
    for sentence, name, dropped in cases:
        given = intent(name)
        text, notes = fill(given, sentence)
        got = json.loads(text)["filters"]["name"] is None
        ok = got == dropped
        print(f"{'ok  ' if ok else 'FAIL'} {sentence!r} / {name!r}: "
              f"{'dropped' if got else 'kept'}" + (f"  [{'; '.join(notes)}]" if notes else ""))
        failures += not ok
    for given in ("not json", json.dumps({"target_type": "work", "filters": {"name": None}})):
        ok = fill(given, "x") == (given, [])
        print(f"{'ok  ' if ok else 'FAIL'} unchanged: {given[:40]!r}")
        failures += not ok
    print("\nall checks passed" if not failures else f"\n{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_self_check())
