#!/usr/bin/env bash
# Load the exact image archive that this run's `container` job built,
# smoke-tested and scanned, after verifying its recorded checksum.
# Failure contract row P6: docs/GITEA_AUTODEPLOY_FAILURES.md.
set -Eeuo pipefail
umask 077

revision=${HELM_CI_REVISION:?exact CI checkout required}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] && [[ "$(git rev-parse HEAD)" = "$revision" ]]
dir=${RUNNER_TEMP:?runner temporary directory required}/helm-container
archive="helm-${revision}.tar.gz"
[[ -f "$dir/$archive" && -f "$dir/$archive.sha256" ]] || { echo "tested image artifact is missing" >&2; exit 1; }
(cd "$dir" && sha256sum --check --strict "$archive.sha256")
gunzip -c "$dir/$archive" | docker image load
docker image inspect "helm:${revision}" >/dev/null
printf 'loaded=helm:%s\n' "$revision"
