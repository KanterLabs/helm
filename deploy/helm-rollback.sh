#!/usr/bin/env bash
# Atomically switch the active Helm-compatible release and recover the previous one if
# the candidate does not become healthy.
set -Eeuo pipefail

compat_env() {
	local canonical=$1 legacy=$2 default_value=${3:-} canonical_value legacy_value
	canonical_value=${!canonical:-}
	legacy_value=${!legacy:-}
	[[ -z "$canonical_value" || -z "$legacy_value" || "$canonical_value" = "$legacy_value" ]] || {
		printf '[helm-rollback] %s and %s must match when both are set\n' "$canonical" "$legacy" >&2
		exit 1
	}
	printf '%s' "${canonical_value:-${legacy_value:-$default_value}}"
}

STATE_DIR=$(compat_env HELM_STATE_DIR ROADMAP_STATE_DIR /var/lib/roadmap)
RELEASES_DIR="$STATE_DIR/releases"
CURRENT_LINK="$STATE_DIR/current"
LOCK_PATH="$STATE_DIR/deploy.lock"
CONFIG_DIR=$(compat_env HELM_CONFIG_DIR ROADMAP_CONFIG_DIR /etc/roadmap)
SERVICE_STOP_TIMEOUT=30
check_writer_only=0
if [[ ${1:-} = --check-writer && $# = 2 ]]; then
	check_writer_only=1
	shift
fi
SHA=${1:-}

fail() {
	printf '[helm-rollback] %s\n' "$*" >&2
	exit 1
}

unit_state() {
	systemctl is-active "$1" 2>/dev/null || true
}

stop_unit() {
	local unit=$1 state load_state
	load_state=$(systemctl show "$unit" --property=LoadState --value 2>/dev/null) || return 1
	[[ "$load_state" = loaded || "$load_state" = masked ]] || return 1
	state=$(unit_state "$unit")
	case "$state" in
		inactive|failed|dead) return 0 ;;
		active|activating|deactivating) ;;
		*) return 1 ;;
	esac
	systemctl stop "$unit" || return 1
	for _ in $(seq 1 "$SERVICE_STOP_TIMEOUT"); do
		state=$(unit_state "$unit")
		case "$state" in
			inactive|failed|dead) return 0 ;;
			active|activating|deactivating) sleep 1 ;;
			*) return 1 ;;
		esac
	done
	return 1
}

