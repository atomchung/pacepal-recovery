"""User-authored files (coach plan, journal set): a one-time rewrite when their schema version is added."""
from __future__ import annotations

import json
import os
import pathlib
import tempfile


def backup_once(path):
    """Copy the file to <name>.bak unless a backup already exists."""
    path = pathlib.Path(path)
    backup = path.with_name(path.name + ".bak")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
        os.chmod(backup, path.stat().st_mode & 0o777)
    return backup


def rewrite_once(path, data):
    """Save migrated user data after a .bak of the original; an unwritable file is left as it was.

    The caller already holds the migrated data, so the run goes on either way and tries again next time."""
    path = pathlib.Path(path)
    try:
        backup_once(path)
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
        os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
        return True
    except OSError:
        return False
