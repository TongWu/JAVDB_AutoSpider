#!/bin/bash

# ============================================================
# JAVDB AutoSpider Docker Build & Deploy Script
# ============================================================
# Quick deployment script for Docker setup
# ============================================================

set -e

echo "=========================================="
echo "JAVDB AutoSpider Docker Setup"
echo "=========================================="
echo ""

# ============================================================
# Check if Docker is installed
# ============================================================
if ! command -v docker &> /dev/null; then
    echo "ERROR: Docker is not installed!"
    echo "Please install Docker first: https://docs.docker.com/get-docker/"
    exit 1
fi

if ! command -v docker-compose &> /dev/null; then
    echo "ERROR: Docker Compose is not installed!"
    echo "Please install Docker Compose first: https://docs.docker.com/compose/install/"
    exit 1
fi

echo "✓ Docker is installed"
echo "✓ Docker Compose is installed"
echo ""

# Get the project root directory (parent of docker directory)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Change to project root directory
cd "$PROJECT_ROOT"

# ============================================================
# Create necessary directories
# ============================================================
SPIDER_UID=10001
SPIDER_GID=10001
RUNTIME_ROOT=".docker-runtime"
LOGS_MOUNT="$RUNTIME_ROOT/logs"
REPORTS_MOUNT="$RUNTIME_ROOT/reports"
OPERATOR_UID="$(id -u)"
OPERATOR_GID="$(id -g)"

run_privileged() {
    if [[ "$(id -u)" = "0" ]]; then
        "$@"
    else
        sudo "$@"
    fi
}

detect_stat_format() {
    local bsd_pattern='^([0-9]+):([0-9]+):([0-7]+):([0-7]+)$'
    local gnu_pattern='^([0-9]+):([0-9]+):([0-7]+):([0-9a-fA-F]+)$'

    # BSD and GNU stat use different format flags. Detect the flavor once and
    # accept only the numeric owner:group:mode:type shape, so an unsupported
    # flag cannot false-green; the privileged walk must match the same shape.
    # GNU %f is hexadecimal st_mode; %F is localized human-readable prose.
    if [[ "$(stat -f '%u:%g:%Lp:%p' . 2>/dev/null || true)" =~ $bsd_pattern ]]; then
        STAT_FORMAT=(-f '%u:%g:%Lp:%p')
        STAT_PATTERN="$bsd_pattern"
        STAT_TYPE_BASE=8
    elif [[ "$(stat -c '%u:%g:%a:%f' . 2>/dev/null || true)" =~ $gnu_pattern ]]; then
        STAT_FORMAT=(-c '%u:%g:%a:%f')
        STAT_PATTERN="$gnu_pattern"
        STAT_TYPE_BASE=16
    else
        echo "ERROR: stat cannot report numeric owner, group, mode, and file type."
        return 1
    fi
}

