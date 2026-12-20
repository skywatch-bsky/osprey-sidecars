#!/usr/bin/env bash
# Wire this sidecar repository into an Osprey deployment checkout (gh #18).
#
# Registers this repository as a git submodule of the deployment, copies its
# ClickHouse init scripts into the deployment's clickhouse-init/
# directory, and prints the remaining manual steps. It never edits Compose
# files and never resets an initialized submodule checkout to the recorded
# gitlink, so an upgrade the operator checked out (git submodule update
# --remote, or a manual checkout) survives re-running this script.
#
# Usage: sidecar_deployment_setup.sh [DEPLOYMENT_PATH] [--submodule-url URL] [--sidecars-path PATH]
# Requires: git, diff, cmp.

set -euo pipefail

deployment="."
submodule_url="https://github.com/skywatch-bsky/osprey-sidecars.git"
sidecars_path="sidecars"

usage() {
    cat <<'EOF'
Usage: sidecar_deployment_setup.sh [DEPLOYMENT_PATH] [--submodule-url URL] [--sidecars-path PATH]

Registers this repository as a git submodule of an Osprey deployment and
copies its ClickHouse init scripts into the deployment's clickhouse-init/
directory.

Arguments:
  DEPLOYMENT_PATH       Osprey deployment checkout (default: .)

Options:
  --submodule-url URL   Sidecar repository URL
                        (default: https://github.com/skywatch-bsky/osprey-sidecars.git)
  --sidecars-path PATH  Submodule path inside the deployment (default: sidecars)
  -h, --help            Show this help
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --submodule-url)
            [[ $# -ge 2 ]] || { echo "error: --submodule-url needs a value" >&2; exit 2; }
            submodule_url="$2"
            shift 2
            ;;
        --sidecars-path)
            [[ $# -ge 2 ]] || { echo "error: --sidecars-path needs a value" >&2; exit 2; }
            sidecars_path="$2"
            shift 2
            ;;
        -h | --help)
            usage
            exit 0
            ;;
        -*)
            echo "error: unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
        *)
            deployment="$1"
            shift
            ;;
    esac
done

# 1. Validate the target checkout.
if [[ ! -d "$deployment" ]]; then
    echo "error: deployment path does not exist: $deployment" >&2
    exit 1
fi
deployment="$(cd "$deployment" && pwd)"
cd "$deployment"

git rev-parse --is-inside-work-tree >/dev/null 2>&1 ||
    { echo "error: $deployment is not a git repository" >&2; exit 1; }
[[ -f docker-compose.yaml ]] ||
    { echo "error: $deployment/docker-compose.yaml not found — is this an Osprey deployment checkout?" >&2; exit 1; }
[[ -f clickhouse-init/01-init.sql ]] ||
    { echo "error: $deployment/clickhouse-init/01-init.sql not found — the engine's init scripts are missing" >&2; exit 1; }

# 2. Register or update the submodule, preserving any operator-set checkout.
# Resolve the submodule's registered name by its path: git allows the name
# to differ from the checkout path, and the .gitmodules URL is keyed by name.
# git config --list emits key=value lines; read splits on the first =.
sub_name=""
while IFS='=' read -r key value; do
    if [[ "$key" == *.path && "$value" == "$sidecars_path" ]]; then
        sub_name="${key#submodule.}"
        sub_name="${sub_name%.path}"
        break
    fi
done < <(git config --file .gitmodules --list 2>/dev/null || true)
if [[ -z "$sub_name" ]]; then
    sub_name="$sidecars_path"
fi
registered_url="$(git config --file .gitmodules --get "submodule.${sub_name}.url" 2>/dev/null || true)"
sub_status="$(git submodule status -- "$sidecars_path" 2>/dev/null || true)"
if [[ -n "$registered_url" && "${registered_url%/}" != "${submodule_url%/}" ]]; then
    echo "WARNING: the registered submodule URL ($registered_url) differs from" >&2
    echo "         --submodule-url ($submodule_url)." >&2
    if [[ -n "$sub_status" && "$sub_status" != -* ]]; then
        echo "         The registered URL stays in use for the existing checkout; to switch, run:" >&2
        echo "           git submodule set-url $sidecars_path $submodule_url" >&2
    else
        echo "         The submodule is not initialized; (re-)adding below adopts the" >&2
        echo "         --submodule-url. To use the registered URL instead, re-run with:" >&2
        echo "           --submodule-url $registered_url" >&2
    fi
fi
if [[ -z "$sub_status" ]]; then
    echo "Registering the sidecars submodule at $sidecars_path ($submodule_url)"
    git submodule add "$submodule_url" "$sidecars_path"
elif [[ "$sub_status" == -* ]]; then
    echo "Initializing the registered submodule $sidecars_path"
    git submodule update --init "$sidecars_path"
else
    echo "Submodule $sidecars_path is already initialized; leaving its checked-out commit untouched"
fi
sidecars_head="$(git -C "$sidecars_path" rev-parse --short HEAD)"
echo "Sidecars submodule is checked out at $sidecars_head"

# 3. Copy the sidecar init scripts into the deployment. The submodule source
# directory defines the managed set (the engine's 01-init.sql lives only in
# the deployment checkout and is never touched), so a script added to the
# submodule later is picked up automatically.
src_dir="$sidecars_path/clickhouse-init"
dest_dir="clickhouse-init"
shopt -s nullglob
src_scripts=("$src_dir"/*.sql)
if [[ ${#src_scripts[@]} -eq 0 ]]; then
    echo "error: no init scripts found in $src_dir — is the submodule checked out?" >&2
    exit 1
fi

copied=0
updated=0
unchanged=0
for src in "${src_scripts[@]}"; do
    name="$(basename "$src")"
    if [[ "$name" == "01-init.sql" ]]; then
        echo "skipping $src_dir/01-init.sql (the engine's script is owned by the deployment)"
        continue
    fi
    dest="$dest_dir/$name"
    if [[ ! -e "$dest" ]]; then
        cp "$src" "$dest"
        echo "copied $name"
        copied=$((copied + 1))
    elif cmp -s "$src" "$dest"; then
        unchanged=$((unchanged + 1))
    else
        echo "--- $name differs from the submodule source; overwriting. Diff summary (first 25 lines):"
        diff -u "$dest" "$src" | head -n 25 || true
        cp "$src" "$dest"
        echo "overwrote $name (the sidecars submodule is the source of truth)"
        updated=$((updated + 1))
    fi
done

# Warn on destination scripts the submodule no longer ships (renamed or
# removed upstream): they would keep running in the deployment init loop.
# Same namespace as the copy loop (minus the engine's own script), so
# anything copied here earlier but gone from the submodule is caught.
for dest in "$dest_dir"/*.sql; do
    name="$(basename "$dest")"
    if [[ "$name" == "01-init.sql" ]]; then
        continue  # the engine's own script, owned by the deployment
    fi
    if [[ ! -e "$src_dir/$name" ]]; then
        echo "WARNING: $name exists in $dest_dir but no longer exists in the sidecars submodule" >&2
        echo "         (renamed or removed upstream). Remove it manually if it is obsolete." >&2
    fi
done

echo
echo "Setup complete: $copied copied, $updated updated, $unchanged already identical."
echo
echo "Next steps:"
echo "  1. Add the sidecar service blocks to your docker-compose.yaml — follow the"
echo "     'Configuration and Docker Compose' example in the sidecars README"
echo "     (https://github.com/skywatch-bsky/osprey-sidecars#configuration-and-docker-compose)."
echo "     exact_dup_classifier has extra requirements; see its own README."
echo "  2. Add the fail-fast init override from"
echo "     https://github.com/skywatch-bsky/osprey-sidecars/blob/main/docs/deployment.md"
echo "     (docker-compose.override.yaml) so a failing init script stops the stack"
echo "     instead of booting half-initialized."
echo "  3. Bring the stack up and verify: see the 'Bring-up and verification' section"
echo "     in docs/deployment.md."
