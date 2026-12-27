""" manages the API keys of the server

    python -m cmplServer.manageKeys add NAME [--expires 2027-03-31] [--maxOpenProblems 3] [--maxRequestsPerDay 500]
                                             [--maxRunTime 300]
    python -m cmplServer.manageKeys list
    python -m cmplServer.manageKeys disable|enable|remove NAME

    The key is shown only once by 'add', the key file contains only its hash. The server takes over changes without
    a restart. """

import argparse
import datetime
import os
import sys

import yaml

from .apiKeys import ApiKey, hashKey, newKey
from .config import DEFAULTS, confDir


def read(path):
    if not os.path.isfile(path):
        return []
    with open(path, encoding='utf-8') as f:
        return yaml.safe_load(f) or []


def write(path, entries):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    mode, owner = 0o600, None
    if os.path.exists(path):            # the server may read the file by its group
        s = os.stat(path)
        mode, owner = s.st_mode & 0o777, (s.st_uid, s.st_gid)
    tmp = path + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
        yaml.safe_dump(entries, f, sort_keys=False, allow_unicode=True)
    if owner and os.geteuid() == 0:
        os.chown(tmp, *owner)
    os.chmod(tmp, mode)
    os.replace(tmp, path)               # the server never reads a half written file


def main():
    parser = argparse.ArgumentParser(prog='manageKeys', description='manages the API keys of the CMPL server')
    parser.add_argument('--keyFile', default=os.path.join(confDir(), 'apiKeys.yml'))
    sub = parser.add_subparsers(dest='command', required=True)
    add = sub.add_parser('add', help='creates a key')
    add.add_argument('name')
    add.add_argument('--expires', type=datetime.date.fromisoformat, help='last valid day, e.g. 2027-03-31')
    for option in ('maxOpenProblems', 'maxRequestsPerDay', 'maxRunTime'):
        add.add_argument('--' + option, type=int)
    sub.add_parser('list', help='lists all keys')
    for command in ('disable', 'enable', 'remove'):
        sub.add_parser(command).add_argument('name')
    args = parser.parse_args()

    entries = read(args.keyFile)
    if args.command == 'list':
        for e in entries:
            k = ApiKey(e, DEFAULTS)
            state = 'valid' if k.isValid() else 'disabled' if k.disabled else 'expired'
            limits = ' '.join(f'{f}: {e[f]}' for f in ('maxOpenProblems', 'maxRequestsPerDay', 'maxRunTime') if f in e)
            print(f'{k.name:25} {state:9} expires: {str(k.expires or "-"):11} {limits}')
        return

    entry = next((e for e in entries if e.get('name') == args.name), None)
    if args.command == 'add':
        if entry:
            sys.exit(f'api key {args.name} exists already')
        key = newKey()
        entry = {'name': args.name, 'hash': hashKey(key)}
        for option in ('expires', 'maxOpenProblems', 'maxRequestsPerDay', 'maxRunTime'):
            if getattr(args, option) is not None:
                entry[option] = getattr(args, option)
        ApiKey(entry, DEFAULTS)         # checks the entry
        write(args.keyFile, entries + [entry])
        print(f'api key for {args.name} (shown only once):\n{key}')
        return

    if not entry:
        sys.exit(f'api key {args.name} not found')
    if args.command == 'remove':
        entries.remove(entry)
    else:
        entry['disabled'] = args.command == 'disable'
    write(args.keyFile, entries)
    print(f'api key {args.name}: {args.command}d')


if __name__ == '__main__':
    main()
