"""English for a result set, instead of a tuple - one sentence, or for a
list of several, a line saying how many and one line per item.

The composer emits a small, fixed set of column shapes, and each one already
says what the question was - a comparison ends in an "answer" column, a person
list carries born/died, a work list carries a year. So the phrasing is chosen
from the columns rather than from the intent, which means it still works when
the SQL came from the model and no intent survived.

What it deliberately does not do: invent anything the row does not say. A
comparison whose answer is NULL says so rather than guessing, and a count that
is really "works in the extract" is never called an oeuvre.

    >>> describe(["entity_1", "entity_2", "born_1", "died_1", "born_2", "died_2", "answer"],
    ...          [("Ludwig van Beethoven", "Wolfgang Amadeus Mozart",
    ...            1770, 1827, 1756, 1791, True)])
    'Yes - Ludwig van Beethoven (1770-1827) and Wolfgang Amadeus Mozart (1756-1791) overlapped by 21 years.'
"""

#What to call the rows of a listing question. The column the composer names the
#target with is the singular, and only these three ever reach here.
PLURALS = {"person": "people", "work": "works", "event": "events"}

#The unit that belongs after a superlative's measure, so "65" reads as a
#lifespan and 1685 as a year rather than both as bare numbers.
UNITS = {"age": " years", "works": " works", "born": None}


def _year(year) -> str:
    """A year as a reader expects it. The dump stores BC as a negative number,
    and "the Darius Painter (b. -400)" is arithmetic, not a date."""
    if year is None:
        return "?"
    return f"{abs(year)} BC" if year < 0 else str(year)


def _life(born, died) -> str:
    """A lifespan in parentheses, honest about a missing death date."""
    if born is None:
        return "dates unknown"
    if died is None:
        #still alive, or the extract never had the date - either way the dash
        #is the claim being made, so leave it open rather than closing it
        return f"b. {_year(born)}"
    return f"{_year(born)}-{_year(died)}"


def _overlap(born, died, window_from, window_to) -> str:
    """The part of a life the question was actually about.

    Only when the window does not already contain the whole life. Someone born
    and dead inside it was there for all of it, and "1646-1716, overlap
    1646-1716" says the same thing twice; someone who outlived it by decades
    was in the answer for a few years and the row should say which.

    Computed here rather than in SQL because least() and greatest() in DuckDB
    skip NULLs: least(died, 1727) where the death year is missing returns 1727,
    which would close an open life on the window's own edge and claim a date
    the extract never had.
    """
    if born is None or window_from is None or window_to is None:
        return ""
    if born >= window_from and died is not None and died <= window_to:
        return ""
    start = max(born, window_from)
    if died is None:
        #an unknown death cannot be clipped to the window's end without
        #inventing the year they died in
        return f"overlap from {_year(start)}"
    end = min(died, window_to)
    if end < start:
        return ""
    return f"overlap {_year(start)}-{_year(end)}"


def _held(office, held_from, held_to) -> str:
    """How long someone held the office the question asked about.

    Separate from _life because a reign is not a lifespan and printing it as
    one would say Peter the Great was born in 1682. Only the offices run7
    dated reach here, so a person with none prints as a bare lifespan rather
    than as an office with question marks in it.
    """
    if not office or held_from is None:
        return ""
    #an office with no end date is one the extract never closed - still held,
    #or simply unrecorded - so it is left open the way _life leaves a life
    when = f"{_year(held_from)}-{_year(held_to)}" if held_to is not None \
        else f"from {_year(held_from)}"
    return f"{office} {when}"


def _join(parts: list) -> str:
    """a, b and c - the serial comma left out, as English rather than SQL."""
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _time_phrase(n1, b1, d1, n2, b2, d2) -> str:
    """What is actually true between two lifespans.

    Said the same way whether the question asked "at the same time", "before"
    or "after": the relation found is the informative part, and the Yes/No in
    front of it already answers what was asked.
    """
    if None in (b1, b2):
        return f"{n1} ({_life(b1, d1)}) and {n2} ({_life(b2, d2)})"
    if d1 is not None and d1 < b2:
        return (f"{n1} ({_life(b1, d1)}) died {b2 - d1} years before"
                f" {n2} was born ({_life(b2, d2)})")
    if d2 is not None and d2 < b1:
        return (f"{n2} ({_life(b2, d2)}) died {b1 - d2} years before"
                f" {n1} was born ({_life(b1, d1)})")
    #they overlap; the shorter end of the overlap is whichever died first, and
    #an unknown death date cannot shorten it
    ends = [d for d in (d1, d2) if d is not None]
    overlap = min(ends) - max(b1, b2) if ends else None
    if overlap is None or overlap < 0:
        return f"{n1} ({_life(b1, d1)}) and {n2} ({_life(b2, d2)}) overlapped"
    return (f"{n1} ({_life(b1, d1)}) and {n2} ({_life(b2, d2)})"
            f" overlapped by {overlap} years")


