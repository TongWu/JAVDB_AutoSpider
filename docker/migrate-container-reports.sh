#!/bin/bash

# Copy both legacy runtime trees while the source container is stopped.
# Sources are preserved; cleanup removes only this attempt's copies.

set -euo pipefail

if [[ "$#" -gt 1 ]]; then
    echo "Usage: $0 [javdb-spider-container-name]"
    exit 64
fi

CONTAINER_NAME="${1:-javdb-spider}"
RUNTIME_ROOT=".docker-runtime"
STAGING_DIRECTORY=""
RESTORE_RUNNING=false
PUBLISHED=()
COMMITTED=false

run_privileged() {
    if [[ "$(id -u)" = "0" ]]; then
        "$@"
    else
        sudo "$@"
    fi
}

running_state() {
    docker container inspect --format '{{.State.Running}}' "$CONTAINER_NAME"
}

cleanup() {
    local status=$? destination
    trap - EXIT
    if [[ "$COMMITTED" != true ]]; then
        # Bash 3.2 treats an empty array as unset under nounset.
        for destination in ${PUBLISHED[@]+"${PUBLISHED[@]}"}; do
            run_privileged rm -rf -- "$destination" || status=1
        done
    fi
    if [[ -n "$STAGING_DIRECTORY" ]]; then
        run_privileged rm -rf -- "$STAGING_DIRECTORY" || status=1
    fi
    if [[ "$RESTORE_RUNNING" = true ]]; then
        if ! docker start "$CONTAINER_NAME" || [[ "$(running_state)" != true ]]; then
            echo "ERROR: could not restore source running state; recover with: docker start $CONTAINER_NAME" >&2
            status=1
        fi
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

if ! initial_state="$(running_state)"; then
    echo "ERROR: source container '$CONTAINER_NAME' does not exist or cannot be inspected."
    exit 1
fi
case "$initial_state" in
    true|false) ;;
    *) echo "ERROR: unknown source running state; refusing to copy."; exit 1 ;;
esac

# Even an empty new bind is a source, not a migration destination. Refuse
# ancestors/descendants too: publishing or failure cleanup could mutate it.
if [[ -L "$RUNTIME_ROOT" ]]; then
    echo "ERROR: runtime parent is a symlink; cannot exclude source overlap."
    exit 1
fi
if ! mounted_sources="$(docker container inspect --format '{{range .Mounts}}{{println .Source}}{{end}}' "$CONTAINER_NAME")"; then
    echo "ERROR: cannot inspect source mounts; refusing migration."
    exit 1
fi
runtime_path="$(pwd -P)/$RUNTIME_ROOT"
while IFS= read -r source; do
    [[ -n "$source" ]] || continue
    source="${source%/}"
    if [[ "$source" = "$runtime_path" || "$source" = "$runtime_path/"* || "$runtime_path" = "$source/"* ]]; then
        echo "ERROR: source mounts overlap migration destinations; refusing to copy onto the source."
        exit 1
    fi
done <<< "$mounted_sources"

# Like prepare-runtime-directories.sh, give the unmounted parent to the invoking
# operator (mode 0700) before the unprivileged checks and staging below: an
# earlier sudo install or Docker bind-source creation may have left it root-owned.
run_privileged install -d -o "$(id -u)" -g "$(id -g)" -m 0700 "$RUNTIME_ROOT"

for name in reports logs; do
    destination="$RUNTIME_ROOT/$name"
    if [[ -L "$destination" || ( -e "$destination" && ! -d "$destination" ) ]]; then
        echo "ERROR: destination '$destination' is not a plain directory."
        exit 1
    fi
    if [[ -d "$destination" ]]; then
        if ! entry="$(run_privileged find "$destination" -mindepth 1 -print -quit)"; then
            echo "ERROR: cannot inspect destination '$destination'."
            exit 1
        fi
        if [[ -n "$entry" ]]; then
            echo "ERROR: destination '$destination' is not empty; refusing to overwrite it."
            exit 1
        fi
    fi
done

# Keep staging on the destination filesystem so publishing uses rename, not copy.
STAGING_DIRECTORY="$(mktemp -d "$RUNTIME_ROOT/.migration.XXXXXX")"
mkdir "$STAGING_DIRECTORY/reports" "$STAGING_DIRECTORY/logs"

if [[ "$initial_state" = true ]]; then
    # Arm restoration before stop: even an interrupted/failed stop may have acted.
    RESTORE_RUNNING=true
    docker stop --time 60 "$CONTAINER_NAME"
fi
for name in reports logs; do
    if [[ "$(running_state)" != false ]]; then
        echo "ERROR: source is not stopped; refusing to copy a live runtime tree."
        exit 1
    fi
    # A file, not $(...): the copy must stay a direct child for signal cleanup.
    copy_errors="$STAGING_DIRECTORY/copy-errors"
    if docker cp "$CONTAINER_NAME:/app/$name/." "$STAGING_DIRECTORY/$name" 2> "$copy_errors"; then
        :
    elif [[ "$name" = reports ]] && grep -Fq \
        -e "Could not find the file /app/reports" \
        -e "No such container:path: $CONTAINER_NAME:/app/reports" "$copy_errors"; then
        # Pre-fix images never created /app/reports, so a source that never
        # ran a job has none. Only Docker's not-found answer is tolerated.
        echo "Source has no /app/reports; publishing an empty reports tree."
    else
        cat "$copy_errors" >&2
        echo "ERROR: cannot copy source '$CONTAINER_NAME:/app/$name'; destination was not changed."
        exit 1
    fi
    rm -f -- "$copy_errors"
done
if [[ "$(running_state)" != false ]]; then
    echo "ERROR: source restarted during migration; discarding copies."
    exit 1
fi

# Do not follow symlinks or repair special files. All inspection is privileged.
if ! unsupported="$(run_privileged find "$STAGING_DIRECTORY" ! -type d ! -type f -print -quit)"; then
    echo "ERROR: cannot validate staged runtime trees."
    exit 1
fi
if [[ -n "$unsupported" ]]; then
    echo "ERROR: unsupported runtime entry: $unsupported"
    exit 1
fi
run_privileged chown -R 10001:10001 "$STAGING_DIRECTORY/reports" "$STAGING_DIRECTORY/logs"
run_privileged find "$STAGING_DIRECTORY" -type d -exec chmod 0700 {} +
run_privileged find "$STAGING_DIRECTORY" -type f -exec chmod 0600 {} +

for name in reports logs; do
    destination="$RUNTIME_ROOT/$name"
    # rmdir refuses a destination populated since the initial preflight.
    if [[ -d "$destination" ]]; then
        run_privileged rmdir -- "$destination"
    fi
    PUBLISHED+=("$destination")
    run_privileged mv -- "$STAGING_DIRECTORY/$name" "$destination"
done
COMMITTED=true

# Restore before claiming success; EXIT retries and reports a failed restore.
if [[ "$RESTORE_RUNNING" = true ]]; then
    docker start "$CONTAINER_NAME"
    [[ "$(running_state)" = true ]]
    RESTORE_RUNNING=false
fi
echo "✓ Copied reports and logs before recreation; restored prior source running state."
echo "Cut over before further source writes, or stop the source and repeat into empty destinations."
