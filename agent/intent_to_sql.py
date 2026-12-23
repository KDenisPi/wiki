#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build DuckDB SQL from a stage-1 intent, deterministically.

Stage 2 used to be a second model asked to turn the intent JSON into SQL. It
kept producing queries that ran and returned rows while quietly answering a
different question: the creator name dropped and replaced with
"a.property IS NOT NULL", a subject regex applied to the creator's alias, a
domain filter invented as attributes.value IN ('literature','fiction') when
that column holds QIDs. Valid SQL, plausible output, wrong answer - the worst
failure mode available, because nothing raises.

Every filter here is one fixed pattern, taken from the queries in queries.sql
that were checked against the database by hand. A filter cannot be dropped,
softened or aimed at the wrong column, because it is a line of Python rather
than a suggestion to a 7B model.

Filters are EXISTS subqueries, not joins. An item usually has several rows per
attribute (three occupations, two citizenships), so joining one pair of tables
per filter multiplies rows and forces a GROUP BY to undo the damage, and two
filters sharing one join pair silently ask a single attribute row to satisfy
both conditions at once. EXISTS asks the question each filter actually means -
"is there such a row" - independently of every other filter.

Anything the composer cannot express raises Unsupported, so the caller can fall
back to the model rather than get a confidently wrong query.

    >>> from intent_to_sql import build_sql
    >>> build_sql({"target_type": "work", "answer_field": None,
    ...            "filters": {"related_entity": {"relation": "creates",
    ...                                           "entity_mention": "Isaac Newton"}}})

Self-check (builds SQL for a set of intents and runs each one):
    python intent_to_sql.py --db /home/denis/projects/wiki_data/run7/wiki.duckdb