def _compare_two(get, row) -> str:
    """A yes/no comparison of two named people."""
    verdict = get(row, "answer")
    n1, n2 = get(row, "entity_1"), get(row, "entity_2")
    said = {True: "Yes", False: "No"}.get(verdict)

    if get(row, "born_1", missing=False) is not False:
        phrase = _time_phrase(n1, get(row, "born_1"), get(row, "died_1"),
                              n2, get(row, "born_2"), get(row, "died_2"))
    elif get(row, "age_1", missing=False) is not False:
        a1, a2 = get(row, "age_1"), get(row, "age_2")
        phrase = f"{n1} lived {a1} years, {n2} {a2}"
    elif get(row, "works_1", missing=False) is not False:
        w1, w2 = get(row, "works_1") or 0, get(row, "works_2") or 0
        #"in the extract" is not padding: this counts the works this database
        #happens to hold, which is not the same as everything they wrote
        phrase = f"{n1} has {w1:,} works in the extract, {n2} {w2:,}"
    else:
        c1, c2 = get(row, "country_1"), get(row, "country_2")
        #each side is a comma-joined list and the SQL answers on their
        #INTERSECTION, so "both from" may name only part of either. Saying
        #"both from Austrian Empire, Electorate of Cologne" when only the
        #first is shared asserts two things the row never claimed.
        shared = [c for c in str(c1 or "").split(", ")
                  if c and c in str(c2 or "").split(", ")]
        if verdict is True and shared:
            phrase = f"both from {_join(shared)}"
        else:
            #each country is itself a comma-joined list ("Salzburg, Holy Roman
            #Empire"), so the two people are split by a semicolon or the
            #sentence reads as one run-on list of places
            phrase = (f"{n1} from {c1 or 'somewhere unrecorded'};"
                      f" {n2} from {c2 or 'somewhere unrecorded'}")

    if said is None:
        #the composer returns NULL when a date is missing or absurd, and that
        #is an answer worth printing plainly instead of as "None"
        return f"Not enough in the extract to say - {phrase}."
    return f"{said} - {phrase}."


def _compare_many(columns, row) -> str:
    """Which of three or more named people wins, and by how much."""
    winner = row[columns.index("answer")]
    measure = next((c.rsplit("_", 1)[0] for c in columns
                    if c.rsplit("_", 1)[0] in UNITS), None)
    unit = UNITS.get(measure) or ""
    names = [row[i] for i, c in enumerate(columns) if c.startswith("entity_")]
    values = [row[i] for i, c in enumerate(columns)
              if measure and c.startswith(f"{measure}_")]

    pairs = list(zip(names, values))
    top = next((v for n, v in pairs if n == winner), None)
    rest = [f"{n} {v}" for n, v in pairs if n != winner and v is not None]
    if top is None:
        return f"{winner}."
    lead = f"{winner} - {top}{unit}" if unit else f"{winner} - born {top}"
    return f"{lead}, against {_join(rest)}." if rest else f"{lead}."


