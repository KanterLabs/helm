#!/usr/bin/env bash
# Publish the image that build-image.sh built, smoke-tested and scanned for
# this exact revision to the Gitea registry, and emit its immutable digest.
# Failure contract rows P6/P8: docs/GITEA_AUTODEPLOY_FAILURES.md.
set -Eeuo pipefail
umask 077

revision=${HELM_CI_REVISION:?exact CI checkout required}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] && [[ "$(git rev-parse HEAD)" = "$revision" ]]
: "${REGISTRY_USER:?registry user required}" "${REGISTRY_TOKEN:?registry token required}"
: "${GITHUB_OUTPUT:?step output file required}"

registry=gitea.home.shanekanterman.dev
repository=$registry/kanterlabs/helm
docker image inspect "helm:${revision}" >/dev/null

login_config=$(mktemp -d "${RUNNER_TEMP:?runner temporary directory required}/helm-registry.XXXXXX")
anonymous_config=$(mktemp -d "$RUNNER_TEMP/helm-anonymous.XXXXXX")
cleanup() { rm -rf -- "$login_config" "$anonymous_config"; }
trap cleanup EXIT

# The token only reaches docker on stdin, inside a throwaway config.
printf '%s' "$REGISTRY_TOKEN" | DOCKER_CONFIG=$login_config \
  docker login "$registry" --username "$REGISTRY_USER" --password-stdin >/dev/null
docker tag "helm:${revision}" "${repository}:${revision}"
push_log=$(DOCKER_CONFIG=$login_config docker push "${repository}:${revision}")
printf '%s\n' "$push_log" | tail -n 1
digest=$(printf '%s\n' "$push_log" | sed -n "s/^${revision}: digest: \(sha256:[0-9a-f]\{64\}\) size: [0-9]*$/\1/p" | tail -n 1)
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "registry push did not report a digest" >&2; exit 1; }

# Coolify's host pulls without credentials: prove the digest is public.
DOCKER_CONFIG=$anonymous_config docker manifest inspect "${repository}@${digest}" >/dev/null
printf 'image=%s@%s\n' "$repository" "$digest" >> "$GITHUB_OUTPUT"
printf 'published=%s@%s\n' "$repository" "$digest"