release_revision() {
	local path=$1 helm_count roadmap_count helm_revision roadmap_revision revision
	[[ -f "$path" && ! -L "$path" ]] || return 1
	helm_count=$(awk -F= '$1 == "HELM_RELEASE_SHA" { count++ } END { print count + 0 }' "$path") || return 1
	roadmap_count=$(awk -F= '$1 == "ROADMAP_RELEASE_SHA" { count++ } END { print count + 0 }' "$path") || return 1
	helm_revision=$(awk -F= '$1 == "HELM_RELEASE_SHA" { print substr($0, index($0, "=") + 1) }' "$path") || return 1
	roadmap_revision=$(awk -F= '$1 == "ROADMAP_RELEASE_SHA" { print substr($0, index($0, "=") + 1) }' "$path") || return 1
	[[ "$helm_count" -le 1 && "$roadmap_count" -le 1 ]] || return 1
	[[ "$helm_count" -eq 1 || "$roadmap_count" -eq 1 ]] || return 1
	if [[ "$helm_count" -eq 1 && "$roadmap_count" -eq 1 ]]; then
		[[ "$helm_revision" = "$roadmap_revision" ]] || return 1
	fi
	revision=${helm_revision:-$roadmap_revision}
	[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || return 1
	printf '%s' "$revision"
}

release_binary_name() {
	local target=$1
	if [[ -x "$target/helm" && ! -L "$target/helm" && -f "$target/helm.sha256" && ! -L "$target/helm.sha256" ]]; then
		printf 'helm'
		return 0
	fi
	if [[ -x "$target/roadmap" && ! -L "$target/roadmap" && -f "$target/roadmap.sha256" && ! -L "$target/roadmap.sha256" ]]; then
		printf 'roadmap'
		return 0
	fi
	return 1
}

# Releases created before the Luna integration do not contain Codex. Preserve
# those rollback targets, but reject a partial or corrupt Codex runtime.
validate_optional_codex() {
	local target=$1
	if [[ ! -e "$target/codex" && ! -L "$target/codex" && ! -e "$target/codex.sha256" && ! -L "$target/codex.sha256" ]]; then
		return 0
	fi
	[[ -x "$target/codex" && ! -L "$target/codex" ]] || return 1
	[[ -f "$target/codex.sha256" && ! -L "$target/codex.sha256" ]] || return 1
	(cd "$target" && sha256sum --check --strict codex.sha256 >/dev/null)
}

validate_release_env() {
	local path=$1 expected=$2 revision
	revision=$(release_revision "$path") || return 1
	[[ "$revision" = "$expected" ]] || return 1
}

install_release_env() {
	local target=$1 expected=$2 temporary="$CONFIG_DIR/roadmap.env.new"
	validate_release_env "$target/roadmap.env" "$expected" || return 1
	[[ ! -e "$temporary" && ! -L "$temporary" ]] || return 1
	install -m 0640 -o root -g roadmap "$target/roadmap.env" "$temporary" || return 1
	mv -T -- "$temporary" "$CONFIG_DIR/roadmap.env" || return 1
}

# release_setting resolves HELM_<suffix>/ROADMAP_<suffix> the way the app's
# config.resolveEnv does, but fails closed on anything a reader could resolve
# differently: duplicates, conflicting aliases, quotes, padding or indented
# and exported keys. Prints the resolved value (possibly empty).
release_setting() {
	local path=$1 suffix=$2
	awk -v helm="HELM_$suffix" -v legacy="ROADMAP_$suffix" '
		index($0, "=") {
			line = $0
			sub(/^[[:space:]]+/, "", line)
			sub(/^export[[:space:]]+/, "", line)
			key = substr(line, 1, index(line, "=") - 1)
			sub(/[[:space:]]+$/, "", key)
			if (key != helm && key != legacy) next
			if (line != $0 || substr($0, 1, length(key) + 1) != key "=") bad = 1
			value = substr($0, index($0, "=") + 1)
			if (seen[key]++) bad = 1
			if (value ~ /^[[:space:]]|[[:space:]]$|^["\047]|["\047]$/) bad = 1
			if (value != "") {
				if (resolved != "" && value != resolved) bad = 1
				resolved = value
			}
		}
		END { if (bad) exit 1; print resolved }
	' "$path"
}

# release_auth_mode additionally rejects mixed case, which the app lowercases.
release_auth_mode() {
	local mode
	mode=$(release_setting "$1" AUTH_MODE) || return 1
	[[ "$mode" = "${mode,,}" ]] || return 1
	printf '%s\n' "$mode"
}

private_profile_kind() {
	local path=$1 mode origin
	[[ -f "$path" && ! -L "$path" ]] || return 1
	mode=$(release_auth_mode "$path") || return 1
	if [[ "$mode" != tailnet ]]; then printf '0'; return; fi
	origin=$(release_setting "$path" PUBLIC_ORIGIN) || return 1
	case "$origin" in
		https://beta-helm.home.shanekanterman.dev) printf '1' ;;
		https://helm.home.shanekanterman.dev) printf '2' ;;
		*) return 1 ;;
	esac
}

validate_private_env() {
	local path=$1 kind=$2 key value owner_value prefix expected_origin expected_addr
	(( kind != 0 )) || return 0
	expected_origin=https://beta-helm.home.shanekanterman.dev
	expected_addr=10.0.0.39:8443
	if (( kind == 2 )); then
		expected_origin=https://helm.home.shanekanterman.dev
		expected_addr=10.0.0.38:8443
	fi
	[[ -f "$CONFIG_DIR/tailnet-owner.env" && ! -L "$CONFIG_DIR/tailnet-owner.env" ]] || return 1
	for prefix in HELM ROADMAP; do
		for key in AUTH_MODE PUBLIC_ORIGIN TAILNET_AUDIENCE TAILNET_ASSERTION_KEY_FILE TAILNET_TLS_ADDR TAILNET_TLS_CERT_FILE TAILNET_TLS_KEY_FILE TAILNET_ALLOWED_PEER_IPS ADMIN_EMAIL TAILNET_OWNER_LOGIN; do
			value=$(awk -F= -v key="${prefix}_$key" '$1 == key { count++; value = substr($0, index($0, "=") + 1) } END { if (count != 1) exit 1; print value }' "$path") || return 1
			owner_value=$(awk -F= -v key="${prefix}_$key" '$1 == key { count++; value = substr($0, index($0, "=") + 1) } END { if (count != 1) exit 1; print value }' "$CONFIG_DIR/tailnet-owner.env") || return 1
			[[ "$value" = "$owner_value" ]] || return 1
			case "$key" in
				AUTH_MODE) [[ "$value" = tailnet ]] || return 1 ;;
				PUBLIC_ORIGIN|TAILNET_AUDIENCE) [[ "$value" = "$expected_origin" ]] || return 1 ;;
				TAILNET_TLS_ADDR) [[ "$value" = "$expected_addr" ]] || return 1 ;;
				TAILNET_ALLOWED_PEER_IPS) [[ "$value" = 10.0.0.101 ]] || return 1 ;;
			esac
		done
		if (( kind == 2 )); then
			for key in ADDR DB SECURE_COOKIES DEMO_SEED BETA_SWITCH_ENABLED LEGACY_ORIGIN; do
				value=$(awk -F= -v key="${prefix}_$key" '$1 == key { count++; value = substr($0, index($0, "=") + 1) } END { if (count != 1) exit 1; print value }' "$path") || return 1
				owner_value=$(awk -F= -v key="${prefix}_$key" '$1 == key { count++; value = substr($0, index($0, "=") + 1) } END { if (count != 1) exit 1; print value }' "$CONFIG_DIR/tailnet-owner.env") || return 1
				[[ "$value" = "$owner_value" ]] || return 1
				case "$key" in
					ADDR) [[ "$value" = 127.0.0.1:8080 ]] || return 1 ;;
					DB) [[ "$value" = /var/lib/roadmap/data/roadmap.db ]] || return 1 ;;
					SECURE_COOKIES) [[ "$value" = true ]] || return 1 ;;
					LEGACY_ORIGIN) [[ "$value" = https://tc.shanekanterman.dev ]] || return 1 ;;
					DEMO_SEED|BETA_SWITCH_ENABLED) [[ "$value" = false ]] || return 1 ;;
				esac
			done
		fi
	done
}

