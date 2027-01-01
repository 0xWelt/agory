"""JSON for persisted records. Wire parsing and command identities have separate rules."""

import json
from dataclasses import asdict, is_dataclass
from functools import cache

from msgspec.json import Decoder, encode


@cache
def decoder[T](model: type[T]) -> Decoder[T]:
    return Decoder(type=model)


def encode_record(record: object) -> str:
    """Serialize directly, retaining the journal's compact ASCII text representation."""
    if not is_dataclass(record) or isinstance(record, type):
        raise RuntimeError('Expected a record within a transaction')
    try:
        raw = encode(record)
    except UnicodeEncodeError:
        # Escaped lone surrogates cannot be emitted as UTF-8.
        pass
    else:
        if raw.isascii() and b'\x7f' not in raw:
            return raw.decode('ascii')
    return json.dumps(asdict(record), separators=(',', ':'))