def _listing(columns, rows, limit=None) -> str:
    """A listing question: how many, and every one of them by name.

    All of them, not a sample. "Which symphonies did Beethoven write" is a
    question about which ones, and naming three of fifteen answered how many
    instead. The row limit the caller passed is what bounds the length - the
    listing reports what the query returned, and someone who wants a shorter
    answer asks for fewer rows.
    """
    target = columns[0]
    count = len(rows)
    #one row is one person, not one people
    noun = target if count == 1 else PLURALS.get(target, target + "s")
    #a result sitting exactly on the row limit was cut off, and saying "200"
    #where the truth is "at least 200" is the one number worth qualifying
    total = f"{count}+" if limit and count >= limit else f"{count}"

    shown = []
    for row in rows:
        name = row[0]
        if "born" in columns:
            detail = _life(row[columns.index("born")], row[columns.index("died")])
            #and, when the question was about rulers, the years they actually
            #ruled - the lifespan says who was alive, the reign says who was
            #in charge, and for "who was the ruler when X" only the second is
            #an answer
            #the slice of that life the question asked about, when the
            #window does not already cover all of it
            if "window_from" in columns:
                shared = _overlap(row[columns.index("born")],
                                  row[columns.index("died")],
                                  row[columns.index("window_from")],
                                  row[columns.index("window_to")])
                detail = f"{detail}, {shared}" if shared else detail
            if "office" in columns:
                held = _held(*(row[columns.index(c)]
                               for c in ("office", "held_from", "held_to")))
                detail = f"{detail}, {held}" if held else detail
        elif "year" in columns:
            year = row[columns.index("year")]
            detail = _year(year) if year is not None else None
        else:
            detail = None
        shown.append(f"{name} ({detail})" if detail else str(name))

    #One per line once there are two: read on the kiosk's strip or in a
    #Telegram message, eight kings of France in one comma-joined sentence were
    #a paragraph to search through, and two hundred names a wall. One stays a
    #sentence.
    if count == 1:
        #the other names the one item goes by - "Symphony No. 3" is the
        #label, the Eroica is what it is called. Only for one item: on a list
        #they would bury the names the question asked for.
        aka = rows[0][columns.index("aka")] if "aka" in columns else None
        if aka:
            shown[0] += ", also called " + _join([f'"{a}"' for a in aka])
        listed = f"{total} {noun}: {shown[0]}."
    else:
        listed = f"{total} {noun}:\n" + "\n".join(f"- {item}" for item in shown)

    #Name the life the window was taken from. "25 people" asserts a relation
    #to Newton without saying which Newton or from when to when, and that is
    #the one part of the answer a reader cannot check against the rows.
    if "anchor" in columns and rows[0][columns.index("anchor")]:
        who = rows[0][columns.index("anchor")]
        span = _life(rows[0][columns.index("anchor_born")],
                     rows[0][columns.index("anchor_died")])
        return f"Against {who} ({span}) - {listed}"
    #a window of plain years came from the sentence rather than from a life,
    #so there is no one to name - but the overlaps below are unreadable
    #without the years they were clipped to
    if "window_from" in columns and rows[0][columns.index("window_from")] is not None:
        return (f"In {_year(rows[0][columns.index('window_from')])}"
                f"-{_year(rows[0][columns.index('window_to')])} - {listed}")
    return listed


def describe(columns, rows, limit=None):
    """The answer for a result set, or None if the shape is unrecognised.

    None rather than a guess: the caller still logs the rows, and a wrong
    sentence about them would be worse than no sentence at all.
    """
    if not columns:
        return None
    if not rows:
        return "Nothing in the extract matches that."

    def get(row, name, missing=None):
        return row[columns.index(name)] if name in columns else missing

    if "answer" in columns and "entity_1" in columns:
        #two entities are a yes/no; three or more name the winner, and the
        #answer column's type is what tells them apart
        answer = rows[0][columns.index("answer")]
        if isinstance(answer, str):
            return _compare_many(columns, rows[0])
        return _compare_two(get, rows[0])

    for field in ("location", "places"):
        if field in columns:
            name, place = rows[0][0], rows[0][columns.index(field)]
            if place is None:
                return f"{name} - no place recorded in the extract."
            #"places" is every place a life touched, so it arrives as a
            #comma-joined list and reads as one; "location" is a single place
            return (f"{name} - {_join(place.split(', '))}." if field == "places"
                    else f"{name} - {place}.")

    if columns[0] in PLURALS or "born" in columns or "year" in columns:
        return _listing(columns, rows, limit)

    return None