configure_private_units() {
	local kind=${1:-1}
	install -d -m 0755 -o root -g root /etc/systemd/system/helm.service.d
	if [[ ! -f /etc/systemd/system/helm.service.d/tailnet-credentials.conf || -L /etc/systemd/system/helm.service.d/tailnet-credentials.conf ]]; then
		local temporary=/etc/systemd/system/helm.service.d/tailnet-credentials.conf.new
		[[ ! -e "$temporary" && ! -L "$temporary" ]] || return 1
		printf '[Service]\nEnvironmentFile=/etc/roadmap/tailnet-owner.env\n' > "$temporary"
		chown root:root "$temporary"
		chmod 0644 "$temporary"
		mv -T -- "$temporary" /etc/systemd/system/helm.service.d/tailnet-credentials.conf
	fi
	if (( kind == 1 )); then
		systemctl mask cloudflared.service || return 1
	else
		systemctl unmask cloudflared.service || return 1
	fi
	systemctl daemon-reload
}

configure_public_units() {
	systemctl unmask cloudflared.service 2>/dev/null || true
	rm -f -- /etc/systemd/system/helm.service.d/tailnet-credentials.conf
	systemctl daemon-reload
}

# Begin embedded rollback preflight
writer_preflight() {
	python3 -I -B "$(dirname -- "${BASH_SOURCE[0]}")/rollback_preflight.py" "$@"
}
# End embedded rollback preflight

check_writer() {
	local directory=$1 binary=$2 declared database="$STATE_DIR/data/roadmap.db"
	declared=$(release_setting "$directory/roadmap.env" DB) || return 1
	if [[ -n "$declared" && "$declared" != "$database" ]]; then
		printf '[helm-rollback] retained writer points at a different database\n' >&2
		return 1
	fi
	writer_preflight --database "$database" --binary "$directory/$binary"
}

# The installer owns the nftables transaction: it validates and atomically
# loads the profile-specific file before switching the release. Rollback only
# changes the release link and service profile, so it deliberately preserves
# that last validated firewall policy rather than replacing it with an
# unvalidated retained-release copy. A private rule therefore remains a
# narrowly scoped LAN source-IP allow, while a missing private rule fails
# closed until a normal private deployment refreshes the policy.

[[ "$(id -u)" -eq 0 ]] || fail 'must run as root'
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || fail 'usage: helm-rollback <40-character git sha>'
[[ -d "$STATE_DIR" && ! -L "$STATE_DIR" ]] || fail 'state directory is unavailable'
[[ "$(stat -c '%U:%G' -- "$STATE_DIR")" = root:root ]] || fail 'state directory owner is invalid'
[[ "$(stat -c '%a' -- "$STATE_DIR")" = 755 ]] || fail 'state directory mode is invalid'
[[ -d "$RELEASES_DIR" && ! -L "$RELEASES_DIR" ]] || fail 'release directory is unavailable'
TARGET="$RELEASES_DIR/$SHA"
[[ -d "$TARGET" && ! -L "$TARGET" ]] || fail 'requested release is not retained'
TARGET_BINARY=$(release_binary_name "$TARGET") || fail 'requested release has no verified binary layout'
[[ -f "$TARGET/roadmap.env" && ! -L "$TARGET/roadmap.env" ]] \
	|| fail 'requested release has no release environment'
