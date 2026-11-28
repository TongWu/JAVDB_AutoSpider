"""Deployment contract for durable, writable local reports.

Configured SQLite files and generated CSV artifacts live below
``/app/reports``. Each application workload needs its own writable mount for
that root: aggregating mounts across services could otherwise accept a
read-only mount or one that belongs only to an unrelated container.
"""

from __future__ import annotations

import ast
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKER_DIR = REPO_ROOT / "docker"
DOCKER_BUILD_SCRIPT = DOCKER_DIR / "docker-build.sh"
DOCKER_CONTAINER_MIGRATION_SCRIPT = DOCKER_DIR / "migrate-container-reports.sh"
DOCKER_RUNTIME_PREPARATION_SCRIPT = DOCKER_DIR / "prepare-runtime-directories.sh"
DOCKER_SMOKE_SCRIPT = DOCKER_DIR / "smoke-reports-persistence.py"
DOCKERIGNORE = REPO_ROOT / ".dockerignore"
DOCKERFILE_API = DOCKER_DIR / "Dockerfile.api"
DOCKER_HANDBOOK_EN = REPO_ROOT / "docs/handbook/en/self-hoster/docker-deploy.md"
DOCKER_HANDBOOK_ZH = REPO_ROOT / "docs/handbook/zh/self-hoster/docker-deploy.md"
BFR_EN = REPO_ROOT / "docs/design/BFR-046-Docker-Reports-Persistence/BFR-046-docker-reports-persistence.md"
BFR_ZH = REPO_ROOT / "docs/design/BFR-046-Docker-Reports-Persistence/BFR-046-docker-reports-persistence.zh.md"
EXPECTED_COMPOSE_FILES = frozenset(
    {"docker-compose.yml", "docker-compose.fullstack.yml"}
)
WORKLOAD_SERVICES = {
    "docker-compose.yml": frozenset({"javdb-spider"}),
    "docker-compose.fullstack.yml": frozenset({"api"}),
}
CANONICAL_REPORT_TARGETS = {
    "/app/reports/history.db",
    "/app/reports/reports.db",
    "/app/reports/operations.db",
    "/app/reports/DailyReport",
    "/app/reports/AdHoc",
}
CANONICAL_REPORTS_BIND_SOURCE = "../.docker-runtime/reports"


def _shipped_compose_files() -> tuple[Path, ...]:
    return tuple(
        sorted(
            {
                *DOCKER_DIR.glob("*compose*.yml"),
                *DOCKER_DIR.glob("*compose*.yaml"),
            }
        )
    )


def _service_mounts(service: dict) -> list[tuple[str | None, str, bool, bool]]:
    mounts = []
    for volume in service.get("volumes", []):
        if isinstance(volume, str):
            fields = volume.split(":")
            # The shipped Unix examples use source:target[:mode]. Docker's
            # omitted mode is writable; any explicit ``ro`` mode is not.
            if len(fields) == 3:
                target, mode = fields[-2:]
                writable = "ro" not in mode.split(",")
            else:
                target, writable = fields[-1], True
            source = fields[0] if len(fields) >= 2 else None
            mounts.append(
                (source, target, writable, bool(source and source.startswith((".", "/"))))
            )
        elif isinstance(volume, dict):
            target = volume.get("target")
            if target:
                mounts.append(
                    (
                        volume.get("source"),
                        target,
                        not volume.get("read_only", False),
                        volume.get("type") == "bind",
                    )
                )
    return mounts


def _workload_reports_violations(
    compose: dict, workload_services: frozenset[str]
) -> dict[str, str]:
    violations = {}
    for name in workload_services:
        service = compose["services"].get(name)
        if service is None:
            violations[name] = "missing workload service"
            continue
        mounts = _service_mounts(service)
        canonical_reports_mounts = [
            (source, writable, is_bind)
            for source, target, writable, is_bind in mounts
            if target == "/app/reports"
        ]
        if not any(
            source == CANONICAL_REPORTS_BIND_SOURCE and writable and is_bind
            for source, writable, is_bind in canonical_reports_mounts
        ):
            violations[name] = (
                "missing canonical writable bind /app/reports root mount; "
                f"found {canonical_reports_mounts}"
            )
    return violations


def _write_executable(path: Path, source: str) -> None:
    path.write_text(source, encoding="utf-8")
    path.chmod(0o755)


