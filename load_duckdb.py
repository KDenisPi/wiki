#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Load the parser output into a DuckDB database.

The workload is analytical - group by century, filter by occupation, country
or genre, join events to items to attributes - over roughly 100M rows on one
machine, so every table is rebuilt from the CSVs instead of being updated in
place. Re-running the loader is therefore safe and idempotent, which is also
why no table carries a primary key: the CSVs are the source of truth and
constraints would only slow the bulk load down.

Input (produced by wpars, plus resolve_values.py and build_class_closure.py):
    DataEvents.csv   key;property;time;type;timezone;qual_prop;qual_value;item;class
    ItemsExt.csv     qid;label;description[;lng;label_lng;description_lng]
    Attributes.csv   key;property;value;item;starts;ends
    ItemClasses.csv  key;item;class
    ItemSites.csv    qid;sitelinks;enwiki;ruwiki
    ItemAliases.csv  key;item;lng;alias
    values.csv       qid;label;description
    select_classes.csv / date_properties.csv / attribute_properties.csv
    properties.json

Files that are missing are skipped with a notice, so the database can be built
before a full run has produced everything.

Wikidata time strings are parsed here: "+1991-02-12T00:00:00Z" and also
"-0044-00-00T00:00:00Z" (BC) or "+1500-00-00T00:00:00Z" (year known, month and
day not). Month and day are 0 when the source has no such precision.

