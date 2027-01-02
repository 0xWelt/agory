"""Run the self-hosted Agory exchange."""

import argparse
import os
from getpass import getpass

import uvicorn

from agory import Exchange, ExchangeError, __version__
from agory.identity import Identity
from agory.server import create_app


def initialize(path: str, user: str) -> None:
    """Create the first administrator on the host without putting a password in argv."""
    if path == ':memory:':
        raise ExchangeError('51000', 'Initialization needs a persistent database')
    with Exchange.open(path) as ex:
        identities = Identity(ex)
        if not identities.setup_required():
            raise ExchangeError('50120', 'Administrator already configured')
        password = getpass('New Agory password: ')
        if password != getpass('Confirm password: '):
            raise ExchangeError('51000', 'Passwords do not match')
        identities.create(user, password, admin=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog='agory')
    parser.add_argument('--version', action='version', version=__version__)
    commands = parser.add_subparsers(required=True, dest='command')
    init = commands.add_parser('init', help='Create the administrator from a terminal')
    init.add_argument('--admin', required=True, help='Local administrator name')
    serve = commands.add_parser('serve', help='Serve the exchange, trading terminal and APIs')
    serve.add_argument(
        '--demo-adjustments',
        action='store_true',
        help='Allow signed trading keys to adjust their own simulated balances',
    )
    serve.add_argument('--host', default='127.0.0.1', help='Bind address (default 127.0.0.1)')
    serve.add_argument('--port', type=int, default=8000)
    for command in (init, serve):
        command.add_argument(
            '--db', default='agory.sqlite3', help='SQLite file (default agory.sqlite3)'
        )
    args = parser.parse_args()
    if args.command == 'init':
        try:
            initialize(args.db, args.admin)
        except ExchangeError as exc:
            parser.error(str(exc))
        return
    uvicorn.run(
        create_app(args.db, demo_adjustments=args.demo_adjustments),
        host=args.host,
        port=args.port,
        forwarded_allow_ips=os.environ.get('FORWARDED_ALLOW_IPS', ''),
    )
