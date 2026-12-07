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
if [[ "${old}" == "${new}" ]]; then
    echo "::error file=${manifest}::Plugin files changed but the Codex manifest version is still ${old}. Bump it and add a CHANGELOG.md heading for the new version."
    printf '%s\n' "${changed}"
    exit 1
fi

heading="$(grep -m1 '^## ' CHANGELOG.md)"
if [[ "${heading}" != "## ${new} "* ]]; then
    echo "::error file=CHANGELOG.md::The newest changelog heading is '${heading}', but the Codex manifest version is ${new}."
    exit 1
fi
echo "Version bumped from ${old} to ${new}; CHANGELOG.md heading matches."