def _run_build_script(
    tmp_path: Path,
    *,
    stat_result: str,
    stat_overrides: dict[str, str] | None = None,
    project_files: dict[str, str] | None = None,
    project_modes: dict[str, int] | None = None,
    project_symlinks: dict[str, str] | None = None,
    project_fifos: tuple[str, ...] = (),
    sudo_find_failure: bool = False,
    process_uid: int = 501,
    private_stat_paths: frozenset[str] = frozenset(),
    start_container: bool = False,
    gnu_locale: bool = False,
    fresh: bool = False,
    runtime_parent_mode: int | None = None,
    container_mounts: list[tuple[str, str, str, bool]] | None = None,
    container_running: bool = True,
    docker_failure: str = "",
    late_container: bool = False,
) -> subprocess.CompletedProcess[str]:
    project = tmp_path / "project"
    script = project / "docker" / "docker-build.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(DOCKER_BUILD_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    script.chmod(0o755)
    (script.parent / "prepare-runtime-directories.sh").write_text(
        DOCKER_RUNTIME_PREPARATION_SCRIPT.read_text(encoding="utf-8"), encoding="utf-8"
    )
    if not fresh:
        for name in ("logs", "reports"):
            (project / ".docker-runtime" / name).mkdir(parents=True)
    if runtime_parent_mode is not None:
        runtime_root = project / ".docker-runtime"
        runtime_root.mkdir(exist_ok=True)
        runtime_root.chmod(runtime_parent_mode)
    (project / "config.py").write_text("# test config\n", encoding="utf-8")
    (project / ".env").write_text("# test env\n", encoding="utf-8")
    for relative_path, content in (project_files or {}).items():
        path = project / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for relative_path, target in (project_symlinks or {}).items():
        path = project / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    for relative_path in project_fifos:
        path = project / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(path)
    for relative_path, mode in (project_modes or {}).items():
        (project / relative_path).chmod(mode)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    compose_log = tmp_path / "compose.log"
    source = tmp_path / "legacy-source"
    source.mkdir()
    (source / "history.db").write_bytes(b"only database copy")
    (source / "job.log").write_bytes(b"only job log copy")
    state = {
        "mounts": None if container_mounts is None else [
            (kind, path.replace("{project}", str(project.resolve())), target, rw)
            for kind, path, target, rw in container_mounts
        ],
        "running": container_running,
        "failure": docker_failure,
        "late": late_container,
        "lookups": 0,
    }
    mounts_format = r'{{range .Mounts}}{{printf "%s\t%s\t%s\t%t\n" .Type .Source .Destination .RW}}{{end}}'
    state_path = tmp_path / "container-state.json"
    state_path.write_text(json.dumps(state))
    _write_executable(
        fake_bin / "docker",
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"state_path = pathlib.Path({str(state_path)!r})\n"
        f"log = pathlib.Path({str(tmp_path / 'docker.log')!r})\n"
        "args = sys.argv[1:]\n"
        "with log.open('a') as f: f.write(json.dumps(args) + '\\n')\n"
        "state = json.loads(state_path.read_text())\n"
        "if args == ['container', 'ls', '--all', '--filter', 'name=^/javdb-spider$', '--format', '{{.ID}}']:\n"
        "    if state['failure'] == 'lookup': sys.exit(1)\n"
        "    state['lookups'] += 1\n"
        "    state_path.write_text(json.dumps(state))\n"
        "    if state['mounts'] is not None and (not state['late'] or state['lookups'] > 1): print('0123456789ab')\n"
        "elif args[:3] == ['container', 'inspect', '--format'] and args[-1] == '0123456789ab':\n"
        "    if state['failure'] == 'inspect': sys.exit(1)\n"
        "    if state['failure'] == 'malformed': print('unknown'); sys.exit(0)\n"
        f"    assert args[3] == {mounts_format!r}, args\n"
        "    for kind, source, target, rw in state['mounts']: print(kind, source, target, str(rw).lower(), sep='\t')\n"
        "else: sys.exit(64)\n",
    )
    _write_executable(
        fake_bin / "docker-compose",
        "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$FAKE_COMPOSE_LOG\"\n",
    )
    _write_executable(
        fake_bin / "sudo",
        "#!/bin/sh\n"
        "[ \"$FAKE_PROCESS_UID\" != 0 ] || exit 127\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_SUDO_LOG\"\n"
        "if [ \"$1\" = find ] && [ \"${FAKE_SUDO_FIND_FAILURE:-0}\" = 1 ]; then\n"
        "  printf '%s\\n' 'find: runtime: Permission denied' >&2\n"
        "  exit 1\n"
        "fi\n"
        "export FAKE_PRIVILEGED_COMMAND=1\n"
        "exec \"$@\"\n",
    )
    _write_executable(
        fake_bin / "id",
        "#!/bin/sh\nif [ \"${1:-}\" = -g ]; then printf '%s\\n' \"$FAKE_PROCESS_GID\"; else printf '%s\\n' \"$FAKE_PROCESS_UID\"; fi\n",
    )
    _write_executable(
        fake_bin / "install",
        "#!/bin/sh\n"
        "[ \"$FAKE_PROCESS_UID\" = 0 ] || [ \"${FAKE_PRIVILEGED_COMMAND:-0}\" = 1 ] || exit 77\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_INSTALL_LOG\"\n"
        "[ \"$1\" = -d ] && [ \"$2\" = -o ] && [ \"$4\" = -g ] && [ \"$6\" = -m ] && [ \"$7\" = 0700 ] || exit 65\n"
        "shift 7\n"
        "for target in \"$@\"; do\n"
        "  if [ \"$target\" = .docker-runtime ]; then\n"
        "    mkdir -p \"$target\"; chmod 0700 \"$target\"; : > \"$FAKE_PARENT_PREPARED\"\n"
        "  else\n"
        "    if [ ! -f \"$FAKE_PARENT_PREPARED\" ]; then chmod 0700 .docker-runtime; fi\n"
        "    mkdir -p \"$target\"\n"
        "    if [ ! -f \"$FAKE_PARENT_PREPARED\" ]; then chmod 0555 .docker-runtime; fi\n"
        "  fi\n"
        "done\n",
    )
    _write_executable(
        fake_bin / "stat",
        "#!/bin/sh\n"
        "if [ \"$FAKE_GNU_LOCALE\" = 1 ] && [ \"$1\" = -f ]; then exit 1; fi\n"
        "[ \"$1\" = -f ] || [ \"$1\" = -c ] || exit 1\n"
        "stat_flag=$1\n"
        "stat_format=$2\n"
        "shift 2\n"
        "# Like real stat, print one line per operand, in operand order.\n"
        "for mount_path do\n"
        "  case \"|$FAKE_PRIVATE_STAT_PATHS|\" in\n"
        "    *\"|$mount_path|\")\n"
        "      if [ \"${FAKE_PRIVILEGED_COMMAND:-0}\" != 1 ]; then\n"
        "        printf '%s\\n' 'stat: private runtime: Permission denied' >&2\n"
        "        exit 1\n"
        "      fi\n"
        "      ;;\n"
        "  esac\n"
        "  case \"$mount_path\" in\n"
        + "".join(
            f"    {shlex.quote(path)}) metadata={shlex.quote(metadata)} ;;\n"
            for path, metadata in (stat_overrides or {}).items()
        )
        + f"    *) metadata={shlex.quote(stat_result)} ;;\n"
        + "  esac\n"
        "  if [ \"$FAKE_FRESH\" = 1 ] && [ ! -f \"$FAKE_INSTALL_LOG\" ]; then metadata=501:20:755; fi\n"
        "  case \"$stat_format\" in\n"
        "    *%p*|*%f*)\n"
        "      if [ -L \"$mount_path\" ]; then bits=40960;\n"
        "      elif [ -p \"$mount_path\" ]; then bits=4096;\n"
        "      elif [ -d \"$mount_path\" ]; then bits=16384;\n"
        "      elif [ -f \"$mount_path\" ]; then bits=32768;\n"
        "      else bits=0; fi\n"
        "      if [ \"$stat_flag\" = -c ]; then raw=$(printf '%x' \"$bits\");\n"
        "      else raw=$(printf '%o' \"$bits\"); fi\n"
        "      printf '%s:%s\\n' \"$metadata\" \"$raw\" ;;\n"
        "    *%HT*)\n"
        "      if [ -L \"$mount_path\" ]; then entry_type='Symbolic Link';\n"
        "      elif [ -p \"$mount_path\" ]; then entry_type=FIFO;\n"
        "      elif [ -d \"$mount_path\" ]; then entry_type=Directory;\n"
        "      elif [ -f \"$mount_path\" ]; then entry_type='Regular File';\n"
        "      else entry_type=Unknown; fi\n"
        "      printf '%s:%s\\n' \"$metadata\" \"$entry_type\"\n"
        "      ;;\n"
        "    *%F*)\n"
        "      if [ -L \"$mount_path\" ]; then entry_type='symbolic link';\n"
        "      elif [ -p \"$mount_path\" ]; then entry_type=fifo;\n"
        "      elif [ -d \"$mount_path\" ]; then entry_type=Verzeichnis;\n"
        "      elif [ -f \"$mount_path\" ]; then entry_type='reguläre Datei';\n"
        "      else entry_type=unknown; fi\n"
        "      printf '%s:%s\\n' \"$metadata\" \"$entry_type\"\n"
        "      ;;\n"
        "    *) printf '%s\\n' \"$metadata\" ;;\n"
        "  esac\n"
        "done\n"
        "exit 0\n",
    )
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "FAKE_COMPOSE_LOG": str(compose_log),
        "FAKE_SUDO_FIND_FAILURE": "1" if sudo_find_failure else "0",
        "FAKE_PROCESS_UID": str(process_uid),
        "FAKE_PROCESS_GID": "20",
        "FAKE_PRIVATE_STAT_PATHS": "|".join(sorted(private_stat_paths)),
        "FAKE_GNU_LOCALE": "1" if gnu_locale else "0",
        "FAKE_FRESH": "1" if fresh else "0",
        "FAKE_INSTALL_LOG": str(tmp_path / "install.log"),
        "FAKE_PARENT_PREPARED": str(tmp_path / "parent-prepared"),
        "FAKE_SUDO_LOG": str(tmp_path / "sudo.log"),
    }
    result = subprocess.run(
        ["bash", str(script)],
        cwd=project,
        input="y\n" if start_container else "n\n",
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    result.compose_log = compose_log  # type: ignore[attr-defined]
    return result


def _run_container_layer_migration(
    tmp_path: Path,
    *,
    source_files: dict[str, str],
    destination_files: dict[str, str] | None = None,
    container_exists: bool = True,
    process_uid: int = 501,
    include_sudo: bool = True,
    running: bool = False,
    fail_at: str = "",
    logs_destination_files: dict[str, str] | None = None,
    mounted_sources: tuple[str, ...] = (),
    runtime_root_symlink: bool = False,
    missing_sources: tuple[str, ...] = (),
    missing_source_message: str = "daemon",
) -> subprocess.CompletedProcess[str]:
    project = tmp_path / "project"
    script = project / "docker" / "migrate-container-reports.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(
        DOCKER_CONTAINER_MIGRATION_SCRIPT.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    script.chmod(0o755)

    if runtime_root_symlink:
        actual_runtime = tmp_path / "actual-runtime"
        actual_runtime.mkdir()
        (project / ".docker-runtime").symlink_to(actual_runtime, target_is_directory=True)

    container_reports = tmp_path / "container-reports"
    container_logs = tmp_path / "container-logs"
    (container_logs / "jobs").mkdir(parents=True)
    (container_logs / "jobs/job.log").write_text("preserved job history\n")
    (tmp_path / "running").write_text("true" if running else "false")
    for relative_path, content in source_files.items():
        path = container_reports / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    container_reports.mkdir(exist_ok=True)
    for kind in missing_sources:
        shutil.rmtree(tmp_path / f"container-{kind}")
    for relative_path, content in (destination_files or {}).items():
        path = project / ".docker-runtime/reports" / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for relative_path, content in (logs_destination_files or {}).items():
        path = project / ".docker-runtime/logs" / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    _write_executable(
        fake_bin / "docker",
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_DOCKER_LOG\"\n"
        "if [ \"$1\" = container ] && [ \"$2\" = inspect ]; then\n"
        "  [ \"$FAKE_CONTAINER_EXISTS\" = 1 ] || exit 1\n"
        "  if [ \"$4\" = '{{range .Mounts}}{{println .Source}}{{end}}' ]; then\n"
        "    [ \"$FAKE_FAIL_AT\" != inspect-mounts ] || exit 1\n"
        "    printf '%s\\n' \"$FAKE_MOUNTED_SOURCES\"; exit 0\n"
        "  fi\n"
        "  cat \"$FAKE_RUNNING\"\n"
        "  exit\n"
        "fi\n"
        "if [ \"$1\" = stop ]; then\n"
        "  [ \"$FAKE_FAIL_AT\" != stop ] || exit 1\n"
        "  [ \"$FAKE_FAIL_AT\" != stop-noop ] || exit 0\n"
        "  printf false > \"$FAKE_RUNNING\"; exit 0\n"
        "fi\n"
        "if [ \"$1\" = start ]; then\n"
        "  [ \"$FAKE_FAIL_AT\" != start ] || exit 1\n"
        "  printf true > \"$FAKE_RUNNING\"; exit 0\n"
        "fi\n"
        "if [ \"$1\" = cp ]; then\n"
        "  if [ \"$(cat \"$FAKE_RUNNING\")\" = true ]; then echo LIVE_COPY >&2; fi\n"
        "  case \"$2\" in\n"
        "    *:/app/reports/.) source=$FAKE_CONTAINER_REPORTS; kind=reports ;;\n"
        "    *:/app/logs/.) source=$FAKE_CONTAINER_LOGS; kind=logs ;;\n"
        "    *) exit 64 ;;\n"
        "  esac\n"
        "  if [ ! -d \"$source\" ]; then\n"
        "    # Current clients relay the daemon's 404 text; older ones wrapped it.\n"
        "    if [ \"$FAKE_MISSING_SOURCE_MESSAGE\" = client ]; then\n"
        "      echo \"Error: No such container:path: $2\" >&2\n"
        "    else\n"
        "      echo \"Error response from daemon: Could not find the file ${2#*:} in container ${2%%:*}\" >&2\n"
        "    fi\n"
        "    exit 1\n"
        "  fi\n"
        "  cp -R \"$source/.\" \"$3/\" || exit\n"
        "  if [ \"$FAKE_FAIL_AT\" = signal ]; then kill -TERM \"$PPID\"; exit 143; fi\n"
        "  [ \"$FAKE_FAIL_AT\" != \"$kind\" ]\n"
        "  exit\n"
        "fi\n"
        "exit 64\n",
    )
    _write_executable(
        fake_bin / "install",
        "#!/bin/sh\n"
        "[ \"$FAKE_PROCESS_UID\" = 0 ] || [ \"${FAKE_PRIVILEGED_COMMAND:-0}\" = 1 ] || exit 77\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(tmp_path / 'install.log'))}\n"
        "mode=\n"
        "while [ \"$#\" -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    -d) shift ;;\n"
        "    -m) mode=$2; shift 2 ;;\n"
        "    -o|-g) shift 2 ;;\n"
        "    *) mkdir -p \"$1\"; [ -z \"$mode\" ] || chmod \"$mode\" \"$1\"; shift ;;\n"
        "  esac\n"
        "done\n",
    )
    _write_executable(
        fake_bin / "mktemp",
        "#!/bin/sh\n"
        "# Model the ordinary operator's DAC even when pytest itself runs as root.\n"
        "template=\n"
        "for argument in \"$@\"; do template=$argument; done\n"
        "parent=$(dirname \"$template\")\n"
        "if [ \"$FAKE_PROCESS_UID\" != 0 ] && [ \"${FAKE_PRIVILEGED_COMMAND:-0}\" != 1 ] \\\n"
        "    && [ -z \"$(find \"$parent\" -maxdepth 0 -perm -200)\" ]; then\n"
        "  echo \"mktemp: failed to create directory via template '$template': Permission denied\" >&2\n"
        "  exit 1\n"
        "fi\n"
        f"exec {shlex.quote(shutil.which('mktemp'))} \"$@\"\n",
    )
    _write_executable(
        fake_bin / "chown", "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_CHOWN_LOG\"\n"
        "[ \"$FAKE_FAIL_AT\" != chown ]\n"
    )
    _write_executable(fake_bin / "id", "#!/bin/sh\nprintf '%s\\n' \"$FAKE_PROCESS_UID\"\n")
    _write_executable(
        fake_bin / "mv", "#!/bin/sh\n"
        "if [ \"$FAKE_FAIL_AT\" = publish-logs ] && [ \"$3\" = .docker-runtime/logs ]; then exit 1; fi\n"
        f"exec {shlex.quote(shutil.which('mv'))} \"$@\"\n",
    )
    if include_sudo:
        _write_executable(
            fake_bin / "sudo",
            "#!/bin/sh\nexport FAKE_PRIVILEGED_COMMAND=1\nexec \"$@\"\n",
        )
    else:
        _write_executable(fake_bin / "sudo", "#!/bin/sh\necho 'sudo unavailable' >&2\nexit 127\n")
    return subprocess.run(
        ["bash", str(script), "javdb-spider"],
        cwd=project,
        text=True,
        capture_output=True,
        env={
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_CONTAINER_REPORTS": str(container_reports),
            "FAKE_CONTAINER_LOGS": str(container_logs),
            "FAKE_CONTAINER_EXISTS": "1" if container_exists else "0",
            "FAKE_PROCESS_UID": str(process_uid),
            "FAKE_RUNNING": str(tmp_path / "running"),
            "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
            "FAKE_CHOWN_LOG": str(tmp_path / "chown.log"),
            "FAKE_FAIL_AT": fail_at,
            "FAKE_MISSING_SOURCE_MESSAGE": missing_source_message,
            "FAKE_MOUNTED_SOURCES": "\n".join(
                value.replace("{project}", str(project.resolve()))
                for value in mounted_sources
            ),
        },
        check=False,
    )


def _run_runtime_preparation(
    tmp_path: Path,
    *,
    runtime_parent_mode: int | None = None,
    symlinks: dict[str, Path] | None = None,
) -> subprocess.CompletedProcess[str]:
    project = tmp_path / "project"
    script = project / "docker" / "prepare-runtime-directories.sh"
    script.parent.mkdir(parents=True)
    script.write_text(
        DOCKER_RUNTIME_PREPARATION_SCRIPT.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    script.chmod(0o755)
    if runtime_parent_mode is not None:
        runtime_root = project / ".docker-runtime"
        runtime_root.mkdir()
        runtime_root.chmod(runtime_parent_mode)
    for relative_path, target in (symlinks or {}).items():
        link = project / relative_path
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "id",
        "#!/bin/sh\nif [ \"${1:-}\" = -g ]; then printf '20\\n'; else printf '501\\n'; fi\n",
    )
    _write_executable(
        fake_bin / "sudo", "#!/bin/sh\nexport FAKE_PRIVILEGED_COMMAND=1\nexec \"$@\"\n"
    )
    _write_executable(
        fake_bin / "install",
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {shlex.quote(str(tmp_path / 'install.log'))}\n"
        "[ \"$1\" = -d ] && [ \"$2\" = -o ] && [ \"$4\" = -g ] && [ \"$6\" = -m ] && [ \"$7\" = 0700 ] || exit 65\n"
        "shift 7\n"
        "for target in \"$@\"; do\n"
        "  if [ \"$target\" = .docker-runtime ]; then\n"
        "    mkdir -p \"$target\"; chmod 0700 \"$target\"; : > \"$FAKE_PARENT_PREPARED\"\n"
        "  else\n"
        "    if [ ! -f \"$FAKE_PARENT_PREPARED\" ]; then chmod 0700 .docker-runtime; fi\n"
        "    mkdir -p \"$target\"\n"
        "    if [ ! -f \"$FAKE_PARENT_PREPARED\" ]; then chmod 0555 .docker-runtime; fi\n"
        "  fi\n"
        "done\n",
    )
    return subprocess.run(
        ["bash", str(script)],
        cwd=project,
        text=True,
        capture_output=True,
        env={
            **os.environ,
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_PARENT_PREPARED": str(tmp_path / "parent-prepared"),
        },
        check=False,
    )


def test_compose_inventory_lists_every_shipped_example():
    """A new Compose example must opt into the workload persistence contract."""
    actual = {path.name for path in _shipped_compose_files()}
    assert actual == EXPECTED_COMPOSE_FILES
    assert set(WORKLOAD_SERVICES) == actual


def test_each_workload_service_persists_every_canonical_reports_destination():
    violations = {}
    for compose_path in _shipped_compose_files():
        compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        service_violations = _workload_reports_violations(
            compose, WORKLOAD_SERVICES[compose_path.name]
        )
        if service_violations:
            violations[compose_path.name] = service_violations

    assert not violations, (
        "Every application workload must have its own writable /app/reports "
        f"mount: {violations}"
    )


def test_configured_output_defaults_stay_below_the_persisted_reports_root():
    """The /app/reports bind covers the shipped defaults only while they stay below it."""
    tree = ast.parse((REPO_ROOT / "config.py.example").read_text(encoding="utf-8"))
    settings = {"HISTORY_DB_PATH", "REPORTS_DB_PATH", "OPERATIONS_DB_PATH", "DAILY_REPORT_DIR", "AD_HOC_DIR"}
    defaults = {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in settings
    }

    # Jobs and the API run with /app as their working directory.
    assert set(defaults) == settings
    assert {f"/app/{path}" for path in defaults.values()} == CANONICAL_REPORT_TARGETS


def test_every_shipped_root_build_context_excludes_runtime_data():
    """A root-context build must not send runtime databases or logs to Docker."""
    root_contexts = []
    for compose_path in _shipped_compose_files():
        compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        for service in compose["services"].values():
            build = service.get("build")
            if not isinstance(build, dict):
                continue
            context = (compose_path.parent / build.get("context", ".")).resolve()
            if context == REPO_ROOT:
                root_contexts.append(compose_path.name)

    assert set(root_contexts) == EXPECTED_COMPOSE_FILES
    ignore_patterns = DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
    assert "/.docker-runtime/" in ignore_patterns
    for runtime_path in (
        ".docker-runtime/reports/history.db",
        ".docker-runtime/logs/jobs/ingestion.log",
    ):
        assert f"/{runtime_path.split('/', 1)[0]}/" in ignore_patterns


@pytest.mark.parametrize(
    "reports_volume",
    [
        "../reports:/app/reports:ro",
        {
            "type": "bind",
            "source": "../reports",
            "target": "/app/reports",
            "read_only": True,
        },
    ],
)
def test_workload_contract_rejects_readonly_reports_mount(reports_volume):
    compose = {"services": {"javdb-spider": {"volumes": [reports_volume]}}}

    violations = _workload_reports_violations(compose, frozenset({"javdb-spider"}))

    assert "javdb-spider" in violations
    assert "writable" in violations["javdb-spider"]


def test_workload_contract_rejects_nonpersistent_tmpfs_reports_mount():
    compose = {
        "services": {
            "javdb-spider": {
                "volumes": [
                    {
                        "type": "tmpfs",
                        "target": "/app/reports",
                        "read_only": False,
                    }
                ]
            }
        }
    }

    violations = _workload_reports_violations(compose, frozenset({"javdb-spider"}))

    assert "javdb-spider" in violations
    assert "canonical writable bind" in violations["javdb-spider"]


def test_workload_contract_accepts_writable_long_syntax_bind_reports_mount():
    compose = {
        "services": {
            "javdb-spider": {
                "volumes": [
                    {
                        "type": "bind",
                        "source": CANONICAL_REPORTS_BIND_SOURCE,
                        "target": "/app/reports",
                        "read_only": False,
                    }
                ]
            }
        }
    }

    assert _workload_reports_violations(compose, frozenset({"javdb-spider"})) == {}


@pytest.mark.parametrize(
    "reports_volume",
    [
        "reports:/app/reports",
        "../reports:/app/reports",
        {
            "type": "bind",
            "source": "../reports",
            "target": "/app/reports",
            "read_only": False,
        },
    ],
)
def test_workload_contract_rejects_noncanonical_reports_volume(reports_volume):
    """Named volumes and alternate host paths cannot bypass the runtime-root gate."""
    compose = {"services": {"javdb-spider": {"volumes": [reports_volume]}}}

    violations = _workload_reports_violations(compose, frozenset({"javdb-spider"}))

    assert "javdb-spider" in violations
    assert "canonical writable bind" in violations["javdb-spider"]


def test_workload_contract_rejects_app_ancestor_bind_mount():
    """A broad /app bind hides image code and is not a reports-root mount."""
    compose = {
        "services": {
            "javdb-spider": {
                "volumes": [
                    {
                        "type": "bind",
                        "source": "../workspace",
                        "target": "/app",
                        "read_only": False,
                    }
                ]
            }
        }
    }

    violations = _workload_reports_violations(compose, frozenset({"javdb-spider"}))

    assert "javdb-spider" in violations
    assert "/app/reports" in violations["javdb-spider"]


def test_workload_contract_rejects_reports_mount_on_unrelated_service():
    compose = {
        "services": {
            "javdb-spider": {"volumes": ["../logs:/app/logs"]},
            "unrelated-sidecar": {"volumes": ["../reports:/app/reports"]},
        }
    }

    violations = _workload_reports_violations(compose, frozenset({"javdb-spider"}))

    assert "javdb-spider" in violations


def test_fullstack_api_uses_the_nonroot_api_image_and_spider_uid_gid():
    compose = yaml.safe_load(
        (DOCKER_DIR / "docker-compose.fullstack.yml").read_text(encoding="utf-8")
    )

    assert compose["services"]["api"]["build"]["dockerfile"] == "docker/Dockerfile.api"
    assert compose["services"]["api"]["user"] == "10001:10001"
    assert "USER spider" in DOCKERFILE_API.read_text(encoding="utf-8")


def test_fullstack_fresh_bind_sources_are_prepared_before_compose_can_create_them(
    tmp_path,
):
    """A fresh host creates UID 10001 runtime roots before Compose starts."""
    result = _run_runtime_preparation(tmp_path)
    compose = yaml.safe_load(
        (DOCKER_DIR / "docker-compose.fullstack.yml").read_text(encoding="utf-8")
    )
    project = tmp_path / "project"

    assert result.returncode == 0, result.stderr
    assert (project / ".docker-runtime/logs").is_dir()
    assert (project / ".docker-runtime/reports").is_dir()
    assert (tmp_path / "install.log").read_text().splitlines() == [
        "-d -o 501 -g 20 -m 0700 .docker-runtime",
        "-d -o 10001 -g 10001 -m 0700 .docker-runtime/logs .docker-runtime/reports",
    ]
    for volume in compose["services"]["api"]["volumes"][:2]:
        assert volume["type"] == "bind"
        assert volume["bind"]["create_host_path"] is False


def test_docker_build_fails_before_compose_for_unwritable_spider_mounts(tmp_path):
    """The setup path must stop, not merely warn, when UID 10001 cannot write."""
    result = _run_build_script(tmp_path, stat_result="501:20:755")

    assert result.returncode != 0
    assert (
        "sudo install -d -o 10001 -g 10001 -m 0700 "
        ".docker-runtime/logs .docker-runtime/reports"
    ) in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_docker_build_accepts_non_english_gnu_stat(tmp_path):
    """Numeric stat type bits accept valid trees even when %F is German."""
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", gnu_locale=True,
        project_files={".docker-runtime/reports/history.db": "database"},
        private_stat_paths=frozenset({".docker-runtime/reports/history.db"}),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.compose_log.exists()


@pytest.mark.parametrize("process_uid", [0, 501])
def test_docker_build_prepares_fresh_runtime_with_exact_identity(tmp_path, process_uid):
    """Fresh deployment must prepare spider ownership before validating it."""
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", fresh=True, process_uid=process_uid,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.compose_log.exists()
    assert (tmp_path / "install.log").read_text().splitlines() == [
        f"-d -o {process_uid} -g 20 -m 0700 .docker-runtime",
        "-d -o 10001 -g 10001 -m 0700 .docker-runtime/logs",
        "-d -o 10001 -g 10001 -m 0700 .docker-runtime/reports",
    ]


@pytest.mark.parametrize("preparation_path", ["direct", "build"])
def test_preparation_repairs_unwritable_parent_before_real_migration_staging(
    tmp_path, preparation_path
):
    """A modeled root-owned parent must permit real mktemp staging after either setup path."""
    if preparation_path == "direct":
        preparation = _run_runtime_preparation(tmp_path, runtime_parent_mode=0o555)
    else:
        preparation = _run_build_script(
            tmp_path,
            stat_result="10001:10001:700",
            fresh=True,
            runtime_parent_mode=0o555,
        )

    runtime_root = tmp_path / "project/.docker-runtime"
    assert preparation.returncode == 0, preparation.stdout + preparation.stderr

    migration = _run_container_layer_migration(
        tmp_path,
        source_files={"history.db": "database bytes\n"},
        running=True,
    )

    assert migration.returncode == 0, migration.stdout + migration.stderr
    assert runtime_root.stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "running").read_text() == "true"
    assert not list(runtime_root.glob(".migration.*"))