"""

import json
import re
import sys

#The tags in classes.domains worth filtering on, one per seed group in
#build_class_closure.py. Anything else matches no row at all, so it is dropped
#rather than applied - and that still includes one of the tags the closure
#emits. Measured on run4: person 7,442,437, literature 2,043,301, event
#1,768,638, art 708,251, music 483,185, science 15,550 - and "place" 914, which
#is why it alone is missing here. Asking for a place empties the answer as
#surely as a misspelling would; locations are filtered through PLACE_PROPS
#instead, which is what a place question actually means.
#
#"art" was dropped from this list too when it reached 3 items, and is back
#because it no longer does: build_class_closure.py had no seed for the visual
#arts at all until painting (Q3305213) was added, which closes over 265 classes
#and carries 708,251 items - 707,888 of them new to the extract in run4.
DOMAINS = ("art", "event", "literature", "music", "person", "science")

#Who made a work. Which one a work uses is not predictable - a book is P50, a
#symphony P86, a painting P170 - so they are always tested together.
CREATOR_PROPS = ("P50", "P86", "P170", "P175", "P676")

#Where an item is, by what the place means for that kind of item. Filtering is
#deliberately broad - "scientists in Germany" should accept citizenship or
#birthplace or where they worked. run5 added two more: P495 "country of
#origin" is what makes "Russian novels" a question with an answer at all -
#P17/P276 match one work, P495 matches 139 - and P551 "residence" catches the
#people a record puts somewhere without making them citizens of it (1,855
#composers in Vienna by the other four, 1,871 with it). P495 is left off
#events on purpose: it sits on 305,851 art/literature/music items and 5,829
#event ones, and on an event it means provenance rather than where it happened.
#run6 brought in P840 "narrative location" and it is deliberately NOT here.
#Every other property in this set answers "where does this work come from";
#P840 answers "where is the story set", which is a different question about
#the same word. Adding it moved three gold cases and all three the wrong way:
#"What novels were written in Saint Petersburg?" went from 2 to 21 by
#collecting Crime and Punishment, The Nose and Nevsky Prospekt - books set
#there, not written there. The grain is fine (18,768 rows, no worse than
#P551); the relation is the problem. P840 belongs to a question this pipeline
#cannot ask yet, "novels set in Russia", which needs stage 1 to tell "set in"
#apart from "created in" before the composer can act on the difference.
PLACE_PROPS = {
    "person": ("P27", "P19", "P20", "P937", "P551"),   # citizenship, birth, death, work, residence
    "work":   ("P17", "P276", "P495"),                 # country, location, country of origin
    "event":  ("P17", "P276"),
}

#Answering "where" is the opposite case: it needs the one place the question
#asked for. Reporting all four for a person turns "where was Einstein born"
#into "Weimar Republic, Germany, Caputh, United States, ... , Ulm".
ANSWER_PLACE_PROPS = {
    "person": ("P19",),                        # place of birth
    "work":   ("P17", "P276"),
    "event":  ("P17", "P276"),
}

#And "which countries did Beethoven live in" is a third case, neither of those.
#It wants every place a life touched, read out instead of matched against.
#It used to be an alias for PLACE_PROPS and is now spelled out, because the
#two sets stopped agreeing when run5 brought P551 in. Residence is good enough
#to filter on and wrong to answer with: its values are cities and buildings,
#not countries - Vienna 13,682 rows, Praha XII 8,040, and Beethoven's one
#statement is "Beethoven House". Only 3.3% of P551 rows point at a sovereign
#state. So a person's places still come from citizenship, birth, death and
#work location, which is why it is called "places" and not "residence" - it
#reports where the record puts them, not where they lived. Works keep P495,
#which is country-grained where residence is not: 301,316 of its 311,044 rows
#point at something classed "country". The tail is small enough to live with
#- Paris appears as the country of origin of three works, Saint Petersburg of
#two - and it is a place either way, so it only misreads as a country when the
#question asked for one.
ANSWER_PLACES_PROPS = {
    "person": ("P27", "P19", "P20", "P937"),   # the country-grained four
    "work":   ("P17", "P276", "P495"),
    "event":  ("P17", "P276"),
}

#"label" is quoted because DuckDB treats it as a keyword in some positions.
#They are names rather than inline strings so that f-strings below stay free of
#backslashes, which Python 3.11 rejects inside an expression part.
I_LABEL = 'i."label"'
V_LABEL = 'v."label"'
W_LABEL = 'w."label"'
C_LABEL = 'c."label"'
#same reason: "class" is quoted, and the quotes cannot go inside an f-string
CLASS_COL = '"class"'

#Is the item a person - asserted for a person question, denied for a work or an
#event one. Both halves have to ask the same thing, so they share the body.
PERSON_CLASS = ('SELECT 1 FROM item_classes l'
                ' JOIN classes c ON c.qid = l."class"'
                ' WHERE l.qid = i.qid AND c.domains LIKE ')

OCCUPATION_PROP = "P106"

#P39 "position held" - the office someone actually occupied, as opposed to
#P106, which is the standing the encyclopaedia files them under. run6 added it.
POSITION_PROP = "P39"

#An occupation word that names a whole area rather than a profession. Matching
#those literally answers nothing useful: the 15th century holds 58,088 dated
#people, but only 50 of them are labelled "scientist" - the rest are
#astronomers, physicians and mathematicians. occupation_areas maps every
#profession in the extract onto these four (build_occupation_areas.py), so the
#area word becomes a lookup instead of a string comparison.
OCCUPATION_AREAS = {
    "science": "science", "scientist": "science", "scientists": "science",
    "researcher": "science", "researchers": "science",
    "music": "music", "musician": "music", "musicians": "music",
    "art": "art", "artist": "art", "artists": "art",
    "literature": "literature", "writer": "literature", "writers": "literature",
    "author": "literature", "authors": "literature",
}

#A country's leaders, which no single P106 label names. Matching the title
#words by word is the wrong instrument - it collects race queens (834), drag
#queens (569), university presidents (321) and lords of the manor (1,115) -
#so the whole label is matched exactly, which collects the 53 queens and 95
#presidents that are meant instead.
#
#Measured against people the encyclopaedia agrees are country leaders, the
#labels that carry the meaning are the offices and the standings, not the
#titles: Peter the Great is ruler and statesperson, Louis XV monarch,
#Charlemagne sovereign and monarch, Churchill head of government and
#statesperson, Napoleon all of them at once.
#
#"politician" was in this list and has been taken out again. It was here for
#one reason: before run6 the extract had no P39, so an office could not be
#asked for at all, and without the plain label the answer to "political
#leaders in Russia in the 16th century" lost Ivan the Terrible, Boris Godunov
#and Feodor I - the encyclopaedia files all three as politician and little
#else. P39 now carries their offices, so every one of them is still found
#while the label itself can go.
#
#Taking it out is what makes the group mean what it says. It is the widest
#label here by two orders of magnitude - 712,787 people, and a local
#councillor carries it - and with P39 beside it the answer was the union of
#both rather than the sum of the right parts: "rulers in Russia alive with
#Newton" came back 175 people led by Boris Morozov and Ilya Miloslavsky, who
#were boyars. Without it that question is 54 and the 16th-century one 15,
#with Ivan, Godunov, Feodor I, Alexei I and Peter the Great all still in. The
#eight people it drops from the latter are a diplomat, an advisor, a
#metropolitan, a writer, the head of the oprichnina, a boyar and a tsarevich
#who died as a child. None of them ruled Russia.
#"statesperson" came out for the same reason, one commit later. It is the
#widest label left once politician has gone - 6,239 people - and it means
#prominent in public life, not in charge of anything: Pyotr Pronsky was a
#military man, Ivan Cherkasov a privy councillor whose own P39 is "Geheimrat".
#Neither reaches the answer by any other route, and taking the label out takes
#"rulers in Russia alive with Newton" from 54 people to 33. Nothing real is
#lost, because the label is never the only one a leader carries: Churchill,
#Peter the Great, Napoleon, de Gaulle and Lincoln are all still found, by
#"head of government", "ruler", "monarch" or their office.
#
#"consul" came out on 2026-11-13. It was here for Rome, and the extract uses it
#for the diplomat: it is the only route into the group for 461 of its 467
#people, led by Roger Casement and Saburo Kurusu, and it put a town consul
#among the leaders of France in Montaigne's lifetime.
LEADER_OCCUPATIONS = (
    "monarch", "sovereign", "ruler",                       # 3,119 / 1,984 / 1,486
    "head of state", "head of government", "regent",       # 24 / 21 / 345
    "emperor", "king", "queen", "tsar", "president",       # 48 / 532 / 53 / 5 / 95
    "prime minister", "chancellor", "lord",                # 19 / 526 / 153
    "prince", "sultan", "caliph", "khan",                  # 54 / 55 / 76 / 42
    "duke", "shah", "pharaoh",                             # 11 / 7 / 3
)

#The other half of the group, and the one that names offices rather than
#standings. P106 says what someone was, P39 says what they held, and the two
#disagree in both directions: Irina Godunova and Feodor II ruled Russia
#without carrying any leader occupation, while most monarchs' own P106 is
#"politician" and nothing more. Both halves are needed, joined by OR.
#
#P39 cannot be used whole. It carries every position there is - its single
#commonest value is "diocesan bishop", then "member of the French National
#Assembly" - so unfiltered it answers "leaders in Russia in the 16th century"
#with patriarchs, diplomats and clerks: 48 people where 24 was already
#generous. Nor can the office be recognised by its class, the way a work is:
#102 of 125,219 office QIDs appear in item_classes, because an office lives in
#value_items and never enters the item base. That leaves the label.
#
#So the title is read off the front of the office name - "Tsar of All Russia",
#"Khan of Kazan" - and the stop-list throws out the organisations, which is
#where the bare titles go wrong. "President" alone is 11,563 people and
#collects the American Medical Association, the French Academy of Sciences and
#the Geological Society of France; excluding those bodies takes the matching
#offices from 2,383 to 1,897 and leaves the heads of state behind.
#
#Two titles are deliberately absent. A viceroy and a governor-general rule a
#territory FOR a sovereign, which is the opposite of being one, and the labels
#say so plainly: Governor-General of the Philippines, of the Dutch East Indies,
#of India, of New Zealand; Viceroy of Sicily, of New Spain, of Peru, of
#Liangjiang. Between them they reached 1,348 people, 1,333 of whom carry no
#leader occupation at all and were in the answer on the strength of that one
#word. It put Baltasar von Campenhausen - a Swedish military officer, filed
#P106 "military officer", Governor-General of Finland on no recorded dates -
#in the list of Russia's leaders, along with Gustav Evertsson Horn and Gustaf
#Fredrik von Rosen, who held that same Finnish office.
LEADER_OFFICE_TITLE = (
    "tsar|tsarina|tsaritsa|king|queen|emperor|empress|monarch|sovereign|"
    "regent|grand duke|grand prince|doge|sultan|shah|pharaoh|caliph|khan|"
    "president|prime minister|chancellor|head of state|head of government|"
    "first secretary|general secretary|supreme leader"
)
#"collegium" is spelled out beside "college" because it does not contain it -
#colleg-i-um against colleg-e - and it is the single biggest leak in the
#pattern. Peter the Great's collegia were government ministries, so their
#president was a minister: the word alone put eight of the thirty-three
#answers to "rulers in Russia alive with Newton" there, Golovin, Golovkin,
#Cherkassky, Osterman, Bestuzhev-Ryumin, Vorontsov and both Panins, plus
#Jacob Bruce at the Collegium of Mining. It costs nothing to exclude: the
#only offices it reaches are those two, thirteen people, none of them rulers.
#
#A consort is married to the ruler, which is the one thing that does not make
#her one. "Queen Consort of France" starts with a ruler's title and passed,
#and so did 260 other people through "queen consort", "empress consort",
#"Queen mother" and "dowager" - among the leaders of France in Montaigne's
#lifetime were Mary Tudor, Margaret of Valois, and Elisabeth of Valois as
#Queen Consort of Spain. A consort who ruled in her own right keeps that
#office and that standing: Irina Godunova is still found by "Tsar of All
#Russia", Catherine de' Medici by "regent". _office_match adds these words to
#the ones below unless the question asked for consorts by name - "queens of
#France" means exactly them (TITLE_OFFICES).
#
#The last four are titles that say nothing on their own. An office labelled
#"president" alone, with no "of" to say of what, is the only way 11,062 people
#reach the group, and they are presidents of academies and societies - H. G.
#Wells, Richard Stallman, Bergson, Joule, Poincare, Laplace - and of the
#parlements: thirteen of the fifty leaders of France in Montaigne's lifetime.
#The heads of state are not among them, because their offices say what they
#led: "President of the French Republic", "President of the United States".
#"General secretary" alone is 1,220 more (Desmond Tutu, Gunnar Myrdal),
#"chancellor" 299 (Pius X, Lord Rayleigh - universities), "first secretary" 54
#regional party secretaries. A bare "regent" is left in: Adrian VI, Margaret
#Tudor and Prince Shotoku ruled with nothing more on their office's label.
CONSORT_OFFICE = "consort|dowager|queen mother"
LEADER_OFFICE_NOT = (
    "academy|society|association|university|college|collegium|institute|club|"
    "federation|company|committee|board|chamber|court|bank|faculty|museum|"
    "foundation|conference|synod|commission|corporation|league|school|hospital|"
    "library|order of|union of|"
    "^president$|^general secretary$|^chancellor$|^first secretary$"
)

#The words a sentence uses for that group. "leader" alone matches 12,503
#people by word - military leaders, religious leaders, labor leaders - which
#is a different question from the one being asked.
OCCUPATION_GROUPS = {
    "leader": LEADER_OCCUPATIONS, "leaders": LEADER_OCCUPATIONS,
    "country leader": LEADER_OCCUPATIONS, "country leaders": LEADER_OCCUPATIONS,
    "head of state": LEADER_OCCUPATIONS, "heads of state": LEADER_OCCUPATIONS,
    "ruler": LEADER_OCCUPATIONS, "rulers": LEADER_OCCUPATIONS,
}

#A ruler's title asked for by name - "France kings", "Russian tsars", "French
#presidents" - is an office someone held, not a standing they are filed under.
#Matched as a P106 label, "king" answered "the kings of France while Montaigne
#was alive" with Margaret of Valois-Angoulême, Henri II of Navarre and Mary of
#Lorraine, and with none of the six kings: they are filed "monarch",
#"sovereign" or nothing at all, and the kingship is in P39, "king of France
#1547-1559". So the title is read off the office, and the office has to have
#been held in the window the question asks about (_title_office_exists).
#
#Each word maps to the office titles that mean it, and to the sex the word
#implies. Most European thrones are not "king of" at all but "monarch of
#England", "Monarch of Sweden", "monarch of the Crown of Aragon" - Mary I,
#Elizabeth I and Lady Jane Grey hold nothing else - so king and queen read
#"monarch" and "sovereign" too, and P21 tells the two words apart. A title
#that is not gendered on the throne keeps everyone who held it: Catherine I is
#one of Russia's emperors, Irina Godunova one of its tsars.
#
#The last flag says the office must carry a date. A modern head of state's
#always does - not one holder of President of the United States, of the
#French Republic or of Germany, Prime Minister of the United Kingdom or of
#France, or Chancellor of Germany lacks a dated claim - and the undated
#"president of ..." offices are academies, clubs and companies: 145 of the
#268 rows "French presidents of the 20th century" first came back with. A
#throne is the other way round: 333 of 406 pharaohs hold theirs undated, so
#an undated office still counts there.
#
#And the last says whether the ruler's wife is meant too. For "king", "ruler"
#and "leader" she is not, but "queen", "empress" and "tsarina" are as often
#the consort's title as the ruler's, and for France only the consort's: it
#never had a reigning queen, so "France queens when Montaigne was alive"
#found nobody until consorts counted. The office column says which was held.
#"Monarch" is any sovereign's title, of either sex and without consorts -
#what a question asking for "kings and queens" wants, since one occupation
#cannot hold both words, and what "monarchs of Russia" wants, whose are tsars.
#A queen reads "Consort of England" too, which is all Anne of Cleves and
#Catherine Parr hold.
SEX_PROP = "P21"
TITLE_OFFICES = {}
for _words, _titles, _sex, _dated, _consorts in (
        (("king", "kings"), "king|monarch|sovereign", "male", False, False),
        (("queen", "queens"), "queen|monarch|sovereign|consort", "female", False, True),
        (("monarch", "monarchs"), "king|queen|monarch|sovereign|emperor|empress|tsar|tsarina|"
                                  "tsaritsa|sultan|shah|pharaoh|caliph|khan|grand duke|grand prince",
         None, False, False),
        (("emperor", "emperors"), "emperor|empress", None, False, False),
        (("empress", "empresses"), "empress|emperor", "female", False, True),
        (("tsar", "tsars", "czar", "czars"), "tsar|tsarina|tsaritsa", None, False, False),
        (("tsarina", "tsarinas", "tsaritsa", "tsaritsas"), "tsarina|tsaritsa|tsar",
         "female", False, True),
        (("sultan", "sultans"), "sultan", None, False, False),
        (("shah", "shahs"), "shah", None, False, False),
        (("pharaoh", "pharaohs"), "pharaoh", None, False, False),
        (("caliph", "caliphs"), "caliph", None, False, False),
        (("khan", "khans"), "khan", None, False, False),
        (("doge", "doges"), "doge", None, False, False),
        (("grand duke", "grand dukes"), "grand duke", None, False, False),
        (("grand prince", "grand princes"), "grand prince", None, False, False),
        (("president", "presidents"), "president", None, True, False),
        (("prime minister", "prime ministers"), "prime minister", None, True, False),
        (("chancellor", "chancellors"), "chancellor", None, True, False)):
    for _word in _words:
        TITLE_OFFICES[_word] = (_titles, _sex, _dated, _consorts)
del _words, _titles, _sex, _dated, _consorts, _word

#Offices that start with a head of state's title and belong to a body inside
#the state - a chamber, a regional parliament, a learned society in its own
#language. Only for a title asked by name: "President of the Council" is
#France's head of government and stays among its leaders, but it is not one
#of its presidents. The German words are what "German presidents of the 20th
#century" held most besides the presidency: 45 presidents of the Bundesrat,
#13 of Berlin's Abgeordnetenhaus, 10 of the Bundestag, 17 of Landtage. With
#these and the dates, French presidents of the 20th century are 87 rows with
#every president of the Republic in them, the rest mostly presidents of
#Algeria, Dahomey or Madagascar born French - "France" is matched on the
#person, as everywhere.
TITLE_OFFICE_NOT = (
    "senate|assembly|parliament|congress|council|convention|pro tempore|"
    "cortes|diet|bundesrat|bundestag|landtag|abgeordnetenhaus|reichstag|duma|sejm|"
    "prefecture|société|académie|comité|institut|organisation|organization|"
    "agency|authority|students"
)
#What a thing is about, or what form it takes. P921 and P136 say what a work is
#ABOUT; P7937 says what it IS, and it is the only one of the three that does -
#nothing else in the extract carries the textual and musical forms. It is worth
#far more than its late arrival suggests: "novel" reaches 73,205 items with it
#against 4,819 without, "poem" 23,968 against 705, "symphony" 1,532 against 652.
#
#P7937 adds nothing for "painting" (0 rows), and should not: object and event
#types - painting, film, battle - are P31, and arrive through the class closure.
#The two properties are complementary, not alternatives.
#
#P101 "field of work" belongs beside these by name and is deliberately absent:
#it is a property of PEOPLE, so including it made subject "painting" match
#13,049 painters - Masaccio, class human, P101 "art of painting" - against the
#items that are actually about painting.
SUBJECT_PROPS = ("P921", "P136", "P7937")      # main subject, genre, form

#A recording is not the work it records. "Which symphonies did Beethoven
#write" returned fifteen rows: the nine symphonies, Wellington's Victory, and
#one 2018 album with its four movements. The recordings carry P136 genre
#"symphony" while the real works carry P7937 form "symphony", so dropping
#genre would separate them - and would also destroy the painting questions,
#because "painting" arrives only as a genre (68,389 rows against none as a
#form). Naming the two classes that mean "a released recording" costs nothing
#instead: a work in its own right is never classed album or audio track.
RECORDING_CLASSES = ("album", "audio track")

#Except when the recording IS the question. "Which albums did they release"
#names the class it wants, so the exclusion stands down rather than answering
#nothing at all.
RECORDING_WORDS = ("album", "albums", "track", "tracks", "recording",
                   "recordings", "single", "singles", "discography")
PARTICIPANT_PROPS = ("P710", "P1344")          # participant, participant in
BIRTH, DEATH = "P569", "P570"

#A death year more than this after the birth year is a data error, not a life.
MAX_LIFESPAN = 110

#Relations that only a time comparison can use. age and work_count both answer
#more/fewer/equal, so those say nothing about which was meant; these three say
#it exactly.
TIME_RELATIONS = ("overlap", "before", "after")

TARGET_TYPES = ("person", "work", "event")


#How the composer says an intent asks for nothing in particular. A model
#handed the same intent answers it with every row of the target type -
#sentence_to_sql reads this to stop that fallback (see stage2_once).
NOTHING_TO_FILTER = "nothing in the sentence survived as a filter"


class Unsupported(Exception):
    """The intent has a shape the composer does not cover."""


def _lit(value: str) -> str:
    """A SQL string literal. Doubling the quote is the whole escape rule."""
    return "'" + str(value).replace("'", "''") + "'"


def _word_match(column: str, value: str) -> str:
    """Match a name against a label on word boundaries.

    Equality is too strict - the anchor "Beethoven" has to find "Ludwig van
    Beethoven", and "physics" has to find "classical physics". ILIKE '%x%' is
    too loose - "Russia" would take "Prussia" and "Byelorussia" with it. The
    word boundary keeps the first and rejects the second.
    """
    pattern = "(?i)\\b" + re.escape(value)
    return f"regexp_matches({column}, {_lit(pattern)})"


#A country under the names it was ruled as at other times. "England" asked
#about the 19th century found 3 people as leaders - Cecil Rhodes, Prime
#Minister of the Cape Colony, among them - and no king or queen at all:
#George III, George IV, William IV and Victoria held "monarch of the United
#Kingdom of Great Britain and Ireland" and were citizens of it, and nothing
#of theirs says England. Kingdom of Great Britain from 1707, United Kingdom
#from 1801 - and each name only counts for a question reaching that year:
#unconditional, it put James V of Scotland among the 16th century's kings of
#England and Mary, Queen of Scots among its queens, by citizenships the
#extract gives them under the later names. Each successor carries the year
#it begins; a question with no period takes them all. Only England and
#Britain so far - the wider historical-names table (Russia and Kievan Rus',
#France and Francia...) is still to come.
#
#"Great Britain" is matched as words, which takes "United Kingdom of Great
#Britain and Ireland" too. "United Kingdom" only as the whole label, the
#modern citizenship's: as words it took "United Kingdom of Portugal, Brazil
#and the Algarves" with it, and Maria I and John VI of Portugal into the
#19th century's monarchs of England. The third field says which.
PLACE_ALIASES = {
    "england": (("Great Britain", 1707, False), ("United Kingdom", 1801, True)),
    "britain": (("United Kingdom", 1801, True),),
    "great britain": (("United Kingdom", 1801, True),),
    "united kingdom": (("Great Britain", None, False),),
}


def _place_match(column: str, place: str, window: tuple = None) -> str:
    """_word_match for a place, under each name PLACE_ALIASES gives it.

    `window` is _window's (start, end): a later name counts only when the
    window reaches the year it begins. A place with no other names is
    matched exactly as before."""
    others = PLACE_ALIASES.get(str(place).strip().lower(), ())
    if not others:
        return _word_match(column, place)
    parts = [_word_match(column, place)]
    for name, since, whole in others:
        match = f"lower({column}) = {_lit(name.lower())}" if whole else _word_match(column, name)
        if since is not None and window:
            match = f"({window[1]} >= {since} AND {match})"
        parts.append(match)
    return "(" + " OR ".join(parts) + ")"


def _title_match(column: str, value: str) -> str:
    """Match a work title, where the sentence rarely has it exactly right.

    "Symphony 5" has to reach the stored "Symphony No. 5", so the internal
    spaces become wildcards.
    """
    pattern = "%" + "%".join(value.split()) + "%"
    match = f"{column} ILIKE {_lit(pattern)}"
    #A number is a whole number: "Symphony No. 5" must not reach "Symphony
    #No. 15" or "No. 50", which the wildcards alone let through - Shostakovich
    #wrote both. The ILIKE stays in front as the cheap filter.
    numbers = [w for w in value.split() if w.isdigit()]
    if numbers:
        bounded = ".*".join(rf"(?:^|\D){w}(?:\D|$)" if w.isdigit() else re.escape(w)
                            for w in value.split())
        match = f"({match} AND regexp_matches({column}, {_lit('(?i)' + bounded)}))"
    return match


def _typo_budget(word: str) -> int:
    """How many single-character slips a word of this length may carry.

    Similarity ratios do not work here. The rule was
    jaro_winkler >= 0.9 per word, which reads as strict-but-forgiving and is
    neither: it passes "Beethowen" for "Beethoven" at 0.956 and refuses
    "Issak" for "Isaac" at 0.787, because the same one or two wrong letters
    weigh four times as much in a five-letter name as in a nine-letter one.
    "Issac", the commonest way to misspell Isaac, scores 0.893 and was refused
    too. A budget in characters is the same leniency at every length, and it
    says plainly what it allows: one slip in a short name, two in a longer
    one, and none at all in three letters, where a slip is a different name.
    """
    return 0 if len(word) <= 3 else 1 if len(word) <= 4 else 2


def _fuzzy_match(column: str, value: str) -> str:
    """Match a name the sentence spells wrong.

    Stage 1 preserves the question's spelling on purpose, typos included, so
    "Beethowen" arrives as written and no exact or word-boundary match will
    ever find "Ludwig van Beethoven". Each word of the mention has to be close
    to some word of the label; whole-label similarity does not work, because
    "Beethowen" against "Ludwig van Beethoven" scores low on length alone.

    Within a word the test is an edit distance - see _typo_budget - and the
    first letter has to be right. The initial is what keeps a budget of two
    from being wild: "Newton" and "Nelson" are two edits apart and both are
    surnames, so the word alone can never carry the answer. What carries it is
    that every word of the mention has to match, and that each caller ranks a
    correctly spelled hit above a close one.
    """
    parts = []
    for word in value.split():
        word = word.lower()
        words = f"str_split(lower({column}), ' ')"
        budget = _typo_budget(word)
        if not budget:
            parts.append(f"list_contains({words}, {_lit(word)})")
            continue
        parts.append(f"len(list_filter({words},"
                     f" lambda w: starts_with(w, {_lit(word[0])})"
                     f" AND damerau_levenshtein(w, {_lit(word)}) <= {budget})) > 0")
    return "(" + " AND ".join(parts) + ")"


def _name_match(column: str, value: str) -> str:
    """A named entity: correct spelling first, misspelling second."""
    return f"({_word_match(column, value)} OR {_fuzzy_match(column, value)})"


def _occupation_area_exists(area: str) -> str:
    """Does this person hold any occupation belonging to the area."""
    return (f"EXISTS (SELECT 1 FROM attributes a"
            f" JOIN occupation_areas oa ON oa.qid = a.\"value\""
            f" WHERE a.qid = i.qid AND a.property = {_lit(OCCUPATION_PROP)}"
            f" AND list_contains(str_split(oa.areas, '|'), {_lit(area)}))")


def _office_match(titles: str = LEADER_OFFICE_TITLE, also_not: str = "",
                  consorts: bool = False) -> str:
    """Is this office label one of these titles, and not an organisation's.

    The title has to start the label - "Tsar of All Russia" - so that "deputy
    to the president" and "king's counsel" do not read as the office itself.
    "Federal" may come first: Adenauer, Brandt, Kohl and Merkel held nothing
    but "Federal Chancellor of Germany", and the only other office it lets in
    is the Federal Chancellor of Austria.
    """
    excluded = (LEADER_OFFICE_NOT + ("" if consorts else f"|{CONSORT_OFFICE}")
                + (f"|{also_not}" if also_not else ""))
    return (f"regexp_matches(lower({V_LABEL}), '^(federal )?({titles})( of | |$)')"
            f" AND NOT regexp_matches(lower({V_LABEL}), '({excluded})')")


def _leader_office_exists() -> str:
    """Did this person hold an office whose name is a ruler's title."""
    return _attribute_exists((POSITION_PROP,), _office_match())


