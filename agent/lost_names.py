#!/usr/bin/env python3
"""Put back a name stage 1 cut down to its last word.

Asked "When was the Second Punic War?", stage 1 returned no name and
subject "war": the name's head noun kept, the words that pick out one war
dropped. The composer then listed every war in the extract, 200 of them,
to a question about one. "When did the French Revolution start?" and "When
did the Hundred Years' War end?" lost theirs the same way, while "When was
the Thirty Years' War?" and "When did the American Civil War start?" kept
theirs - the model is not consistent about it.

What the dropped names have in common is visible in the sentence alone: a
run of capitalised words ("Second Punic War") that ends in, or holds, the
subject stage 1 kept. Such a run is the name, and it is put back here, right
after stage 1, with the subject left as it was - the composer answers name
and subject together, as it does for the Thirty Years' War.

Only then. A capitalised run that does not hold the subject ("Who was the
President of France?", "Which painters lived in the Dutch Golden Age?") is
not a lost name, and one another field already carries - a country, a
creator, an entity to compare with - was placed, not lost.

    python lost_names.py       # self-check, no model and no database
"""

import json
import re
import sys

#lowercase words that may stand inside a name: "Battle of Hastings",
#"War of the Spanish Succession"; never at its ends
JOINERS = {"of", "the", "de", "la", "le", "du", "von", "van", "der", "upon"}

#a sentence's first word is capitalised whatever it is
OPENERS = {"when", "what", "who", "whom", "whose", "which", "where", "why", "how", "did",
           "does", "do", "was", "were", "is", "are", "show", "list", "give", "tell", "name",
           "find", "in", "on", "during", "after", "before"}

_WORD = re.compile(r"[^\W\d_][\w'’.-]*|\d+")


def _runs(sentence: str) -> list:
    """Every run of capitalised words in the sentence, joiners allowed inside."""
    words = _WORD.findall(sentence)
    if words and words[0].lower() in OPENERS:
        words = words[1:]
    runs, run = [], []
    for word in words + [""]:
        if word[:1].isupper() or (run and word.lower() in JOINERS):
            run.append(word)
            continue
        while run and not run[-1][:1].isupper():
            run.pop()
        if run:
            runs.append(" ".join(run))
        run = []
    return runs


def _holds(run: str, subject: str) -> bool:
    """Does the run hold the subject, singular or plural ("War", "Wars")?"""
    stem = subject.lower().strip()
    if len(stem) > 3 and stem.endswith("s"):
        stem = stem[:-1]
    return bool(stem) and re.search(rf"\b{re.escape(stem)}s?\b", run.lower()) is not None


def _placed(filters: dict) -> list:
    """The names the intent already carries in fields other than `name`."""
    found = []
    for key in ("location", "occupation"):
        if isinstance(filters.get(key), str):
            found.append(filters[key])
    for key in ("related_entity", "time_constraint"):
        slot = filters.get(key)
        if isinstance(slot, dict) and isinstance(slot.get("entity_mention"), str):
            found.append(slot["entity_mention"])
    compare = filters.get("compare_entities")
    if isinstance(compare, dict) and isinstance(compare.get("entities"), list):
        found += [e for e in compare["entities"] if isinstance(e, str)]
    return [f.lower() for f in found if f.strip()]


def lost(sentence: str, subjects: list, placed: list):
    """The first capitalised run of 2+ words that holds a subject and that no
    other field carries, or None."""
    for run in _runs(sentence):
        if sum(w[:1].isupper() for w in run.split()) < 2:
            continue
        if not any(_holds(run, s) for s in subjects):
            continue
        low = run.lower()
        if any(p in low or low in p for p in placed):
            continue
        return run
    return None


def fill(intent_text: str, sentence: str) -> tuple:
    """Returns (intent_text, notes); the same string back when nothing changed."""
    try:
        intent = json.loads(intent_text)
    except (json.JSONDecodeError, TypeError):
        return intent_text, []
    filters = intent.get("filters") if isinstance(intent, dict) else None
    if not isinstance(filters, dict) or filters.get("name"):
        return intent_text, []
    subject = filters.get("subject")
    subjects = [s for s in (subject if isinstance(subject, list) else [subject])
                if isinstance(s, str) and s.strip()]
    if not subjects:
        return intent_text, []
    name = lost(sentence, subjects, _placed(filters))
    if name is None:
        return intent_text, []
    filters["name"] = name
    return json.dumps(intent, indent=2, ensure_ascii=False), [
        f"name {name!r} put back - stage 1 kept only the subject "
        f"{subjects[0] if len(subjects) == 1 else subjects!r}"]


def _self_check() -> int:
    def intent(subject, **more):
        filters = {"name": None, "occupation": None, "subject": subject, "location": None,
                   "domain": "event", "time_constraint": None, "related_entity": None,
                   "compare_entities": None}
        filters.update(more)
        return json.dumps({"target_type": "event", "answer_field": None, "filters": filters})

    cases = [
        #(sentence, intent stage 1 gave, name expected after the fill)
        ("When was the Second Punic War?", intent("war"), "Second Punic War"),
        ("When did the French Revolution start?", intent("revolution"), "French Revolution"),
        ("When did the Hundred Years' War end?", intent("war"), "Hundred Years' War"),
        ("When was the War of the Spanish Succession?", intent("war"),
         "War of the Spanish Succession"),
        ("When were the Napoleonic Wars?", intent("wars"), "Napoleonic Wars"),
        ("What revolutions or wars were in France between 1780 and 1810?",
         intent(["revolution", "war"], location="France"), None),
        ("Who was the President of France in 1990?",
         intent(None, occupation="president", location="France"), None),
        ("Which wars did the Roman Republic fight?",
         intent("war", compare_entities={"entities": ["Roman Republic"], "aspect": "location",
                                         "relation": "same"}), None),
        ("Which wars did France and Britain fight?", intent("war"), None),
        ("Which battles were fought in New York?", intent("battle", location="New York"), None),
        ("Which painters lived in the Dutch Golden Age?", intent("painter"), None),
        ("Show all symphonies by Beethoven",
         intent("symphony", related_entity={"relation": "creates",
                                             "entity_mention": "Beethoven"}), None),
        ("When was the Thirty Years' War?",
         json.dumps({"target_type": "event", "filters": {"name": "Thirty Years' War",
                                                         "subject": "war"}}),
         "Thirty Years' War"),
        ("When did World War Two start?", intent("war"), "World War Two"),
    ]
    failures = 0
    for sentence, given, expected in cases:
        text, notes = fill(given, sentence)
        got = json.loads(text)["filters"]["name"]
        ok = got == expected
        print(f"{'ok  ' if ok else 'FAIL'} {sentence!r}: {got!r}"
              + (f"  [{'; '.join(notes)}]" if notes else ""))
        failures += not ok
    for given in ("not json", json.dumps({"target_type": "event", "filters": {"name": None}})):
        ok = fill(given, "When was the Second Punic War?") == (given, [])
        print(f"{'ok  ' if ok else 'FAIL'} unchanged: {given[:40]!r}")
        failures += not ok
    print("\nall checks passed" if not failures else f"\n{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(_self_check())