def test_docker_build_rejects_owner_write_without_directory_search(tmp_path):
    """Mode 0200 is insufficient: spider needs write and search on directories."""
    result = _run_build_script(tmp_path, stat_result="10001:10001:200")

    assert result.returncode != 0
    assert "owner read/write access on files and owner read/write/execute access" in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_docker_build_rejects_directory_without_owner_read(tmp_path):
    """Reports and logs enumerate directories, so a 0300 directory is insufficient."""
    result = _run_build_script(tmp_path, stat_result="10001:10001:300")

    assert result.returncode != 0
    assert "owner read/write/execute access for directories" in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_docker_build_accepts_directory_with_owner_read_write_execute(tmp_path):
    """The least-privilege positive control is an owner-only 0700 directory."""
    result = _run_build_script(tmp_path, stat_result="10001:10001:700")

    assert result.returncode == 0, result.stderr
    assert result.compose_log.read_text(encoding="utf-8") == "-f docker/docker-compose.yml build\n"


def test_docker_build_uses_dedicated_runtime_root_for_fresh_clone_reports(tmp_path):
    """Tracked reports content must not be the runtime bind mount or ownership gate."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:750",
        stat_overrides={"reports": "501:20:755"},
        project_files={
            "reports/history.db": "tracked database\n",
            "reports/DailyReport/2026/09/existing.csv": "tracked report\n",
        },
    )

    assert result.returncode == 0, result.stderr
    assert result.compose_log.read_text(encoding="utf-8") == "-f docker/docker-compose.yml build\n"
    assert ".docker-runtime/reports" in DOCKER_BUILD_SCRIPT.read_text(encoding="utf-8")
    compose = yaml.safe_load((DOCKER_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    runtime_binds = {
        volume["target"]: volume
        for volume in compose["services"]["javdb-spider"]["volumes"]
        if isinstance(volume, dict)
    }
    for name in ("logs", "reports"):
        # Short syntax would let Compose create a missing source as root.
        assert runtime_binds[f"/app/{name}"] == {
            "type": "bind",
            "source": f"../.docker-runtime/{name}",
            "target": f"/app/{name}",
            "bind": {"create_host_path": False},
        }


def test_docker_build_rejects_unwritable_existing_runtime_descendant(tmp_path):
    """The setup gate validates every existing runtime file and directory."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:750",
        stat_overrides={".docker-runtime/reports/history.db": "501:20:644"},
        project_files={
            ".docker-runtime/reports/history.db": "existing runtime database\n",
            ".docker-runtime/reports/DailyReport/2026/09/existing.csv": "report\n",
        },
    )

    assert result.returncode != 0
    assert ".docker-runtime/reports/history.db" in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_docker_build_propagates_privileged_runtime_traversal_failure(tmp_path):
    """A failed privileged walk must stop before Compose rather than false-green."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:750",
        project_files={".docker-runtime/reports/history.db": "database\n"},
        sudo_find_failure=True,
        process_uid=501,
    )

    assert result.returncode != 0
    assert "cannot traverse" in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_docker_build_reads_private_descendant_metadata_with_traversal_authority(
    tmp_path,
):
    """Valid UID 10001 descendants stay valid when only privileged stat can read them."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:750",
        stat_overrides={".docker-runtime/reports/history.db": "10001:10001:600"},
        project_files={".docker-runtime/reports/history.db": "database\n"},
        process_uid=501,
        private_stat_paths=frozenset({".docker-runtime/reports/history.db"}),
    )

    assert result.returncode == 0, result.stderr
    assert result.compose_log.read_text(encoding="utf-8") == "-f docker/docker-compose.yml build\n"


