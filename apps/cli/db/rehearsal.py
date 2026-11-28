"""Capture and rehearse D1 backups in a dedicated disposable account."""
import argparse
import os
from pathlib import Path

from javdb.storage.d1_rehearsal import (
    capture, cleanup, read_json, rehearse, require_confirmed_apply, validate_policy,
)
from javdb.storage.d1_rehearsal_transport import D1Transport


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('capture', 'rehearse', 'cleanup'):
        command = commands.add_parser(name)
        command.add_argument('--policy', required=True, type=Path)
        command.add_argument('--wrangler', default='wrangler', help='Installed, operator-approved Wrangler executable')
        if name == 'capture':
            command.add_argument('--allow-source-export', action='store_true',
                                 help='Acknowledge separately approved source read/export and its locking effect')
        if name in ('capture', 'rehearse'):
            command.add_argument('--output', required=True, type=Path, help='New private directory outside Git')
        if name == 'rehearse':
            command.add_argument('--bundle', required=True, type=Path)
        if name == 'cleanup':
            command.add_argument('--manifest', required=True, type=Path)
        if name in ('rehearse', 'cleanup'):
            command.add_argument('--apply', action='store_true', help='Allow target mutations; default is local-only preview')
            command.add_argument('--confirm-account', help='Must exactly match rehearsal_account_id when applying')
    args = parser.parse_args(argv)
    try:
        policy = read_json(args.policy)
        validate_policy(policy)
        if args.command in ('rehearse', 'cleanup'):
            if not args.apply:
                if args.command == 'rehearse':
                    result = rehearse(policy, args.bundle, None, args.output)
                    failed = sum(c['status'] == 'failed' for c in result['backup_checks'])
                    details = f"3 databases; backup checks failed: {failed}"
                else:
                    result = cleanup(policy, args.manifest, None)
                    failed = 0
                    details = f"cleanup after: {result['cleanup_after']}"
                print(f"{args.command}: preview; account: {policy['rehearsal_account_id']}; {details}; "
                      'local inputs only, remote identity and restore unverified; no artifacts written')
                return 1 if failed else 0
            require_confirmed_apply(policy, args.apply, args.confirm_account)
        source_token = os.environ.get('D1_CAPTURE_TOKEN')
        target_token = os.environ.get('D1_REHEARSAL_TOKEN')
        if source_token and target_token and source_token == target_token:
            raise ValueError('Capture and rehearsal credentials must differ')
        if args.command == 'capture':
            if not args.allow_source_export:
                raise ValueError('Source export acknowledgment required')
            backend = D1Transport(policy['source_account_id'], source_token, args.wrangler)
            result = capture(policy, backend, args.output)
            status = result['status']
            artifact = args.output / 'bundle.json'
        else:
            backend = D1Transport(policy['rehearsal_account_id'], target_token, args.wrangler)
            if args.command == 'rehearse':
                result = rehearse(policy, args.bundle, backend, args.output,
                                  apply=args.apply, confirm_account=args.confirm_account)
                status = result['status']
                artifact = args.output / 'manifest.json'
            else:
                result = cleanup(policy, args.manifest, backend, apply=args.apply,
                                 confirm_account=args.confirm_account)
                status = result['cleanup_status']
                artifact = args.manifest
        print(f'{args.command}: {status}; evidence: {artifact}')
        if 'checks' in result:
            failed = sum(c['status'] == 'failed' for c in result['checks'])
            print(f"Checks: {len(result['checks'])}; failed: {failed}; "
                  f"cross-database atomicity: unverifiable; cleanup after: {result['cleanup_after']}")
        return 0 if status in ('captured', 'passed', 'preview', 'deleted') else 1
    except Exception as exc:
        # Do not print provider bodies, SQL text, token-bearing subprocess errors or tracebacks.
        print(f'{args.command}: rejected ({type(exc).__name__}); inspect policy, inputs and protected evidence')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
