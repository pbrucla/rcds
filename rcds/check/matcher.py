"""
Searching data for a flag
"""

import re
from dataclasses import dataclass
from typing import List, Optional


@dataclass
class Matches:
    # Where the flag was found, in human-readable form
    flags: List[str]
    # How many other strings match the project's flag format
    lookalikes: int


class FlagMatcher:
    def __init__(self, flag: str, flag_format: Optional[str] = None):
        self._flag = flag
        self._format_regex = re.compile(flag_format.encode()) if flag_format else None

    def redact(self, text: str) -> str:
        """
        Remove the flag from text that is going to be shown, e.g. a file name
        """
        return text.replace(self._flag, "<flag>")

    def search(self, data: bytes) -> Matches:
        """
        Find the first occurrence of the flag in each encoding, and count other
        strings that look like flags
        """
        flags = []
        # .NET and some Windows programs store strings as UTF-16
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            index = data.find(self._flag.encode(encoding))
            if index == -1:
                continue
            if b"\0" in data:
                where = f"offset {index}"
            else:
                line = data.count(b"\n", 0, index) + 1
                where = f"line {line}"
            flags.append(where if encoding == "utf-8" else f"{where}, as UTF-16")

        lookalikes = 0
        if self._format_regex is not None:
            for match in self._format_regex.finditer(data):
                if match[0] and self._flag.encode() not in match[0]:
                    lookalikes += 1
        return Matches(flags, lookalikes)
