"""TUF 7 authenticated release cache with fixed HTTPS origins and bounded resume.

No root metadata, certificate, URL, target pathname or device is accepted from
RPC callers. All authority starts with the separately provisioned bootstrap.
"""
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit, unquote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import update_store as store

image, require = store.image, store.require
BASE = Path('/data/privileged/update')
BOOTSTRAP = Path('/etc/dotger/update-root.json')
MAX_FILES = 32


def relative(value):
    require(type(value) is str and len(value) <= 200 and re.fullmatch(r'[A-Za-z0-9_./-]+', value)
            and not value.startswith('/') and all(v and not v.startswith('.') for v in value.split('/')),
            'TUF_TARGET_PATH_INVALID')
    return value


def base_url(value):
    require(type(value) is str and len(value) <= 1024, 'TUF_HTTPS_ORIGIN_REQUIRED')
    parsed = urlsplit(value)
    require(parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment and parsed.path.endswith('/')
            and all(p not in ('.', '..') for p in unquote(parsed.path).split('/')),
            'TUF_HTTPS_ORIGIN_REQUIRED')
    return value


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise image.Rejected('TUF_REDIRECT_FORBIDDEN')


class HTTPS:
    def __init__(self, prefixes):
        self.prefixes = tuple(base_url(v) for v in prefixes)
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def open(self, url, offset=0):
        require(any(url.startswith(p) for p in self.prefixes), 'TUF_URL_OUTSIDE_PINNED_REPOSITORY')
        # URLs originate only in validated TUF target names or numeric metadata
        # versions. Reject encodings which could escape the configured prefix.
        require('%' not in url and '\\' not in url and not any(v in ('.', '..') for v in urlsplit(url).path.split('/')),
                'TUF_URL_PATH_INVALID')
        headers = {'User-Agent': 'dotger-updater/1', 'Accept-Encoding': 'identity'}
        if offset:
            headers['Range'] = 'bytes=' + str(offset) + '-'
        return self.opener.open(Request(url, headers=headers), timeout=30)


def fetcher(network):
    from tuf.ngclient.fetcher import FetcherInterface
    from tuf.api.exceptions import DownloadHTTPError

    class FixedFetcher(FetcherInterface):
        def _fetch(self, url):
            started = time.monotonic()
            try:
                response = network.open(url)
            except HTTPError as error:
                raise DownloadHTTPError('repository HTTP response', error.code) from None
            with response:
                require(response.status == 200 and response.headers.get('Content-Encoding', 'identity') == 'identity',
                        'TUF_METADATA_RESPONSE_INVALID')
                while True:
                    require(time.monotonic() - started <= 120, 'TUF_METADATA_TIMEOUT')
                    block = response.read(65536)
                    if not block:
                        break
                    yield block
    return FixedFetcher()


def target_url(config, info, consistent_snapshot):
    relative(info.path)
    require(type(info.length) is int and info.length > 0 and set(info.hashes) == {'sha256'}, 'TUF_SHA256_TARGET_REQUIRED')
    store.digest(info.hashes['sha256'])
    path = PurePosixPath(info.path)
    if consistent_snapshot:
        path = path.with_name(info.hashes['sha256'] + '.' + path.name)
    return config['targetsUrl'] + str(path)


def download(network, config, info, destination, scratch, consistent_snapshot):
    """Resume only root-private partial bytes; final signed length/hash is mandatory."""
    destination, scratch = Path(destination), Path(scratch)
    image.private_directory(destination.parent, root_required=True)
    url = target_url(config, info, consistent_snapshot)
    if destination.exists() or destination.is_symlink():
        with image.oskit.regular_fd(destination) as stream:
            info.verify_length_and_hashes(stream)
        return destination
    partial = scratch / (info.hashes['sha256'] + '.partial')
    descriptor = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        metadata = os.fstat(descriptor)
        store.regular_metadata(metadata, private=True)
        require(metadata.st_size <= info.length, 'TUF_PARTIAL_UNTRUSTED')
        started = time.monotonic()
        with os.fdopen(descriptor, 'r+b', closefd=False) as stream:
            offset = metadata.st_size
            if offset < info.length:
                response = network.open(url, offset)
                with response:
                    require(response.headers.get('Content-Encoding', 'identity') == 'identity', 'TUF_ENCODING_FORBIDDEN')
                    if response.status == 200:
                        offset = 0
                        stream.seek(0); stream.truncate()
                    else:
                        require(response.status == 206 and offset > 0, 'TUF_RANGE_STATUS_INVALID')
                        require(response.headers.get('Content-Range') == 'bytes %d-%d/%d' % (offset, info.length - 1, info.length),
                                'TUF_CONTENT_RANGE_INVALID')
                    length = response.headers.get('Content-Length')
                    require(length is not None and length.isdigit() and int(length) == info.length - offset,
                            'TUF_CONTENT_LENGTH_INVALID')
                    stream.seek(offset)
                    while offset < info.length:
                        require(time.monotonic() - started <= 3600, 'TUF_TARGET_TIMEOUT')
                        chunk = response.read(min(1 << 20, info.length - offset))
                        require(chunk, 'TUF_TRUNCATED_DOWNLOAD')
                        stream.write(chunk); offset += len(chunk)
                    require(response.read(1) == b'', 'TUF_TARGET_TOO_LONG')
                stream.flush(); os.fsync(descriptor)
            stream.seek(0)
            info.verify_length_and_hashes(stream)
    finally:
        os.close(descriptor)
    os.link(partial, destination, follow_symlinks=False)
    image.sync_dir(destination.parent)
    # The published file becomes single-linked before admission readers run.
    partial.unlink(); image.sync_dir(scratch)
    return destination


