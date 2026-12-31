"""Offline regression checks for the release job."""

import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest


def test_release_visibility(monkeypatch: pytest.MonkeyPatch) -> None:
    publish = runpy.run_path(str(Path(__file__).parents[1] / '.github/release.py'))['publish']
    write = Mock()
    check = Mock()
    monkeypatch.setattr('time.sleep', Mock())
    for key, value in {
        'distributions': Mock(return_value={}),
        'missing_files': Mock(return_value=set()),
        'released': check,
        'run': write,
    }.items():
        monkeypatch.setitem(publish.__globals__, key, value)

    args = ('finalize', 'a' * 40, '0.1.1')
    check.side_effect = [False, False, False, True]
    publish(*args)
    write.assert_called_once()
    assert write.call_args.args[:3] == ('gh', 'release', 'create')

    write.reset_mock()
    check.side_effect = [True]
    publish(*args)
    write.assert_not_called()

    check.side_effect = [False, RuntimeError('Conflicting release')]
    with pytest.raises(RuntimeError, match='Conflicting release'):
        publish(*args)
    write.assert_called_once()

    write.reset_mock()
    check.side_effect = None
    check.return_value = False
    with pytest.raises(RuntimeError, match='Could not confirm'):
        publish(*args)
    write.assert_called_once()
