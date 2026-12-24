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


def test_adhoc_qb_target_selects_instance():
    adhoc = _read('.github/workflows/AdHocIngestion.yml')
    for field in ('URL', 'USERNAME', 'PASSWORD'):
        expr = re.search(rf"VAR_QB_{field}: \$\{{\{{ (.+) \}}\}}", adhoc).group(1)
        # GitHub's &&/|| return operands like Python's and/or.
        expr = expr.replace('&&', 'and').replace('||', 'or')
        expr = re.sub(r"(?:inputs|secrets)\.(\w+)", r"\1", expr)

        def pick(target, category, adhoc_secret='adhoc'):
            return eval(expr, {
                'qb_target': target, 'qb_category': category,
                f'QB_{field}': 'primary', f'QB_{field}_ADHOC': adhoc_secret,
            })

        assert pick('auto', '顶级') == 'primary'
        assert pick('auto', '') == 'adhoc'
        assert pick('auto', '', adhoc_secret='') == 'primary'
        assert pick('primary', '') == 'primary'
        assert pick('adhoc', '顶级') == 'adhoc'


def test_primary_target_requires_full_credentials():
    # A missing primary credential would otherwise fall back to the adhoc one.
    adhoc = _read('.github/workflows/AdHocIngestion.yml')
    guard = re.search(r"HAS_PRIMARY: \$\{\{ (.+) \}\}", adhoc).group(1)
    for secret in ('QB_URL', 'QB_USERNAME', 'QB_PASSWORD'):
        assert f"secrets.{secret} != ''" in guard
