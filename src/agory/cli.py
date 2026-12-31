"""Run the local Agory service."""

import argparse

import uvicorn

from agory import __version__
from agory.server import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog='agory')
    parser.add_argument('--version', action='version', version=__version__)
    serve = parser.add_subparsers(required=True).add_parser('serve', help='Serve Agory locally')
    serve.add_argument('--port', type=int, default=8000)
    serve.add_argument('--db', default='agory.sqlite3', help='SQLite file or :memory:')
    args = parser.parse_args()
    uvicorn.run(create_app(args.db), host='127.0.0.1', port=args.port)
