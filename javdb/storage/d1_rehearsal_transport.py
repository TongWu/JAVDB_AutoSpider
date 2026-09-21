"""D1 REST + isolated official Wrangler transport, with no application config."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

import requests

from javdb.storage.d1_rehearsal import identifier
from javdb.storage.d1_rehearsal_evidence import inspect_database


class D1Transport:
    def __init__(self, account_id, token, wrangler='wrangler'):
        self.account_id = identifier(account_id, account=True)
        if not isinstance(token, str) or not token.strip():
            raise ValueError('Explicit D1 credential required')
        self._token = token
        self.wrangler = shutil.which(wrangler)
        if not self.wrangler:
            raise ValueError('Installed Wrangler executable required')
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({'Authorization': 'Bearer ' + token})
        self.base = f'https://api.cloudflare.com/client/v4/accounts/{self.account_id}/d1/database'

    def _request(self, method, suffix='', payload=None):
        response = self.session.request(method, self.base + suffix, json=payload,
                                        timeout=30, allow_redirects=False)
        response.raise_for_status()
        body = response.json()
        if body.get('success') is not True or 'result' not in body:
            raise RuntimeError('D1 request failed')
        return body['result']

    def metadata(self, database_id):
        return self._request('GET', '/' + identifier(database_id))

    def create(self, name):
        return self._request('POST', payload={'name': name})

    def delete(self, database_id):
        return self._request('DELETE', '/' + identifier(database_id))

    def query(self, database_id, sql):
        result = self._request('POST', '/' + identifier(database_id) + '/query', {'sql': sql})
        if (not isinstance(result, list) or len(result) != 1 or
                result[0].get('success') is not True or not isinstance(result[0].get('results'), list)):
            raise RuntimeError('D1 query failed')
        return result[0]['results']

    def inspect(self, database_id):
        return inspect_database(lambda sql: self.query(database_id, sql))

    def _wrangler(self, database_id, verb, flag, path):
        database_id = identifier(database_id)
        with tempfile.TemporaryDirectory(prefix='javdb-rehearsal-') as directory:
            config = Path(directory) / 'wrangler.json'
            config.write_text(json.dumps({
                'name': 'javdb-rehearsal', 'account_id': self.account_id,
                'd1_databases': [{'binding': 'DB', 'database_name': database_id, 'database_id': database_id}],
            }))
            config.chmod(0o600)
            # No inherited config, dotenv, OAuth login, proxies, NODE_OPTIONS or CF bindings.
            env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': directory,
                   'XDG_CONFIG_HOME': directory, 'CLOUDFLARE_ACCOUNT_ID': self.account_id,
                   'CLOUDFLARE_API_TOKEN': self._token, 'CI': 'true', 'WRANGLER_SEND_METRICS': 'false'}
            args = [self.wrangler, 'd1', verb, 'DB', '--remote', '--config', str(config),
                    flag, str(Path(path).resolve())]
            args.append('--yes' if verb == 'execute' else '--skip-confirmation')
            result = subprocess.run(args, cwd=directory, env=env, timeout=900,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if result.returncode:
                raise RuntimeError('Wrangler command failed')

    def export_sql(self, database_id, path):
        self._wrangler(database_id, 'export', '--output', path)

    def import_sql(self, database_id, path):
        self._wrangler(database_id, 'execute', '--file', path)
