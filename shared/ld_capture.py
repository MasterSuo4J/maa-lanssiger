"""A capture-only LDPlayer controller, calibrated against the leased ADB controller."""
from pathlib import Path
import time
import zlib

import cv2
import numpy as np
from maa.controller import AdbController
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from maa.toolkit import Toolkit


def _check_image(image):
    if not isinstance(image, np.ndarray) or image.dtype != np.uint8 or image.shape != (720, 1280, 3):
        raise ValueError('invalid_1280x720_bgr_frame')


def restore_portrait_buffer(raw):
    """Undo the native bottom-up row flip with 720 pixels per physical row."""
    _check_image(raw)
    # Reversing native rows, reshaping, transposing and flipping both output
    # axes is exactly equivalent to reversing columns before this reshape.
    return np.ascontiguousarray(raw[:, ::-1].reshape(1280, 720, 3).transpose(1, 0, 2))


def _thumbnail(image):
    return cv2.resize(image, (160, 90), interpolation=cv2.INTER_AREA)


def _distinctive(thumb):
    gray = cv2.cvtColor(thumb, cv2.COLOR_BGR2GRAY)
    tiles = gray.reshape(3, 30, 4, 40)
    return np.count_nonzero(tiles.std(axis=(1, 3)) >= 10) >= 5


def _coherent(image):
    # Misread row strides preserve local detail along just one axis.
    sample = image[:-1:4, :-1:4]
    across = cv2.absdiff(sample, image[:-1:4, 1::4]).mean()
    down = cv2.absdiff(sample, image[1::4, :-1:4]).mean()
    return max(across, down) <= 3 * min(across, down) + 8


def _distance(a, b):
    differences = cv2.absdiff(a, b)
    # Reject an isolated wrong panel even when the surrounding screen matches.
    tiles = differences.reshape(3, 30, 4, 40, 3).mean(axis=(1, 3, 4))
    return max(float(differences.mean()), float(tiles.max()) / 3)


def _local_change(a, b):
    # A number or button can change on an otherwise identical frozen page.
    changed = cv2.absdiff(a, b).max(axis=2) > 10
    return bool((changed.reshape(90, 8, 160, 8).sum(axis=(1, 3)) >= 12).any())


def _job(nav, job, timeout):
    if job.job_id <= 0:
        raise RuntimeError('invalid_ld_capture_job')
    end = time.monotonic() + min(timeout, nav.config['job_timeout_seconds'])
    while not job.done:
        nav.check_stop()
        if time.monotonic() >= end:
            raise TimeoutError('ld_capture_timeout')
        time.sleep(.002)
    if not job.succeeded:
        raise RuntimeError('ld_capture_job_failed')
    return job.job_id