validate_release_env "$TARGET/roadmap.env" "$SHA" ||
	fail 'requested release environment revision is invalid'
(cd "$TARGET" && sha256sum --check --strict "$TARGET_BINARY.sha256" >/dev/null) \
	|| fail 'requested release binary checksum failed'
validate_optional_codex "$TARGET" || fail 'requested release Codex checksum failed'

# The installer already holds deploy.lock when it rechecks its fallback.
# This read-only invocation can never reach a switch or service command.
if (( check_writer_only )); then
	check_writer "$TARGET" "$TARGET_BINARY" || fail 'installer recovery writer is incompatible'
	exit 0
fi

if [[ -e "$LOCK_PATH" || -L "$LOCK_PATH" ]]; then
	[[ -f "$LOCK_PATH" && ! -L "$LOCK_PATH" ]] || fail 'deployment lock is not a regular file'
	[[ "$(stat -c '%U:%G' -- "$LOCK_PATH")" = root:root ]] || fail 'deployment lock owner is invalid'
fi
exec 9>"$LOCK_PATH"
chmod 0600 "$LOCK_PATH"
flock -x 9
check_writer "$TARGET" "$TARGET_BINARY" || fail 'requested recovery writer is incompatible'

target_private_profile=$(private_profile_kind "$TARGET/roadmap.env") || fail 'requested private profile is invalid'
validate_private_env "$TARGET/roadmap.env" "$target_private_profile" || fail 'requested private profile conflicts with provisioned configuration'
# The live environment is the input rollback exists to replace, so it never
# blocks recovery. Profile crossing is judged against the verified release
# that the current link names (below).
if ! private_profile_kind "$CONFIG_DIR/roadmap.env" >/dev/null 2>&1; then
	printf '[helm-rollback] current configuration is unrecognized; restoring from the release envelope\n' >&2
fi

