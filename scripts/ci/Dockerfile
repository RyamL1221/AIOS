# A Linux box like CI's ubuntu-latest runner, for running the CI jobs
# locally (docs/CI.md, "Running a job locally"). The checkouts are
# copied in at run time by scripts/ci/local.sh; the venvs live in a
# volume, built by scripts/ci/setup_venvs.sh.
FROM python:3.11-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       git curl rsync procps lsof ca-certificates build-essential \
    && rm -rf /var/lib/apt/lists/*
RUN ln -sf /usr/local/bin/python3.11 /usr/local/bin/python3.11 || true
WORKDIR /work
