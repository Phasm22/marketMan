"""Canonical bytes and state files shared by the desk."""
import contextlib
import fcntl
import hashlib
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def state():
    path = Path(os.environ.get('DESK_STATE', '~/.local/state/desk')).expanduser().resolve()
    if path == ROOT or ROOT in path.parents:
        raise ValueError('DESK_STATE must be outside the repository')
    path.mkdir(parents=True, exist_ok=True)
    return path


@contextlib.contextmanager
def lock(name):
    path = state() / 'locks'
    path.mkdir(exist_ok=True)
    with (path / (hashlib.sha256(name.encode()).hexdigest() + '.lock')).open('a') as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def append(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('ab') as file:
        file.write(canonical(value) + b'\n')
        file.flush()
        os.fsync(file.fileno())


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