def test_docker_build_reads_runtime_metadata_in_one_privileged_walk_per_tree(tmp_path):
    """Privilege prompts must not grow with the number of runtime entries."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:700",
        project_files={
            ".docker-runtime/logs/jobs/first.log": "log\n",
            ".docker-runtime/logs/jobs/second.log": "log\n",
            ".docker-runtime/reports/history.db": "database\n",
            ".docker-runtime/reports/reports.db": "database\n",
            ".docker-runtime/reports/operations.db": "database\n",
            ".docker-runtime/reports/DailyReport/2026/09/report.csv": "report\n",
        },
        process_uid=501,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    privileged = [
        line.split(" ", 2)[:2]
        for line in (tmp_path / "sudo.log").read_text(encoding="utf-8").splitlines()
    ]
    assert [path for command, path in privileged if command == "find"] == [
        ".docker-runtime/logs",
        ".docker-runtime/reports",
    ]
    assert all(command in {"install", "find"} for command, _ in privileged), privileged


ODD_RUNTIME_ENTRY = ".docker-runtime/reports/odd name\nwith newline.csv"
PLAIN_RUNTIME_ENTRY = ".docker-runtime/reports/plain.db"


@pytest.mark.parametrize(
    "invalid_entry",
    [None, ODD_RUNTIME_ENTRY, PLAIN_RUNTIME_ENTRY],
    ids=["all-valid", "odd-name-invalid", "plain-name-invalid"],
)
def test_docker_build_keeps_runtime_names_with_spaces_and_newlines_intact(
    tmp_path, invalid_entry
):
    """A name with spaces or newlines cannot shift metadata onto another entry."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:700",
        stat_overrides={invalid_entry: "501:20:644"} if invalid_entry else None,
        project_files={ODD_RUNTIME_ENTRY: "report\n", PLAIN_RUNTIME_ENTRY: "database\n"},
    )

    if invalid_entry is None:
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.compose_log.exists()
    else:
        assert result.returncode != 0
        assert f"ERROR: {invalid_entry} is not a supported" in result.stdout
        assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_docker_build_rejects_real_write_only_existing_database(tmp_path):
    """SQLite files need real owner read and write access, not mode 0200."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:750",
        stat_overrides={".docker-runtime/reports/history.db": "10001:10001:200"},
        project_files={".docker-runtime/reports/history.db": "database\n"},
        project_modes={".docker-runtime/reports/history.db": 0o200},
    )

    assert result.returncode != 0
    assert ".docker-runtime/reports/history.db" in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("project_symlinks", "project_fifos", "expected_entry"),
    [
        ({".docker-runtime/reports/history.db": "missing-target"}, (), "history.db"),
        ({}, (".docker-runtime/reports/report.pipe",), "report.pipe"),
    ],
)
def test_docker_build_rejects_unsupported_runtime_entry_types(
    tmp_path, project_symlinks, project_fifos, expected_entry
):
    """The privileged walk must surface symlinks and FIFOs for explicit rejection."""
    result = _run_build_script(
        tmp_path,
        stat_result="10001:10001:700",
        project_symlinks=project_symlinks,
        project_fifos=project_fifos,
    )

    assert result.returncode != 0
    assert expected_entry in result.stdout
    assert not result.compose_log.exists(), result.compose_log.read_text(encoding="utf-8")


def test_container_layer_migration_copies_reports_before_recreate(tmp_path):
    result = _run_container_layer_migration(
        tmp_path,
        source_files={
            "history.db": "database bytes\n",
            "DailyReport/2026/09/report.csv": "report bytes\n",
        },
    )

    destination = tmp_path / "project/.docker-runtime/reports"
    assert result.returncode == 0, result.stderr
    assert (destination / "history.db").read_text(encoding="utf-8") == "database bytes\n"
    assert (destination / "DailyReport/2026/09/report.csv").read_text(encoding="utf-8") == "report bytes\n"
    assert (tmp_path / "container-reports/history.db").exists()


def test_container_layer_migration_runs_as_root_without_sudo_binary(tmp_path):
    """Root-managed hosts do not need an otherwise absent sudo executable."""
    result = _run_container_layer_migration(
        tmp_path,
        source_files={"history.db": "database bytes\n"},
        process_uid=0,
        include_sudo=False,
    )

    assert result.returncode == 0, result.stderr
    assert (
        tmp_path / "project/.docker-runtime/reports/history.db"
    ).read_text(encoding="utf-8") == "database bytes\n"


@pytest.mark.parametrize("running", [True, False])
def test_migration_quiesces_reports_and_logs_and_restores_prior_state(tmp_path, running):
    """Both trees are copied only while stopped and old API jobs stay readable."""
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"}, running=running,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LIVE_COPY" not in result.stderr
    assert (tmp_path / "running").read_text() == ("true" if running else "false")
    logs = tmp_path / "project/.docker-runtime/logs"
    assert (logs / "jobs/job.log").read_text() == "preserved job history\n"
    assert logs.stat().st_mode & 0o777 == 0o700
    assert (logs / "jobs").stat().st_mode & 0o777 == 0o700
    assert (logs / "jobs/job.log").stat().st_mode & 0o777 == 0o600
    calls = (tmp_path / "docker.log").read_text()
    if running:
        assert calls.index("stop ") < calls.index("cp ") < calls.index("start ")
    else:
        assert "stop " not in calls and "start " not in calls
    chown_args = shlex.split((tmp_path / "chown.log").read_text())
    assert chown_args[:2] == ["-R", "10001:10001"]
    assert len(chown_args) == 4
    assert chown_args[2].endswith("/reports")
    assert chown_args[3].endswith("/logs")
    assert (tmp_path / "container-logs/jobs/job.log").read_text() == "preserved job history\n"


@pytest.mark.parametrize("fail_at", ["stop", "stop-noop", "reports", "logs", "chown", "publish-logs", "signal", "start"])
def test_migration_failure_cleans_partial_destination_and_restores_source(tmp_path, fail_at):
    """A failed phase cannot report success or leave a partial published runtime."""
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"},
        running=True, fail_at=fail_at,
    )
    assert result.returncode != 0, result.stdout
    assert "LIVE_COPY" not in result.stderr
    assert (tmp_path / "container-reports/history.db").read_text() == "database bytes\n"
    if fail_at == "start":
        assert "restore" in result.stdout + result.stderr
    else:
        assert (tmp_path / "running").read_text() == "true"
        root = tmp_path / "project/.docker-runtime"
        assert not list(root.glob("**/history.db"))
        assert not list(root.glob("**/job.log"))


def test_migration_refuses_nonempty_logs_without_stopping_source(tmp_path):
    """Existing job history cannot be overwritten even when reports is empty."""
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"}, running=True,
        logs_destination_files={"jobs/existing.log": "keep me"},
    )
    assert result.returncode != 0
    assert (tmp_path / "project/.docker-runtime/logs/jobs/existing.log").read_text() == "keep me"
    assert "stop " not in (tmp_path / "docker.log").read_text()


@pytest.mark.parametrize(
    ("container_exists", "destination_files"),
    [
        (False, None),
        (True, {"already.db": "do not overwrite\n"}),
    ],
)
def test_container_layer_migration_requires_source_and_empty_destination(
    tmp_path, container_exists, destination_files
):
    result = _run_container_layer_migration(
        tmp_path,
        source_files={"history.db": "database bytes\n"},
        destination_files=destination_files,
        container_exists=container_exists,
    )

    assert result.returncode != 0
    if destination_files:
        assert (
            tmp_path / "project/.docker-runtime/reports/already.db"
        ).read_text(encoding="utf-8") == "do not overwrite\n"


def test_paired_docs_and_bfr_limit_acl_only_access_to_direct_compose():
    """The documented ACL boundary must match the scripted numeric-owner gate."""
    assert "ACL-only access is supported only for direct Docker Compose" in DOCKER_HANDBOOK_EN.read_text(encoding="utf-8")
    assert "仅限直接执行 Docker Compose" in DOCKER_HANDBOOK_ZH.read_text(encoding="utf-8")
    assert "ACL-only access" in BFR_EN.read_text(encoding="utf-8")
    assert "仅限直接执行 Docker Compose" in BFR_ZH.read_text(encoding="utf-8")


def test_paired_docs_and_bfr_document_pre_recreation_container_migration():
    for path in (DOCKER_HANDBOOK_EN, BFR_EN):
        content = path.read_text(encoding="utf-8")
        assert "migrate-container-reports.sh javdb-spider" in content
        assert "before recreating" in content
    for path in (DOCKER_HANDBOOK_ZH, BFR_ZH):
        content = path.read_text(encoding="utf-8")
        assert "migrate-container-reports.sh javdb-spider" in content
        assert "重建前" in content


@pytest.mark.parametrize("link", [
    ".docker-runtime", ".docker-runtime/logs", ".docker-runtime/reports",
])
def test_runtime_preparation_refuses_symlinked_paths_before_privileged_install(tmp_path, link):
    """install -d follows a symlink, so a privileged call would re-own its target."""
    victim = tmp_path / "victim"
    victim.mkdir()
    victim.chmod(0o755)

    result = _run_runtime_preparation(tmp_path, symlinks={link: victim})

    assert result.returncode != 0
    assert f"ERROR: {link} must be a real directory or absent" in result.stdout
    install_log = tmp_path / "install.log"
    installed = install_log.read_text(encoding="utf-8") if install_log.exists() else ""
    assert link not in installed.split()
    assert stat.S_IMODE(victim.stat().st_mode) == 0o755


def test_docker_build_refuses_a_symlinked_runtime_root_before_privileged_install(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    victim.chmod(0o755)

    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", fresh=True,
        project_symlinks={".docker-runtime": str(victim)},
    )

    assert result.returncode != 0
    assert "ERROR: .docker-runtime must be a real directory or absent" in result.stdout
    assert not (tmp_path / "install.log").exists()
    assert stat.S_IMODE(victim.stat().st_mode) == 0o755
    assert not result.compose_log.exists()


CUTOVER_STEPS = (
    "docker stop javdb-spider",
    "./docker/prepare-runtime-directories.sh",
    "./docker/migrate-container-reports.sh javdb-spider",
    "docker update --restart=no javdb-spider",
    "docker rename javdb-spider javdb-spider-pre-migration",
    "./docker/docker-build.sh",
)


@pytest.mark.parametrize("path", [DOCKER_HANDBOOK_EN, DOCKER_HANDBOOK_ZH], ids=["en", "zh"])
def test_paired_docs_give_a_runnable_cutover_after_container_migration(path):
    """A migrated source that keeps its name keeps tripping the upgrade guard,
    and rerunning the helper fails on the now non-empty destination."""
    content = path.read_text(encoding="utf-8")
    rename = content.index("docker rename javdb-spider javdb-spider-pre-migration")
    block = content[content.rindex("```bash", 0, rename):content.index("```", rename)]
    positions = [block.index(step) for step in CUTOVER_STEPS]
    assert positions == sorted(positions)


def test_docker_build_advertises_nonroot_python3_manual_command(tmp_path):
    """A successful setup must not invite root-owned report writes."""
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:750", start_container=True
    )

    assert result.returncode == 0, result.stderr
    assert (
        "docker exec -u spider javdb-spider python3 -m apps.cli.spider --use-proxy"
        in result.stdout
    )


NEW_REPORTS_BIND = ("bind", "{project}/.docker-runtime/reports", "/app/reports", True)
NEW_LOGS_BIND = ("bind", "{project}/.docker-runtime/logs", "/app/logs", True)
LEGACY_LOGS_BIND = ("bind", "{project}/logs", "/app/logs", True)


@pytest.mark.parametrize("running", [True, False])
@pytest.mark.parametrize("mounts", [
    [], [LEGACY_LOGS_BIND], [NEW_REPORTS_BIND, LEGACY_LOGS_BIND],
    [NEW_LOGS_BIND],
    [("bind", "{project}/reports", "/app/reports", True), NEW_LOGS_BIND],
    [("volume", "{project}/.docker-runtime/reports", "/app/reports", True), NEW_LOGS_BIND],
    [("bind", "{project}/.docker-runtime/reports", "/app/reports", False), NEW_LOGS_BIND],
    [NEW_REPORTS_BIND, NEW_LOGS_BIND, ("bind", "/old/db", "/app/reports/nested", True)],
])
@pytest.mark.parametrize("populated", [False, True])
def test_upgrade_guard_refuses_legacy_before_up_without_touching_source(
    tmp_path, running, mounts, populated,
):
    """Removing the guard would allow recreation of the only legacy copy."""
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", start_container=True,
        container_mounts=mounts, container_running=running,
        project_files={".docker-runtime/reports/prior.db": "stale copy"} if populated else None,
    )
    assert result.returncode != 0, result.stdout
    calls = result.compose_log.read_text() if result.compose_log.exists() else ""
    assert "up -d" not in calls
    assert "./docker/migrate-container-reports.sh javdb-spider" in result.stdout
    # After a successful migration the same guard must offer a runnable cutover.
    assert "docker stop javdb-spider" in result.stdout
    assert (
        "docker update --restart=no javdb-spider && "
        "docker rename javdb-spider javdb-spider-pre-migration"
    ) in result.stdout
    assert (tmp_path / "legacy-source/history.db").read_bytes() == b"only database copy"
    assert (tmp_path / "legacy-source/job.log").read_bytes() == b"only job log copy"
    assert json.loads((tmp_path / "container-state.json").read_text())["running"] is running
    assert all(json.loads(line)[:2] in (["container", "ls"], ["container", "inspect"])
               for line in (tmp_path / "docker.log").read_text().splitlines())


@pytest.mark.parametrize("mounts", [None, [NEW_REPORTS_BIND, NEW_LOGS_BIND]])
@pytest.mark.parametrize("running", [True, False])
def test_upgrade_guard_allows_fresh_or_exact_new_binds_without_copy(tmp_path, mounts, running):
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", fresh=True, start_container=True,
        container_mounts=mounts, container_running=running,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "up -d" in result.compose_log.read_text()
    log = tmp_path / "docker.log"
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    assert all(args[0] == "container" for args in calls)


@pytest.mark.parametrize("failure", ["lookup", "inspect", "malformed"])
def test_upgrade_guard_inspection_failure_cannot_be_treated_as_fresh(tmp_path, failure):
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", start_container=True,
        container_mounts=[NEW_REPORTS_BIND, NEW_LOGS_BIND], docker_failure=failure,
    )
    assert result.returncode != 0
    assert not result.compose_log.exists() or "up -d" not in result.compose_log.read_text()


def test_upgrade_guard_rechecks_after_build_before_up(tmp_path):
    result = _run_build_script(
        tmp_path, stat_result="10001:10001:700", start_container=True,
        container_mounts=[LEGACY_LOGS_BIND], late_container=True,
    )
    assert result.returncode != 0
    assert "build" in result.compose_log.read_text()
    assert "up -d" not in result.compose_log.read_text()


@pytest.mark.parametrize("mounted_sources", [
    ("{project}/.docker-runtime/reports",),
    ("{project}/.docker-runtime/logs",),
    ("{project}/.docker-runtime",),
    ("{project}",),
    ("{project}/.docker-runtime/reports/nested",),
])
@pytest.mark.parametrize("running", [True, False])
def test_migration_refuses_source_overlapping_new_destination_before_copy(
    tmp_path, mounted_sources, running,
):
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"},
        running=running, mounted_sources=mounted_sources,
    )
    assert result.returncode != 0
    assert "overlap" in result.stdout
    calls = (tmp_path / "docker.log").read_text()
    assert "stop " not in calls and "cp " not in calls and "start " not in calls
    assert (tmp_path / "running").read_text() == ("true" if running else "false")
    assert (tmp_path / "container-reports/history.db").read_text() == "database bytes\n"


def test_migration_mount_inspection_failure_preserves_source(tmp_path):
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"},
        running=True, fail_at="inspect-mounts",
    )
    assert result.returncode != 0
    assert "stop " not in (tmp_path / "docker.log").read_text()
    assert (tmp_path / "running").read_text() == "true"


@pytest.mark.parametrize("running", [True, False])
def test_migration_refuses_symlink_runtime_parent_before_copy(tmp_path, running):
    """A runtime alias must not bypass the source/destination overlap check."""
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"},
        running=running, runtime_root_symlink=True,
        mounted_sources=(str(tmp_path / "actual-runtime/reports"),),
    )
    assert result.returncode != 0
    calls = (tmp_path / "docker.log").read_text()
    assert "stop " not in calls and "cp " not in calls
    assert (tmp_path / "running").read_text() == ("true" if running else "false")
    assert not list((tmp_path / "actual-runtime").iterdir())


@pytest.mark.parametrize("fail_at", ["reports", "logs", "chown", "publish-logs", "signal"])
def test_migration_failure_keeps_stopped_legacy_source_stopped(tmp_path, fail_at):
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"},
        running=False, fail_at=fail_at,
    )
    assert result.returncode != 0
    assert (tmp_path / "running").read_text() == "false"
    calls = (tmp_path / "docker.log").read_text()
    assert "stop " not in calls and "start " not in calls
    assert (tmp_path / "container-reports/history.db").read_text() == "database bytes\n"
    assert (tmp_path / "container-logs/jobs/job.log").read_text() == "preserved job history\n"
    assert not list((tmp_path / "project/.docker-runtime").glob("**/history.db"))
    assert not list((tmp_path / "project/.docker-runtime").glob("**/job.log"))


def test_migration_repairs_root_owned_runtime_parent_before_staging(tmp_path):
    """A parent left root-owned by sudo install or Docker must not block staging."""
    runtime_root = tmp_path / "project/.docker-runtime"
    runtime_root.mkdir(parents=True)
    runtime_root.chmod(0o555)  # The ordinary operator cannot write a root:root 0755 parent.

    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"}, running=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert runtime_root.stat().st_mode & 0o777 == 0o700
    assert (runtime_root / "reports/history.db").read_text() == "database bytes\n"
    assert (tmp_path / "running").read_text() == "true"
    assert not list(runtime_root.glob(".migration.*"))


@pytest.mark.parametrize("message_style", ["daemon", "client"])
@pytest.mark.parametrize("running", [True, False])
def test_migration_treats_missing_legacy_reports_root_as_empty(
    tmp_path, message_style, running
):
    """A pre-fix image never created /app/reports; an unused source has only logs."""
    result = _run_container_layer_migration(
        tmp_path, source_files={}, running=running,
        missing_sources=("reports",), missing_source_message=message_style,
    )

    runtime_root = tmp_path / "project/.docker-runtime"
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no /app/reports" in result.stdout
    assert (runtime_root / "reports").is_dir()
    assert not list((runtime_root / "reports").iterdir())
    assert (runtime_root / "reports").stat().st_mode & 0o777 == 0o700
    assert (runtime_root / "logs/jobs/job.log").read_text() == "preserved job history\n"
    assert (tmp_path / "running").read_text() == ("true" if running else "false")
    assert not list(runtime_root.glob(".migration.*"))


def test_migration_still_fails_when_legacy_logs_root_is_missing(tmp_path):
    """Only an absent reports root is empty; other copy failures stay fatal."""
    result = _run_container_layer_migration(
        tmp_path, source_files={"history.db": "database bytes\n"}, running=True,
        missing_sources=("logs",),
    )

    runtime_root = tmp_path / "project/.docker-runtime"
    assert result.returncode != 0
    assert "Could not find the file /app/logs" in result.stderr
    assert (tmp_path / "running").read_text() == "true"
    assert not (runtime_root / "reports").exists()
    assert not list(runtime_root.glob(".migration.*"))


@pytest.mark.parametrize("cleanup_failure", ["nonzero-exit", "missing-command"])
def test_smoke_cleanup_failure_does_not_mask_the_smoke_error(tmp_path, cleanup_failure):
    """A failed scratch removal warns with the resource prefix and keeps the smoke error."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _write_executable(
        fake_bin / "docker",
        "#!/bin/sh\n[ \"$1\" = version ] && exit 0\necho 'fake build failure' >&2\nexit 42\n",
    )
    if cleanup_failure == "nonzero-exit":
        for name in ("rm", "sudo"):
            _write_executable(fake_bin / name, "#!/bin/sh\necho 'fake cleanup failure' >&2\nexit 1\n")

    # Only the fakes are on PATH, so an absent rm/sudo raises OSError.
    result = subprocess.run(
        [sys.executable, str(DOCKER_SMOKE_SCRIPT)],
        text=True,
        capture_output=True,
        env={**os.environ, "PATH": str(fake_bin)},
        check=False,
    )

    assert result.returncode != 0
    assert (
        "WARNING: Disposable Docker cleanup failed; inspect resources with prefix bfr046-"
        in result.stderr
    )
    final_error = result.stderr.rstrip().splitlines()[-1]
    assert final_error.startswith(
        "subprocess.CalledProcessError: Command '('docker', 'build'"
    ), final_error
    assert final_error.endswith("returned non-zero exit status 42."), final_error