def _title_office_exists(title: tuple, window: tuple = None, place: str = None) -> str:
    """Did this person hold the office the question names, while it asked.

    `title` is a TITLE_OFFICES entry. The office has to fall in the window
    when it carries dates - Irina Godunova was Tsar of All Russia in 1598 and
    is not one of the 17th century's tsars for having lived until 1603 - and
    an office with no dates is let through on the person's lifespan, which
    the time filter has already tested, because a quarter of ruler offices
    carry none.

    With `place`, the office has to name it as well - "Queen Consort of
    France". The sex the title implies is build_sql's to add, once.
    """
    titles, sex, dated, consorts = title
    match = _office_match(titles, TITLE_OFFICE_NOT, consorts)
    if place:
        match += f" AND {_place_match(V_LABEL, place, window)}"
    if dated:
        match += " AND a.start_year IS NOT NULL"
    if window:
        start, end = window
        match += (f" AND (a.start_year IS NULL OR (a.start_year <= {end}"
                  f" AND coalesce(a.end_year, a.start_year) >= {start}))")
    return _attribute_exists((POSITION_PROP,), match)


def _leader_office_in_window(window: tuple) -> str:
    """Not a leader of this window if every dated office says otherwise.

    The leader group takes people by standing as well as by office, so a
    window that only tests the lifespan lets in everyone filed "monarch" who
    was alive in it. Once "alive" meant alive at any point rather than born or
    died inside, "the leader in Russia between 1721 and 1727" was 13 people:
    the three emperors, then Anna I and Elizabeth I, who reigned from 1730 and
    1741, and the nobility of Courland and Brandenburg. Someone whose ruler's
    offices are dated, and all dated outside the window, did not lead in it.
    Someone with no dated office keeps the benefit of the doubt, as before -
    a quarter of ruler offices carry no dates, and many leaders hold none.
    """
    start, end = window
    dated = f"{_office_match()} AND a.start_year IS NOT NULL"
    inside = (f"{dated} AND a.start_year <= {end}"
              f" AND coalesce(a.end_year, a.start_year) >= {start}")
    return (f"(NOT {_attribute_exists((POSITION_PROP,), dated)}"
            f" OR {_attribute_exists((POSITION_PROP,), inside)})")


