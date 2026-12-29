#!/usr/bin/env python3
"""Read a virtual regular-file image without allocating an image-sized file.

This module has no target-device, formatter, manifest, receipt, or broker API.
The caller must authenticate the recipe and supply an already trusted directory
descriptor. Every source range is authenticated before the reader is returned.
Held no-follow descriptors and range hashes are checked again during each pass.
Implicit gaps are returned as bytes; a future writer must actually write them.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import re
import stat
import sys

MAX_CHUNK = 1024 * 1024
MAX_SEGMENTS = 4096
MAX_INLINE_BYTES = 64 * 1024
MAX_IMAGE_BYTES = (1 << 63) - 1


class StreamError(RuntimeError):
    """A bounded public error code, without source paths or OS exception text."""


@dataclass(frozen=True)
class FileSegment:
    offset: int
    length: int
    path: str
    source_offset: int
    sha256: str


@dataclass(frozen=True)
class InlineSegment:
    offset: int
    data: bytes


def _integer(value: object, *, minimum: int = 0, maximum: int = MAX_IMAGE_BYTES) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _relative(value: object) -> list[str]:
    if (type(value) is not str or not value or len(value) > 4096
            or "\\" in value or ":" in value
            or any(ord(character) < 32 or ord(character) == 127 for character in value)):
        raise StreamError("SOURCE_PATH_INVALID")
    parts = value.split("/")
    if any(part in ("", ".", "..") or len(part) > 255 for part in parts):
        raise StreamError("SOURCE_PATH_INVALID")
    return parts


def validate_segments(length: int, segments: list[FileSegment | InlineSegment] | tuple[FileSegment | InlineSegment, ...]) -> tuple[FileSegment | InlineSegment, ...]:
    """Validate the entire layout before opening any source descriptor."""
    if not _integer(length, minimum=1) or type(segments) not in (list, tuple) or len(segments) > MAX_SEGMENTS:
        raise StreamError("LAYOUT_INVALID")
    previous_end = 0
    inline_bytes = 0
    result = tuple(segments)
    for segment in result:
        if type(segment) is FileSegment:
            _relative(segment.path)
            if (not _integer(segment.source_offset) or not _integer(segment.length, minimum=1)
                    or segment.source_offset + segment.length > MAX_IMAGE_BYTES
                    or type(segment.sha256) is not str
                    or re.fullmatch(r"[0-9a-f]{64}", segment.sha256) is None):
                raise StreamError("FILE_SEGMENT_INVALID")
            segment_length = segment.length
        elif type(segment) is InlineSegment:
            if type(segment.data) is not bytes or not segment.data:
                raise StreamError("INLINE_SEGMENT_INVALID")
            segment_length = len(segment.data)
            inline_bytes += segment_length
            if inline_bytes > MAX_INLINE_BYTES:
                raise StreamError("INLINE_LIMIT_EXCEEDED")
        else:
            raise StreamError("SEGMENT_TYPE_INVALID")
        if (not _integer(segment.offset) or segment.offset < previous_end
                or segment.offset + segment_length > length):
            raise StreamError("SEGMENT_RANGE_INVALID")
        previous_end = segment.offset + segment_length
    return result


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_uid,
            info.st_gid, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class VirtualImage:
    """Linux-only bounded sequential reader; seek is restricted to rewind.

    File ranges are hashed once during construction and on every completed pass.
    A source failure or explicit cancellation poisons the reader permanently.
    read() returns at most max_chunk bytes, including for a fully sparse image.
    No unbounded read(-1) or arbitrary seek is accepted.
    """

    def __init__(self, directory_fd: int, length: int,
                 segments: list[FileSegment | InlineSegment] | tuple[FileSegment | InlineSegment, ...],
                 *, max_chunk: int = MAX_CHUNK):
        self.segments = validate_segments(length, segments)
        if not _integer(max_chunk, minimum=1, maximum=MAX_CHUNK):
            raise StreamError("READ_LIMIT_INVALID")
        if sys.platform != "linux" or not hasattr(os, "pread") or not hasattr(os, "O_NOFOLLOW"):
            raise StreamError("PLATFORM_UNSUPPORTED")
        if not _integer(directory_fd, maximum=(1 << 31) - 1):
            raise StreamError("SOURCE_DIRECTORY_INVALID")
        self.length = length
        self.max_chunk = max_chunk
        self._fds: dict[str, int] = {}
        self._identities: dict[str, tuple[int, ...]] = {}
        self._directory = -1
        self._closed = False
        self._poisoned = False
        self._position = 0
        self._index = 0
        self._segment_hash = None
        try:
            self._directory = os.dup(directory_fd)
            os.set_inheritable(self._directory, False)
            if not stat.S_ISDIR(os.fstat(self._directory).st_mode):
                raise StreamError("SOURCE_DIRECTORY_INVALID")
            for segment in self.segments:
                if type(segment) is not FileSegment:
                    continue
                if segment.path not in self._fds:
                    descriptor = self._open_source(segment.path)
                    self._fds[segment.path] = descriptor
                    self._identities[segment.path] = _identity(os.fstat(descriptor))
                if segment.source_offset + segment.length > self._identities[segment.path][6]:
                    raise StreamError("SOURCE_RANGE_INVALID")
            self._authenticate_sources()
        except BaseException as error:
            self.close()
            if isinstance(error, StreamError):
                raise
            if isinstance(error, OSError):
                raise StreamError("SOURCE_OPEN_FAILED") from None
            raise

    def _open_source(self, path: str) -> int:
        parts = _relative(path)
        parent = os.dup(self._directory)
        try:
            for part in parts[:-1]:
                next_parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
                os.close(parent)
                parent = next_parent
            descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise StreamError("SOURCE_TYPE_INVALID")
            except BaseException:
                os.close(descriptor)
                raise
            return descriptor
        finally:
            os.close(parent)

    def _stable(self, path: str) -> None:
        try:
            unchanged = _identity(os.fstat(self._fds[path])) == self._identities[path]
        except OSError:
            raise StreamError("SOURCE_STAT_FAILED") from None
        if not unchanged:
            raise StreamError("SOURCE_CHANGED")

    def _read_exact(self, path: str, offset: int, length: int) -> bytes:
        result = bytearray()
        while len(result) < length:
            self._stable(path)
            try:
                chunk = os.pread(self._fds[path], length - len(result), offset + len(result))
            except OSError:
                raise StreamError("SOURCE_READ_FAILED") from None
            self._stable(path)
            if not chunk:
                raise StreamError("SOURCE_SHORT_READ")
            # A complete pread already owns an immutable bytes object.
            if len(chunk) == length:
                return chunk
            result.extend(chunk)
        return bytes(result)

    def _authenticate_sources(self) -> None:
        authenticated = set()
        for segment in self.segments:
            if type(segment) is not FileSegment:
                continue
            key = (segment.path, segment.source_offset, segment.length, segment.sha256)
            if key in authenticated:
                continue
            digest = hashlib.sha256()
            consumed = 0
            while consumed < segment.length:
                chunk = self._read_exact(segment.path, segment.source_offset + consumed,
                                         min(self.max_chunk, segment.length - consumed))
                digest.update(chunk)
                consumed += len(chunk)
            if digest.hexdigest() != segment.sha256:
                raise StreamError("SOURCE_HASH_MISMATCH")
            authenticated.add(key)

    def _usable(self) -> None:
        if self._closed:
            raise StreamError("READER_CLOSED")
        if self._poisoned:
            raise StreamError("READER_POISONED")

    def read(self, size: int | None = None) -> bytes:
        self._usable()
        size = self.max_chunk if size is None else size
        if not _integer(size, maximum=self.max_chunk):
            raise StreamError("READ_LIMIT_INVALID")
        remaining = min(size, self.length - self._position)
        result = None
        try:
            while remaining:
                segment = self.segments[self._index] if self._index < len(self.segments) else None
                if segment is None or self._position < segment.offset:
                    gap_end = self.length if segment is None else segment.offset
                    count = min(remaining, gap_end - self._position)
                    chunk = bytes(count)
                else:
                    relative = self._position - segment.offset
                    segment_length = segment.length if type(segment) is FileSegment else len(segment.data)
                    count = min(remaining, segment_length - relative)
                    if type(segment) is FileSegment:
                        if relative == 0:
                            self._segment_hash = hashlib.sha256()
                        chunk = self._read_exact(segment.path, segment.source_offset + relative, count)
                        self._segment_hash.update(chunk)
                        if relative + count == segment_length:
                            if self._segment_hash.hexdigest() != segment.sha256:
                                raise StreamError("SOURCE_HASH_MISMATCH")
                            self._segment_hash = None
                    else:
                        chunk = segment.data[relative:relative + count]
                    if relative + count == segment_length:
                        self._index += 1
                self._position += count
                remaining -= count
                # Most reads stay within a single file or gap. Assemble a
                # mutable buffer only when a read crosses segment boundaries.
                if result is None and not remaining:
                    result = chunk
                else:
                    if result is None:
                        result = bytearray()
                    result.extend(chunk)
            if self._position == self.length:
                for path in self._fds:
                    self._stable(path)
        except BaseException:
            self._poisoned = True
            raise
        return bytes(result) if result is not None else b""

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        self._usable()
        if type(offset) is not int or offset != 0 or type(whence) is not int or whence != os.SEEK_SET:
            raise StreamError("REWIND_ONLY")
        try:
            for path in self._fds:
                self._stable(path)
        except StreamError:
            self._poisoned = True
            raise
        self._position = self._index = 0
        self._segment_hash = None
        return 0

    def tell(self) -> int:
        self._usable()
        return self._position

    def cancel(self) -> None:
        self._usable()
        self._poisoned = True

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for descriptor in self._fds.values():
            os.close(descriptor)
        self._fds.clear()
        if self._directory >= 0:
            os.close(self._directory)
            self._directory = -1

    def __enter__(self) -> VirtualImage:
        self._usable()
        return self

    def __exit__(self, *_arguments: object) -> None:
        self.close()