class _LDCapture:
    def __init__(self, nav, controller, safe_capture):
        self.nav = nav
        self.lease = nav.lease
        self.address = nav.config['address']
        self._controller = controller
        self.safe_capture = safe_capture
        self.mode = None
        self.last_crc = None
        self.mismatch = None
        self.same_since = self.last_audit = 0.0
        self.closed = False

    def _guard(self):
        self.nav.check_stop()
        if (self.closed or self.nav.lease is not self.lease or not self.lease.locked
                or self.address != self.nav.config['address']):
            raise RuntimeError('ld_capture_lease_not_active')

    def _raw(self):
        self._guard()
        job_id = _job(self.nav, self._controller.post_screencap(), 1.0)
        raw = self._controller.cached_image
        _check_image(raw)
        return raw, job_id

    def _adb(self):
        self._guard()
        return self.safe_capture()

    def calibrate(self):
        fast_times, safe_times = [], []
        previous_mode = None
        for _ in range(2):
            started = time.perf_counter()
            raw, _ = self._raw()
            corrected = restore_portrait_buffer(raw)
            fast_times.append(time.perf_counter() - started)
            started = time.perf_counter()
            reference, _ = self._adb()
            safe_times.append(time.perf_counter() - started)
            _check_image(reference)
            target = _thumbnail(reference)
            if not _distinctive(target):
                raise ValueError('low_detail_reference')
            scores = sorted((_distance(_thumbnail(image), target), name)
                            for image, name in ((raw, 'native'), (corrected, 'portrait_buffer')))
            (best, mode), (other, _) = scores
            if best > 7 or other - best < 12 or (previous_mode and mode != previous_mode):
                raise ValueError('ambiguous_or_different_screen')
            previous_mode = mode
        fast, safe = max(fast_times), min(safe_times)
        if safe - fast < .015 or fast > safe * .75:
            raise ValueError('no_capture_speed_gain')
        self.last_audit = time.monotonic()
        self.nav.record('ld_capture_calibrated', mode=previous_mode, fast_ms=round(fast*1000, 2),
                        adb_ms=round(safe*1000, 2))
        self.mode = previous_mode

    def _disable(self, reason):
        self.mode = None
        self.mismatch = None
        self._controller = None
        self.nav.record('ld_capture_fallback', reason=reason)

    def _frame(self):
        raw, job_id = self._raw()
        image = restore_portrait_buffer(raw) if self.mode == 'portrait_buffer' else raw
        return image, job_id

    def capture(self):
        self._guard()
        if self.mode is None:
            return self._adb()
        try:
            image, job_id = self._frame()
            thumb = _thumbnail(image)
            detailed = _distinctive(thumb)
            if detailed and not _coherent(image):
                raise ValueError('incoherent_rows_or_columns')
            crc = zlib.crc32(image)
        except Exception as error:
            self._disable(str(error))
            return self._adb()

        now = time.monotonic()
        if crc != self.last_crc:
            self.last_crc, self.same_since = crc, now
        frozen = now - self.same_since >= .40
        if frozen or self.mismatch is not None or now - self.last_audit >= 3.0 or not detailed:
            reference, adb_job = self._adb()
            _check_image(reference)
            target = _thumbnail(reference)
            same_fast = self.mismatch is not None and crc == self.mismatch[0]
            differs = _distance(thumb, target) > 7 or ((frozen or same_fast) and _local_change(image, reference))
            if differs and self.mismatch is not None:
                # A transition can happen while the slower ADB sample is in flight.
                # Bracket it with another fast frame before retiring the channel.
                try:
                    after, _ = self._frame()
                    settled = np.array_equal(image, after)
                    differs = (_distance(_thumbnail(after), target) > 7
                               or (settled and _local_change(after, reference)))
                    if differs and (settled or np.array_equal(reference, self.mismatch[1])):
                        self._disable('frozen_or_different_from_adb')
                except Exception as error:
                    self._disable(str(error))
            self.mismatch = (crc, reference.copy()) if differs and self.mode is not None else None
            self.same_since = self.last_audit = time.monotonic()
            # We already paid for a newer authoritative frame and its job ID.
            return reference, adb_job
        return image, job_id

    def close(self):
        self.closed = True
        self.mode = None
        self._controller = None


def make_ld_capture(nav, adb_path, safe_capture):
    """Return a calibrated read-only sidecar or None; nav retains its input controller."""
    if nav.offline or nav.lease is None or not nav.lease.locked:
        return None
    sidecar = None
    try:
        nav.check_stop()
        devices = [dev for dev in Toolkit.find_adb_devices()
                   if dev.address == nav.config['address'] and Path(dev.adb_path).resolve() == Path(adb_path).resolve()
                   and dev.config.get('extras', {}).get('ld', {}).get('enable') is True]
        if len(devices) != 1:
            return None
        controller = AdbController(adb_path, nav.config['address'],
                                   screencap_methods=MaaAdbScreencapMethodEnum.EmulatorExtras,
                                   input_methods=MaaAdbInputMethodEnum.Null, config=devices[0].config)
        sidecar = _LDCapture(nav, controller, safe_capture)
        sidecar._guard()
        _job(nav, controller.post_connection(), 4.0)
        sidecar.calibrate()
        return sidecar
    except Exception as error:
        nav.record('ld_capture_fallback', reason=str(error))
        return None
    finally:
        if sidecar is not None and sidecar.mode is None:
            sidecar.close()