def _office_period_columns(start: str, end: str, titles: str = LEADER_OFFICE_TITLE,
                           also_not: str = "", consorts: bool = False,
                           place: str = None) -> list:
    """The office a leader held during the window the question asked about.

    run7 is the first extract to carry P580/P582 as qualifiers, so a P39 claim
    can say from when to when it was true. That interval is what a question
    about rulers is actually asking: "who was the ruler of Russia when Newton
    was alive" wants a reign, and answering it with a lifespan seats Elizabeth
    I of Russia - alive from 1709, on the throne only 1741-1761, fourteen years
    after Newton died - next to Peter the Great, who ruled through his whole
    adult life.

    Projected, not filtered. The rows that come back are the same rows as
    before; each one now says which office and for how long, so a reader can
    see for themselves whether it falls inside the window. Filtering on it
    would be a larger change than printing it, and would silently drop the 22%
    of ruler-titled offices the dump never dated.

    Undated offices are left out of the projection rather than guessed at, so
    a person whose office carries no period prints as a bare lifespan - the
    honest reading of a claim with no dates on it.
    """
    #The same office test the filter used - every ruler title for the leader
    #group, the one title for a question that named it - narrowed to claims
    #that carry a period and overlap the window. Of those, the one held for
    #most of the window rather than the one that started first: Ivan the
    #Terrible was Sovereign of all Russia 1533-1547 and Tsar 1547-1584, and a
    #question about the 16th century that answers "Sovereign, 1533-1547" has
    #picked the 14 years over the 37.
    #
    #Two offices held for the same years were a coin toss: George IV was
    #monarch of the United Kingdom and King of Hanover 1820-1830, and the
    #same question printed either. The one naming the country the question
    #asked about wins, then the label, so a question answers the same twice.
    prefer_place = (f"CASE WHEN {_place_match(V_LABEL, place, (start, end))} THEN 0 ELSE 1 END, "
                    if place else "")
    where = (f"""FROM attributes a JOIN value_items v ON v.qid = a."value"
             WHERE a.qid = i.qid AND a.property = {_lit(POSITION_PROP)}
               AND {_office_match(titles, also_not, consorts)}
               AND a.start_year IS NOT NULL
               AND a.start_year <= {end}
               AND coalesce(a.end_year, a.start_year) >= {start}
             ORDER BY least(coalesce(a.end_year, a.start_year), {end})
                      - greatest(a.start_year, {start}) DESC,
                      {prefer_place}a.start_year, {V_LABEL}
             LIMIT 1""")
    return [f"(SELECT {V_LABEL} {where}) AS office",
            f"(SELECT a.start_year {where}) AS held_from",
            f"(SELECT a.end_year {where}) AS held_to"]


def _attribute_exists(props, match: str) -> str:
    """One attribute filter: is there a row of these properties whose value
    label matches. `match` is an expression over the alias `v`."""
    plist = ", ".join(_lit(p) for p in props)
    return (f"EXISTS (SELECT 1 FROM attributes a"
            f" JOIN value_items v ON v.qid = a.\"value\""
            f" WHERE a.qid = i.qid AND a.property IN ({plist})"
            f" AND {match})")


def _subject_exists(value: str) -> str:
    """The kind of thing an item is, matched two ways because the data splits
    them and neither half is the general answer.

    One is what the item is ABOUT - main subject or genre - which is where a
    symphony's kind lives: 652 items carry it there and none carry it as a
    class. The other is what the item IS, its class, which is where a battle's
    kind lives: 14,824 as a class against 636 as a subject. Elections
    and festivals go the same way as battles, paintings and novels the same way
    as symphonies. Requiring both would answer none of them.

    classes.domains stays the coarse filter beside it, so "musical works by
    Beethoven" can become "symphonies by Beethoven". Only work and event
    questions get here; see build_sql for why a person question does not."""
    by_subject = _attribute_exists(SUBJECT_PROPS, _word_match(V_LABEL, value))
    class_match = _word_match(C_LABEL, value)
    by_class = (f"EXISTS (SELECT 1 FROM item_classes l"
                f" JOIN classes c ON c.qid = l.{CLASS_COL}"
                f" WHERE l.qid = i.qid AND {class_match})")
    return f"({by_subject}\n       OR {by_class})"


def _not_a_recording() -> str:
    """Exclude items that are ONLY a released recording.

    Only, because the class label is ambiguous and carrying it proves nothing
    on its own. "Album" in Wikidata is both a music release and a bound book
    of paintings, so excluding everything classed album took three real works
    out of "paintings created before Picasso" - the Wen Zhengming albums,
    classed album AND painting. The same on the other side: "Ain't Nobody
    Home" is classed audio track, single AND song, and is a song.

    An item that is a work in its own right says so with a second class. The
    2018 recording of the Fifth says nothing else - the release is classed
    album alone and its four movements audio track alone - which is what
    separates them from everything worth keeping. An item with no class at all
    still passes, the same way the person exclusion lets it pass.
    """
    labels = ", ".join(_lit(c) for c in RECORDING_CLASSES)
    in_class = (f"SELECT 1 FROM item_classes l JOIN classes c ON c.qid = l.{CLASS_COL}"
                f" WHERE l.qid = i.qid AND lower({C_LABEL})")
    return (f"NOT (EXISTS ({in_class} IN ({labels}))"
            f"\n            AND NOT EXISTS ({in_class} NOT IN ({labels})))")


def _year_expr(prop: str = None) -> str:
    """The item's year, as a scalar subquery so it needs no join and cannot
    multiply rows.

    Named property (a person's birth or death): max, to settle the handful of
    items carrying two conflicting values, matching query 3 in queries.sql.
    Any property (a work or an event): min, because a work usually has several
    dates - inception 1680 and publication 1687 for the Principia - and the
    question "works created in the 18th century" means the earliest of them.
    """
    if prop:
        return (f"(SELECT max(e.year) FROM events e"
                f" WHERE e.qid = i.qid AND e.property = {_lit(prop)})")
    return "(SELECT min(e.year) FROM events e WHERE e.qid = i.qid)"


def _anchor_cte(mention: str) -> str:
    """The lifespan of one named person, used as a time anchor.

    Many items share a surname, so the anchor is resolved to a person who has a
    birth date and is the best known of the candidates - never LIMIT 1 on the
    bare label, which picks an arbitrary namesake.

    Best known is sitelinks, the same measure _person_cte uses, and not the
    number of attribute rows. Counting attributes measures how much of an item
    this extract happens to carry, which is a property of the run rather than
    of the person: in run5 Isaac Newton and Olivia Newton-John held 45 rows
    each, so "physicists who worked before Newton" resolved to whichever of the
    two the tie handed back and answered "before 1948" about half the time.
    Sitelinks separates them 300 to 74 and does not move when a run asks the
    dump for more properties.

    The name comes back beside the dates because a reader cannot check the
    window otherwise: "people who lived when Newton was alive" is only a
    verifiable claim once the answer says which Newton, and from when to when.

    The mention is matched as it stands, on word boundaries, and a name the
    sentence spelled wrong is not this function's problem: resolve_names
    rewrites it to the extract's spelling before the composer ever sees it.
    The same match here would cost 7-10s a query instead of 0.3s - that
    module's docstring has the measurements and the reason.
    """
    label = 'coalesce(i."label", i.label_ru)'
    return f"""anchor AS (
    SELECT {label} AS who,
           {_year_expr(BIRTH)} AS born,
           {_year_expr(DEATH)} AS died
    FROM items i
    WHERE {_word_match(label, mention)}
      AND {_year_expr(BIRTH)} IS NOT NULL
    ORDER BY (SELECT sitelinks FROM sites s WHERE s.qid = i.qid) DESC NULLS LAST,
             (SELECT count(*) FROM attributes a WHERE a.qid = i.qid) DESC
    LIMIT 1
)"""


def _person_cte(name: str, mention: str) -> str:
    """Resolve one named person to a single row of the facts comparisons need.

    The same disambiguation as the time anchor: a person, with a birth date,
    and the best known of the candidates - the fuzzy name match is deliberately
    loose enough to reach a misspelling, so it also reaches noise, and
    sitelinks is what separates Ludwig van Beethoven from a clinical trial
    whose title happens to contain a similar word.
    """
    creators = ", ".join(_lit(p) for p in CREATOR_PROPS)
    return f"""{name} AS (
    SELECT coalesce(i."label", i.label_ru) AS name,
           {_year_expr(BIRTH)} AS born,
           {_year_expr(DEATH)} AS died,
           (SELECT count(DISTINCT a.qid) FROM attributes a
             WHERE a."value" = i.qid AND a.property IN ({creators})) AS works,
           (SELECT string_agg(DISTINCT {V_LABEL}, ', ') FROM attributes a
             JOIN value_items v ON v.qid = a."value"
             WHERE a.qid = i.qid AND a.property = {_lit('P27')}) AS country
    FROM items i
    WHERE EXISTS (SELECT 1 FROM item_classes l JOIN classes c ON c.qid = l."class"
                  WHERE l.qid = i.qid AND c.domains LIKE {_lit('%person%')})
      AND {_name_match('coalesce(i."label", i.label_ru)', mention)}
      AND {_year_expr(BIRTH)} IS NOT NULL
    ORDER BY CASE WHEN {_word_match('coalesce(i."label", i.label_ru)', mention)}
                  THEN 0 ELSE 1 END,
             (SELECT sitelinks FROM sites s WHERE s.qid = i.qid) DESC NULLS LAST
    LIMIT 1
)"""


#With three or more entities the question stops being a relation between two
#and becomes a superlative: not "did Beethoven live longer than Mahler" but
#"who lived longest, Beethoven, Mahler or Mozart". The answer is a name, not a
#boolean, which is why this cannot be the two-entity query with a longer FROM.
#Keyed by (aspect, relation), each entry is the direction to look and the
#measure to look at.
SUPERLATIVES = {
    ("age",        "more"):   ("greatest", "age"),
    ("age",        "fewer"):  ("least",    "age"),
    ("time",       "before"): ("least",    "born"),
    ("time",       "after"):  ("greatest", "born"),
    ("work_count", "more"):   ("greatest", "works"),
    ("work_count", "fewer"):  ("least",    "works"),
}


def _measure(alias: str, measure: str) -> str:
    """One entity's value for the quantity being compared.

    Age is guarded the way the two-entity query guards it: a missing or absurd
    death year would otherwise win or lose the comparison outright. NULL is the
    right answer for "we do not know", and greatest/least skip it, so an entity
    with no death date drops out of the running instead of deciding it.
    """
    if measure == "age":
        return (f"CASE WHEN {alias}.died IS NOT NULL"
                f" AND {alias}.died - {alias}.born BETWEEN 0 AND {MAX_LIFESPAN}"
                f" THEN {alias}.died - {alias}.born END")
    return f"{alias}.{measure}"


