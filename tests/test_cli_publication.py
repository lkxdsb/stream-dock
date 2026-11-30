from __future__ import annotations

import errno
from pathlib import Path
import signal

import pytest


@pytest.mark.parametrize('directory', [False, True])
def test_publication_never_replaces_an_existing_target(tmp_path, directory):
    from streamdock.publication import publish_no_replace
    source, target = tmp_path / 'source', tmp_path / 'target'
    if directory:
        source.mkdir()
        target.mkdir()
        (source / 'data.txt').write_text('new')
        (target / 'data.txt').write_text('existing')
    else:
        source.write_text('new')
        target.write_text('existing')
    with pytest.raises(FileExistsError):
        publish_no_replace(source, target)
    assert (target / 'data.txt' if directory else target).read_text() == 'existing'
    assert (source / 'data.txt' if directory else source).read_text() == 'new'


@pytest.mark.parametrize('directory', [False, True])
def test_publication_moves_a_complete_product(tmp_path, directory):
    from streamdock.publication import publish_no_replace
    source, target = tmp_path / 'source', tmp_path / 'target'
    if directory:
        source.mkdir()
        (source / 'data.txt').write_text('new')
    else:
        source.write_text('new')
    publish_no_replace(source, target)
    assert (target / 'data.txt' if directory else target).read_text() == 'new'
    assert not source.exists()


def test_filesystem_without_hard_links_uses_exclusive_creation(tmp_path, monkeypatch):
    from streamdock import publication
    source, target = tmp_path / 'source', tmp_path / 'target'
    source.write_text('new')
    def unsupported(*args):
        raise OSError(errno.EOPNOTSUPP, 'hard links unavailable')
    monkeypatch.setattr(publication.os, 'link', unsupported)
    publication.publish_no_replace(source, target)
    assert target.read_text() == 'new'
    source.write_text('second')
    with pytest.raises(FileExistsError):
        publication.publish_no_replace(source, target)
    assert target.read_text() == 'new'


def test_interrupt_can_be_deferred_until_publication_is_recorded():
    from streamdock.publication import defer_sigint
    previous = signal.getsignal(signal.SIGINT)
    with defer_sigint() as state:
        signal.raise_signal(signal.SIGINT)
        assert state['interrupted'] is True
    assert signal.getsignal(signal.SIGINT) == previous
