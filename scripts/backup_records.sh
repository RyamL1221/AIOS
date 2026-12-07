#!/usr/bin/env bash
# One dated, key-scanned tar.gz of the run records, kept off this laptop.
#
#   bash scripts/backup_records.sh [DEST]
#
# Packs ../repo-artifacts/, ../Cerebrum/results/ and
# ../Cerebrum/benchmarks/human_rating/runs/ (the checkouts are siblings
# in ~/dev/neurips/, DEV_STATUS rule 4; members are named from there:
# repo-artifacts/..., Cerebrum/results/...) into
# DEST/neurips-records-<YYYYMMDD-HHMMSS>.tar.gz, with its SHA256 beside
# it in <archive>.sha256 (`shasum -a 256 -c` reads it). DEST defaults to
# ~/Library/Mobile Documents/com~apple~CloudDocs/neurips-backups/, so
# iCloud Drive uploads it. Only the newest five backups in DEST are kept
# (KEEP); older ones, and their .sha256, are deleted. Run it after every
# archived run (DEV_STATUS rule 4).
#
# Key scan (scripts/archive_artifacts.py --check, the rule every archive
# goes through): the sources are scanned first (compressed files read
# through), then the archive itself, in a temporary directory of this
# machine, before it is moved into DEST. If
# either holds a configured key value or a fragment of one, the archive
# is deleted, nothing is rotated, and the script exits 2 naming the
# files, never a value.
#
# Overrides (for tests): BASE (the directory members are named from),
# ARTIFACTS, RESULTS, HUMAN_RATING (the three sources, each under BASE),
# KEY_ROOT (the AIOS checkout whose .env and config.yaml hold the keys),
# PYTHON, KEEP.
#
# Exit status: 0 written, 2 refused (a key found), 1 any other error.
set -euo pipefail

AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NEURIPS="$(dirname "$AIOS")"
BASE="${BASE:-$NEURIPS}"
ARTIFACTS="${ARTIFACTS:-$BASE/repo-artifacts}"
RESULTS="${RESULTS:-$BASE/Cerebrum/results}"
HUMAN_RATING="${HUMAN_RATING:-$BASE/Cerebrum/benchmarks/human_rating/runs}"
SOURCES=("$ARTIFACTS" "$RESULTS" "$HUMAN_RATING")
KEY_ROOT="${KEY_ROOT:-$AIOS}"
PYTHON="${PYTHON:-$AIOS/.venv/bin/python}"
KEEP="${KEEP:-5}"
DEST="${1:-$HOME/Library/Mobile Documents/com~apple~CloudDocs/neurips-backups}"
SCAN=("$PYTHON" "$AIOS/scripts/archive_artifacts.py" --check
      --root "$KEY_ROOT")

MEMBERS=()
for source in "${SOURCES[@]}"; do
    if [ ! -d "$source" ]; then
        echo "backup: no such directory: $source" >&2
        exit 1
    fi
    member="${source#"$BASE"/}"
    if [ "$member" = "$source" ]; then
        echo "backup: $source is not under $BASE" >&2
        exit 1
    fi
    MEMBERS+=("$member")
done
case "$KEEP" in
    ''|*[!0-9]*|0) echo "backup: KEEP must be a positive integer" >&2
                   exit 1 ;;
esac

sha256() {
    if command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$@"
    else
        sha256sum "$@"
    fi
}

echo "backup: scanning ${MEMBERS[*]} for key values"
status=0
"${SCAN[@]}" "${SOURCES[@]}" || status=$?
if [ "$status" -ne 0 ]; then
    [ "$status" -eq 2 ] && echo "backup: refused; nothing written" >&2
    exit "$status"
fi

mkdir -p "$DEST"
NAME="neurips-records-$(date +%Y%m%d-%H%M%S).tar.gz"
if [ -e "$DEST/$NAME" ]; then
    echo "backup: refused: $DEST/$NAME exists" >&2
    exit 1
fi
# Written and scanned on this machine, never in DEST (a synced folder)
# before the scan passes.
WORK="$(mktemp -d)"
PARTIAL="$WORK/$NAME"
trap 'rm -rf "$WORK"; rm -f "$DEST/.$NAME.partial"' EXIT

tar -czf "$PARTIAL" -C "$BASE" "${MEMBERS[@]}"

# The archive as written (a file changed since the first scan included).
status=0
"${SCAN[@]}" "$PARTIAL" || status=$?
if [ "$status" -ne 0 ]; then
    [ "$status" -eq 2 ] && echo "backup: refused; nothing written" >&2
    exit "$status"
fi

mv "$PARTIAL" "$DEST/.$NAME.partial"
mv "$DEST/.$NAME.partial" "$DEST/$NAME"
(cd "$DEST" && sha256 "$NAME" > "$NAME.sha256")
(cd "$DEST" && sha256 -c "$NAME.sha256" >/dev/null)
echo "backup: wrote $DEST/$NAME ($(du -h "$DEST/$NAME" | cut -f1))"
echo "backup: sha256 $(cut -d' ' -f1 "$DEST/$NAME.sha256")"

# Keep the newest KEEP backups. The names sort by their date.
old=()
while IFS= read -r name; do
    old+=("$name")
done < <(cd "$DEST" && ls -1 | grep -E \
    '^neurips-records-[0-9]{8}-[0-9]{6}\.tar\.gz$' | sort -r \
    | tail -n +"$((KEEP + 1))")
for name in ${old[@]+"${old[@]}"}; do
    rm -f "$DEST/$name" "$DEST/$name.sha256"
    echo "backup: removed old backup $name"
done
