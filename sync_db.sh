#!/bin/bash
#
# Replace the database the wiki question service reads with a new build from
# the data computer - the machine that holds the dump and runs
# rerun_extract.sh - and switch the service over to it.
#
# Run it here, on the host that runs the wiki-server container. It pulls the
# file over ssh with rsync, so this host needs ssh access to the data computer
# (a key, or type the password when asked).
#
# What it does, in order. Nothing touches the live file until the new one
# has passed every check, and the old one is kept beside it:
#
#   fetch    rsync the new file to .wiki.duckdb.incoming next to the live one.
#            --partial: an interrupted copy resumes where it stopped. rsync
#            checks every file it writes against the source's checksum
#   check    open the copy with the container's own image, so with the DuckDB
#            the service will use (2.0.0): a file it cannot read fails here,
#            not after the switch. The tables the pipeline queries must be
#            there, and the item count must be at least 90% of the live one's -
#            a truncated or half-loaded build is refused. A missing aliases
#            table is a warning: the service runs without it, as on run7
#   switch   stop wiki-server, keep the live file as wiki.duckdb.prev (the one
#            kept from the sync before is deleted), move the new one into its
#            place, start wiki-server
#   test     wait for /health, then ask one question and print the answer.
#            If the service does not come up, or the question fails, the
#            previous file goes back and the service is started on it
#
# The live path stays the one AI_agents' start_all.sh gives the container
# (/data/run7/wiki.duckdb, which is LIVE below on this host), so nothing else
# has to change. A SOURCE file beside it says which build is in there, since
# the directory name no longer does.
#
# Usage:
#   ./sync_db.sh user@datahost:/home/denis/projects/wiki_data/run8/wiki.duckdb
#   ./sync_db.sh /mnt/usb/wiki.duckdb          # a local copy works too
#   ./sync_db.sh --rollback                     # put wiki.duckdb.prev back
#
# Settings (environment):
#   LIVE        the file the service reads    /home/denis/projects/wiki_data/run7/wiki.duckdb
#   CONTAINER   the service's container       wiki-server
#   IMAGE       its image, used for the check wiki-server:latest
#   URL         the service                   http://localhost:8200
#   QUESTION    the test question             (Beethoven's Symphony No. 3)

set -uo pipefail

LIVE=${LIVE:-/home/denis/projects/wiki_data/run7/wiki.duckdb}
CONTAINER=${CONTAINER:-wiki-server}
IMAGE=${IMAGE:-wiki-server:latest}
URL=${URL:-http://localhost:8200}
QUESTION=${QUESTION:-What is the name of the symphony No. 3 written by Ludwig Beethoven?}

LIVE_DIR=$(dirname "$LIVE")
INCOMING="$LIVE_DIR/.wiki.duckdb.incoming"
PREV="$LIVE.prev"

step() { echo; echo "=== $(date '+%F %T')  $1"; }
die()  { echo "FAILED: $1" >&2; exit 1; }

wait_healthy() {
    local i
    for i in $(seq 1 60); do
        curl -sf "$URL/health" >/dev/null 2>&1 && return 0
        sleep 2
    done
    return 1
}

# Start the container on whatever file is live now, and say whether it came up.
start_service() {
    docker start "$CONTAINER" >/dev/null || return 1
    wait_healthy
}

rollback() {
    step "rollback"
    [ -f "$PREV" ] || die "no $PREV to go back to"
    docker stop "$CONTAINER" >/dev/null 2>&1
    mv -f "$LIVE" "$LIVE.failed" 2>/dev/null
    mv -f "$PREV" "$LIVE" || die "could not move $PREV back to $LIVE"
    #SOURCE says what is live: the previous one's note, or none if it had none
    if [ -f "$LIVE_DIR/SOURCE.prev" ]; then
        mv -f "$LIVE_DIR/SOURCE.prev" "$LIVE_DIR/SOURCE"
    else
        rm -f "$LIVE_DIR/SOURCE"
    fi
    if start_service; then
        echo "  back on the previous database; the one taken out is $LIVE.failed"
    else
        die "the previous database is back in place, but $CONTAINER did not come up -
       see: docker logs $CONTAINER"
    fi
}

if [ "${1:-}" = "--rollback" ]; then
    rollback
    exit 0
fi

SRC=${1:-}
[ -n "$SRC" ] || die "usage: $0 user@host:/path/to/wiki.duckdb | /local/path/wiki.duckdb | --rollback"

command -v rsync >/dev/null || die "rsync is not installed here (sudo apt install rsync)"
command -v docker >/dev/null || die "docker is not available here"
command -v jq >/dev/null || die "jq is not installed here (sudo apt install jq)"
[ -f "$LIVE" ] || die "no live database at $LIVE - set LIVE to the file the service reads"
docker image inspect "$IMAGE" >/dev/null 2>&1 || die "no image $IMAGE to check the new file with"

# ---------------------------------------------------------------------------
step "fetch $SRC"

# A database still being written has a .wal beside it; copying it mid-write
# gives a file that may not open, or opens without the last tables. The
# loader closes the database when it is done, which removes the .wal.
RSYNC_SSH=()
case "$SRC" in
    *:*)
        host=${SRC%%:*}
        path=${SRC#*:}
        # One connection for the checks and the copy: without a key, ssh
        # asks for the password once, not once per command.
        ctl_dir=$(mktemp -d)
        ctl="$ctl_dir/ssh"
        trap 'ssh -o ControlPath="$ctl" -O exit "$host" 2>/dev/null; rm -rf "$ctl_dir"' EXIT
        ssh -o ControlMaster=yes -o ControlPath="$ctl" -o ControlPersist=yes -fN "$host" \
            || die "cannot connect to $host"
        rssh() { ssh -o ControlPath="$ctl" "$host" "$@"; }
        RSYNC_SSH=(-e "ssh -o ControlPath=$ctl")
        rssh "test -f '$path'" || die "no file $path on $host"
        rssh "test ! -e '$path.wal'" \
            || die "$path.wal exists on $host - the database is still being written"
        size=$(rssh "stat -c %s '$path'") || die "cannot read the size of $path on $host"
        ;;
    *)
        [ -f "$SRC" ] || die "no file $SRC"
        [ ! -e "$SRC.wal" ] || die "$SRC.wal exists - the database is still being written"
        size=$(stat -c %s "$SRC")
        ;;