is_spider_writable_metadata() {
    local metadata="$1"
    local owner group mode entry_type required_mode

    [[ "$metadata" =~ $STAT_PATTERN ]] || return 1
    owner="${BASH_REMATCH[1]}"
    group="${BASH_REMATCH[2]}"
    mode="${BASH_REMATCH[3]}"
    entry_type=$(( ${STAT_TYPE_BASE}#${BASH_REMATCH[4]} & 0170000 ))
    case "$entry_type" in
        16384) required_mode=0700 ;; # S_IFDIR
        32768) required_mode=0600 ;; # S_IFREG
        *) return 1 ;;
    esac
    [[ "$owner" = "$SPIDER_UID" && "$group" = "$SPIDER_GID" ]] \
        && (( (8#$mode & required_mode) == required_mode ))
}

require_real_directory_or_missing() {
    # install -d follows a symlink and would re-own and re-mode its target.
    if [[ -L "$1" || ( -e "$1" && ! -d "$1" ) ]]; then
        echo "ERROR: $1 must be a real directory or absent, not a symlink or another file type; refusing privileged preparation."
        exit 1
    fi
}

privileged_find() {
    run_privileged find "$@"
}

validate_spider_writable_tree() {
    local mount_path="$1"
    local records_file record entry metadata
    local -a batch=()
    # Each find batch prints its names as NUL-terminated records plus an empty
    # record, then one numeric stat line per name in the same order.
    # shellcheck disable=SC2016 # Expanded by the privileged sh, not here.
    local stat_batch='flag=$1 format=$2; shift 2; printf "%s\0" "$@" "" && exec stat "$flag" "$format" "$@"'

    records_file="$(mktemp "${TMPDIR:-/tmp}/javdb-runtime-entries.XXXXXX")" || {
        echo "ERROR: cannot create a temporary file for runtime validation."
        return 1
    }
    # One privileged walk per tree reads all metadata with traversal authority:
    # an operator need not be able to search a valid private runtime tree, and
    # sudo is not re-entered for each entry.
    if ! privileged_find "$mount_path" -exec sh -c "$stat_batch" sh "${STAT_FORMAT[@]}" {} + \
        > "$records_file"; then
        echo "ERROR: cannot traverse $mount_path to validate every runtime entry."
        rm -f "$records_file"
        return 1
    fi

    # The loop only reads this list; failure cleanup occurs after its last read.
    # shellcheck disable=SC2094
    while IFS= read -r -d '' record; do
        if [[ -n "$record" ]]; then
            batch+=("$record")
            continue
        fi
        for entry in "${batch[@]}"; do
            if ! IFS= read -r metadata || ! is_spider_writable_metadata "$metadata"; then
                echo "ERROR: $entry is not a supported spider-owned runtime entry with owner read/write access for files and owner read/write/execute access for directories."
                rm -f "$records_file"
                return 1
            fi
        done
        batch=()
    done < "$records_file"
    rm -f "$records_file"
}

guard_container_upgrade() {
    local container_id mounts kind source target writable extra
    local reports=0 logs=0 unsafe=false

    # A failed inspect is not evidence of a fresh install. Include stopped
    # containers: their writable layers are just as vulnerable to recreation.
    if ! container_id="$(docker container ls --all --filter 'name=^/javdb-spider$' --format '{{.ID}}')"; then
        echo "ERROR: cannot list containers; refusing automatic recreation."
        return 1
    fi
    [[ -n "$container_id" ]] || return 0
    if [[ ! "$container_id" =~ ^[a-f0-9]+$ ]] \
        || ! mounts="$(docker container inspect --format '{{range .Mounts}}{{printf "%s\t%s\t%s\t%t\n" .Type .Source .Destination .RW}}{{end}}' "$container_id")"; then
        echo "ERROR: cannot inspect the existing container; refusing automatic recreation."
        return 1
    fi
    while IFS=$'\t' read -r kind source target writable extra; do
        case "$target" in
            /app/reports)
                reports=$((reports + 1))
                [[ "$kind" = bind && "$source" = "$PROJECT_ROOT/.docker-runtime/reports" && "$writable" = true ]] || unsafe=true
                ;;
            /app/logs)
                logs=$((logs + 1))
                [[ "$kind" = bind && "$source" = "$PROJECT_ROOT/.docker-runtime/logs" && "$writable" = true ]] || unsafe=true
                ;;
            /app/reports/*|/app/logs/*) unsafe=true ;;
        esac
        [[ -n "$kind" && -n "$source" && "$target" = /* && "$writable" =~ ^(true|false)$ && -z "$extra" ]] || unsafe=true
    done <<< "$mounts"
    if [[ "$reports" = 1 && "$logs" = 1 && "$unsafe" = false ]]; then
        return 0
    fi
    echo "ERROR: legacy or unverified reports/logs layout; refusing automatic recreation of javdb-spider."
    echo "The source container and its running state have not been changed."
    echo "From this repository root, keep the source stopped from migration through cutover:"
    echo "  docker stop javdb-spider"
    echo "  ./docker/prepare-runtime-directories.sh && ./docker/migrate-container-reports.sh javdb-spider"
    echo "The helper refuses non-empty or source-overlapping destinations; do not bypass that refusal."
    echo "Skip it only if it already succeeded while the source stayed stopped. Then keep the old"
    echo "container as a rollback copy under another name, and rerun this script to start the new one:"
    echo "  docker update --restart=no javdb-spider && docker rename javdb-spider javdb-spider-pre-migration"
    echo "  ./docker/docker-build.sh"
    echo "See docs/handbook/en/self-hoster/docker-deploy.md for exclusive-access migration and cutover."
    return 1
}

guard_container_upgrade

echo "Creating necessary directories..."
# Existing leaves are never installed over; symlinked ones fail validation below.
require_real_directory_or_missing "$RUNTIME_ROOT"
run_privileged install -d -o "$OPERATOR_UID" -g "$OPERATOR_GID" -m 0700 \
    "$RUNTIME_ROOT"
for mount_path in "$LOGS_MOUNT" "$REPORTS_MOUNT"; do
    if [[ ! -e "$mount_path" && ! -L "$mount_path" ]]; then
        run_privileged install -d -o "$SPIDER_UID" -g "$SPIDER_GID" -m 0700 "$mount_path"
    fi
done
if ! detect_stat_format \
    || ! validate_spider_writable_tree "$LOGS_MOUNT" \
    || ! validate_spider_writable_tree "$REPORTS_MOUNT"; then
    echo "ERROR: .docker-runtime logs and reports must contain only supported spider-owned files/directories with owner read/write access on files and owner read/write/execute access on directories."
    echo "Remediation for a new runtime root: sudo install -d -o $(id -u) -g $(id -g) -m 0700 .docker-runtime; sudo install -d -o 10001 -g 10001 -m 0700 .docker-runtime/logs .docker-runtime/reports"
    echo "For existing runtime data, repair ownership and least-privilege modes:"
    echo "  sudo chown -R 10001:10001 .docker-runtime/logs .docker-runtime/reports"
    echo "  sudo find .docker-runtime/logs .docker-runtime/reports -type d -exec chmod 0700 {} +"
    echo "  sudo find .docker-runtime/logs .docker-runtime/reports -type f -exec chmod 0600 {} +"
    exit 1
fi
echo "✓ Runtime directories and existing entries are writable by spider (UID/GID 10001)"
echo ""

# ============================================================
# Check for config.py
# ============================================================
if [ ! -f "config.py" ]; then
    echo "WARNING: config.py not found!"
    echo ""
    if [ -f "config.py.example" ]; then
        echo "Would you like to copy config.py.example to config.py? (y/n)"
        read -r response
        if [[ "$response" =~ ^[Yy]$ ]]; then
            cp config.py.example config.py
            echo "✓ Copied config.py.example to config.py"
            echo ""
            echo "IMPORTANT: Please edit config.py with your configuration before running!"
            echo "Edit config.py now? (y/n)"
            read -r edit_response
            if [[ "$edit_response" =~ ^[Yy]$ ]]; then
                ${EDITOR:-nano} config.py
            fi
        else
            echo "Please create config.py manually before proceeding"
            exit 1
        fi
    else
        echo "ERROR: config.py.example not found!"
        exit 1
    fi
else
    echo "✓ config.py found"
fi
echo ""

# ============================================================
# Check for .env file
# ============================================================
if [ ! -f ".env" ]; then
    echo "WARNING: .env file not found!"
    echo ""
    if [ -f ".env.example" ]; then
        echo "Would you like to copy .env.example to .env? (y/n)"
        read -r response
        if [[ "$response" =~ ^[Yy]$ ]]; then
            cp .env.example .env
            echo "✓ Copied .env.example to .env"
            echo ""
            echo "You can edit .env for Docker/cron schedules and (if needed) API secrets"
            echo "Edit .env now? (y/n)"
            read -r edit_response
            if [[ "$edit_response" =~ ^[Yy]$ ]]; then
                ${EDITOR:-nano} .env
            fi
        else
            echo "Creating default .env file..."
            cp .env.example .env
            echo "✓ Created default .env"
        fi
    else
        echo "WARNING: .env.example not found, creating minimal .env"
        cat > .env << 'EOF'
CRON_SPIDER=0 3 * * *
SPIDER_COMMAND=cd /app && /usr/local/bin/python -m apps.cli.spider --use-proxy >> /var/log/cron.log 2>&1
ENABLE_SPIDER=true
ENABLE_PIPELINE=false
ENABLE_QBTORRENT=false
ENABLE_PIKPAK=false
EOF
        echo "✓ Created minimal .env"
    fi
else
    echo "✓ .env file found"
fi
echo ""

# ============================================================
# Build Docker image
# ============================================================
echo "=========================================="
echo "Building Docker Image"
echo "=========================================="
echo ""
docker-compose -f docker/docker-compose.yml build

echo ""
echo "✓ Docker image built successfully"
echo ""

# ============================================================
# Ask to start container
# ============================================================
echo "=========================================="
echo "Build Complete!"
echo "=========================================="
echo ""
echo "Would you like to start the container now? (y/n)"
read -r start_response

if [[ "$start_response" =~ ^[Yy]$ ]]; then
    echo ""
    echo "Starting container..."
    # Recheck after the build and interactive prompt, immediately before up.
    guard_container_upgrade
    docker-compose -f docker/docker-compose.yml up -d
    echo ""
    echo "✓ Container started successfully!"
    echo ""
    echo "=========================================="
    echo "Quick Commands"
    echo "=========================================="
    echo "View logs:           docker-compose -f docker/docker-compose.yml logs -f"
    echo "View cron logs:      docker exec javdb-spider tail -f /var/log/cron.log"
    echo "Stop container:      docker-compose -f docker/docker-compose.yml down"
    echo "Restart container:   docker-compose -f docker/docker-compose.yml restart"
    echo "Run script manually: docker exec -u spider javdb-spider python3 -m apps.cli.spider --use-proxy"
    echo "=========================================="
else
    echo ""
    echo "To start the container later, run:"
    echo "  ./docker/docker-build.sh"
fi

echo ""
echo "Setup complete!"
echo ""