previous_target=
if [[ -L "$CURRENT_LINK" ]]; then
	previous_target=$(readlink "$CURRENT_LINK")
	[[ "$previous_target" = "$RELEASES_DIR"/* ]] || fail 'current release link escapes release directory'
	[[ -d "$previous_target" && ! -L "$previous_target" ]] || fail 'current release is unavailable'
elif [[ -e "$CURRENT_LINK" ]]; then
	fail 'current release path is not a symlink'
fi
previous_sha=
previous_private_profile=0
if [[ -n "$previous_target" ]]; then
	previous_sha=${previous_target##*/}
	[[ "$previous_sha" =~ ^[0-9a-f]{40}$ ]] || fail 'current release directory name is invalid'
	previous_binary=$(release_binary_name "$previous_target") || fail 'current release binary layout is invalid'
	(cd "$previous_target" && sha256sum --check --strict "$previous_binary.sha256" >/dev/null) ||
		fail 'current release binary checksum failed'
	validate_optional_codex "$previous_target" || fail 'current release Codex checksum failed'
	[[ -f "$previous_target/roadmap.env" && ! -L "$previous_target/roadmap.env" ]] ||
		fail 'current release has no release environment'
	validate_release_env "$previous_target/roadmap.env" "$previous_sha" ||
		fail 'current release environment revision is invalid'
	previous_private_profile=$(private_profile_kind "$previous_target/roadmap.env") || fail 'previous private profile is invalid'
fi
# With no current release there is nothing to cross from; a private target is
# still pinned to the provisioned owner environment by validate_private_env.
if (( target_private_profile != 0 && previous_private_profile != 0 && target_private_profile != previous_private_profile )); then
	fail 'rollback cannot cross production and beta private profiles'
fi

atomic_switch() {
	local target=$1 tmp="$STATE_DIR/.current.$$"
	[[ ! -e "$tmp" && ! -L "$tmp" ]] || return 1
	ln -s -- "$target" "$tmp" || return 1
	if ! mv -T -- "$tmp" "$CURRENT_LINK"; then
		rm -f -- "$tmp"
		return 1
	fi
}

healthy() {
	local attempt
	for attempt in $(seq 1 30); do
		if curl --fail --silent --show-error --max-time 3 http://127.0.0.1:8080/healthz >/dev/null 2>&1 &&
			curl --fail --silent --show-error --max-time 3 http://127.0.0.1:8080/readyz >/dev/null 2>&1; then
			return 0
		fi
		sleep 1
	done
	return 1
}

healthy_revision() {
	local expected=$1 attempt response
	for attempt in $(seq 1 30); do
		if response=$(curl --fail --silent --show-error --max-time 3 --dump-header - http://127.0.0.1:8080/healthz) &&
			curl --fail --silent --show-error --max-time 3 http://127.0.0.1:8080/readyz >/dev/null 2>&1 &&
			grep -Eq '^X-Roadmap-Revision:[[:space:]]*'"$expected"'[[:space:]]*$' <<<"$response" &&
			grep -Eq '"revision"[[:space:]]*:[[:space:]]*"'"$expected"'"' <<<"$response"; then
			return 0
		fi
		sleep 1
	done
	return 1
}

start_and_verify_previous() {
	local reason=$1 previous_profile=${previous_private_profile:-0}
	[[ -n "$previous_target" ]] || {
		printf '[helm-rollback] %s; no previous release exists\n' "$reason" >&2
		return 1
	}

	printf '[helm-rollback] %s; restoring previous release\n' "$reason" >&2
	# Stop both units before switching the link. This makes recovery the same
	# transaction for application and connector failures, and prevents a
	# connector from retaining target-release configuration during the switch.
	if (( previous_profile != 1 )); then
		stop_unit cloudflared.service || return 1
	fi
	stop_unit roadmap.service || return 1
	stop_unit helm.service || return 1
	# A failed boot may already have migrated the database.
	check_writer "$previous_target" "$previous_binary" || return 1
	install_release_env "$previous_target" "$previous_sha" || return 1
	atomic_switch "$previous_target" || return 1
	if (( previous_profile != 0 )); then
		if declare -F configure_private_units >/dev/null 2>&1; then
			configure_private_units "$previous_profile" || return 1
		fi
	else
		if declare -F configure_public_units >/dev/null 2>&1; then
			configure_public_units || return 1
		fi
	fi
	systemctl start helm.service || return 1
	healthy_revision "$previous_sha" || return 1
	systemctl is-active --quiet helm.service || return 1
	systemctl is-active --quiet roadmap.service || return 1
	if (( previous_profile != 1 )); then
		systemctl start cloudflared.service || return 1
		systemctl is-active --quiet cloudflared.service || return 1
	fi
	return 0
}

recovery_needed=0
recovery_in_progress=0
on_exit() {
	local status=$?
	# Recovery itself must never re-enter this transaction if a command calls
	# exit (for example, an unexpected system utility failure).
	trap - EXIT
	rm -f -- "$CONFIG_DIR/roadmap.env.new" || true
	if [[ "$status" -ne 0 && "$recovery_needed" -eq 1 && "$recovery_in_progress" -eq 0 ]]; then
		recovery_in_progress=1
		if ! start_and_verify_previous 'deployment failed before completion'; then
			printf '[helm-rollback] previous release recovery failed; inspect systemd and the local health endpoint\n' >&2
		fi
		recovery_in_progress=0
	fi
	exit "$status"
}
trap on_exit EXIT

recovery_needed=1
if (( previous_private_profile != 1 )); then
	stop_unit cloudflared.service || fail 'could not stop cloudflared.service and verify it is inactive'
fi
stop_unit roadmap.service || fail 'could not stop roadmap.service and verify it is inactive'
stop_unit helm.service || fail 'could not stop helm.service and verify it is inactive'
check_writer "$TARGET" "$TARGET_BINARY" || fail 'database changed while stopping the current writer'
install_release_env "$TARGET" "$SHA" || fail 'could not install requested release environment'
atomic_switch "$TARGET" || fail 'could not switch to requested release'
if (( target_private_profile != 0 )); then
	configure_private_units "$target_private_profile" || fail 'could not configure private units'
else
	configure_public_units || fail 'could not configure public units'
fi

# Validate the application before starting the connector. Either this health
# failure or the connector failure below must restore the prior release.
if ! systemctl start helm.service || ! healthy_revision "$SHA" || ! systemctl is-active --quiet helm.service || ! systemctl is-active --quiet roadmap.service; then
	if start_and_verify_previous 'requested release failed app health'; then
		recovery_needed=0
		exit 1
	fi
	fail 'requested release failed app health and previous release recovery failed'
fi

if (( target_private_profile != 1 )); then
	if ! systemctl start cloudflared.service || ! systemctl is-active --quiet cloudflared.service; then
		if start_and_verify_previous 'requested release failed cloudflared validation'; then
			recovery_needed=0
			exit 1
		fi
		fail 'requested release failed cloudflared validation and previous release recovery failed'
	fi
fi

recovery_needed=0
printf 'rollback_sha=%s\n' "$SHA"