Year is signed and BIGINT. Not SMALLINT: 40 rows in the January extract are
outside 16 bits already. Not even INTEGER: the Big Bang is stored as
-13800000000, which overflows 32 bits.
"""

import argparse
import json
import os
import sys

TIME_RE = r'^([+-])0*(\d+)-(\d{2})-(\d{2})T'


def year_of(col: str) -> str:
    """Just the signed year of a Wikidata time string, or NULL if there is none.

    The attribute periods need a year and nothing finer - a reign is asked
    about by century or by overlap, never by the day - so they get this rather
    than the four columns parse_time_cols produces. Same regex, so a date that
    an event row reads one way cannot read another way here.
    """
    return (f"""CASE WHEN regexp_extract({col}, '{TIME_RE}', 2) = '' THEN NULL ELSE
        CASE WHEN regexp_extract({col}, '{TIME_RE}', 1) = '-' THEN -1 ELSE 1 END
            * TRY_CAST(regexp_extract({col}, '{TIME_RE}', 2) AS INTEGER) END""")


def parse_time_cols(col: str) -> str:
    """SQL fragment turning a Wikidata time string into year/month/day/bc."""
    return f"""
        CASE WHEN regexp_extract({col}, '{TIME_RE}', 1) = '-' THEN -1 ELSE 1 END
            * TRY_CAST(regexp_extract({col}, '{TIME_RE}', 2) AS BIGINT) AS year,
        TRY_CAST(regexp_extract({col}, '{TIME_RE}', 3) AS UTINYINT) AS month,
        TRY_CAST(regexp_extract({col}, '{TIME_RE}', 4) AS UTINYINT) AS day,
        regexp_extract({col}, '{TIME_RE}', 1) = '-' AS bc"""


def csv(path: str, columns: dict, tolerant_ok: bool = False) -> str:
    """SQL fragment reading one of the ';'-delimited output files."""
    cols = ", ".join(f"'{n}':'{t}'" for n, t in columns.items())
    #comment='#' so the selection files can keep their header comments; the
    #parser's own output never starts a line with '#'
    return (f"read_csv('{path}', delim=';', quote='\"', escape='\"', header=false,"
            f" auto_detect=false, null_padding=true, comment='#', columns={{{cols}}})")


def items_tolerant(path: str) -> str:
    """Read ItemsExt.csv written before the CSV escaping fix (commit d0c19b5).

    In those files an unescaped ';' inside a description spills into extra
    fields. The language block always starts with a literal ';<lng>;', so the
    line can still be split reliably: id, then label, then everything left is
    the description.
    """
    return f"""
        WITH raw AS (
            SELECT line FROM read_csv('{path}', delim='\x07', header=false,
                                      auto_detect=false, columns={{'line':'VARCHAR'}})
        ), split_id AS (
            SELECT regexp_extract(line, '^([^;]*);(.*)$', 1) AS qid,
                   regexp_extract(line, '^([^;]*);(.*)$', 2) AS rest
            FROM raw
        ), split_lng AS (
            SELECT qid,
                   CASE WHEN contains(rest, ';ru;') THEN split_part(rest, ';ru;', 1) ELSE rest END AS en,
                   CASE WHEN contains(rest, ';ru;') THEN split_part(rest, ';ru;', 2) END AS ru
            FROM split_id
        )
        SELECT qid,
               split_part(en, ';', 1) AS label,
               CASE WHEN contains(en, ';') THEN substr(en, strpos(en, ';') + 1) END AS description,
               split_part(ru, ';', 1) AS label_ru,
               CASE WHEN contains(ru, ';') THEN substr(ru, strpos(ru, ';') + 1) END AS description_ru
        FROM split_lng
        WHERE qid <> ''"""


def backfill_labels(con):
    """Give the English Wikipedia article title to Items that came out of the
    parser with no English label.

    Wikidata moved labels that read the same in every language into a single
    labels.mul entry and dropped labels.en for those Items, so the 2025-09-22
    dump has Q762 (Leonardo da Vinci) with no English label at all - 1.6M
    Items in that run, and the migration went through the most-linked Items
    first, which is why the ones people ask about are exactly the ones missing.
    cpp/item_parser.h now reads labels.mul when labels.en is absent, so a
    reparse fixes this at the source; this repairs what is already loaded.

    Only Items with an English Wikipedia article can be repaired here (2,247 of
    them in run2) - the rest need the reparse. The title is not quite a label,
    since it carries a disambiguator now and then ("Mercury (planet)"), which
    is close enough to find the Item and better than a NULL that matches
    nothing."""
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    if not {"items", "sites"} <= tables:
        return

    repaired = con.execute("""
        UPDATE items SET "label" = s.enwiki FROM sites s
        WHERE s.qid = items.qid AND items."label" IS NULL AND s.enwiki IS NOT NULL
        """).fetchone()[0]
    print(f"  labels backfilled from enwiki titles: {repaired:,}")


def load_properties(con, props_file, date_file, attr_file):
    """Property dictionary, tagged with the role each property plays here."""
    if not os.path.exists(props_file):
        print(f"  skip properties: no {props_file}")
        return

    with open(props_file) as fd:
        props = json.load(fd)

    def ids(path):
        if not os.path.exists(path):
            return set()
        with open(path) as fd:
            return {line.split(";", 1)[0].strip() for line in fd
                    if line.strip() and not line.startswith("#")}

    dates, attrs = ids(date_file), ids(attr_file)

    rows = [(pid, info[0], info[1] if len(info) > 1 else None,
             "date" if pid in dates else "attribute" if pid in attrs else "other")
            for pid, info in props.items()]

    con.execute("CREATE OR REPLACE TABLE properties"
                " (pid VARCHAR, label VARCHAR, description VARCHAR, kind VARCHAR)")
    con.executemany("INSERT INTO properties VALUES (?, ?, ?, ?)", rows)
    print(f"  properties: {len(rows):,}"
          f" ({len(dates)} date, {len(attrs)} attribute)")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", default=".", help="directory holding the wpars output")
    parser.add_argument("--config-dir", default="/home/denis/projects/wiki_data/classes",
                        help="directory holding the selection files")
    parser.add_argument("--properties", default="/home/denis/projects/wiki_data/properties.json")
    parser.add_argument("--db", default="wiki.duckdb")
    parser.add_argument("--tolerant", action="store_true",
                        help="repair ItemsExt.csv files written before the CSV escaping fix")
    args = parser.parse_args()

    try:
        import duckdb
    except ImportError:
        print("duckdb is not available in this interpreter", file=sys.stderr)
        return 1

    d = lambda name: os.path.join(args.data_dir, name)
    c = lambda name: os.path.join(args.config_dir, name)

    con = duckdb.connect(args.db)
    print(f"Building {args.db}")

    # ---- items -----------------------------------------------------------
    if os.path.exists(d("ItemsExt.csv")):
        if args.tolerant:
            src = items_tolerant(d("ItemsExt.csv"))
        else:
            src = "SELECT qid, label, description, label_ru, description_ru FROM " + csv(
                d("ItemsExt.csv"),
                {"qid": "VARCHAR", "label": "VARCHAR", "description": "VARCHAR",
                 "lng": "VARCHAR", "label_ru": "VARCHAR", "description_ru": "VARCHAR"})
        con.execute(f"CREATE OR REPLACE TABLE items AS {src}")
        print(f"  items: {con.execute('SELECT count(*) FROM items').fetchone()[0]:,}")
    else:
        print(f"  skip items: no {d('ItemsExt.csv')}")

    # ---- events ----------------------------------------------------------
    if os.path.exists(d("DataEvents.csv")):
        src = csv(d("DataEvents.csv"),
                  {"key": "VARCHAR", "property": "VARCHAR", "time_raw": "VARCHAR",
                   "type": "VARCHAR", "timezone": "VARCHAR", "qual_property": "VARCHAR",
                   "qual_value": "VARCHAR", "qid": "VARCHAR", "class": "VARCHAR"})
        con.execute(f"""CREATE OR REPLACE TABLE events AS
            SELECT DISTINCT qid, property, "class", time_raw,
                   {parse_time_cols('time_raw')},
                   TRY_CAST(timezone AS INTEGER) AS timezone,
                   nullif(qual_property, '0') AS qual_property,
                   nullif(qual_value, '0') AS qual_value
            FROM {src}""")
        print(f"  events: {con.execute('SELECT count(*) FROM events').fetchone()[0]:,}")
    else:
        print(f"  skip events: no {d('DataEvents.csv')}")

    # ---- attributes, class links, value labels ---------------------------
    optional = [
        #starts/ends are the P580/P582 qualifiers of the claim - when a
        #statement was true, not when the item existed. Files written before
        #run7 have four columns and read back with both as NULL, which
        #null_padding handles, so an older run still loads.
        ("attributes", d("Attributes.csv"),
         {"key": "VARCHAR", "property": "VARCHAR", "value": "VARCHAR", "qid": "VARCHAR",
          "starts": "VARCHAR", "ends": "VARCHAR"},
         "SELECT DISTINCT qid, property, value,"
         f" {year_of('starts')} AS start_year, {year_of('ends')} AS end_year FROM"),
        ("item_classes", d("ItemClasses.csv"),
         {"key": "VARCHAR", "qid": "VARCHAR", "class": "VARCHAR"},
         'SELECT DISTINCT qid, "class" FROM'),
        ("value_items", d("values.csv"),
         {"qid": "VARCHAR", "label": "VARCHAR", "description": "VARCHAR"},
         "SELECT qid, label, description FROM"),
        ("sites", d("ItemSites.csv"),
         {"qid": "VARCHAR", "sitelinks": "INTEGER", "enwiki": "VARCHAR", "ruwiki": "VARCHAR"},
         # sitelinks ranks items by notability, the titles join to article text
         "SELECT qid, sitelinks, nullif(enwiki, '') AS enwiki,"
         " nullif(ruwiki, '') AS ruwiki FROM"),
        #the other names an item goes by - "Eroica" is only an alias of
        #Beethoven's Symphony No. 3, whose label it shares with 40 others.
        #lng is en, mul or ru; written by wpars from run8 on, and a run
        #without the file simply has no aliases table
        ("aliases", d("ItemAliases.csv"),
         {"key": "VARCHAR", "qid": "VARCHAR", "lng": "VARCHAR", "alias": "VARCHAR"},
         "SELECT DISTINCT qid, lng, alias FROM"),
        ("classes", c("select_classes.csv"),
         {"qid": "VARCHAR", "label": "VARCHAR", "description": "VARCHAR", "domains": "VARCHAR"},
         "SELECT qid, label, description, domains FROM"),
        ("occupation_areas", c("occupation_areas.csv"),
         {"qid": "VARCHAR", "label": "VARCHAR", "areas": "VARCHAR", "people": "BIGINT"},
         # "which scientists" means an area, the data records a profession;
         # built by build_occupation_areas.py from the P279 closure
         "SELECT qid, label, areas, people FROM"),
    ]

    for table, path, columns, select in optional:
        if not os.path.exists(path):
            print(f"  skip {table}: no {path}")
            continue
        con.execute(f"CREATE OR REPLACE TABLE {table} AS {select} {csv(path, columns)}")
        print(f"  {table}: {con.execute(f'SELECT count(*) FROM {table}').fetchone()[0]:,}")

    load_properties(con, args.properties, c("date_properties.csv"), c("attribute_properties.csv"))
    backfill_labels(con)

    con.close()
    print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