def _compare_many(compare: dict, entities: list) -> str:
    """Which of three or more named people wins on one measure."""
    aspect, relation = compare.get("aspect"), compare.get("relation")
    if aspect == "location":
        #"were they all born in the same country" is a fold over the whole
        #list, not a winner, and no question in the set asks it yet
        raise Unsupported(f"{aspect} comparison across {len(entities)} entities")
    picked = SUPERLATIVES.get((aspect, relation))
    if picked is None:
        raise Unsupported(f"{aspect} comparison {relation!r} across {len(entities)} entities")
    extreme, measure = picked

    aliases = [f"e{n}" for n in range(1, len(entities) + 1)]
    ctes = [_person_cte(alias, mention) for alias, mention in zip(aliases, entities)]
    values = [_measure(alias, measure) for alias in aliases]

    names_list = "[" + ", ".join(f"{a}.name" for a in aliases) + "]"
    values_list = "[" + ", ".join(values) + "]"
    winner = f"{extreme}(" + ", ".join(values) + ")"

    select = [f"{a}.name AS entity_{n}" for n, a in enumerate(aliases, 1)]
    select += [f"({v}) AS {measure}_{n}" for n, v in enumerate(values, 1)]
    #the name sitting at the same position as the winning value. list_position
    #returns the first match, so an exact tie answers with the earliest named,
    #which is the order the question asked them in.
    select.append(f"list_extract({names_list},"
                  f" list_position({values_list}, {winner})) AS answer")
    sql = ("WITH " + ",\n".join(ctes) + "\n"
           + "SELECT " + ",\n       ".join(select)
           + "\nFROM " + ", ".join(aliases) + ";")
    if compare.get("work_type"):
        #"who composed more symphonies" is answered by counting every work
        #each of them made, the same approximation the two-entity query makes.
        #Saying so beats answering a narrower question than was asked without
        #mentioning it: Beethoven leads on all works 166 to 49, and on
        #symphonies alone the three are within one of each other.
        sql = (f"-- dropped: work_type {compare['work_type']!r}"
               f" - counting every work, not only that kind\n" + sql)
    return sql


def _compare_query(compare: dict) -> str:
    """Compare two named people directly - who lived longer, who wrote more.

    A different shape from every other question here: not a list of items
    filtered down, but one row holding both entities' facts and the answer.
    """
    entities = compare.get("entities") or []
    if len(entities) > 2:
        return _compare_many(compare, entities)
    if len(entities) != 2:
        raise Unsupported(f"compare_entities with {len(entities)} entities")

    aspect = compare.get("aspect")
    relation = compare.get("relation")
    if relation in TIME_RELATIONS and aspect != "time":
        #The relation names the aspect when the two disagree. "Were Tolstoy and
        #Dostoevsky alive at the same time?" arrives as aspect "age" with
        #relation "overlap", and "Was Beethoven born after Mozart?" as "age"
        #with "after" - but overlap, before and after are questions about WHEN,
        #and an age comparison can only be more, fewer or equal. The relation is
        #the unambiguous half, so it wins.
        #
        #This does not work in the other direction: more/fewer/equal is shared
        #by age and work_count, so a relation of "more" cannot say which was
        #meant. Only the time relations identify their aspect on their own.
        aspect = "time"
    ctes = [_person_cte("e1", entities[0]), _person_cte("e2", entities[1])]

    #a death year missing or absurd would make any of these comparisons lie
    sane = (f"e1.died IS NOT NULL AND e2.died IS NOT NULL"
            f" AND e1.died - e1.born BETWEEN 0 AND {MAX_LIFESPAN}"
            f" AND e2.died - e2.born BETWEEN 0 AND {MAX_LIFESPAN}")

    if aspect == "time":
        answers = {
            "overlap": "e1.born <= e2.died AND e1.died >= e2.born",
            "before":  "e1.died <= e2.born",
            "after":   "e1.born >= e2.died",
        }
        if relation not in answers:
            raise Unsupported(f"time comparison {relation!r}")
        columns = ["e1.born AS born_1", "e1.died AS died_1",
                   "e2.born AS born_2", "e2.died AS died_2"]
        answer = f"CASE WHEN {sane} THEN ({answers[relation]}) END"

    elif aspect == "age":
        columns = ["e1.died - e1.born AS age_1", "e2.died - e2.born AS age_2"]
        comparison = {"more": ">", "fewer": "<", "equal": "="}.get(relation)
        if comparison is None:
            raise Unsupported(f"age comparison {relation!r}")
        answer = (f"CASE WHEN {sane} THEN"
                  f" ((e1.died - e1.born) {comparison} (e2.died - e2.born)) END")

    elif aspect == "work_count":
        columns = ["e1.works AS works_1", "e2.works AS works_2"]
        comparison = {"more": ">", "fewer": "<", "equal": "="}.get(relation)
        if comparison is None:
            raise Unsupported(f"work_count comparison {relation!r}")
        #work_type would need the class closure per work; counting every work
        #either created is the honest approximation, so it is not applied
        answer = f"e1.works {comparison} e2.works"

    elif aspect == "location":
        columns = ["e1.country AS country_1", "e2.country AS country_2"]
        if relation not in ("same", "different"):
            raise Unsupported(f"location comparison {relation!r}")
        overlap = ("len(list_intersect(str_split(e1.country, ', '),"
                   " str_split(e2.country, ', '))) > 0")
        answer = overlap if relation == "same" else f"NOT ({overlap})"

    else:
        raise Unsupported(f"compare aspect {aspect!r}")

    select = ["e1.name AS entity_1", "e2.name AS entity_2"] + columns + [f"({answer}) AS answer"]
    return ("WITH " + ",\n".join(ctes) + "\n"
            + "SELECT " + ",\n       ".join(select) + "\nFROM e1, e2;")


def _window(filters: dict, ctes: list, lived_through: bool = False):
    """The years the question is about, as two SQL expressions, or None.

    A named person's lifespan when the time filter was built from one (the
    anchor CTE), otherwise an in_range's own years. With lived_through, only a
    window the answer has to have lived THROUGH counts - "alive with
    Montaigne", "in the 16th century" - and not "before Montaigne" or "born in
    the 16th century", whose years say nothing about when an office was held.
    """
    constraint = filters.get("time_constraint") or {}
    if any(c.startswith("anchor AS") for c in ctes):
        if lived_through and constraint.get("relation") != "overlap":
            return None
        return ("(SELECT born FROM anchor)",
                f"coalesce((SELECT died FROM anchor),"
                f" (SELECT born FROM anchor) + {MAX_LIFESPAN})")
    if (constraint.get("type") == "in_range"
            and constraint.get("start_year") is not None
            and constraint.get("end_year") is not None):
        if lived_through and (constraint.get("event") or "alive") != "alive":
            return None
        return (str(int(constraint["start_year"])), str(int(constraint["end_year"])))
    return None


def _time_conditions(target: str, constraint: dict, ctes: list,
                     dropped: list = None) -> list:
    """Turn a time_constraint into conditions on the target's dates."""
    kind = constraint.get("type")

    if kind == "in_range":
        start, end = constraint.get("start_year"), constraint.get("end_year")
        if start is None or end is None:
            #A range without both bounds cannot be applied, and refusing the
            #whole query over it was costing 7 of the 13 cases the composer
            #declined. Stage 1 emits it for "When did Einstein die?" - an
            #in_range carrying only event "died" and no years at all - and for
            #that sentence the gold intent is simply no constraint, so dropping
            #it IS the right answer rather than a salvage. The other filters
            #still narrow the query, and the comment says what went missing.
            #
            #A half-open range would be real information, and is deliberately
            #not built: across 288 intents from two eval runs, in_range arrives
            #with both years or with neither, never with one. Guessing at a
            #shape nothing produces would be untested code on a live path -
            #the first draft of it filtered on any event after the start year
            #while still printing the earliest, answering "works from 1900 on"
            #with a manuscript from 973.
            if dropped is not None:
                which = ("no years" if start is None and end is None
                         else "only one year")
                dropped.append(f"time_constraint in_range with {which}")
            return []
        if target == "person":
            #Which date the window applies to. "Who was born in 1920" and "which
            #composers were active in 1920" are different questions and were
            #answered the same way until this field existed - the second answer,
            #which returns anyone whose life touched the window and so is wrong
            #for the first by everyone who merely died in it.
            event = constraint.get("event") or "alive"
            if event == "born":
                properties = [BIRTH]
            elif event == "died":
                properties = [DEATH]
            elif event == "alive":
                properties = None
            else:
                raise Unsupported(f"in_range event {event!r}")
            born, died = _year_expr(BIRTH), _year_expr(DEATH)
            if properties:
                listed = ", ".join(_lit(p) for p in properties)
                window = (f"EXISTS (SELECT 1 FROM events e WHERE e.qid = i.qid"
                          f" AND e.property IN ({listed})"
                          f" AND e.year BETWEEN {int(start)} AND {int(end)})")
            else:
                #Alive at some point in the window, the way the anchor branch
                #reads "alive at the same time as X". It used to be "born or
                #died inside it", which drops everyone who lived through it:
                #"Who was the leader in Russia between 1721 and 1727?" lost
                #Peter II (1715-1730), emperor from 1727, and a single year
                #keeps almost nobody. A life with no death date counts at its
                #birth year, as in the anchor branch; with no birth date, the
                #death has to fall inside, as before.
                #
                #The earliest birth and the latest death on record, not the
                #latest of each that the answer prints: 19 composers of the
                #18th century carry two birth years, and the latest alone
                #moved them out of it - Alexander Alyabyev was born in 1787
                #and also, says the extract, in 1802. With both ends taken
                #wide, everyone born or dying inside the window still passes.
                earliest = (f"(SELECT min(e.year) FROM events e WHERE e.qid = i.qid"
                            f" AND e.property = {_lit(BIRTH)})")
                window = (f"(({earliest} <= {int(end)}"
                          f" AND coalesce({died}, {born}) >= {int(start)})"
                          f" OR ({earliest} IS NULL AND EXISTS (SELECT 1 FROM events e"
                          f" WHERE e.qid = i.qid AND e.property = {_lit(DEATH)}"
                          f" AND e.year BETWEEN {int(start)} AND {int(end)})))")
            if event != "alive":
                #One date is the question, and the other one's sanity is not:
                #someone born in 1920 was born in 1920 whatever the extract
                #thinks it knows about their death.
                return [window]
            #"Alive in the window" is a claim about a whole life, so it is only
            #as good as both dates - and the same guard the anchor branch
            #applies was missing here. "Who was the ruler of Russia in 1600?"
            #answered with Juan de Bermudez (1401-1600) and Lorenzo Vazquez de
            #Segovia (1401-1600), 199 years each, and the 17th century answered
            #with Ivan Susanin (1501-1613) at 112: all of them in because one
            #date landed in the window while the other says the record cannot
            #be read. A life that long is a century-precision date or a data
            #error, which is what MAX_LIFESPAN is for.
            return [window, f"coalesce({died} - {born}, 0) <= {MAX_LIFESPAN}"]
        return [f"EXISTS (SELECT 1 FROM events e WHERE e.qid = i.qid"
                f" AND e.year BETWEEN {int(start)} AND {int(end)})"]

    if kind == "relative_to_entity":
        mention = constraint.get("entity_mention")
        relation = constraint.get("relation")
        if not mention or relation not in ("overlap", "before", "after"):
            raise Unsupported(f"relative_to_entity {relation!r}")
        ctes.append(_anchor_cte(mention))
        if target != "person":
            #A work has one date, not a lifespan, so it cannot be compared the
            #way two lives are - and asking it for a birth year, as this branch
            #did for every target, matched nothing at all. The anchor is still
            #a person, so "before Picasso" means before he was born and "after"
            #means after he died, exactly as in the person case below.
            year = _year_expr()
            conditions = [f"{year} IS NOT NULL"]
            if relation == "overlap":
                conditions += [f"{year} >= (SELECT born FROM anchor)",
                               f"{year} <= coalesce((SELECT died FROM anchor),"
                               f" (SELECT born FROM anchor) + {MAX_LIFESPAN})"]
            elif relation == "before":
                conditions += [f"{year} <= (SELECT born FROM anchor)"]
            else:
                conditions += [f"{year} >= (SELECT died FROM anchor)"]
            return conditions
        born, died = _year_expr(BIRTH), _year_expr(DEATH)
        conditions = [f"{born} IS NOT NULL",
                      f"coalesce({died} - {born}, 0) <= {MAX_LIFESPAN}"]
        if relation == "overlap":
            conditions += [f"{born} <= (SELECT died FROM anchor)",
                           f"coalesce({died}, {born}) >= (SELECT born FROM anchor)"]
        elif relation == "before":
            conditions += [f"coalesce({died}, {born}) <= (SELECT born FROM anchor)"]
        else:
            conditions += [f"{born} >= (SELECT died FROM anchor)"]
        return conditions

    raise Unsupported(f"time_constraint type {kind!r}")


