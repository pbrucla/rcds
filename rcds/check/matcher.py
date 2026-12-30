"""
Searching a stream of bytes for a flag
"""

import re
from base64 import b64encode, urlsafe_b64encode
from dataclasses import dataclass, field
from io import BytesIO
from typing import BinaryIO, Dict, List, Optional, Pattern, Set

CHUNK_SIZE = 1024 * 1024
# The longest regex match that is guaranteed to be found across two chunks
REGEX_WINDOW = 4096
# Encoded flags shorter than this are too likely to show up by chance
MIN_BASE64_LENGTH = 8


@dataclass
class Matches:
    # Where the flag was found, in human-readable form
    flags: List[str] = field(default_factory=list)
    # How many other strings match the project's flag format
    lookalikes: int = 0


def _base64_needles(data: bytes) -> Set[bytes]:
    """
    Get what the base64 of anything that contains `data` has to contain. There
    are three options, depending on the position of `data` modulo 3.
    """
    needles = set()
    for offset, start in ((0, 0), (1, 2), (2, 3)):
        # Only keep characters that aren't affected by the surrounding data
        end = (offset + len(data)) * 8 // 6
        for encode in (b64encode, urlsafe_b64encode):
            needle = encode(b"\0" * offset + data)[start:end]
            if len(needle) >= MIN_BASE64_LENGTH:
                needles.add(needle)
    return needles


def _compile_unanchored(regex: str) -> Pattern[bytes]:
    if regex.startswith("^"):
        regex = regex[1:]
    if regex.endswith("$") and not regex.endswith("\\$"):
        regex = regex[:-1]
    return re.compile(regex.encode())


class FlagMatcher:
    """
    Finds a flag, given as either a string or a regex, in binary data
    """

    _needles: Dict[bytes, str]
    _flag: Optional[str]
    _flag_regex: Optional[Pattern[bytes]]
    _format_regex: Optional[Pattern[bytes]]

    def __init__(
        self,
        flag: Optional[str] = None,
        flag_regex: Optional[str] = None,
        flag_format: Optional[str] = None,
    ):
        self._flag = flag
        self._needles = dict()
        if flag is not None:
            data = flag.encode()
            for needle in _base64_needles(data):
                self._needles[needle] = "base64"
            self._needles[data.hex().encode()] = "hex"
            self._needles[data.hex().upper().encode()] = "hex"
            self._needles[flag.encode("utf-16-le")] = "UTF-16"
            self._needles[flag.encode("utf-16-be")] = "UTF-16"
            self._needles[data] = ""
        self._flag_regex = (
            _compile_unanchored(flag_regex) if flag_regex is not None else None
        )
        self._format_regex = (
            _compile_unanchored(flag_format) if flag_format is not None else None
        )

    def redact(self, text: str) -> str:
        """
        Remove the flag from text that is going to be shown, e.g. a file name
        """
        if self._flag is not None:
            text = text.replace(self._flag, "<flag>")
        if self._flag_regex is not None:
            data = text.encode(errors="surrogateescape")
            data = self._flag_regex.sub(lambda m: b"<flag>" if m[0] else b"", data)
            text = data.decode(errors="surrogateescape")
        return text

    def _is_flag(self, data: bytes) -> bool:
        if any(needle in data for needle in self._needles):
            return True
        return self._flag_regex is not None and bool(self._flag_regex.search(data))

    def search(self, stream: BinaryIO) -> Matches:
        """
        Search all of a seekable stream. Only the first occurrence of the flag is
        returned for each encoding.
        """
        found: Dict[str, str] = dict()
        lookalikes: Set[int] = set()
        overlap = max([REGEX_WINDOW, *(len(n) for n in self._needles)])

        stream.seek(0)
        window = b""
        window_start = 0  # offset of `window` in the stream
        lines = 0  # number of newlines before `window`
        is_text = True

        while True:
            chunk = stream.read(CHUNK_SIZE)
            if not chunk:
                break
            window += chunk
            is_text = is_text and b"\0" not in chunk

            def add(encoding: str, index: int) -> None:
                if encoding in found:
                    return
                newlines = window.count(b"\n", 0, index)
                if is_text:
                    where = f"line {lines + newlines + 1}"
                else:
                    where = f"offset {window_start + index}"
                found[encoding] = f"{where}, as {encoding}" if encoding else where

            for needle, encoding in self._needles.items():
                index = window.find(needle)
                if index != -1:
                    add(encoding, index)
            if self._flag_regex is not None:
                for match in self._flag_regex.finditer(window):
                    if match[0]:
                        add("", match.start())
                        break
            if self._format_regex is not None:
                for match in self._format_regex.finditer(window):
                    if match[0] and not self._is_flag(match[0]):
                        lookalikes.add(window_start + match.start())

            drop = max(len(window) - overlap, 0)
            lines += window.count(b"\n", 0, drop)
            window_start += drop
            window = window[drop:]

        return Matches(flags=list(found.values()), lookalikes=len(lookalikes))

    def search_text(self, text: str) -> Matches:
        return self.search(BytesIO(text.encode(errors="surrogatepass")))
