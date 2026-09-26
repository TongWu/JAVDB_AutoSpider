#!/usr/bin/env python3
"""Disposable BFR-046 persistence and stopped/running WAL migration probes.

Run from any directory. Requires Docker/Compose and sudo for host ownership repair
unless run as root. Builds Dockerfile.api unless --image supplies an existing API
image. Only uniquely named disposable containers and a temporary tree are touched.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid


REPO = Path(__file__).resolve().parents[1]
WRITE = """
import os, pathlib, sqlite3
assert (os.getuid(), os.getgid()) == (10001, 10001)
root = pathlib.Path('/app/reports')
for name in ('history.db', 'reports.db', 'operations.db'):
    with sqlite3.connect(root / name) as db:
        db.execute('CREATE TABLE sentinel(value TEXT)')
        db.execute("INSERT INTO sentinel VALUES ('persistent')")
for name in ('DailyReport/2026/09/probe.csv', 'AdHoc/2026/09/probe.csv'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('persistent')
logs = pathlib.Path('/app/logs/jobs')
logs.mkdir(parents=True, exist_ok=True)
(logs / 'probe.log').write_text('persistent')
"""
READ = """
import os, pathlib, sqlite3
assert (os.getuid(), os.getgid()) == (10001, 10001)
root = pathlib.Path('/app/reports')
for name in ('history.db', 'reports.db', 'operations.db'):
    with sqlite3.connect(root / name) as db:
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute("SELECT count(*) FROM sentinel WHERE value='persistent'").fetchone()[0] > 0
        db.execute("INSERT INTO sentinel VALUES ('after-recreate')")
for name in ('DailyReport/2026/09/probe.csv', 'AdHoc/2026/09/probe.csv'):
    assert (root / name).read_text() == 'persistent'
assert pathlib.Path('/app/logs/jobs/probe.log').read_text() == 'persistent'
with pathlib.Path('/app/logs/jobs/probe.log').open('a') as log:
    log.write('after-recreate')
print('PASS: UID/GID 10001, SQLite integrity/read/write, CSV and job history')
"""
WAL_WRITER = """
import os, pathlib, signal, sqlite3, time
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
root = pathlib.Path('/app/reports')
root.mkdir(parents=True, exist_ok=True)
connections = []
for name in ('history.db', 'reports.db', 'operations.db'):
    db = sqlite3.connect(root / name)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA wal_autocheckpoint=0')
    db.execute('CREATE TABLE IF NOT EXISTS sentinel(value TEXT)')
    connections.append(db)
for name in ('DailyReport/2026/09/probe.csv', 'AdHoc/2026/09/probe.csv'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('persistent')
logs = pathlib.Path('/app/logs/jobs')
logs.mkdir(parents=True, exist_ok=True)
(logs / 'probe.log').write_text('persistent')
while True:
    for db in connections:
        db.execute("INSERT INTO sentinel VALUES ('persistent')")
        db.commit()
    print('READY', flush=True)
    time.sleep(.2)
"""


def run(*args: str, cwd: Path | None = None, timeout: int = 120,
        env: dict[str, str] | None = None) -> str:
    """Run a checked command and retain its output in the smoke transcript."""
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True, timeout=timeout, env=env)
    if result.stdout:
        print(result.stdout, end="", flush=True)
    if result.stderr:
        print(result.stderr, end="", flush=True)
    result.check_returncode()
    return result.stdout


def main() -> None:
    """Validate real image identity, persistence, and both migration state branches."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", help="Existing Dockerfile.api image; otherwise build a disposable tag")
    args = parser.parse_args()
    run("docker", "version", "--format", "{{.Server.Version}}", timeout=20)
    token = "bfr046-" + uuid.uuid4().hex[:12]
    image = args.image or token + ":smoke"
    containers: list[str] = []
    built_image = False
    smoke_failed = False
    with tempfile.TemporaryDirectory(prefix=token + "-") as directory:
        scratch = Path(directory).resolve()
        try:
            if not args.image:
                run("docker", "build", "-f", str(REPO / "docker/Dockerfile.api"),
                    "-t", image, str(REPO), timeout=1800)
                built_image = True

            # Normalize the shipped contracts in an isolated clone of their paths.
            (scratch / "docker").mkdir()
            (scratch / ".env").write_text("")
            compose_env = {**os.environ, **dict.fromkeys(
                ("API_SECRET_KEY", "SECRETS_ENCRYPTION_KEY", "ADMIN_USERNAME", "ADMIN_PASSWORD"),
                "disposable-smoke-only",
            )}

            def create_host_path(mount: dict) -> object:
                """Return the create_host_path value Compose reports for a bind."""
                return (mount.get("bind") or {}).get("create_host_path")

            # Releases before compose-go v2.10.0 omit false; later ones omit the
            # default true. Learn how this release reports an opted-out bind.
            probe = scratch / "docker" / "bind-probe.yml"
            probe.write_text("services:\n  probe:\n    image: bind-probe\n    volumes:\n"
                             "      - ./created:/created\n"
                             "      - {type: bind, source: ./refused, target: /refused,"
                             " bind: {create_host_path: false}}\n")
            probe_binds = {
                mount["target"]: create_host_path(mount)
                for mount in json.loads(run("docker", "compose", "-f", str(probe), "config",
                                            "--format", "json"))["services"]["probe"]["volumes"]
            }
            assert probe_binds["/created"] != probe_binds["/refused"], probe_binds
            for filename, service in (("docker-compose.yml", "javdb-spider"),
                                      ("docker-compose.fullstack.yml", "api")):
                compose = scratch / "docker" / filename
                compose.write_bytes((REPO / "docker" / filename).read_bytes())
                config = json.loads(run("docker", "compose", "-f", str(compose),
                                        "--env-file", str(scratch / ".env"),
                                        "config", "--format", "json", env=compose_env))
                mounts = config["services"][service]["volumes"]
                for name in ("reports", "logs"):
                    mount = next(m for m in mounts if m["target"] == "/app/" + name)
                    assert mount["type"] == "bind" and not mount.get("read_only", False)
                    # Compose must not create a missing runtime source as root.
                    assert create_host_path(mount) == probe_binds["/refused"], mount
                    assert Path(mount["source"]) == scratch / ".docker-runtime" / name

            def mounted_probe(root: Path, code: str) -> None:
                name = token + "-probe"
                containers.append(name)
                run("docker", "create", "--name", name, "--no-healthcheck",
                    "--mount", f"type=bind,src={root}/reports,dst=/app/reports",
                    "--mount", f"type=bind,src={root}/logs,dst=/app/logs",
                    "--entrypoint", "python3", image, "-c", code)
                run("docker", "start", "-a", name)
                assert run("docker", "inspect", "--format", "{{.State.ExitCode}}", name).strip() == "0"
                run("docker", "rm", name)
                containers.remove(name)

            fresh = scratch / "fresh"
            fresh.mkdir()
            run("bash", str(REPO / "docker/prepare-runtime-directories.sh"), cwd=fresh)
            mounted_probe(fresh / ".docker-runtime", WRITE)
            mounted_probe(fresh / ".docker-runtime", READ)
            print("PASS: disposable write/remove/recreate/read", flush=True)

            for running in (True, False):
                source = token + ("-running" if running else "-stopped")
                containers.append(source)
                legacy_logs = scratch / (source + "-legacy-logs")
                legacy_logs.mkdir()
                run("docker", "run", "-d", "--name", source, "--no-healthcheck",
                    "--mount", f"type=bind,src={legacy_logs},dst=/app/logs",
                    "--user", "0:0", "--entrypoint", "python3", image, "-c", WAL_WRITER)
                deadline = time.monotonic() + 30
                while "READY" not in run("docker", "logs", source):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("WAL writer did not become ready")
                    time.sleep(.5)
                run("docker", "exec", source, "python3", "-c",
                    "from pathlib import Path; assert all((Path('/app/reports')/(n+'.db-wal')).stat().st_size > 0 for n in ('history','reports','operations'))")
                if not running:
                    run("docker", "stop", "--time", "10", source)
                migration = scratch / source
                migration.mkdir()
                run("bash", str(REPO / "docker/migrate-container-reports.sh"), source,
                    cwd=migration, timeout=180)
                assert run("docker", "inspect", "--format", "{{.State.Running}}", source).strip() == str(running).lower()
                mounted_probe(migration / ".docker-runtime", READ)
                run("docker", "cp", source + ":/app/logs/jobs/probe.log", str(migration / "source-job.log"))
                assert (migration / "source-job.log").read_text() == "persistent"
                print(f"PASS: WAL migration, prior running={running}, source preserved", flush=True)
        except BaseException:
            smoke_failed = True
            raise
        finally:
            cleanup_failed = False
            for name in containers:
                result = subprocess.run(["docker", "rm", "-f", name], check=False)
                cleanup_failed |= result.returncode != 0
            if built_image:
                result = subprocess.run(["docker", "image", "rm", image], check=False)
                cleanup_failed |= result.returncode != 0
            # Only this newly allocated tree can contain UID 10001 private data.
            command = ["rm", "-rf", "--", str(scratch)]
            try:
                result = subprocess.run(command if os.getuid() == 0 else ["sudo", *command], check=False)
                cleanup_failed |= result.returncode != 0
            except OSError as error:  # For example, sudo is not installed.
                print(error, file=sys.stderr, flush=True)
                cleanup_failed = True
            if cleanup_failed:
                message = f"Disposable Docker cleanup failed; inspect resources with prefix {token}"
                if not smoke_failed:
                    raise RuntimeError(message)
                # Report the leak without masking the smoke failure in flight.
                print(f"WARNING: {message}", file=sys.stderr, flush=True)
    print("PASS: all BFR-046 disposable Docker probes", flush=True)


if __name__ == "__main__":
    main()