def _related_conditions(target: str, related: dict) -> list:
    """A named entity the target is linked to."""
    relation = related.get("relation")
    mention = related.get("entity_mention")
    if not mention:
        raise Unsupported("related_entity without entity_mention")
    #"Who painted the Mona Lisa?" reaches here as "the Mona Lisa" and matched
    #five people, none of them Leonardo; the same mention without the article
    #matches him first. The prompt asks stage 1 not to normalise a mention and
    #it is right not to - an article carried in from the sentence is not part
    #of the title, so it comes off here instead. Titles that own their article
    #lose nothing: matching is by word, so "Magic Flute" still finds "The
    #Magic Flute".
    mention = re.sub(r"(?i)^(the|a|an)\s+", "", str(mention).strip()) or mention

    if relation == "creates":
        if target == "work":
            #the named person made this work
            return [_attribute_exists(CREATOR_PROPS, _word_match(V_LABEL, mention))]
        if target == "person":
            #this person made the named work: the attribute row sits on the
            #work and points back at the person
            #
            #The work is one work. "Who painted the Mona Lisa?" matched every
            #title holding the words - "Mona Lisa Overdrive", "The Ballad of
            #Mona Lisa", three songs called "Mona Lisa" - and answered with
            #51 people, Leonardo among them. Of the works that have a
            #creator, the one meant is an exact title before a title that
            #only contains the words, and the best known of those: Leonardo's
            #painting, 143 sitelinks, against 11 for Nat King Cole's single.
            plist = ", ".join(_lit(p) for p in CREATOR_PROPS)
            w2_label = 'w2."label"'
            exact = (f"lower(regexp_replace({w2_label}, '(?i)^(the|a|an)\\s+', ''))"
                     f" = {_lit(mention.lower())}")
            work = (f"(SELECT w2.qid FROM items w2"
                    f" LEFT JOIN sites s2 ON s2.qid = w2.qid"
                    f" WHERE {_title_match(w2_label, mention)}"
                    f" AND EXISTS (SELECT 1 FROM attributes a2 WHERE a2.qid = w2.qid"
                    f" AND a2.property IN ({plist}))"
                    f" ORDER BY {exact} DESC, coalesce(s2.sitelinks, 0) DESC, w2.qid"
                    f" LIMIT 1)")
            return [f"EXISTS (SELECT 1 FROM attributes a"
                    f" WHERE a.\"value\" = i.qid AND a.property IN ({plist})"
                    f" AND a.qid = {work})"]
        raise Unsupported(f"creates with target {target!r}")

    if relation == "participates_in":
        #recorded from either side, so both directions are checked
        return [f"({_attribute_exists(PARTICIPANT_PROPS, _word_match(V_LABEL, mention))}"
                f" OR EXISTS (SELECT 1 FROM attributes a JOIN items w ON w.qid = a.qid"
                f" WHERE a.\"value\" = i.qid AND a.property IN ({_lit('P710')}, {_lit('P1344')})"
                f" AND {_title_match(W_LABEL, mention)}))"]

    if relation == "located_in":
        return [_attribute_exists(PLACE_PROPS[target], _word_match(V_LABEL, mention))]

    raise Unsupported(f"relation {relation!r}")


