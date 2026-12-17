"""Bounded sparse copies of the pinned Model:Cycles eMMC image."""

import errno
import hashlib
import os
import stat

CARD_NAME = "plusdrive.img"
CARD_MAX_BYTES = 0x3B0000 * 512  # pinned emu/esdhc.py's SLC sector count
CHUNK = 1 << 20
_ZEROES = bytes(CHUNK)


class ImageChanged(ValueError):
    """The file changed while it was read. This proves nothing about its content."""


def image_stat(source):
    info = os.fstat(source)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
        or not 512 <= info.st_size <= CARD_MAX_BYTES
        or info.st_size % 512
        or os.pread(source, 4, 0) != b"\xbe\xef\xba\xce"
    ):
        raise ValueError("invalid private +Drive image")
    return info


def stream_card(source, destination=None):
    """Copy and hash the logical bytes, including holes, with bounded memory."""
    info = image_stat(source)
    digest = hashlib.sha256()
    offset = 0
    sparse = True
    while offset < info.st_size:
        data_at = offset
        if sparse:
            try:
                data_at = min(os.lseek(source, offset, os.SEEK_DATA), info.st_size)
            except OSError as exc:
                if exc.errno == errno.ENXIO:
                    data_at = info.st_size
                elif exc.errno in (errno.EINVAL, errno.ENOTSUP):
                    sparse = False
                else:
                    raise
        while offset < data_at:
            size = min(data_at - offset, CHUNK)
            digest.update(memoryview(_ZEROES)[:size])
            offset += size
        if offset == info.st_size:
            break
        end = info.st_size
        if sparse:
            end = min(os.lseek(source, offset, os.SEEK_HOLE), end)
        while offset < end:
            data = os.pread(source, min(end - offset, CHUNK), offset)
            if not data:
                raise ImageChanged("+Drive image changed while reading")
            digest.update(data)
            if destination is not None and data != _ZEROES[: len(data)]:
                view = memoryview(data)
                while view:
                    written = os.pwrite(destination, view, offset + len(data) - len(view))
                    view = view[written:]
            offset += len(data)
    after = image_stat(source)
    if (info.st_size, info.st_ctime_ns) != (after.st_size, after.st_ctime_ns):
        raise ImageChanged("+Drive image changed while reading")
    if destination is not None:
        os.ftruncate(destination, info.st_size)
        os.fsync(destination)
    return digest.hexdigest()
