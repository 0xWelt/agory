"""Offline benchmarks. Report raw samples and nearest-rank p95 in milliseconds."""

import json
import platform
import sqlite3
import sys
from math import ceil
from statistics import median
from time import perf_counter_ns
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Callable


def measure[T](times: list[float], run: Callable[[], T]) -> T:
    start = perf_counter_ns()
    value = run()
    times.append((perf_counter_ns() - start) / 1e6)
    return value


def report(config: dict[str, int], times: dict[str, list[float]]) -> None:
    result = {
        name: {
            'median': median(values),
            'p95': sorted(values)[ceil(len(values) * 0.95) - 1],
            'samples': values,
        }
        for name, values in times.items()
    }
    sys.stdout.write(
        json.dumps(
            {
                'python': platform.python_version(),
                'sqlite': sqlite3.sqlite_version,
                'config': config,
                'ms': result,
            }
        )
        + '\n'
    )
