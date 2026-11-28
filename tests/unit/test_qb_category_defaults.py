"""Every default qB category agrees with the action's intent (BFR-052 #29).

Daily ingestion uses 'Daily Ingestion', ad hoc uses 'Ad Hoc'. A drifting
fallback makes one step (file filter, PikPak bridge) silently scan
a category the uploader never used.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DAILY, ADHOC = 'Daily Ingestion', 'Ad Hoc'


def _read(rel):
    return (ROOT / rel).read_text(encoding='utf-8')


def test_code_fallbacks_match_intent():
    pattern = re.compile(r"""cfg\(\s*['"](TORRENT_CATEGORY(?:_ADHOC)?)['"]\s*,\s*['"]([^'"]*)['"]""")
    found = []
    for path in list((ROOT / 'javdb').rglob('*.py')) + list((ROOT / 'apps').rglob('*.py')):
        if 'legacy' in path.parts:
            continue
        for key, default in pattern.findall(path.read_text(encoding='utf-8')):
            found.append((str(path.relative_to(ROOT)), key, default))
    assert found
    for path, key, default in found:
        assert default == (ADHOC if key.endswith('_ADHOC') else DAILY), (path, key, default)


def test_config_example_and_generator_match_intent():
    example = _read('config.py.example')
    assert f"TORRENT_CATEGORY = '{DAILY}'" in example
    assert f"TORRENT_CATEGORY_ADHOC = '{ADHOC}'" in example
    gen = _read('javdb/infra/config_generator.py')
    assert f"('TORRENT_CATEGORY', 'TORRENT_CATEGORY', get_env, '{DAILY}'" in gen
    assert f"('TORRENT_CATEGORY_ADHOC', 'TORRENT_CATEGORY_ADHOC', get_env, '{ADHOC}'" in gen


def test_reconcile_scans_every_category_by_default():
    # BFR-052 #30: reconcile has no category default; it scans all of qB.
    from javdb.ops.reconcile.models import ReconcileOptions
    assert tuple(ReconcileOptions().categories) == (None,)


def test_workflow_fallbacks_match_intent():
    daily = _read('.github/workflows/DailyIngestion.yml')
    assert f"vars.TORRENT_CATEGORY || '{DAILY}'" in daily
    assert not re.search(r"vars\.TORRENT_CATEGORY \|\| '(?!Daily Ingestion')", daily)
    adhoc = _read('.github/workflows/AdHocIngestion.yml')
    assert f"vars.TORRENT_CATEGORY_ADHOC || '{ADHOC}'" in adhoc
