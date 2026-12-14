"""Expire ONLY explicitly disposable artifacts from completed v1 writers.

Legacy runs, images referenced as protected evidence, active writers and
interrupted runs have no eligible completed manifest and are never deleted.
"""
import json
from pathlib import Path
import time
from .evidence_lock import EvidenceLease


def prune_diagnostics(root, *, now=None, byte_limit=1024*1024*1024, max_age_days=3):
    root = Path(root).resolve()
    now = time.time() if now is None else now
    candidates = []
    for marker in root.rglob('evidence-retention.json'):
        try:
            data = json.loads(marker.read_text(encoding='utf8'))
            if data.get('schema') != 'langrisser-disposable-v1' or not data.get('completed'):
                continue
            directory = marker.parent.resolve()
            if not directory.is_relative_to(root):
                continue
            for entry in data.get('disposable', []):
                # The writer emits only digest PNGs under this dedicated dir.
                relative = Path(entry)
                if relative.is_absolute() or len(relative.parts)!=2 or relative.parts[0]!='diagnostic-images':
                    continue
                path = (directory/relative).resolve()
                if (not path.is_relative_to(directory/'diagnostic-images') or
                        path.suffix!='.png' or not path.is_file()):
                    continue
                stat = path.stat()
                candidates.append((stat.st_mtime, path, stat.st_size, marker))
        except (OSError, ValueError, TypeError):
            continue
    total = sum(size for _,_,size,_ in candidates)
    removed = []
    for stamp,path,size,marker in sorted(candidates):
        if now-stamp <= max_age_days*86400 and total <= byte_limit:
            continue
        try:
            lease = EvidenceLease(marker.parent)
            try:
                # Recheck under the same OS lease used by the writer. A run
                # may have reopened since discovery; never race its output.
                latest = json.loads(marker.read_text(encoding='utf8'))
                if (latest.get('schema') != 'langrisser-disposable-v1' or
                        not latest.get('completed') or
                        str(path.relative_to(marker.parent)) not in latest.get('disposable', [])):
                    continue
                path.unlink()
                total -= size; removed.append(str(path))
            finally:
                lease.close()
        except (OSError, ValueError, TypeError):
            continue
    return dict(removed=removed, remaining_bytes=total)
