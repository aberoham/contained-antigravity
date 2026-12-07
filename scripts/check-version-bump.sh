#!/usr/bin/env bash
# Fail a pull request that changes the shipped plugin without bumping its
# version. Codex refreshes a plugin installed from a local marketplace (such as
# a development checkout) only when the version in the Codex manifest changes,
# so an unbumped change never reaches those installs. The changelog's newest
# heading must name the new version.
#
# Usage: scripts/check-version-bump.sh <base commit>
set -euo pipefail

base="${1:?usage: $0 <base commit>}"
manifest="plugins/agy/.codex-plugin/plugin.json"

changed="$(git diff --name-only "${base}...HEAD" -- plugins/agy ':(exclude)plugins/agy/README.md')"
if [[ -z "${changed}" ]]; then
    echo "No shipped plugin files changed; no version bump needed."
    exit 0
fi

read_version='import json, sys; print(json.load(sys.stdin)["version"])'
old="$(git show "${base}:${manifest}" | python3 -c "${read_version}")"
new="$(python3 -c "${read_version}" <"${manifest}")"
# The new version must be MAJOR.MINOR.PATCH and higher than the base's.
if ! python3 - "${old}" "${new}" <<'PY'; then
import re
import sys

old, new = sys.argv[1:]
semver = re.compile(r"\d+\.\d+\.\d+")
if not semver.fullmatch(new):
    sys.exit(f"version {new!r} is not MAJOR.MINOR.PATCH")
if semver.fullmatch(old) and tuple(map(int, new.split("."))) <= tuple(map(int, old.split("."))):
    sys.exit(f"version {new} is not higher than {old}")
PY
    echo "::error file=${manifest}::Plugin files changed, so the Codex manifest version must rise above ${old} (it is ${new}). Bump it and add a CHANGELOG.md heading for the new version."
    printf '%s\n' "${changed}"
    exit 1
fi

heading="$(grep -m1 '^## ' CHANGELOG.md)"
if ! [[ "${heading}" =~ ^"## ${new} ("[0-9]{4}-[0-9]{2}-[0-9]{2}")"$ ]]; then
    echo "::error file=CHANGELOG.md::The newest changelog heading is '${heading}'; it must be '## ${new} (YYYY-MM-DD)'."
    exit 1
fi
echo "Version raised from ${old} to ${new}; CHANGELOG.md heading matches."
