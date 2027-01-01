"""Typed readers for persisted dataclasses. Wire parsing has separate rules."""

from functools import cache

from msgspec.json import Decoder


@cache
def decoder[T](model: type[T]) -> Decoder[T]:
    return Decoder(type=model)