def build_sql(intent: dict, limit: int = 200, aliases: bool = False) -> str:
    """Compose one DuckDB SELECT for a stage-1 intent.

    Raises Unsupported for shapes not covered, so the caller can fall back to
    the model instead of running a query that answers the wrong question.

    `aliases`: the database has the aliases table (run8 on). A name then also
    matches the names an item goes by, and a named item's answer carries them
    in an `aka` column. Off, the SQL is what it always was - run7 has no such
    table, and a query naming it fails.
    """
    if not isinstance(intent, dict):
        raise Unsupported("intent is not an object")

    target = intent.get("target_type")
    if target not in TARGET_TYPES:
        raise Unsupported(f"target_type {target!r}")

    filters = intent.get("filters") or {}
    compare = filters.get("compare_entities")
    if compare and len(compare.get("entities") or []) < 2:
        #A comparison needs two sides. Stage 1 sometimes emits a one-entity
        #comparison beside a time_constraint that is already correct - "Which
        #composers lived at the same time as Beethoven?" arrives as
        #relative_to_entity(overlap, Beethoven) AND a comparison of
        #["Beethowen"] alone. The constraint answers the question and the
        #comparison is a leftover, so dropping it leaves exactly the gold
        #intent rather than an approximation of it.
        #But when there is no constraint beside it, that leftover is the only
        #thing the sentence said about time, and dropping it answered "which
        #Russia leaders lived on the same time with Isaac Newton" with every
        #Russian in the extract, Fyodor I of 950 at the top. One entity and a
        #time relation is precisely what relative_to_entity means, so it is
        #promoted into one rather than discarded.
        entities = compare.get("entities") or []
        relation = compare.get("relation")
        if (entities and relation in TIME_RELATIONS
                and not filters.get("time_constraint")):
            filters = dict(filters, compare_entities=None,
                           time_constraint={"type": "relative_to_entity",
                                            "relation": relation,
                                            "entity_mention": entities[0]})
        else:
            filters = dict(filters, compare_entities=None)
        compare = None
    if compare:
        #a comparison answers with one row about two entities, not a filtered
        #list, so it is built separately and returned whole
        sql = _compare_query(compare)
        name = filters.get("name")
        if name:
            #A comparison names its own entities, so a name filter beside one
            #is either redundant or a contradiction, and stage 1 produces the
            #second: "On which countries did Beethoven live" arrived as name
            #"Beethoven" AND a comparison of "Beethowen" with "Mahler", who is
            #not in the sentence at all. The name cannot be applied to a
            #comparison, but its presence is the evidence that the comparison
            #was invented, so it is recorded rather than silently discarded.
            entities = compare.get("entities") or []
            note = ("redundant" if any(str(name).lower() in str(e).lower()
                                       or str(e).lower() in str(name).lower()
                                       for e in entities)
                    else f"not among {', '.join(map(str, entities))}")
            sql = f"-- dropped: name {name!r} beside a comparison - {note}\n" + sql
        return sql

    answer_field = intent.get("answer_field")
    if answer_field not in (None, "time", "location", "places"):
        raise Unsupported(f"answer_field {answer_field!r}")

    ctes, where = [], []
    dropped = []
    #an area can arrive twice - "which scientists" often sets both occupation
    #and domain - and the same EXISTS twice only costs time
    areas_applied = set()

    if target == "person":
        #A "person" question must come back with people. Without this, a name
        #match on "Albert Einstein" also finds the quotation item labelled
        #"'Not everything that can be counted counts...' (attributed to Albert
        #Einstein)", which has no birthplace and sorts first alphabetically.
        where.append(f"EXISTS ({PERSON_CLASS}{_lit('%person%')})")
    else:
        #And the mirror: a work or an event is not a person. The subject filter
        #reaches people through properties they share with works - "paintings
        #of the 15th century" led with Masaccio - and the class tag is the one
        #signal that separates them. The tag is exactly "human" (7,442,341 of
        #the 7,442,450 items carrying it), so this excludes people and nothing
        #else, and an item with no class at all still passes.
        where.append(f"NOT EXISTS ({PERSON_CLASS}{_lit('%person%')})")

    #Everything above is the target-type guard, which every query carries and
    #which constrains nothing the sentence asked for. What follows is the
    #sentence itself, and the count is kept so that a query with none of it
    #can be told apart from a query with some.
    guard_only = len(where)
    #whether the answer is a list of rulers, which the projection prints
    #differently - see _office_period_columns
    leaders = False
    #a ruler's title the sentence named, as its TITLE_OFFICES entry. Its
    #condition is built after the time filter, whose window it needs.
    asked_title = None
    #and the leader group, whose offices are held to that window too
    leader_group = False

    #keeps an exact title over titles that only contain it - see below
    qualify = None
    if filters.get("name"):
        #"When was the Mona Lisa painted?" came back named "the Mona Lisa",
        #and no label holds "the" in front of it. The article comes off as it
        #does for a related mention (see _related_conditions); a title that
        #owns its article loses nothing, "Beatles" still finds "The Beatles".
        name = re.sub(r"(?i)^(the|a|an)\s+", "", str(filters["name"]).strip()) or filters["name"]
        #A name the item goes by but is not labelled with: "the Eroica" is
        #Beethoven's Symphony No. 3, labelled "Symphony No. 3" like 40 other
        #items, and only its aliases say Eroica. Exact, not wildcarded - a
        #painting titled "An Expression from Beethoven's Eroica" is not it.
        aliased = (f"i.qid IN (SELECT qid FROM aliases WHERE lower(alias) = {_lit(name.lower())})"
                   if aliases else None)
        where.append(f"({_title_match(I_LABEL, name)}"
                     f" OR {_title_match('i.label_ru', name)}"
                     + (f" OR {aliased}" if aliased else "") + ")")
        #A name picks one entity out, and the words of a famous one are in
        #many titles: "World War II" matched 165 events - "Allies of World
        #War II", "Bombing of Hamburg in World War II" - and "When did World
        #War II start?" listed them all. When an item carries the name as its
        #whole label, only such items are the answer; the wildcards stay for
        #a name no label holds whole ("Symphony 5", stored "Symphony No. 5").
        exact = (f"(lower(regexp_replace({I_LABEL}, '(?i)^(the|a|an)\\s+', ''))"
                 f" = {_lit(name.lower())} OR lower(i.label_ru) = {_lit(name.lower())})")
        qualify = f"{exact} OR NOT bool_or({exact}) OVER ()"
        #A name the item goes by counts as whole too, but not as much as a
        #label: the Lancastrian War goes by "Hundred Years' War" and Isaac
        #Newton's father by "Isaac Newton", and the labelled item is the one
        #meant. Unless the item going by it is the better known: an album is
        #labelled "Eroica" (2 sitelinks), the symphony only goes by it. The
        #same test resolve_names makes before it keeps a name as written.
        #With no label the name whole, "Beethoven" is Ludwig's alias alone.
        if aliased:
            known = "coalesce((SELECT sitelinks FROM sites s WHERE s.qid = i.qid), 0)"
            qualify = (f"{exact}"
                       f" OR ({aliased} AND {known} > coalesce(max(CASE WHEN {exact}"
                       f" THEN {known} END) OVER (), -1))"
                       f" OR NOT bool_or({exact} OR {aliased}) OVER ()")

    if filters.get("occupation"):
        #an occupation is a value in the P106 vocabulary, never a word in the
        #item's own label
        occupation = str(filters["occupation"]).strip().lower()
        area = OCCUPATION_AREAS.get(occupation)
        group = OCCUPATION_GROUPS.get(occupation)
        asked_title = TITLE_OFFICES.get(occupation)
        if asked_title:
            #the office, not the label - see TITLE_OFFICES
            leaders = True
        elif area:
            #"scientists" is 2,039 professions, not one label
            where.append(_occupation_area_exists(area))
            areas_applied.add(area)
        elif group:
            #and "leaders" is a named handful, matched whole so that a race
            #queen is not one of them
            labels = ", ".join(_lit(g) for g in group)
            by_standing = _attribute_exists((OCCUPATION_PROP,),
                                            f"lower({V_LABEL}) IN ({labels})")
            if group is LEADER_OCCUPATIONS:
                #a leader is either filed as one or held the office of one
                where.append(f"({by_standing} OR {_leader_office_exists()})")
                leader_group = True
                #and the office is worth printing beside the answer, so the
                #select below knows this filter ran
                leaders = True
            else:
                where.append(by_standing)
        else:
            where.append(_attribute_exists((OCCUPATION_PROP,),
                                           _word_match(V_LABEL, filters['occupation'])))

    #A place with other names needs the question's period to pick among them
    #(PLACE_ALIASES), so it is matched after the time filter has made it;
    #any other place here, where it always was.
    deferred_place = None
    if filters.get("location") and not asked_title:
        if str(filters["location"]).strip().lower() in PLACE_ALIASES:
            deferred_place = filters["location"]
        else:
            where.append(_attribute_exists(PLACE_PROPS[target],
                                           _word_match(V_LABEL, filters['location'])))

    if filters.get("domain"):
        domain = str(filters["domain"]).lower()
        if target == "person" and domain in OCCUPATION_AREAS:
            #A person's class tag is "person" - never science or music, which
            #describe what a work IS. For someone, the area is carried by their
            #occupation, so "scientists in Germany" sends domain there too;
            #applied to classes.domains it would match nobody at all.
            area = OCCUPATION_AREAS[domain]
            if area not in areas_applied:
                where.append(_occupation_area_exists(area))
                areas_applied.add(area)
        elif domain in DOMAINS:
            where.append(f"EXISTS (SELECT 1 FROM item_classes l"
                         f" JOIN classes c ON c.qid = l.\"class\""
                         f" WHERE l.qid = i.qid AND c.domains LIKE {_lit('%' + domain + '%')})")
        else:
            #a tag outside the seven matches nothing, so applying it would
            #empty the answer instead of narrowing it
            dropped.append(f"domain {domain!r} is not one of {', '.join(DOMAINS)}")

    if filters.get("subject"):
        #the specific kind of thing asked for - "symphonies" rather than
        #"musical works". See _subject_exists for why it is matched two ways.
        #A list is two kinds asked together - "revolutions or wars" - and an
        #item of either kind answers it.
        raw = filters["subject"]
        kinds = [str(k) for k in raw if k] if isinstance(raw, list) else [str(raw)]
        subject = " or ".join(kinds)
        if target == "person":
            #What kind of thing a person is has one answer, "human", and the
            #question never means that. Stage 1 fills the field anyway when the
            #sentence has a noun to spare - "which musicians worked in jazz"
            #arrives as subject "musicians" - and applying it drops everyone.
            #The role is already carried by occupation.
            dropped.append(f"subject {subject!r} on a person question")
        elif filters.get("name"):
            #The name has already picked the entity out; a kind can only narrow
            #it further, and narrows it to nothing when the guess is wrong -
            #"When was the Mona Lisa painted?" arrives with subject "painting",
            #which the item itself does not claim.
            dropped.append(f"subject {subject!r} beside an explicit name")
            #The kind still says what the name is not: "Symphony No. 5" by
            #Beethoven is also a 2018 album and its four tracks, each titled
            #after the symphony, and the question is about the symphony. A
            #named album ("Abbey Road", subject none or "album") keeps its
            #recordings.
            if not any(re.search(rf"(?i)\b{w}\b", subject) for w in RECORDING_WORDS):
                where.append(_not_a_recording())
        else:
            where.append(_subject_exists(kinds[0]) if len(kinds) == 1 else
                         "(" + "\n       OR ".join(_subject_exists(k) for k in kinds) + ")")
            if not any(re.search(rf"(?i)\b{w}\b", subject) for w in RECORDING_WORDS):
                where.append(_not_a_recording())

    if filters.get("related_entity"):
        where += _related_conditions(target, filters["related_entity"])

    if filters.get("time_constraint"):
        where += _time_conditions(target, filters["time_constraint"], ctes, dropped)

    if deferred_place:
        where.append(_attribute_exists(PLACE_PROPS[target],
                                       _place_match(V_LABEL, deferred_place,
                                                    _window(filters, ctes))))

    if leader_group:
        window = _window(filters, ctes, lived_through=True)
        if window:
            where.append(_leader_office_in_window(window))

    if asked_title:
        window = _window(filters, ctes, lived_through=True)
        where.append(_title_office_exists(asked_title, window))
        if asked_title[1]:
            where.append(_attribute_exists((SEX_PROP,), f"{V_LABEL} = {_lit(asked_title[1])}"))
        if filters.get("location"):
            #The country is the person's, as for any question, or the title's
            #own: Eleanor of Austria, a citizen of Spain and Portugal, was
            #Queen Consort of France 1530-1548, and Mary, Queen of Scots
            #after her. Either is enough - the office alone would lose every
            #President of the French Republic, whose label never says France.
            place = filters["location"]
            where.append(f"({_attribute_exists(PLACE_PROPS[target], _place_match(V_LABEL, place, _window(filters, ctes)))}"
                         f" OR {_title_office_exists(asked_title, window, place)})")

    if len(where) <= guard_only:
        #Nothing the sentence said survived - every filter was malformed and
        #dropped, or there were none to begin with. This used to test "not
        #where", which no query can satisfy because the target-type guard is
        #always in it, so the refusal never fired and the answer came back as
        #every person in the extract sorted by birth year: "Russia leaders
        #lived on the same time with Isaac Newton?" was answered with Mtoto,
        #76000 BC. Listing the whole table is not a worse answer than refusing,
        #it is a confident one, which is worse.
        raise Unsupported(f"{NOTHING_TO_FILTER}: "
                          + ("; ".join(dropped) if dropped else "no filters given"))

    label = 'coalesce(i."label", i.label_ru)'
    chosen = (ANSWER_PLACES_PROPS if answer_field == "places"
              else ANSWER_PLACE_PROPS)[target]
    place_props = ", ".join(_lit(p) for p in chosen)
    places = (f"(SELECT string_agg(DISTINCT {V_LABEL}, ', ') FROM attributes a"
              f" JOIN value_items v ON v.qid = a.\"value\""
              f" WHERE a.qid = i.qid AND a.property IN ({place_props}))")

    sitelinks = "(SELECT sitelinks FROM sites s WHERE s.qid = i.qid)"

    if answer_field in ("location", "places"):
        select = [f"{label} AS {target}", f"{places} AS {answer_field}"]
        order = ""
    elif target == "person":
        select = [f"{label} AS person",
                  f"{_year_expr(BIRTH)} AS born",
                  f"{_year_expr(DEATH)} AS died"]
        order = "born NULLS LAST"
        #What the question compared these lives against. A window taken from
        #another person's life is only checkable if the answer says whose life
        #and when: "25 people: ..." asserts a relation to Newton without ever
        #naming the Newton it found or the years it used - and which Newton it
        #found is exactly what went wrong once already, when the anchor was
        #ordered by attribute count and Olivia Newton-John kept winning.
        window = _window(filters, ctes)
        if any(c.startswith("anchor AS") for c in ctes):
            select += ["(SELECT who FROM anchor) AS anchor",
                       "(SELECT born FROM anchor) AS anchor_born",
                       "(SELECT died FROM anchor) AS anchor_died"]
        if window:
            #The window itself, so the answer can say which part of each life
            #the question was actually about. A person whose life runs past
            #both ends of the window is in the list for a few years of it, and
            #"Michael I of Russia (1596-1645)" does not say which few: he and
            #Newton shared 1643-1645, two years of a forty-nine year life.
            select += [f"{window[0]} AS window_from", f"{window[1]} AS window_to"]
        if leaders and window:
            place = filters.get("location")
            select += (_office_period_columns(*window, asked_title[0], TITLE_OFFICE_NOT,
                                              asked_title[3], place=place)
                       if asked_title else _office_period_columns(*window, place=place))
            #Reigns first, in the order they began. Birth order buried the six
            #kings of France among the 35 leaders of Montaigne's lifetime -
            #lords, regents of Montferrat and Tuscany, the house of Lorraine -
            #and cut the presidents of 20th-century France out of the first
            #200 rows altogether, behind people born before them. Who has no
            #dated office still follows in birth order, since 22% of ruler
            #offices carry no dates and an undated ruler is still a ruler.
            order = "held_from NULLS LAST, born NULLS LAST"
    else:
        #Show the date the question asked about. A work often carries several
        #dates, and the filter only requires one of them to fall in the window,
        #so projecting the earliest of all of them lists a 15th-century carol
        #under "musical works of the 18th century" - the row matches, the year
        #printed next to it does not.
        #Both bounds are needed to narrow the projection to the window. An
        #in_range missing either one is dropped or read as open-ended by
        #_time_conditions above, and there is no window left to project into.
        constraint = filters.get("time_constraint") or {}
        if (constraint.get("type") == "in_range"
                and constraint.get("start_year") is not None
                and constraint.get("end_year") is not None):
            year = (f"(SELECT min(e.year) FROM events e WHERE e.qid = i.qid"
                    f" AND e.year BETWEEN {int(constraint['start_year'])}"
                    f" AND {int(constraint['end_year'])})")
        else:
            year = _year_expr()
        select = [f"{label} AS {target}", f"{year} AS year"]
        order = "year NULLS LAST"

    #The sitelink count is the only ranking signal the dump offers. A question
    #naming an entity wants that entity, so notability leads the ordering: 21
    #items are labelled "Symphony No. 9" and several hundred contain "Albert
    #Einstein". Listing questions stay in date order with notability as the
    #tie-break.
    select.append(f"{sitelinks} AS sitelinks")
    #The other names of a named item, for the answer to say: "Symphony No. 3"
    #alone does not tell a reader it is the Eroica. Only for a name - a
    #listing of 200 would carry 200 lists - and shortest first, which puts
    #the nickname ahead of "Symphony No. 3 in E-flat major, Op. 55".
    if aliases and filters.get("name"):
        select.append(
            "(SELECT list(alias ORDER BY length(alias), alias)[1:3]"
            " FROM (SELECT DISTINCT a.alias FROM aliases a WHERE a.qid = i.qid"
            " AND a.lng IN ('en', 'mul')"
            f" AND lower(a.alias) <> lower(coalesce({I_LABEL}, '')))) AS aka")
    lead = "sitelinks DESC NULLS LAST"
    order = lead if (filters.get("name") or not order) else f"{order}, {lead}"

    sql = ""
    if ctes:
        sql += "WITH " + ",\n".join(ctes) + "\n"
    sql += ("SELECT " + ",\n       ".join(select)
            + "\nFROM items i\nWHERE " + "\n  AND ".join(where)
            + (f"\nQUALIFY {qualify}" if qualify else "")
            + f"\nORDER BY {order}\nLIMIT {int(limit)};")

    if dropped:
        sql = "-- dropped: " + "; ".join(dropped) + "\n" + sql
    return sql


