#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

revision=${HELM_CI_REVISION:?exact CI checkout required}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] && [[ "$(git rev-parse HEAD)" = "$revision" ]]
[[ "$(id -u)" = 1001 && "${DOCKER_HOST:-}" = unix:///var/run/docker/docker.sock ]]
[[ ! -S /var/run/docker.sock ]]
docker info --format '{{.Driver}} cgroup{{.CgroupVersion}}'

out=${RUNNER_TEMP:?runner temporary directory required}/helm-container
install -d -m 0700 "$out"
image="helm:${revision}"
archive="$out/helm-${revision}.tar"
scanner=aquasec/trivy:0.67.2@sha256:e2b22eac59c02003d8749f5b8d9bd073b62e30fefaef5b7c8371204e0a4b0c08

docker build --pull --platform linux/amd64 \
  --label "org.opencontainers.image.revision=$revision" \
  --label org.opencontainers.image.source=https://gitea.home.shanekanterman.dev/KanterLabs/helm \
  --tag "$image" .

app_container=
scan_container=
cleanup() {
  for container in "$app_container" "$scan_container"; do
    [[ -z "$container" ]] || docker rm -fv "$container" >/dev/null
  done
}
trap cleanup EXIT

app_container=$(docker run --detach --network none --env "HELM_RELEASE_SHA=$revision" "$image")
for attempt in {1..30}; do
  if docker exec "$app_container" /usr/local/bin/helm healthcheck >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec "$app_container" /usr/local/bin/helm healthcheck || { docker logs "$app_container"; exit 1; }
docker exec "$app_container" /usr/local/bin/cloudflared --version
docker exec "$app_container" /usr/local/bin/cloudflared tunnel --help >/dev/null
for binary in codex cloudflared; do
  docker cp "$app_container:/usr/local/bin/$binary" "$out/$binary"
  test -x "$out/$binary"
done

docker image save --output "$archive" "$image"
# The contained daemon cannot bind paths from the job container.
scan_container=$(docker create "$scanner" image --input /tmp/helm.tar \
  --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 --no-progress)
docker cp "$archive" "$scan_container:/tmp/helm.tar"
docker start --attach "$scan_container"
test "$(docker inspect --format '{{.State.ExitCode}}' "$scan_container")" = 0

gzip -n "$archive"
cd "$out"
sha256sum "${archive##*/}.gz" > "${archive##*/}.gz.sha256"
sha256sum codex > codex.sha256
sha256sum cloudflared > cloudflared.sha256
printf 'container_smoke=ok\n'
