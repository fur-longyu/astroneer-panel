"""Small, comment-preserving Unreal-style INI editor.

Unreal's dedicated server keeps its settings in Windows INI files.  Editing
them from a web panel should not destroy hand written comments or unrelated
keys, so this module edits lines in place instead of round-tripping through a
parser that loses that information.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Iterable, Optional

_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_KEY_RE = re.compile(r"^\s*([^;#=\s][^=]*?)\s*=")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*$")


def read_text(path: os.PathLike[str] | str) -> str:
    p = Path(path)
    raw = p.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def backup_file(path: os.PathLike[str] | str, backup_dir: os.PathLike[str] | str) -> Optional[Path]:
    """Copy *path* into a timestamped backup folder and return the copy."""
    src = Path(path)
    if not src.exists():
        return None
    dest_dir = Path(backup_dir) / time.strftime("%Y%m%d-%H%M%S")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    n = 2
    while dest.exists():
        dest = dest_dir / f"{src.stem}-{n}{src.suffix}"
        n += 1
    shutil.copy2(src, dest)
    return dest


class IniFile:
    """An INI document whose formatting is preserved when possible."""

    def __init__(self, path: Optional[os.PathLike[str] | str] = None, text: Optional[str] = None):
        self.path = Path(path) if path else None
        self.lines: list[str] = []
        self.newline = "\r\n"
        if text is not None:
            self._set_text(text)
        elif self.path is not None and self.path.exists():
            self._set_text(read_text(self.path))

    # ------------------------------------------------------------------ load
    def _set_text(self, text: str) -> None:
        self.newline = "\r\n" if "\r\n" in text or os.name == "nt" else "\n"
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        self.lines = text.split("\n")
        if self.lines and self.lines[-1] == "":
            self.lines.pop()

    def load(self) -> bool:
        if self.path is None or not self.path.exists():
            return False
        self._set_text(read_text(self.path))
        return True

    # --------------------------------------------------------------- helpers
    @staticmethod
    def _norm_section(section: str) -> str:
        return section.strip().strip("[]")

    def _section_bounds(self, section: str) -> tuple[Optional[int], Optional[int]]:
        want = self._norm_section(section)
        start = None
        for i, line in enumerate(self.lines):
            m = _SECTION_RE.match(line)
            if not m:
                continue
            current = m.group(1).strip()
            if start is None:
                if current.lower() == want.lower():
                    start = i
            else:
                return start, i
        if start is None:
            return None, None
        return start, len(self.lines)

    @staticmethod
    def _line_key(line: str) -> Optional[str]:
        if _SECTION_RE.match(line) or line.lstrip().startswith((";", "#")):
            return None
        m = _KEY_RE.match(line)
        return m.group(1).strip() if m else None

    # ------------------------------------------------------------------- get
    def get(self, section: str, key: str, default: Optional[str] = None) -> Optional[str]:
        start, end = self._section_bounds(section)
        if start is None:
            return default
        for line in self.lines[start + 1 : end]:
            found = self._line_key(line)
            if found is not None and found.lower() == key.lower():
                return line.split("=", 1)[1].strip()
        return default

    def has_section(self, section: str) -> bool:
        start, _end = self._section_bounds(section)
        return start is not None

    def section(self, section: str) -> dict[str, str]:
        start, end = self._section_bounds(section)
        result: dict[str, str] = {}
        if start is None:
            return result
        for line in self.lines[start + 1 : end]:
            found = self._line_key(line)
            if found is not None:
                result[found] = line.split("=", 1)[1].strip()
        return result

    def keys(self, section: str) -> Iterable[str]:
        return self.section(section).keys()

    # ------------------------------------------------------------------- set
    def set(self, section: str, key: str, value: object) -> None:
        if not _SAFE_KEY_RE.match(key):
            raise ValueError(f"invalid INI key: {key!r}")
        if "\n" in str(value) or "\r" in str(value):
            raise ValueError("INI values may not contain newlines")
        value_text = "" if value is None else str(value)
        section = self._norm_section(section)
        start, end = self._section_bounds(section)

        if start is None:
            if self.lines and self.lines[-1].strip() != "":
                self.lines.append("")
            self.lines.append(f"[{section}]")
            self.lines.append(f"{key}={value_text}")
            return

        for i in range(start + 1, end):
            found = self._line_key(self.lines[i])
            if found is not None and found.lower() == key.lower():
                self.lines[i] = f"{key}={value_text}"
                return

        # Insert at the end of this section, before the trailing blank lines
        # that usually separate sections.
        insert_at = end
        while insert_at - 1 > start and self.lines[insert_at - 1].strip() == "":
            insert_at -= 1
        self.lines.insert(insert_at, f"{key}={value_text}")

    def remove(self, section: str, key: str) -> bool:
        start, end = self._section_bounds(section)
        if start is None:
            return False
        for i in range(start + 1, end):
            found = self._line_key(self.lines[i])
            if found is not None and found.lower() == key.lower():
                del self.lines[i]
                return True
        return False

    def set_many(self, section: str, values: dict[str, object]) -> None:
        for key, value in values.items():
            self.set(section, key, value)

    # ------------------------------------------------------------------ save
    def to_text(self) -> str:
        nl = self.newline
        return nl.join(self.lines) + nl

    def save(self, backup_dir: Optional[os.PathLike[str] | str] = None) -> Optional[Path]:
        if self.path is None:
            raise ValueError("cannot save an in-memory INI file")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        backup = backup_file(self.path, backup_dir) if backup_dir else None
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(self.to_text().encode("utf-8"))
        os.replace(tmp, self.path)
        return backup
