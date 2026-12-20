#!/usr/bin/env python3
"""Drop the years stage 1 supplied as the answer to a "when" question.

Asked "When was the Eiffel Tower built?", stage 1 returned the time
constraint 1887-1889: what it knows of the answer, put into the filter. The
sentence has no year in it, and the stage 1 prompt says to leave the time
constraint empty when the sentence gives none, "even if it's common
knowledge". A question that asks when cannot be narrowed by its own answer:
the filter either repeats the model's guess or, when the guess is off by a
year, empties the result.

So when the question asks for a time (answer_field "time") and the sentence
states no number at all - no digits ("1889", "19th"), no number words
("nineteenth"), no decades ("the sixties") - the years are cleared, right
after stage 1. A time constraint tied to an entity ("before Beethoven")
keeps that entity and loses only the years.

    python invented_years.py       # self-check, no model and no database
"""

import json
import re
import sys

from invented_names import NUMBER_WORDS

DECADES = {"twenties", "thirties", "forties", "fifties", "sixties", "seventies",
           "eighties", "nineties", "hundreds"}


def _states_a_number(sentence: str) -> bool:
    if re.search(r"\d", sentence):
        return True
    words = set(re.findall(r"[a-z]+", sentence.lower()))
    return bool(words & (set(NUMBER_WORDS) | DECADES))


def fill(intent_text: str, sentence: str) -> tuple:
    """Returns (intent_text, notes); the same string back when nothing changed."""
    try:
        intent = json.loads(intent_text)
    except (json.JSONDecodeError, TypeError):
        return intent_text, []
    if not isinstance(intent, dict) or intent.get("answer_field") != "time":
        return intent_text, []
    filters = intent.get("filters")
    slot = filters.get("time_constraint") if isinstance(filters, dict) else None
    if not isinstance(slot, dict):
        return intent_text, []
    years = [slot.get(k) for k in ("start_year", "end_year") if slot.get(k) is not None]
    if not years or _states_a_number(sentence):
        return intent_text, []
    if slot.get("entity_mention"):
        slot["start_year"] = slot["end_year"] = None
    else:
        filters["time_constraint"] = None
    span = "-".join(str(y) for y in dict.fromkeys(years))
    return json.dumps(intent, indent=2, ensure_ascii=False), [
        f"years {span} dropped - the question asks when, and the sentence gives no year"]


def _self_check() -> int:
    def intent(answer_field, slot):
        return json.dumps({"target_type": "event", "answer_field": answer_field, "filters": {
            "name": "Eiffel Tower", "subject": None, "time_constraint": slot}})

    built = {"type": "in_range", "start_year": 1887, "end_year": 1889, "precision": "year"}
    cases = [
        #(sentence, intent stage 1 gave, years dropped?)
        ("When was the Eiffel Tower built?", intent("time", built), True),
        ("When was the Eiffel Tower built, in 1889?", intent("time", built), False),
        ("Which wars happened in the 19th century?", intent(None, built), False),
        ("When in the nineteenth century was it built?", intent("time", built), False),
        ("When in the sixties did it open?", intent("time", built), False),
        ("Which painters lived in the Renaissance?", intent(None, built), False),
        ("When was Mozart's Requiem finished?",
         intent("time", {"type": "relative_to_entity", "relation": "before",
                         "entity_mention": "Mozart", "start_year": 1756, "end_year": None}),
         True),
        ("When was the Eiffel Tower built?", intent("time", None), False),
    ]
    failures = 0
    for sentence, given, dropped in cases:
        text, notes = fill(given, sentence)
        got = text != given
        slot = json.loads(text)["filters"]["time_constraint"]
        ok = got == dropped and (not got or slot is None or slot.get("start_year") is None)
        print(f"{'ok  ' if ok else 'FAIL'} {sentence!r}: {'dropped' if got else 'kept'}"
              + (f"  [{'; '.join(notes)}]" if notes else ""))
        failures += not ok
    for given in ("not json", json.dumps({"answer_field": "time", "filters": None})):
        ok = fill(given, "When was it built?") == (given, [])
        print(f"{'ok  ' if ok else 'FAIL'} unchanged: {given[:40]!r}")
        failures += not ok
    print("\nall checks passed" if not failures else f"\n{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_self_check())