def _self_check() -> int:
    cases = [
        (["entity_1", "entity_2", "born_1", "died_1", "born_2", "died_2", "answer"],
         [("Ludwig van Beethoven", "Wolfgang Amadeus Mozart", 1770, 1827, 1756, 1791, True)],
         "Yes - Ludwig van Beethoven (1770-1827) and Wolfgang Amadeus Mozart"
         " (1756-1791) overlapped by 21 years."),
        (["entity_1", "entity_2", "born_1", "died_1", "born_2", "died_2", "answer"],
         [("Isaac Newton", "Albert Einstein", 1643, 1727, 1879, 1955, False)],
         "No - Isaac Newton (1643-1727) died 152 years before Albert Einstein"
         " was born (1879-1955)."),
        (["entity_1", "entity_2", "born_1", "died_1", "born_2", "died_2", "answer"],
         [("A", "B", 1900, None, 1950, None, None)],
         "Not enough in the extract to say - A (b. 1900) and B (b. 1950) overlapped."),
        (["entity_1", "entity_2", "age_1", "age_2", "answer"],
         [("Ludwig van Beethoven", "Wolfgang Amadeus Mozart", 57, 35, True)],
         "Yes - Ludwig van Beethoven lived 57 years, Wolfgang Amadeus Mozart 35."),
        (["entity_1", "entity_2", "works_1", "works_2", "answer"],
         [("Beethoven", "Mozart", 1234, 890, True)],
         "Yes - Beethoven has 1,234 works in the extract, Mozart 890."),
        (["entity_1", "entity_2", "country_1", "country_2", "answer"],
         [("Bach", "Beethoven", "Germany", "Germany", True)],
         "Yes - both from Germany."),
        #only the overlap is shared, and it is the only part that may be named
        (["entity_1", "entity_2", "country_1", "country_2", "answer"],
         [("Ludwig van Beethoven", "Gustav Mahler",
           "Austrian Empire, Electorate of Cologne",
           "Austria, Austrian Empire, Cisleithania", True)],
         "Yes - both from Austrian Empire."),
        (["entity_1", "entity_2", "country_1", "country_2", "answer"],
         [("Mozart", "Beethoven", "Austria", "Germany", False)],
         "No - Mozart from Austria; Beethoven from Germany."),
        (["entity_1", "entity_2", "entity_3", "age_1", "age_2", "age_3", "answer"],
         [("Bach", "Beethoven", "Mozart", 65, 57, 35, "Bach")],
         "Bach - 65 years, against Beethoven 57 and Mozart 35."),
        (["entity_1", "entity_2", "entity_3", "born_1", "born_2", "born_3", "answer"],
         [("Bach", "Beethoven", "Mozart", 1685, 1770, 1756, "Bach")],
         "Bach - born 1685, against Beethoven 1770 and Mozart 1756."),
        (["work", "year", "sitelinks"],
         [("Symphony No. 1", 1799, 40), ("Symphony No. 2", 1801, 38),
          ("Symphony No. 3", 1803, 55), ("Symphony No. 4", 1806, 33)],
         "4 works:\n- Symphony No. 1 (1799)\n- Symphony No. 2 (1801)"
         "\n- Symphony No. 3 (1803)\n- Symphony No. 4 (1806)"),
        #a named item's other names, from the aliases table (run8 on)
        (["work", "year", "sitelinks", "aka"],
         [("Symphony No. 3", 1803, 42, ["Eroica", "Eroica Symphony"])],
         '1 work: Symphony No. 3 (1803), also called "Eroica" and "Eroica Symphony".'),
        (["work", "year", "sitelinks", "aka"], [("Symphony No. 3", 1803, 42, None)],
         "1 work: Symphony No. 3 (1803)."),
        (["work", "year", "sitelinks", "aka"],
         [("Symphony No. 3", 1803, 42, ["Eroica"]), ("Symphony No. 3", 1898, 9, ["Op. 9"])],
         "2 works:\n- Symphony No. 3 (1803)\n- Symphony No. 3 (1898)"),
        (["person", "born", "died", "sitelinks"],
         [("Hermann Zoestius", 1420, 1480, 3)],
         "1 person: Hermann Zoestius (1420-1480)."),
        (["person", "location", "sitelinks"],
         [("Albert Einstein", "Ulm", 200)],
         "Albert Einstein - Ulm."),
        (["person", "places", "sitelinks"],
         [("Ludwig van Beethoven", "Electorate of Cologne, Austrian Empire, Bonn", 9)],
         "Ludwig van Beethoven - Electorate of Cologne, Austrian Empire and Bonn."),
        (["work", "year", "sitelinks"], [], "Nothing in the extract matches that."),
        #BC years reach here as negative numbers, from items like the Darius Painter
        (["person", "born", "died", "sitelinks"], [("Darius Painter", -400, -320, 9)],
         "1 person: Darius Painter (400 BC-320 BC)."),
        #a window taken from another life names that life and its dates, so the
        #relation the question asked about can be checked against the rows
        (["person", "born", "died", "anchor", "anchor_born", "anchor_died", "sitelinks"],
         [("Gottfried Wilhelm Leibniz", 1646, 1716, "Isaac Newton", 1643, 1727, 190)],
         "Against Isaac Newton (1643-1727) - 1 person:"
         " Gottfried Wilhelm Leibniz (1646-1716)."),
        #and a ruler question prints the reign beside the lifespan: Elizabeth
        #was alive in Newton's window and ruled outside it, which is the whole
        #difference between the two dates
        (["person", "born", "died", "anchor", "anchor_born", "anchor_died",
          "office", "held_from", "held_to", "sitelinks"],
         [("Peter the Great", 1672, 1725, "Isaac Newton", 1643, 1727,
           "Tsar of All Russia", 1682, 1721, 200),
          ("Elizabeth I of Russia", 1709, 1761, "Isaac Newton", 1643, 1727,
           None, None, None, 150)],
         "Against Isaac Newton (1643-1727) - 2 people:"
         "\n- Peter the Great (1672-1725, Tsar of All Russia 1682-1721)"
         "\n- Elizabeth I of Russia (1709-1761)"),
        #the part of a life the question was about, when the window does not
        #cover all of it - Michael I was in the answer for two years of a
        #forty-nine year life, Leibniz for the whole of his
        (["person", "born", "died", "anchor", "anchor_born", "anchor_died",
          "window_from", "window_to", "sitelinks"],
         [("Michael I of Russia", 1596, 1645, "Isaac Newton", 1643, 1727, 1643, 1727, 74),
          ("Gottfried Wilhelm Leibniz", 1646, 1716, "Isaac Newton", 1643, 1727, 1643, 1727, 190)],
         "Against Isaac Newton (1643-1727) - 2 people:"
         "\n- Michael I of Russia (1596-1645, overlap 1643-1645)"
         "\n- Gottfried Wilhelm Leibniz (1646-1716)"),
        #a window of plain years names itself, or the clipped interval beside
        #each life has nothing to be read against
        (["person", "born", "died", "window_from", "window_to", "sitelinks"],
         [("Ivan the Terrible", 1530, 1584, 1500, 1599, 120)],
         "In 1500-1599 - 1 person: Ivan the Terrible (1530-1584)."),
        #an unknown death cannot be clipped to the window's far edge
        (["person", "born", "died", "window_from", "window_to", "sitelinks"],
         [("Someone", 1490, None, 1500, 1599, 3)],
         "In 1500-1599 - 1 person: Someone (b. 1490, overlap from 1500)."),
        #all three intervals at once: a life, the part of it in the window,
        #and the years they actually ruled
        (["person", "born", "died", "anchor", "anchor_born", "anchor_died",
          "window_from", "window_to", "office", "held_from", "held_to", "sitelinks"],
         [("Michael I of Russia", 1596, 1645, "Isaac Newton", 1643, 1727,
           1643, 1727, "Tsar of All Russia", 1613, 1645, 74)],
         "Against Isaac Newton (1643-1727) - 1 person:"
         " Michael I of Russia (1596-1645, overlap 1643-1645,"
         " Tsar of All Russia 1613-1645)."),
        #an office the extract never closed is left open, not closed at "?"
        (["person", "born", "died", "office", "held_from", "held_to", "sitelinks"],
         [("Vladimir Putin", 1952, None, "President of Russia", 2012, None, 300)],
         "1 person: Vladimir Putin (b. 1952, President of Russia from 2012)."),
    ]
    failures = 0
    for columns, rows, expected in cases:
        got = describe(columns, rows)
        if got == expected:
            print(f"ok   {got!r}")
        else:
            print(f"FAIL expected: {expected!r}\n     got:      {got!r}")
            failures += 1

    #the row-limit qualifier, which needs the limit the caller used
    got = describe(["work", "year", "sitelinks"],
                   [("W", 1800, 1)] * 200, limit=200)
    if got.startswith("200+ works:"):
        print(f"ok   {got[:40]}...")
    else:
        print(f"FAIL limit qualifier: {got[:60]}")
        failures += 1

    print("\nall checks passed" if not failures else f"\n{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_self_check())
