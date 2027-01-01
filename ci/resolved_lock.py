"""Immutable generated Cargo.lock handoff; dependency resolution is separate."""
import hashlib
import json
import os
import re
import stat
import tomllib

MAX_LOCK = 8 * 1024 * 1024
MAX_RECEIPT = 4096
REV = re.compile(r'[0-9a-f]{40}')
SHA = re.compile(r'[0-9a-f]{64}')
PACKAGE = re.compile(r'lawn-[a-z0-9]+(?:-[a-z0-9]+)*')


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def _identity(package, source, toolkit, framework):
    require(isinstance(package, str) and len(package) <= 64 and PACKAGE.fullmatch(package), 'Unsafe package name')
    require(isinstance(source, str) and REV.fullmatch(source), 'Invalid source commit')
    for name, ref in (('Toolkit', toolkit), ('Framework', framework)):
        require(ref is None or isinstance(ref, str) and REV.fullmatch(ref), f'Invalid {name} commit')
    return {'schema': 1, 'lock_origin': 'generated', 'package': package,
            'source': source, 'toolkit': toolkit, 'framework': framework}


def validate_legacy_lock(data, expected_sha256=None):
    """Validate explicit upstream/generated lock bytes; never synthesize them."""
    require(isinstance(data, bytes) and 0 < len(data) <= MAX_LOCK, 'Invalid Cargo.lock size')
    if expected_sha256 is not None:
        require(isinstance(expected_sha256, str) and SHA.fullmatch(expected_sha256), 'Invalid expected lock digest')
        require(hashlib.sha256(data).hexdigest() == expected_sha256, 'Cargo.lock digest mismatch')
    try:
        lock = tomllib.loads(data.decode('utf-8'))
    except (UnicodeError, ValueError) as error:
        raise RuntimeError('Malformed Cargo.lock') from error
    require(type(lock.get('version')) is int and lock['version'] in (3, 4), 'Unsupported Cargo.lock version')
    packages = lock.get('package')
    require(isinstance(packages, list) and packages and all(isinstance(p, dict) and
            isinstance(p.get('name'), str) and p['name'] and
            isinstance(p.get('version'), str) and p['version'] for p in packages), 'Incomplete Cargo.lock packages')
    return data


def _dir(path, dir_fd=None):
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)


def _read(fd, name, max_size):
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as file:
        info = os.fstat(file.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= max_size, f'Invalid {name} file')
        data = file.read(max_size + 1)
    require(len(data) == info.st_size and len(data) <= max_size, f'Changed {name} file')
    return data


def read_lock_file(path, expected_sha256):
    """Read a bounded regular-file lock without following a substituted symlink."""
    path = os.fspath(path)
    base = _dir(os.path.dirname(path) or '.')
    try:
        return validate_legacy_lock(_read(base, os.path.basename(path), MAX_LOCK), expected_sha256)
    finally:
        os.close(base)


def _write(fd, name, data):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o644, dir_fd=fd), 'wb') as file:
        file.write(data)


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, 'Duplicate lock receipt field')
        obj[key] = value
    return obj


def write_generated_lock(root, package, source, data, *, toolkit=None, framework=None):
    """Create a new immutable package receipt. Root must already exist."""
    receipt = _identity(package, source, toolkit, framework)
    validate_legacy_lock(data)
    receipt['cargo_lock_sha256'] = hashlib.sha256(data).hexdigest()
    encoded = (json.dumps(receipt, sort_keys=True, indent=2) + '\n').encode('utf-8')
    base = _dir(root)
    try:
        os.mkdir(package, 0o755, dir_fd=base)
        fd = _dir(package, base)
        try:
            _write(fd, 'Cargo.lock', data)
            _write(fd, 'receipt.json', encoded)
        finally:
            os.close(fd)
    finally:
        os.close(base)
    return receipt


def read_generated_lock(root, package, source, *, toolkit=None, framework=None, expected_sha256=None):
    """Read exact selected input; pass trusted plan SHA for release builds."""
    expected = _identity(package, source, toolkit, framework)
    base = _dir(root)
    try:
        fd = _dir(package, base)
        try:
            encoded = _read(fd, 'receipt.json', MAX_RECEIPT)
            data = _read(fd, 'Cargo.lock', MAX_LOCK)
        finally:
            os.close(fd)
    finally:
        os.close(base)
    try:
        receipt = json.loads(encoded.decode('utf-8'), object_pairs_hook=_unique_object)
    except (UnicodeError, ValueError) as error:
        raise RuntimeError('Malformed lock receipt') from error
    require(isinstance(receipt, dict) and set(receipt) == set(expected) | {'cargo_lock_sha256'}, 'Invalid lock receipt fields')
    require(type(receipt['schema']) is int and all(receipt[key] == value for key, value in expected.items()), 'Lock receipt identity mismatch')
    digest = receipt['cargo_lock_sha256']
    require(isinstance(digest, str) and SHA.fullmatch(digest), 'Invalid receipt lock digest')
    if expected_sha256 is not None:
        require(digest == expected_sha256, 'Lock receipt differs from selected plan')
    validate_legacy_lock(data, digest)
    return receipt, data
