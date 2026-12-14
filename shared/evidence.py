"""Bounded in-memory frames and immutable, ROI-first evidence. No device IO.

Observation references are JSON objects, never invented PNG paths. Only
checkpoint/protect publishes pixels. Legacy string paths remain untouched.
"""
from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import uuid
import weakref
import functools
import re

import cv2
import numpy as np
from .evidence_lock import EvidenceLease



class EvidenceError(RuntimeError):
    pass


def read_color_image(path):
    """Read a local image using Unicode-aware filesystem access on Windows."""
    try:
        contents = Path(path).read_bytes()
    except OSError:
        return None
    if not contents:
        return None
    return cv2.imdecode(np.frombuffer(contents, dtype=np.uint8), cv2.IMREAD_COLOR)


def append_json(path, value, durable=False):
    raw = (json.dumps(value, ensure_ascii=False, allow_nan=False) + '\n').encode('utf8')
    with Path(path).open('ab', buffering=0) as stream:
        if stream.write(raw) != len(raw):
            raise EvidenceError('evidence_short_write')
        if durable:
            os.fsync(stream.fileno())


def atomic_bytes(path, raw):
    """Publish complete bytes in the destination directory, never half a PNG."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb', buffering=0) as stream:
            if stream.write(raw) != len(raw):
                raise EvidenceError('evidence_short_write')
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


class FrameRef(dict):
    """JSON-compatible observation. It owns metadata, never an unbounded image."""
    def __init__(self, store, **data):
        super().__init__(kind='frame_observation', **data)
        self.store = store

    def persist(self, reason='ledger', roi=None, full=False):
        return self.store.persist(self, reason, roi=roi, full=full)


def protect(value, reason='ledger'):
    """Resolve live references BEFORE a durable journal is appended."""
    if isinstance(value, FrameRef):
        return value.persist(reason)
    if isinstance(value, dict):
        return {k: protect(v, reason) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [protect(v, reason) for v in value]
    return value


def reference(nav, image=None):
    store = getattr(nav, 'evidence_store', None)
    if isinstance(store, EvidenceStore):
        return store.reference(image) if image is not None else store.latest
    return str(nav.output)  # lightweight fake ports and old adapters


def capture(nav, name):
    if isinstance(getattr(nav, 'evidence_store', None), EvidenceStore) or 'capture' in vars(nav):
        return nav.capture(name)
    return nav.screenshot(name)


def checkpoint(nav, reason, count=1, full=False):
    store = getattr(nav, 'evidence_store', None)
    if not isinstance(store, EvidenceStore):
        return str(getattr(nav, 'output', ''))
    return store.checkpoint(reason, count, full=full)


def keep_recent(evidence, ref):
    """Keep durable checkpoints and two pending observations, not every poll."""
    pending = [x for x in evidence if isinstance(x, FrameRef) and not x.get('path')]
    evidence[:] = [x for x in evidence if not isinstance(x, FrameRef) or x.get('path')]
    evidence.extend(pending[-1:])
    if ref is not None:
        evidence.append(ref)


def restore_crop(path, manifest):
    """Explicit legacy recognition bridge; unknown pixels remain black.

    Only a recorded, hash-verified crop can be positioned on a canvas. It is
    not an original screenshot and must not be exported as original evidence.
    """
    path, manifest = Path(path).resolve(), Path(manifest)
    if not manifest.is_file():
        return None
    for line in reversed(manifest.read_text(encoding='utf8').splitlines()):
        row = json.loads(line)
        if row.get('path') != str(path):
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256']:
            raise EvidenceError('evidence_hash_mismatch')
        image = read_color_image(path); x,y,w,h = row['crop_roi']
        width,height = row['original_size']
        if image is None or image.shape[:2] != (h,w):
            raise EvidenceError('evidence_crop_shape_mismatch')
        canvas = np.zeros((height,width,3), dtype=np.uint8)
        canvas[y:y+h,x:x+w] = image
        return canvas
    return None


def derived(nav, crop, original, roi):
    store = getattr(nav, 'evidence_store', None)
    if isinstance(store, EvidenceStore):
        store.derive(crop, original, roi)
    return crop


def evidence_boundary(reason, count=2):
    """Checkpoint only after the existing business predicate has succeeded."""
    def decorate(fn):
        @functools.wraps(fn)
        def wrapped(self, *args, **kwargs):
            result = fn(self, *args, **kwargs)
            checkpoint(self.nav, reason, count=count)
            return result
        return wrapped
    return decorate


class EvidenceStore:
    def __init__(self, root, mode='normal', source=None, max_frames=12, max_bytes=32*1024*1024, config=None):
        if mode not in ('normal', 'offline', 'debug', 'sample'):
            raise ValueError('invalid_evidence_mode')
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lease = EvidenceLease(self.root)
        self.output = self.root
        self.mode, self.source = mode, Path(source).resolve() if source else None
        self.config_sha256 = hashlib.sha256(json.dumps(config or {}, sort_keys=True).encode()).hexdigest()
        self.max_frames, self.max_bytes = max_frames, max_bytes
        self.run_id, self.sequence = uuid.uuid4().hex, 0
        self.frames = OrderedDict()
        self.derived = {}
        self.latest = None
        self.lock = threading.RLock()
        self.blobs = {}
        self.closed = False
        self.disposable = set()
        marker = self.root/'evidence-retention.json'
        if marker.exists():
            previous = json.loads(marker.read_text(encoding='utf8'))
            if previous.get('schema') == 'langrisser-disposable-v1':
                self.disposable.update(previous.get('disposable', []))
        self.last_debug = 0.
        self.debug_bytes = 0
        self.stats = dict(captures=0, encodes=0, png_writes=0, png_bytes=0,
                          deduplicated=0, checkpoints=0, offline_references=0,
                          diagnostic_dropped=0)
        source_bytes = self.source.read_bytes() if self.source else None
        self.source_sha = hashlib.sha256(source_bytes).hexdigest() if source_bytes else None
        self.source_pixels = cv2.imdecode(np.frombuffer(source_bytes,dtype=np.uint8),cv2.IMREAD_COLOR) if source_bytes else None
        atomic_bytes(self.root/'evidence-retention.json', json.dumps(dict(
            schema='langrisser-disposable-v1', completed=False, disposable=[])).encode())

    def set_output(self, output):
        with self.lock:
            if self.closed:
                raise EvidenceError('evidence_store_closed')
            self.flush()
            self.output = Path(output).resolve()
            self.output.mkdir(parents=True, exist_ok=True)
            # Old references retain their original destination in their metadata.
            self.frames.clear(); self.derived.clear(); self.latest = None

    def capture(self, image, label, job_id=None):
        if image is None:
            raise EvidenceError('empty_frame')
        with self.lock:
            if self.closed:
                raise EvidenceError('evidence_store_closed')
            self.sequence += 1
            pixels = np.array(image, copy=True, order='C')
            pixels.flags.writeable = False
            ref = FrameRef(self, frame_id=f'{self.run_id}:{self.sequence}', label=str(label),
                           captured_at=datetime.now(timezone.utc).isoformat(),
                           monotonic_ns=time.monotonic_ns(), job_id=job_id,
                           config_sha256=self.config_sha256,
                           original_size=[pixels.shape[1], pixels.shape[0]],
                           manifest=str(self.output/'frames.jsonl'), pixels_retained=False)
            if self.mode == 'offline':
                original = self.source is not None and np.array_equal(pixels,self.source_pixels)
                ref.update(mode='offline', source=str(self.source) if original else None,
                           source_sha256=self.source_sha if original else None)
            self.frames[ref['frame_id']] = dict(ref=ref, image=pixels, regions=[], observations=[])
            self.latest = ref
            self.stats['captures'] += 1
            append_json(ref['manifest'], dict(event='capture', **ref))
            while (len(self.frames)>self.max_frames or
                   sum(f['image'].nbytes for f in self.frames.values())>self.max_bytes):
                self.frames.popitem(last=False)
            self.derived = {k:v for k,v in self.derived.items()
                            if v[0]() is not None and v[1] in self.frames}
            if self.mode == 'debug' and time.monotonic()-self.last_debug >= 1:
                self.last_debug = time.monotonic()
                self.persist(ref, 'debug_sample', full=True, diagnostic=True)
            return pixels

    def reference(self, image):
        for frame in reversed(list(self.frames.values())):
            if frame['image'] is image:
                return frame['ref']
        entry = self.derived.get(id(image))
        if entry and entry[0]() is image and entry[1] in self.frames:
            return self.frames[entry[1]]['ref']
        return None

    def derive(self, crop, original, roi):
        ref = self.reference(original)
        if ref is not None:
            self.derived[id(crop)] = (weakref.ref(crop), ref['frame_id'], tuple(roi))

    def observe(self, image, params, detail, label):
        ref = self.reference(image)
        if ref is None:
            return
        frame = self.frames.get(ref['frame_id'])
        if frame is None:
            return
        rec = detail.nodes[0].recognition if detail and detail.nodes else None
        hits = list(rec.filtered_results) if rec and rec.hit else []
        boxes = [list(h.box) for h in hits if hasattr(h, 'box')]
        if hits and not boxes and getattr(params, 'roi', None):
            boxes = [list(params.roi)]
        entry = self.derived.get(id(image))
        if entry and entry[0]() is image:
            ox, oy, ow, oh = entry[2]
            boxes = [[ox+x*ow/image.shape[1], oy+y*oh/image.shape[0],
                      w*ow/image.shape[1], h*oh/image.shape[0]] for x,y,w,h in boxes]
        # Preserve query metadata as well as actual hits. Padding adds context;
        # task checkpoints can supply an explicit semantic region if necessary.
        observation = dict(label=label, hit=bool(hits), boxes=boxes,
                           roi=list(getattr(params, 'roi', ()) or ()),
                           detail=getattr(rec, 'raw_detail', None))
        frame['observations'].append(observation)
        frame['regions'].extend(boxes)
        append_json(ref['manifest'], dict(event='recognition', frame_id=ref['frame_id'], **observation))

    def persist(self, ref, reason, roi=None, full=False, diagnostic=False, export_target=None):
        with self.lock:
            if ref.get('path') and roi is None and not full and not diagnostic and export_target is None:
                return ref['path']
            if self.closed:
                raise EvidenceError('evidence_store_closed')
            frame = self.frames.get(ref['frame_id'])
            if frame is None:
                if ref.get('path'):
                    return ref['path']
                raise EvidenceError('evidence_frame_expired: '+ref['frame_id'])
            image = frame['image']; height, width = image.shape[:2]
            if roi is None and not full:
                boxes = frame['regions']
                if not boxes:
                    raise EvidenceError('evidence_roi_missing: '+ref['label'])
                x = max(0, int(min(b[0] for b in boxes))-16)
                y = max(0, int(min(b[1] for b in boxes))-16)
                right = min(width, int(np.ceil(max(b[0]+b[2] for b in boxes)))+16)
                bottom = min(height, int(np.ceil(max(b[1]+b[3] for b in boxes)))+16)
                roi = (x, y, right-x, bottom-y)
                label = ref['label'].lower()
                # A bare counter is insufficient: keep the owning card row or
                # page header. These are storage crops, never recognition ROIs.
                if re.search(r'(list[-_]reward|card-reward)', label):
                    y = max(0, bottom-175)
                    roi = (min(x,325), y, max(right,980)-min(x,325), bottom-y)
                elif 'reward' in label and bottom <= 160:
                    roi = (min(x,400), 0, width-min(x,400), max(bottom,150))
                elif 'result' in label and bottom <= 200:
                    # A generic settlement title alone cannot identify the
                    # dungeon. Its header preserves the owning page too.
                    roi = (min(x,400), 0, width-min(x,400), max(bottom,150))
                # Template hits can cover only "Lv70" or the confirm button.
                # Preserve the whole owning dialog, including long stage names.
                if any(o['hit'] and re.search(r'confirm|dialog',o['label'],re.I)
                       for o in frame['observations']):
                    rx,ry,rw,rh = roi
                    left,top = min(rx,300),min(ry,150)
                    right,bottom = min(width,max(rx+rw,980)),min(height,max(ry+rh,550))
                    roi = (left,top,right-left,bottom-top)
            if ref.get('path') and not diagnostic and list(roi or ()) == ref.get('requested_roi'):
                return ref['path']
            roi = (0,0,width,height) if full else tuple(map(int, roi))
            x,y,w,h = roi
            if min(x,y)<0 or min(w,h)<=0 or x+w>width or y+h>height:
                raise EvidenceError('evidence_roi_invalid')
            directory = Path(ref['manifest']).parent
            # Repeated immutable fixture frames reference the original; no PNG
            # encoding, and mutations/synthetic images are never mislabeled.
            original_source = (self.mode=='offline' and self.source is not None and
                               np.array_equal(image, self.source_pixels))
            if original_source:
                if hashlib.sha256(self.source.read_bytes()).hexdigest() != self.source_sha:
                    raise EvidenceError('offline_source_changed')
                path = self.source; digest = self.source_sha
                self.stats['offline_references'] += 1
                stored_roi = (0,0,width,height)
            elif self.mode=='offline' and not full:
                # A synthetic successful test keeps observation metadata only.
                ref.update(pixels_retained=False, source=None)
                return dict(ref)
            else:
                crop = np.ascontiguousarray(image[y:y+h,x:x+w])
                key = hashlib.sha256(str(crop.shape).encode()+crop.tobytes()).hexdigest()
                blob_key = (key, diagnostic, str(export_target) if export_target else None)
                path = self.blobs.get(blob_key)
                if path is None:
                    self.stats['encodes'] += 1
                    ok, encoded = cv2.imencode('.png', crop)
                    if not ok:
                        raise EvidenceError('png_encode_failed')
                    raw = encoded.tobytes(); digest = hashlib.sha256(raw).hexdigest()
                    if diagnostic and self.debug_bytes+len(raw)>128*1024*1024:
                        self.stats['diagnostic_dropped'] += 1
                        return None
                    path = self.root/('diagnostic-images' if diagnostic else 'evidence-images')/(digest+'.png')
                    if export_target is not None:
                        path = Path(export_target).resolve()
                        if path.parent != directory or path.suffix != '.png':
                            raise EvidenceError('sample_export_path_invalid')
                    if path.exists():
                        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                            raise EvidenceError('evidence_existing_hash_mismatch')
                        self.stats['deduplicated'] += 1
                    else:
                        atomic_bytes(path, raw)
                        self.stats['png_writes'] += 1; self.stats['png_bytes'] += len(raw)
                    if diagnostic:
                        self.debug_bytes += len(raw)
                        self.disposable.add(str(path.relative_to(self.root)))
                    self.blobs[blob_key] = path
                else:
                    digest = path.stem
                    self.stats['deduplicated'] += 1
                stored_roi = roi
            receipt = dict(event='persist', frame_id=ref['frame_id'], reason=reason,
                           captured_at=ref['captured_at'], monotonic_ns=ref['monotonic_ns'],
                           job_id=ref['job_id'], config_sha256=self.config_sha256,
                           path=str(path), sha256=digest, crop_roi=list(stored_roi),
                           requested_roi=list(roi), original_size=[width,height],
                           full_frame_reason=(reason if full else 'recognized_regions_span_frame'
                                              if roi == (0,0,width,height) else None),
                           protected=not diagnostic, source_frame_saved=original_source or full,
                           observations=frame['observations'])
            append_json(directory/'evidence.jsonl', receipt, durable=not diagnostic)
            if not diagnostic:
                ref.update(path=str(path), pixels_retained=True, crop_roi=list(stored_roi),
                           requested_roi=list(roi), sha256=digest)
            self.stats['checkpoints'] += 1
            return str(path)

    def checkpoint(self, reason, count=1, full=False):
        frames = [f for f in self.frames.values()
                  if Path(f['ref']['manifest']).parent == self.output and (full or f['regions'])]
        refs = [f['ref'] for f in frames[-count:]]
        return [self.persist(ref, reason, full=full) for ref in refs]

    def failure(self, reason):
        # No controller calls or cancellation checks while preserving evidence.
        if self.mode == 'offline':
            # Expected negative tests are not failed test cases. The test
            # runner exports pixels only for an unexpected assertion/error.
            return [dict(f['ref']) for f in list(self.frames.values())[-3:]]
        return self.checkpoint('failure:'+str(reason), count=3, full=True)

    def flush(self):
        atomic_bytes(self.output/'evidence-summary.json', json.dumps(dict(
            schema_version=1, mode=self.mode, run_id=self.run_id, **self.stats), indent=2).encode())

    def close(self):
        if not self.closed:
            try:
                self.flush()
                atomic_bytes(self.root/'evidence-retention.json', json.dumps(dict(
                    schema='langrisser-disposable-v1', completed=True,
                    disposable=sorted(self.disposable))).encode())
            finally:
                self.closed=True
                self.lease.close()


class RecognitionJob:
    def __init__(self, job, store, image, params):
        self.job, self.store, self.image, self.params = job, store, image, params
        self.label, self.recorded = '', False

    def __getattr__(self, name):
        return getattr(self.job, name)

    def get(self):
        result = self.job.get()
        if not self.recorded:
            self.store.observe(self.image, self.params, result, self.label)
            self.recorded = True
        return result


class EvidenceTasker:
    """Transparent observer: the original Maa call and image remain unchanged."""
    def __init__(self, target, store):
        self.target, self.store = target, store

    def __getattr__(self, name):
        return getattr(self.target, name)

    def post_recognition(self, kind, params, image, *args, **kwargs):
        return RecognitionJob(self.target.post_recognition(kind, params, image, *args, **kwargs),
                              self.store, image, params)

    def post_task(self, entry, *args, **kwargs):
        pipeline = args[0] if args and isinstance(args[0],dict) else kwargs.get('pipeline_override', {})
        names = ' '.join([entry, *pipeline.keys()]) if isinstance(pipeline,dict) else entry
        if re.search(r'confirm|sweep|repeat|ball|lv70|hamburger', names, re.I):
            self.store.checkpoint('before_input:'+entry, count=1)
        return self.target.post_task(entry, *args, **kwargs)
