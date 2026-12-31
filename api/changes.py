"""Conservative line merges and short-lived, file-scoped undo for a local workspace."""
import difflib
import os
import stat
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from threading import RLock

from fastapi import HTTPException

WRITE_LOCK = RLock()


def merge(base: str, proposed: str, current: str) -> str:
    """Map both sets of edits to base coordinates, refusing ambiguous overlaps."""
    if current == base or current == proposed:
        return proposed
    if base == proposed:
        return current
    lines = base.splitlines(True)

    def edits(text):
        other = text.splitlines(True)
        diff = difflib.SequenceMatcher(None, lines, other, autojunk=False)
        return [(a, b, tuple(other[c:d])) for tag, a, b, c, d in diff.get_opcodes() if tag != 'equal']

    combined = sorted(set(edits(proposed) + edits(current)))
    output = []
    cursor = 0
    previous = None
    for start, end, replacement in combined:
        if start < cursor or (previous == (start, start) and start == end):
            raise HTTPException(409, "Overlapping changes. Rescan the project and review a fresh diff.")
        output.extend(lines[cursor:start])
        output.extend(replacement)
        cursor = end
        previous = (start, end)
    return ''.join(output + lines[cursor:])


@dataclass
class Snapshot:
    root: Path
    before: dict[Path, bytes]
    after: dict[Path, bytes]
    updated: float


snapshots: dict[str, Snapshot] = {}


def _expire():
    for key, value in list(snapshots.items()):
        if time.monotonic() - value.updated > 1800:
            del snapshots[key]


def _replace(path, data):
    old_mode = stat.S_IMODE(path.stat().st_mode)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            name.chmod(old_mode)
            os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def _commit(before, after):
    written = []
    try:
        for path, data in after.items():
            if not path.is_file() or path.resolve() != path or path.read_bytes() != before[path]:
                raise HTTPException(409, f"{path.name} changed on disk. Refresh the preview.")
            _replace(path, data)
            written.append(path)
    except Exception:
        for path in reversed(written):
            if path.read_bytes() == after[path]:
                _replace(path, before[path])
        raise


def write_changes(session, edits):
    """Preflight all files, write via atomic renames and keep unrelated work intact."""
    with WRITE_LOCK:
        _expire()
        root = Path(session['folder_path']).resolve()
        before, after = {}, {}
        key = session.get('checkpoint_id')
        existing = snapshots.get(key)
        for rel, (original, proposed) in edits.items():
            path = root / rel
            if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
                raise HTTPException(409, f"Invalid or missing target: {rel}")
            raw = path.read_bytes()
            text = raw.decode('utf-8')
            crlf = '\r\n' in text and '\n' not in text.replace('\r\n', '')
            current = text.replace('\r\n', '\n')
            if existing and path in existing.after and existing.after[path] != raw:
                raise HTTPException(409, f"{rel} changed since your previous decision.")
            result = merge(original, proposed, current)
            if result == current:
                continue
            before[path] = raw
            after[path] = (result.replace('\n', '\r\n') if crlf else result).encode()
        if not after:
            return
        _commit(before, after)
        if not existing:
            if len(snapshots) >= 50:
                del snapshots[min(snapshots, key=lambda k: snapshots[k].updated)]
            key = uuid.uuid4().hex
            session['checkpoint_id'] = key
            existing = snapshots[key] = Snapshot(root, {}, {}, time.monotonic())
        for path, raw in before.items():
            existing.before.setdefault(path, raw)
        existing.after.update(after)
        existing.updated = time.monotonic()


def restore(root, key):
    with WRITE_LOCK:
        _expire()
        snap = snapshots.get(key)
        if not snap or snap.root != Path(root).resolve():
            raise HTTPException(404, "Undo expired or unavailable for this project.")
        _commit(snap.after, snap.before)
        del snapshots[key]
        return {"status": "success", "message": "Restored the files changed by this review."}
