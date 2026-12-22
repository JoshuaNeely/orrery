"""Pack a run's or a flight record's files into one zip for download.

Only regular files under each root are packed, never a symlink, so an archive holds nothing
from outside the record. Images and archives are stored as they are; text is deflated.
"""

from __future__ import annotations

import os
import tempfile
import zipfile
from pathlib import Path

#: Suffixes already compressed, which deflating only slows.
_STORED = {".png", ".jpg", ".jpeg", ".zip", ".gz", ".gem"}


def files_under(root: Path) -> list[Path]:
    """Return the regular files under ``root``, sorted, skipping symlinks and what they lead to."""
    out: list[Path] = []
    if not root.is_dir() or root.is_symlink():
        return out
    for folder, dirs, names in os.walk(root, followlinks=False):
        base = Path(folder)
        dirs[:] = [d for d in dirs if not (base / d).is_symlink()]
        out += [base / n for n in names if not (base / n).is_symlink() and (base / n).is_file()]
    return sorted(out)


def write_archive(parts: list[tuple[str, Path]]) -> Path:
    """Write each ``(folder, root)``'s files under ``folder/`` in a new zip; return its path."""
    handle = tempfile.NamedTemporaryFile(prefix="orrery-", suffix=".zip", delete=False)
    handle.close()
    out = Path(handle.name)
    try:
        with zipfile.ZipFile(out, "w", allowZip64=True) as archive:
            for folder, root in parts:
                for path in files_under(root):
                    arcname = f"{folder}/{path.relative_to(root).as_posix()}"
                    stored = path.suffix.lower() in _STORED
                    archive.write(
                        path, arcname, zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
                    )
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    return out
