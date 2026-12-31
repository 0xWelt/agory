"""Run the local Agory service."""

import argparse

import uvicorn

from agory import __version__


def main() -> None:
    parser = argparse.ArgumentParser(prog='agory')
    parser.add_argument('--version', action='version', version=__version__)
    serve = parser.add_subparsers(required=True).add_parser('serve', help='Serve Agory locally')
    serve.add_argument('--port', type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run('agory.server:app', host='127.0.0.1', port=args.port)