esac
echo "  source size: $(numfmt --to=iec "$size")"

free=$(df -B1 --output=avail "$LIVE_DIR" | tail -1 | tr -dc '0-9')
# the incoming copy, plus room to spare; the old file stays as .prev
[ "$free" -gt $((size + size / 10)) ] \
    || die "not enough space in $LIVE_DIR: $(numfmt --to=iec "$free") free, $(numfmt --to=iec "$size") needed"

rsync -a --partial --info=progress2 "${RSYNC_SSH[@]}" "$SRC" "$INCOMING" || die "rsync stopped - run again to resume"
[ "$(stat -c %s "$INCOMING")" -eq "$size" ] || die "the copy is $(stat -c %s "$INCOMING") bytes, the source $size"
echo "  copied to $INCOMING"

# ---------------------------------------------------------------------------
step "check the new file with $IMAGE"

docker run --rm -i -u "$(id -u):$(id -g)" \
    -v "$LIVE_DIR:/check:ro" "$IMAGE" python - <<'PYCODE' || die "the new file did not pass - the live database is untouched"
import duckdb, sys

new = duckdb.connect("/check/.wiki.duckdb.incoming", read_only=True)
old = duckdb.connect("/check/wiki.duckdb", read_only=True)
print(f"  duckdb {duckdb.__version__} opens it")

tables = lambda con: {r[0] for r in con.execute("SELECT table_name FROM duckdb_tables()").fetchall()}
needed = {"items", "events", "attributes", "item_classes", "classes", "sites",
          "value_items", "properties"}
missing = needed - tables(new)
if missing:
    sys.exit(f"  missing tables: {', '.join(sorted(missing))}")

count = lambda con, t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
for t in sorted(needed | ({"aliases"} & tables(new))):
    was = count(old, t) if t in tables(old) else None
    print(f"  {t:<14} {count(new, t):>13,}" + (f"   (live: {was:,})" if was is not None else "   (new)"))

items, live_items = count(new, "items"), count(old, "items")
if items < 0.9 * live_items:
    sys.exit(f"  {items:,} items against {live_items:,} live - a build that lost a tenth"
             " of the items is not a replacement")

if "aliases" in tables(new):
    eroica = new.execute("SELECT count(*) FROM aliases WHERE qid = 'Q157489'"
                         " AND lower(alias) LIKE '%eroica%'").fetchone()[0]
    print(f"  Symphony No. 3 goes by Eroica: {'yes' if eroica else 'NO'}")
else:
    print("  WARNING: no aliases table - the service runs, without other names")
PYCODE

# ---------------------------------------------------------------------------
step "switch $CONTAINER to the new database"

docker stop "$CONTAINER" >/dev/null || die "could not stop $CONTAINER - nothing changed"
rm -f "$PREV"
[ -f "$LIVE_DIR/SOURCE" ] && mv -f "$LIVE_DIR/SOURCE" "$LIVE_DIR/SOURCE.prev"
mv -f "$LIVE" "$PREV" || { start_service; die "could not move $LIVE aside - nothing changed"; }
mv -f "$INCOMING" "$LIVE" || { mv -f "$PREV" "$LIVE"; start_service; die "could not move the new file in - back on the old one"; }
printf '%s\nfetched %s from %s\n' "$(stat -c '%s bytes, built %y' "$LIVE")" "$(date '+%F %T')" "$SRC" \
    > "$LIVE_DIR/SOURCE"
echo "  live: $LIVE (previous kept as $PREV)"

# ---------------------------------------------------------------------------
step "test"

if ! start_service; then
    echo "  $CONTAINER did not come up on the new database"
    rollback
    exit 1
fi
echo "  $CONTAINER is up"

reply=$(curl -s --max-time 120 "$URL/ask" -d "$(jq -nc --arg q "$QUESTION" '{question: $q}')")
status=$(printf '%s' "$reply" | jq -r '.status // empty' 2>/dev/null)
echo "  Q: $QUESTION"
echo "  A: $(printf '%s' "$reply" | jq -r '.answer // empty' 2>/dev/null)"
if [ "$status" != "success" ]; then
    echo "  the test question came back '${status:-no reply}'"
    rollback
    exit 1
fi

step "done"
echo "  To go back to the previous database: $0 --rollback"
