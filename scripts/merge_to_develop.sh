#!/bin/sh
# Merges one pull request, only if it targets develop and its tests have passed.
set -eu

case "${1:-}" in
    "" | *[!0-9]*) echo "Usage: scripts/merge_to_develop.sh <pull request number>" >&2; exit 2 ;;
esac

base=$(gh pr view "$1" --json baseRefName --jq .baseRefName)
head=$(gh pr view "$1" --json headRefOid --jq .headRefOid)
if [ "$base" != "develop" ]; then
    echo "Refused: pull request $1 targets $base. Only the user merges into it." >&2
    exit 1
fi

gh pr checks "$1"
# Fails if anything was pushed after the checks were read.
gh pr merge "$1" --merge --match-head-commit "$head"
