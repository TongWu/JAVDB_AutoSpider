"""Startup tests must not strand FastAPI's already registered dependencies."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap


def test_auth_startup_tests_restore_registered_dependencies(tmp_path):
    root = Path(__file__).resolve().parents[2]
    probe = tmp_path / 'test_auth_identity_probe.py'
    probe.write_text(textwrap.dedent('''\
        import importlib
        import sys
        from apps.api.infra import auth
        from apps.api.services.runtime import app
        from tests.api_route_helpers import iter_effective_routes

        original = auth
        namespace = dict(vars(auth))
        state_name = 'apps.api.infra._auth_runtime_state'
        state = sys.modules.get(state_name)
        state_namespace = dict(vars(state)) if state is not None else None

        def test_identity():
            current = importlib.import_module('apps.api.infra.auth')
            from apps.api.infra import auth as parent_binding
            assert current is original
            assert parent_binding is original
            assert vars(original) == namespace
            assert sys.modules.get(state_name) is state
            if state is not None:
                assert vars(state) == state_namespace
            def verify(dep):
                if getattr(dep.call, '__name__', '') == '_require_auth':
                    assert dep.call is current._require_auth
                for child in dep.dependencies:
                    verify(child)
            for route in iter_effective_routes(app):
                if getattr(route, 'path', '') == '/api/config/consumers':
                    verify(route.dependant)
        '''))
    env = {**os.environ, 'PYTHONPATH': str(root)}
    result = subprocess.run(
        [sys.executable, '-m', 'pytest', '-q',
         'tests/unit/test_api_auth_security.py',
         'tests/unit/test_auth_config_fallback.py', str(probe)],
        cwd=root, env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
