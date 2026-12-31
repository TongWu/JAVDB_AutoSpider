"""ADR-065 guard: every workflow that uses the proxy pool can load the roster.

Once the ``PROXY_POOL_JSON`` secret is deleted, a config step without
``--proxy-pool`` or without the coordinator settings silently produces an empty
pool, and the run goes out without a proxy.
"""

import glob
import os

import yaml

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_GENERATOR = "apps.cli.ops.config_generator"

# required: the job is useless without proxies. optional: jobs that must still
# run while the coordinator is down, and runs that do not need the pool.
MODES = {
    "AdHocIngestion.yml": "required",
    "BackfillTorrentQuality.yml": "${{ inputs.no_proxy && 'optional' || 'required' }}",
    "CFBypassProbe.yml": "required",
    "DailyIngestion.yml": "required",
    "IndexProbe.yml": "${{ inputs.proxy_spider && 'required' || 'optional' }}",
    "Migration.yml": (
        "${{ ((inputs.backfill_actors && !inputs.no_proxy)"
        " || (inputs.align_inventory_history && !inputs.align_no_proxy)"
        " || (inputs.backfill_metadata && !inputs.backfill_metadata_no_proxy))"
        " && 'required' || 'optional' }}"
    ),
    "ProxyLoginProbe.yml": "required",
    "ProxyUnban.yml": "${{ inputs.all && 'required' || 'optional' }}",
    "SiteContractSentinel.yml": "required",
    "SubscriptionMonitor.yml": "${{ env.INPUT_PROXY_SPIDER == 'true' && 'required' || 'optional' }}",
    "TestIngestion.yml": "required",
    "QBFileFilter.yml": "optional",
    "RollbackD1.yml": "optional",
    "StaleSessionCleanup.yml": "optional",
}
COORDINATOR_ENV = {
    "VAR_PROXY_COORDINATOR_URL": "${{ vars.PROXY_COORDINATOR_URL }}",
    "VAR_PROXY_COORDINATOR_TOKEN": "${{ secrets.PROXY_COORDINATOR_TOKEN }}",
}


def _config_steps():
    """Yield ``(workflow_file, env, command line)`` for every config step."""
    for path in sorted(glob.glob(os.path.join(PROJECT_ROOT, ".github", "workflows", "*.yml"))):
        with open(path, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        for job in doc["jobs"].values():
            for step in job.get("steps") or []:
                for line in (step.get("run") or "").splitlines():
                    if f"python3 -m {CONFIG_GENERATOR}" in line:
                        yield os.path.basename(path), step.get("env") or {}, line


def test_steps_with_a_proxy_pool_can_load_the_roster():
    pool_steps = [s for s in _config_steps() if "VAR_PROXY_POOL_JSON" in s[1]]
    assert {name for name, _, _ in pool_steps} == set(MODES)
    assert len(pool_steps) == len(MODES) + 1, "QBFileFilter has two config steps"
    for name, env, line in pool_steps:
        assert f"--proxy-pool {MODES[name]}" in line, name
        for key, value in COORDINATOR_ENV.items():
            assert env.get(key) == value, f"{name}: {key}"


def test_steps_without_a_proxy_pool_do_not_load_the_roster():
    other = [s for s in _config_steps() if "VAR_PROXY_POOL_JSON" not in s[1]]
    assert other
    for name, _, line in other:
        assert "--proxy-pool" not in line, name


def test_a_paused_pipeline_skips_its_config():
    """A mask equal to "true" would make GitHub drop the ``paused`` job output."""
    for name in ("AdHocIngestion.yml", "DailyIngestion.yml"):
        with open(os.path.join(PROJECT_ROOT, ".github", "workflows", name), encoding="utf-8") as fh:
            steps = yaml.safe_load(fh)["jobs"]["setup"]["steps"]
        first = next(i for i, s in enumerate(steps) if CONFIG_GENERATOR in (s.get("run") or ""))
        assert len(steps[first:]) == 3, "generate, encrypt, upload"
        for step in steps[first:]:
            assert step.get("if") == "steps.pause_gate.outputs.paused != 'true'", (name, step["name"])