def _self_check(db_path: str) -> int:
    """Build SQL for a spread of intents and run each one."""
    def intent(target, answer=None, **filters):
        base = {"name": None, "occupation": None, "location": None, "domain": None,
                "subject": None, "time_constraint": None, "related_entity": None,
                "compare_entities": None}
        base.update(filters)
        return {"target_type": target, "answer_field": answer, "filters": base}

    cases = [
        ("books by Newton",
         intent("work", domain="literature",
                related_entity={"relation": "creates", "entity_mention": "Isaac Newton"})),
        ("works by Newton, no domain",
         intent("work", related_entity={"relation": "creates", "entity_mention": "Isaac Newton"})),
        ("works by Newton in mathematics",
         intent("work", subject="mathematics",
                related_entity={"relation": "creates", "entity_mention": "Isaac Newton"})),
        ("works by Newton in physics",
         intent("work", subject="physics",
                related_entity={"relation": "creates", "entity_mention": "Isaac Newton"})),
        ("musical works of the 18th century",
         intent("work", domain="music",
                time_constraint={"type": "in_range", "start_year": 1701, "end_year": 1800})),
        ("German mathematicians of the 1400s",
         intent("person", occupation="mathematician", location="Germany",
                time_constraint={"type": "in_range", "start_year": 1400, "end_year": 1499})),
        ("German scientists of the 1400s (area, not a job title)",
         intent("person", occupation="scientists", location="Germany",
                time_constraint={"type": "in_range", "start_year": 1400, "end_year": 1499})),
        ("composers before Beethoven",
         intent("person", occupation="composer",
                time_constraint={"type": "relative_to_entity", "relation": "before",
                                 "entity_mention": "Beethoven"})),
        ("where was Einstein born",
         intent("person", answer="location", name="Albert Einstein")),
        ("who lived longer, misspelled",
         intent("person", compare_entities={"entities": ["Beethowen", "Mahler"],
                                            "aspect": "age", "relation": "more"})),
        ("who lived longest of three",
         intent("person", compare_entities={"entities": ["Beethoven", "Mahler", "Mozart"],
                                            "aspect": "age", "relation": "more"})),
        ("who was born first of three",
         intent("person", compare_entities={"entities": ["Bach", "Handel", "Vivaldi"],
                                            "aspect": "time", "relation": "before"})),
        ("who composed more, of four",
         intent("person", compare_entities={"entities": ["Beethoven", "Mahler", "Brahms", "Haydn"],
                                            "aspect": "work_count", "relation": "more"})),
        ("did they live at the same time",
         intent("person", compare_entities={"entities": ["Beethowen", "Mahler"],
                                            "aspect": "time", "relation": "overlap"})),
        ("who composed more",
         intent("person", compare_entities={"entities": ["Beethoven", "Mahler"],
                                            "aspect": "work_count", "relation": "more",
                                            "work_type": "symphony"})),
        ("born in the same country",
         intent("person", compare_entities={"entities": ["Beethoven", "Mahler"],
                                            "aspect": "location", "relation": "same"})),
        ("unknown domain is dropped, not applied",
         intent("work", domain="mathematics",
                related_entity={"relation": "creates", "entity_mention": "Isaac Newton"})),
        #a recording of a work is not the work; the 2018 album of the Fifth and
        #its four movements carry genre "symphony" and used to answer with it
        ("symphonies are works, not the recordings of them",
         intent("work", subject="symphony", domain="music",
                related_entity={"relation": "creates", "entity_mention": "Beethoven"})),
        #and the exclusion stands down when the recording is what was asked for
        ("an album question still reaches albums",
         intent("work", subject="album", domain="music",
                related_entity={"relation": "creates", "entity_mention": "Beethoven"})),
        #the three malformed shapes stage 1 emits that used to be refused
        #outright, each of which cost the whole query rather than one filter
        ("in_range with no years is dropped, not refused",
         intent("person", answer="time", name="Albert Einstein",
                time_constraint={"type": "in_range", "start_year": None,
                                 "end_year": None, "precision": None,
                                 "event": "died"})),
        ("a one-entity comparison is dropped, leaving the real constraint",
         intent("person", occupation="composer", domain="music",
                time_constraint={"type": "relative_to_entity",
                                 "relation": "overlap",
                                 "entity_mention": "Beethoven"},
                compare_entities={"entities": ["Beethowen"], "aspect": "time",
                                  "relation": "before"})),
        ("'overlap' means a time comparison even when the aspect says age",
         intent("person", compare_entities={"entities": ["Tolstoy", "Dostoevsky"],
                                            "aspect": "age", "relation": "overlap"})),
        ("'after' means a time comparison even when the aspect says age",
         intent("person", compare_entities={"entities": ["Beethoven", "Mozart"],
                                            "aspect": "age", "relation": "after"})),
        #The gold corpus asks nothing about leaders, so these three are the only
        #cover the group has, one per route into it. Vasili IV is filed
        #"monarch" and arrives by standing. Irina Godunova is filed "nun" and
        #"empress consort", neither of which is a leader label, so she arrives
        #by her office and by no other route - as does Ivan the Terrible, whom
        #the encyclopaedia files as torturer, politician and prison officer.
        #Vasili IV reigned 1606-1610. This asked the 16th century while
        #"alive" meant born or died inside the window, which he passed by
        #being born in 1552; held to his reign, he is a leader of the 17th.
        ("a leader is found by standing",
         intent("person", occupation="leaders", location="Russia",
                time_constraint={"type": "in_range", "start_year": 1600,
                                 "end_year": 1699}),
         "Vasili IV of Russia"),
        ("a leader is found by office alone",
         intent("person", occupation="leaders", location="Russia",
                time_constraint={"type": "in_range", "start_year": 1500,
                                 "end_year": 1599}),
         "Irina Godunova"),
        ("a tsar filed as a politician is still found",
         intent("person", occupation="leaders", location="Russia",
                time_constraint={"type": "in_range", "start_year": 1500,
                                 "end_year": 1599}),
         "Ivan the Terrible"),
        #And the other direction, which is the easier mistake to make: every
        #title added to the pattern is a claim that holding it makes someone a
        #leader, and "governor-general" was not. Campenhausen is a Swedish
        #military officer who administered Finland; he is here because his
        #citizenship says Russian Empire and his office once said ruler.
        #the window a named person sets, which is what a misspelling used to
        #leave NULL - resolve_names.py has the misspelled half of this case
        ("a name sets the window it is spelled with",
         intent("person", occupation="physician", location="England",
                time_constraint={"type": "relative_to_entity",
                                 "relation": "overlap",
                                 "entity_mention": "Isaac Newton"}),
         "William Harvey"),
        ("administering a territory for a sovereign is not ruling",
         intent("person", occupation="leaders", location="Russia",
                compare_entities={"entities": ["Isaac Newton"],
                                  "aspect": "time", "relation": "overlap"}),
         "-Baltasar von Campenhausen"),
    ]
    #run on a database with the aliases table (run8 on), and only there
    alias_cases = [
        ("a label beats an alias of the same name",
         intent("event", answer="time", name="Hundred Years' War"), "-Lancastrian War"),
        ("the father goes by his son's name, the son is labelled with it",
         intent("person", answer="time", name="Isaac Newton"), "-Isaac Newton Sr."),
        ("an alias when no label is the name",
         intent("person", answer="time", name="Beethoven"), "Ludwig van Beethoven"),
        ("and only it",
         intent("person", answer="time", name="Beethoven"), "-Johann van Beethoven"),
        ("a work found by the name it goes by",
         intent("work", answer="time", name="the Eroica", domain="music"), "Symphony No. 3"),
    ]

    #asked before the connection below: DuckDB will not open the same file
    #twice in one process with different settings, and has_table opens its own
    from wiki_db import has_table
    with_aliases = has_table(db_path, "aliases")

    try:
        import duckdb
        con = duckdb.connect(db_path, read_only=True)
    except Exception as e:                      # noqa: BLE001 - report and keep going
        print(f"no database ({e}) - checking SQL generation only\n")
        con = None

    runs = [(case, False) for case in cases]
    if con is not None and with_aliases:
        runs += [(case, True) for case in alias_cases]
    else:
        print(f"no aliases table - skipping {len(alias_cases)} alias check(s)\n")

    failures = 0
    for (title, value, *expect), aliases in runs:
        #a case may name someone who has to be in the answer, or - written
        #"-Name" - someone who must not be. Both run wide enough to see the
        #whole answer; the rest just have to build and execute.
        want = expect[0] if expect else None
        unwanted = want[1:] if want and want.startswith("-") else None
        if unwanted:
            want = None
        try:
            sql = build_sql(value, limit=1000 if want or unwanted else 5, aliases=aliases)
        except Unsupported as e:
            print(f"FAIL {title}: unsupported ({e})")
            failures += 1
            continue

        if con is None:
            print(f"ok   {title}: built {len(sql)} chars")
            continue

        try:
            rows = con.execute(sql).fetchall()
        except Exception as e:                  # noqa: BLE001 - the point of the check
            print(f"FAIL {title}: {e}\n{sql}\n")
            failures += 1
            continue

        if want and want not in [r[0] for r in rows]:
            print(f"FAIL {title}: {want!r} is not in the {len(rows)} row(s)")
            failures += 1
            continue

        if unwanted and unwanted in [r[0] for r in rows]:
            print(f"FAIL {title}: {unwanted!r} is in the {len(rows)} row(s)")
            failures += 1
            continue

        first = rows[0][0] if rows else "-"
        print(f"ok   {title}: {len(rows)} row(s), first {first!r}")

    if con is not None:
        con.close()
    print("\nall checks passed" if not failures else f"\n{failures} check(s) failed")
    return 1 if failures else 0


if __name__ == "__main__":
    db = "/home/denis/projects/wiki_data/run7/wiki.duckdb"
    args = sys.argv[1:]
    if args and args[0] == "--db":
        db = args[1]
        args = args[2:]
    if args:
        #an intent on stdin or as a file, printed as SQL
        print(build_sql(json.loads(open(args[0]).read())))
        sys.exit(0)
    sys.exit(_self_check(db))