FRESH_START_COMPOSE_UP = {
    "docs/handbook/en/self-hoster/docker-deploy.md": "docker-compose -f docker/docker-compose.yml up -d",
    "docs/handbook/zh/self-hoster/docker-deploy.md": "docker-compose -f docker/docker-compose.yml up -d",
    "docs/handbook/en/self-hoster/web-ui-deploy.md": "docker compose -f docker/docker-compose.fullstack.yml up -d --build",
    "docs/handbook/zh/self-hoster/web-ui-deploy.md": "docker compose -f docker/docker-compose.fullstack.yml up -d --build",
    "docs/handbook/en/developer/smoke-checklist.md": "docker compose -f docker/docker-compose.fullstack.yml up -d --build",
    "docs/handbook/zh/developer/smoke-checklist.md": "docker compose -f docker/docker-compose.fullstack.yml up -d --build",
}


NEW_DEPLOYMENT_ONLY = {"en": "New deployments only", "zh": "仅适用于全新部署"}


@pytest.mark.parametrize(("relative_path", "compose_up"), sorted(FRESH_START_COMPOSE_UP.items()))
def test_fresh_start_docs_run_uid_aware_preparation_before_compose_up(relative_path, compose_up):
    """Documented first starts work on root hosts without sudo and never let Compose create binds.

    They are marked new-deployment-only before any Compose command, because an
    existing deployment must migrate and cut over before Compose recreates it.
    """
    content = (REPO_ROOT / relative_path).read_text(encoding="utf-8")
    first_up = content.index(compose_up)
    first_compose = min(
        index
        for index in (content.find("docker-compose -f"), content.find("docker compose -f"))
        if index >= 0
    )

    assert "./docker/prepare-runtime-directories.sh" in content[:first_up]
    assert "sudo install" not in content[:first_up]
    assert NEW_DEPLOYMENT_ONLY[Path(relative_path).parts[2]] in content[:first_compose]