def descriptor(value, release, channel):
    require(type(value) is dict and set(value) == {'schemaVersion', 'release', 'channel', 'files'}
            and type(value['schemaVersion']) is int and value['schemaVersion'] == 1 and value['release'] == release
            and value['channel'] == channel and type(value['files']) is list and 3 <= len(value['files']) <= MAX_FILES,
            'TUF_RELEASE_DESCRIPTOR_INVALID')
    paths, targets = set(), set()
    for item in value['files']:
        require(type(item) is dict and set(item) == {'path', 'target'}, 'TUF_RELEASE_FILE_SCHEMA')
        path, target = relative(item['path']), relative(item['target'])
        require(path not in paths and target not in targets and target == 'releases/' + release + '/' + path,
                'TUF_RELEASE_TARGET_BINDING')
        paths.add(path); targets.add(target)
    require({'release-manifest.json', 'release-manifest.p7s', 'update.raucb'} <= paths, 'TUF_RELEASE_REQUIRED_FILES')
    return value


def acquire(release):
    """Refresh TUF metadata and authenticate every release file before publication."""
    store.root(); image.name(release)
    config = store.config()
    base_url(config['metadataUrl']); base_url(config['targetsUrl'])
    bootstrap = store.read_bytes(BOOTSTRAP, 512000)
    require(hashlib.sha256(bootstrap).hexdigest() == config['bootstrapSha256'], 'TUF_BOOTSTRAP_PIN_MISMATCH')
    from tuf.api.metadata import Metadata
    from tuf.ngclient import Updater
    from tuf.ngclient.config import UpdaterConfig
    with store.lock('cache.lock'):
        metadata = store.prepare_directory(BASE, 'metadata')
        scratch = store.prepare_directory(BASE, 'downloads')
        releases = store.prepare_directory(BASE, 'releases')
        directory = store.prepare_directory(releases, release)
        network = HTTPS((config['metadataUrl'], config['targetsUrl']))
        updater = Updater(str(metadata), config['metadataUrl'], str(scratch), config['targetsUrl'],
                          fetcher=fetcher(network), config=UpdaterConfig(max_root_rotations=32, max_delegations=16),
                          bootstrap=bootstrap)
        updater.refresh()
        consistent = Metadata.from_file(str(metadata / 'root.json')).signed.consistent_snapshot
        info = updater.get_targetinfo('channels/' + config['channel'] + '/' + release + '.json')
        require(info is not None and 0 < info.length <= store.MAX_JSON, 'TUF_RELEASE_NOT_IN_CHANNEL')
        desc_path = download(network, config, info, scratch / (info.hashes['sha256'] + '.json'), scratch, consistent)
        value = descriptor(store.read(desc_path), release, config['channel'])
        files = []
        for item in value['files']:
            target = updater.get_targetinfo(item['target'])
            require(target is not None and 0 < target.length <= config['maximumReleaseBytes'], 'TUF_ASSET_UNAVAILABLE')
            files.append((item, target))
        total = sum(target.length for _, target in files)
        require(total <= config['maximumReleaseBytes'], 'TUF_RELEASE_SIZE_LIMIT')
        capacity = os.statvfs(BASE)
        required = sum(target.length for item, target in files if not (directory / item['path']).exists())
        require(capacity.f_bavail * capacity.f_frsize >= required + config['reserveBytes'], 'TUF_CAPACITY_RESERVATION_FAILED')
        for item, target in files:
            destination = directory / item['path']
            parent = directory
            for component in PurePosixPath(item['path']).parts[:-1]:
                parent = store.prepare_directory(parent, component)
            download(network, config, target, destination, scratch, consistent)
        receipt = {'schemaVersion': 1, 'release': release, 'channel': config['channel'],
                   'descriptorSha256': info.hashes['sha256'], 'bundleSha256': image.sha(directory / 'update.raucb'),
                   'authenticatedAt': int(time.time())}
        store.write(directory / '.tuf-admission.json', receipt, replace=(directory / '.tuf-admission.json').exists())
        return directory, receipt
