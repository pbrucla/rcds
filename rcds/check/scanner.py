"""
Scanning files for a flag, including the contents of archives

Handouts can come from untrusted pull requests. Archive members are only ever read
into memory, so there is no path that could be written to (i.e. no zip slip), and
member names are only used for messages. Do not use `extract`/`extractall` here.
"""

import bz2
import gzip
import lzma
import tarfile
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import BinaryIO, Callable, List, Tuple, cast

from .matcher import CHUNK_SIZE, FlagMatcher

# Limits for everything inside of a single handout
MAX_DEPTH = 8
MAX_MEMBERS = 50_000
MAX_MEMBER_SIZE = 512 * 1024 * 1024
MAX_TOTAL_SIZE = 1024 * 1024 * 1024

DECOMPRESSORS: List[Tuple[bytes, Callable[[BinaryIO], BinaryIO]]] = [
    (b"\x1f\x8b\x08", lambda f: cast(BinaryIO, gzip.GzipFile(fileobj=f, mode="rb"))),
    (b"BZh", lambda f: cast(BinaryIO, bz2.BZ2File(f))),
    (b"\xfd7zXZ\x00", lambda f: cast(BinaryIO, lzma.LZMAFile(f))),
]
UNSUPPORTED = [
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"Rar!\x1a\x07", "RAR"),
    (b"\x28\xb5\x2f\xfd", "Zstandard"),
    (b"\x04\x22\x4d\x18", "LZ4"),
]
GIT_LFS_POINTER = b"version https://git-lfs.github.com/spec/"


class LimitExceededError(Exception):
    pass


@dataclass
class ScanReport:
    """
    The result of scanning one handout. Each entry is a message that starts with
    the file it is about.
    """

    leaks: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    lookalikes: List[str] = field(default_factory=list)


class _Scanner:
    def __init__(self, matcher: FlagMatcher):
        self.matcher = matcher
        self.report = ScanReport()
        self._members = 0
        self._total_size = 0

    def _count_member(self) -> None:
        self._members += 1
        if self._members > MAX_MEMBERS:
            raise LimitExceededError(f"more than {MAX_MEMBERS} files in archive")

    def _read(self, stream: BinaryIO) -> BytesIO:
        """
        Read an archive member into memory. The limits are for the amount of data
        that really comes out, since sizes in archive headers can be wrong.
        """
        out = BytesIO()
        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                return out
            self._total_size += len(chunk)
            if out.tell() + len(chunk) > MAX_MEMBER_SIZE:
                raise LimitExceededError(
                    f"file in archive is larger than {MAX_MEMBER_SIZE >> 20} MiB"
                )
            if self._total_size > MAX_TOTAL_SIZE:
                raise LimitExceededError(
                    f"archive contents are larger than {MAX_TOTAL_SIZE >> 20} MiB"
                )
            out.write(chunk)

    def scan(self, stream: BinaryIO, name: str, depth: int = 0) -> None:
        report = self.report
        leaks, lookalikes = len(report.leaks), len(report.lookalikes)
        matches = self.matcher.search(stream)

        self._scan_contents(stream, name, depth)

        # Uncompressed members also match in the archive itself. The message for
        # the member is more useful, so don't report both.
        if len(report.leaks) == leaks:
            report.leaks += [f"{name} ({where})" for where in matches.flags]
        if len(report.lookalikes) == lookalikes and matches.lookalikes:
            report.lookalikes.append(f"{name} ({matches.lookalikes}x)")

    def _scan_contents(self, stream: BinaryIO, name: str, depth: int) -> None:
        stream.seek(0)
        header = stream.read(512)

        if header.startswith(GIT_LFS_POINTER):
            self.report.errors.append(
                f"{name}: is a Git LFS pointer, not the real file (run `git lfs pull`"
                " or set `lfs: true` on actions/checkout)"
            )
            return
        for magic, format_name in UNSUPPORTED:
            if header.startswith(magic):
                self.report.errors.append(
                    f"{name}: {format_name} files are not supported"
                )
                return

        # Set if this has to be an archive, as opposed to a file that can also be
        # read as one (e.g. a zip file appended to an image)
        strict = True
        scan: Callable[[BinaryIO, str, int], None]
        for magic, decompressor in DECOMPRESSORS:
            if header.startswith(magic):
                scan = self._compressed_scanner(decompressor)
                break
        else:
            # Check for tar first, because `is_zipfile` looks at the end of the file,
            # so it is also true for a tar file with a zip file as the last member
            is_tar = header[257:262] == b"ustar"
            if not is_tar and (
                zipfile.is_zipfile(stream) or header.startswith(b"PK\x03\x04")
            ):
                scan = self._scan_zip
                strict = header.startswith(b"PK")
            else:
                scan = self._scan_tar
                strict = is_tar

        errors = len(self.report.errors)
        try:
            stream.seek(0)
            scan(stream, name, depth + 1)
        except LimitExceededError:
            raise
        except Exception as e:
            # Many different exceptions are possible for malformed archives. Their
            # messages can have file contents in them, so only show the type.
            if strict or len(self.report.errors) != errors:
                self.report.errors.append(
                    f"{name}: could not read archive ({type(e).__name__})"
                )

    def _check_depth(self, depth: int) -> None:
        if depth > MAX_DEPTH:
            raise LimitExceededError(f"archives nested more than {MAX_DEPTH} deep")

    def _compressed_scanner(
        self, decompressor: Callable[[BinaryIO], BinaryIO]
    ) -> Callable[[BinaryIO, str, int], None]:
        def scan(stream: BinaryIO, name: str, depth: int) -> None:
            self._check_depth(depth)
            self._count_member()
            with decompressor(stream) as fd:
                contents = self._read(fd)
            self.scan(contents, name, depth)

        return scan

    def _scan_zip(self, stream: BinaryIO, name: str, depth: int) -> None:
        with zipfile.ZipFile(stream) as archive:
            self._check_depth(depth)
            for info in archive.infolist():
                self._count_member()
                if info.is_dir() and info.file_size == 0:
                    continue
                member_name = f"{name} -> {info.filename}"
                if info.flag_bits & 0x1:
                    self.report.errors.append(f"{member_name}: is encrypted")
                    continue
                try:
                    with archive.open(info) as fd:
                        contents = self._read(cast(BinaryIO, fd))
                except LimitExceededError:
                    raise
                except Exception as e:
                    self.report.errors.append(
                        f"{member_name}: could not be read ({type(e).__name__})"
                    )
                    continue
                self.scan(contents, member_name, depth)

    def _scan_tar(self, stream: BinaryIO, name: str, depth: int) -> None:
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for member in archive:
                self._check_depth(depth)
                self._count_member()
                # Links are not followed; their target is scanned by itself if it
                # is in the archive
                if not member.isreg():
                    continue
                fd = archive.extractfile(member)
                assert fd is not None
                contents = self._read(cast(BinaryIO, fd))
                self.scan(contents, f"{name} -> {member.name}", depth)


def scan_file(path: Path, name: str, matcher: FlagMatcher) -> ScanReport:
    """
    Scan a file, and anything inside of it if it is an archive

    :param pathlib.Path path: The file to scan
    :param str name: What to call the file in messages
    :param FlagMatcher matcher: What to look for
    """
    scanner = _Scanner(matcher)
    with path.open("rb") as fd:
        try:
            scanner.scan(fd, name)
        except LimitExceededError as e:
            scanner.report.errors.append(f"{name}: {e}")
    return scanner.report
