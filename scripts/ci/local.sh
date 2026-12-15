#!/usr/bin/env bash
# Run a CI job's command in a Linux container, as CI runs it (docs/CI.md,
# "Running a job locally").
#
#   bash scripts/ci/local.sh [--neo4j] COMMAND...
#   bash scripts/ci/local.sh bash AIOS/scripts/ci/backend_job.sh inhouse
#   bash scripts/ci/local.sh --neo4j bash AIOS/scripts/ci/backend_job.sh graphiti
#
# The AIOS and Cerebrum checkouts (siblings) are copied into a Docker
# volume (aios-ci-work) as git lists them (git ls-files -co
# --exclude-standard, and .git): tracked files and untracked ones git
# does not ignore, so never .env or config.yaml. The
# command runs in /work, where they are AIOS/ and Cerebrum/; the venvs
# (scripts/ci/setup_venvs.sh) stay in the volume between runs. With
# --neo4j a Neo4j container (aios-ci-neo4j) runs beside it and the job
# shares its network, so Neo4j is on localhost:7687 as in CI (a fresh
# database each run). The jobs' output (ci-out/, ignored by git) is the
# checkout's own ci-out/.
#
# Unlike CI it runs the working trees as they are (uncommitted edits
# included), and Cerebrum as checked out beside AIOS, not at
# .github/cerebrum-pin: a rehearsal, not a replay of a CI run.
# docker volume rm aios-ci-work starts over.
set -euo pipefail

AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
NEURIPS="$(dirname "$AIOS")"
IMAGE=aios-ci:local
VOLUME=aios-ci-work
NEO4J_IMAGE=neo4j:5.26.33-community
# The CI service container's own password (docs/CI.md): not a secret.
NEO4J_PASSWORD=ci-neo4j-password

network=()
if [ "${1:-}" = --neo4j ]; then
    shift
    # A fresh database every run, as CI's.
    docker rm -f aios-ci-neo4j >/dev/null 2>&1 || true
    docker run -d --name aios-ci-neo4j \
        -e NEO4J_AUTH="neo4j/$NEO4J_PASSWORD" "$NEO4J_IMAGE" >/dev/null
    network=(--network container:aios-ci-neo4j)
fi
[ "$#" -gt 0 ] || { echo "usage: $0 [--neo4j] COMMAND..." >&2; exit 1; }

docker build -q -t "$IMAGE" "$AIOS/scripts/ci" >/dev/null
docker run --rm ${network[@]+"${network[@]}"} \
    -v "$NEURIPS:/src:ro" -v "$VOLUME:/work" \
    -v "$AIOS/ci-out:/work/AIOS/ci-out" \
    -e NEO4J_PASSWORD="$NEO4J_PASSWORD" -e CI_LOCAL=1 -e ONLY="${ONLY:-}" \
    ${SLURM_ONLY+-e "SLURM_ONLY=$SLURM_ONLY"} \
    ${ALLOC_ONLY+-e "ALLOC_ONLY=$ALLOC_ONLY"} \
    "$IMAGE" bash -c '
        set -e
        git config --global --add safe.directory "*"
        for repo in AIOS Cerebrum; do
            # What git lists, nothing else: tracked files and untracked
            # ones git does not ignore, and .git. The venv and the jobs
            # output stay.
            mkdir -p "/work/$repo"
            find "/work/$repo" -mindepth 1 -maxdepth 1 ! -name .venv \
                ! -name ci-out -exec rm -rf {} +
            git -C "/src/$repo" ls-files -z -co --exclude-standard \
                | rsync -a --from0 --ignore-missing-args --files-from=- \
                    "/src/$repo/" "/work/$repo/"
            rsync -a "/src/$repo/.git" "/work/$repo/"
        done
        cd /work
        exec "$@"' bash "$@"
