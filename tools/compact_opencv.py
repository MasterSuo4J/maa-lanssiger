"""The assistant's image operations backed by the OpenCV DLL already shipped with Maa.

Copied to the private Windows runtime only. The script ZIP uses opencv-python.
The builder checks calls in every shipped application module against this surface.
"""
from contextlib import contextmanager
import ctypes as C
import os
from pathlib import Path

import numpy as np

IMREAD_COLOR = 1
INTER_LINEAR, INTER_AREA = 1, 3
COLOR_BGR2GRAY, COLOR_GRAY2BGR, COLOR_BGR2HSV = 6, 8, 40
FONT_HERSHEY_SIMPLEX = 0
TM_CCOEFF_NORMED = 5

_bin = Path(__file__).resolve().parent / "maa/bin"
_search = os.add_dll_directory(str(_bin))
_cv = C.CDLL(str(_bin / "opencv_world4_maa.dll"))
_maa = C.CDLL(str(_bin / "MaaFramework.dll"))
_ptr, _int, _size, _ok = C.c_void_p, C.c_int, C.c_size_t, C.c_uint8


def _bind(lib, name, result, *args):
    func = getattr(lib, name)
    func.argtypes, func.restype = list(args), result
    return func


_new_header = _bind(_cv, "cvCreateMatHeader", _ptr, _int, _int, _int)
_set_data = _bind(_cv, "cvSetData", None, _ptr, _ptr, _int)
_release = _bind(_cv, "cvReleaseMat", None, C.POINTER(_ptr))
_resize = _bind(_cv, "cvResize", None, _ptr, _ptr, _int)
_color = _bind(_cv, "cvCvtColor", None, _ptr, _ptr, _int)
_difference = _bind(_cv, "cvAbsDiff", None, _ptr, _ptr, _ptr)
_match = _bind(_cv, "cvMatchTemplate", None, _ptr, _ptr, _ptr, _int)
_new_image = _bind(_maa, "MaaImageBufferCreate", _ptr)
_destroy_image = _bind(_maa, "MaaImageBufferDestroy", None, _ptr)
_set_encoded = _bind(_maa, "MaaImageBufferSetEncoded", _ok, _ptr, _ptr, _size)
_get_encoded = _bind(_maa, "MaaImageBufferGetEncoded", _ptr, _ptr)
_encoded_size = _bind(_maa, "MaaImageBufferGetEncodedSize", _size, _ptr)
_raw = _bind(_maa, "MaaImageBufferGetRawData", _ptr, _ptr)
_width = _bind(_maa, "MaaImageBufferWidth", _int, _ptr)
_height = _bind(_maa, "MaaImageBufferHeight", _int, _ptr)
_channels = _bind(_maa, "MaaImageBufferChannels", _int, _ptr)
_set_raw = _bind(_maa, "MaaImageBufferSetRawData", _ok, _ptr, _ptr, _int, _int, _int)


def _pixels(image):
    if image.dtype != np.uint8 or image.ndim not in (2, 3) or image.size == 0:
        raise ValueError("Expected a nonempty unsigned byte image")
    if image.ndim == 3 and image.shape[2] != 3:
        raise ValueError("Expected one or three channels")
    return np.ascontiguousarray(image)


def _type(image):
    if image.dtype == np.float32 and image.ndim == 2:
        return 5  # CV_32FC1 template score map
    return 16 if image.ndim == 3 else 0  # CV_8UC3 or CV_8UC1


@contextmanager
def _mat(image):
    height, width = image.shape[:2]
    header = _ptr(_new_header(height, width, _type(image)))
    if not header.value:
        raise MemoryError("OpenCV matrix header allocation failed")
    try:
        _set_data(header, image.ctypes.data, image.strides[0])
        yield header
    finally:
        _release(C.byref(header))


def resize(image, dsize, interpolation=INTER_LINEAR):
    image = _pixels(image)
    width, height = dsize
    if min(width, height) < 1 or interpolation not in (INTER_LINEAR, INTER_AREA):
        raise ValueError("Unsupported resize dimensions or interpolation")
    result = np.empty((height, width, *image.shape[2:]), dtype=np.uint8)
    with _mat(image) as source, _mat(result) as target:
        _resize(source, target, interpolation)
    return result


def cvtColor(image, code):
    image = _pixels(image)
    if code in (COLOR_BGR2GRAY, COLOR_BGR2HSV) and image.ndim == 3:
        shape = image.shape[:2] if code == COLOR_BGR2GRAY else image.shape
    elif code == COLOR_GRAY2BGR and image.ndim == 2:
        shape = (*image.shape, 3)
    else:
        raise ValueError("Unsupported color conversion or source channels")
    result = np.empty(shape, dtype=np.uint8)
    with _mat(image) as source, _mat(result) as target:
        _color(source, target, code)
    return result


def absdiff(first, second):
    first, second = _pixels(first), _pixels(second)
    if first.shape != second.shape:
        raise ValueError("absdiff images have different shapes")
    result = np.empty_like(first)
    with _mat(first) as left, _mat(second) as right, _mat(result) as target:
        _difference(left, right, target)
    return result


def matchTemplate(image, template, method):
    image, template = _pixels(image), _pixels(template)
    height = image.shape[0] - template.shape[0] + 1
    width = image.shape[1] - template.shape[1] + 1
    if min(height, width) < 1 or template.ndim != image.ndim or method != TM_CCOEFF_NORMED:
        raise ValueError("Unsupported template geometry or comparison")
    result = np.empty((height, width), dtype=np.float32)
    with _mat(image) as source, _mat(template) as pattern, _mat(result) as target:
        _match(source, pattern, target, method)
    return result


def imdecode(data, flags):
    if flags != IMREAD_COLOR or data.dtype != np.uint8:
        raise ValueError("Expected encoded image bytes in color mode")
    data = np.ascontiguousarray(data)
    handle = _new_image()
    try:
        if not data.size or not _set_encoded(handle, data.ctypes.data, data.nbytes):
            return None
        height, width, channels = _height(handle), _width(handle), _channels(handle)
        if not height or not width:
            return None
        if channels != 3:
            raise ValueError("Unexpected decoded image channels")
        pixels = C.string_at(_raw(handle), height * width * channels)
        return np.frombuffer(pixels, np.uint8).reshape(height, width, channels).copy()
    finally:
        _destroy_image(handle)


def imread(path, flags=IMREAD_COLOR):
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return imdecode(np.frombuffer(data, np.uint8), flags)


def imencode(extension, image):
    if extension != ".png":
        raise ValueError("Only PNG evidence is supported")
    image = _pixels(image)
    height, width = image.shape[:2]
    handle = _new_image()
    try:
        if not _set_raw(handle, image.ctypes.data, width, height, _type(image)):
            return False, None
        data = _get_encoded(handle)
        if not data:
            return False, None
        return True, np.frombuffer(C.string_at(data, _encoded_size(handle)), np.uint8).copy()
    finally:
        _destroy_image(handle)


def imwrite(path, image):
    path = Path(path)
    ok, data = imencode(path.suffix.lower(), image)
    if not ok:
        return False
    try:
        path.write_bytes(data.tobytes())
    except OSError:
        return False
    return True


class _Point(C.Structure):
    _fields_ = [("x", _int), ("y", _int)]


class _Scalar(C.Structure):
    _fields_ = [("values", C.c_double * 4)]


class _Font(C.Structure):
    _fields_ = [
        ("name", C.c_char_p), ("color", _Scalar), ("face", _int),
        ("ascii", _ptr), ("greek", _ptr), ("cyrillic", _ptr),
        ("horizontal", C.c_float), ("vertical", C.c_float), ("shear", C.c_float),
        ("thickness", _int), ("spacing", C.c_float), ("line_type", _int),
    ]


_init_font = _bind(_cv, "cvInitFont", None, C.POINTER(_Font), _int, C.c_double, C.c_double,
                   C.c_double, _int, _int)
_put_text = _bind(_cv, "cvPutText", None, _ptr, C.c_char_p, _Point, C.POINTER(_Font), _Scalar)


def putText(image, text, origin, face, scale, color, thickness=1):
    """Draw the verification glyphs used by the packaged OCR smoke test."""
    if face != FONT_HERSHEY_SIMPLEX or len(color) != 3:
        raise ValueError("Unsupported verification font or color")
    if not image.flags.c_contiguous or not image.flags.writeable:
        raise ValueError("Expected a writable contiguous image")
    _pixels(image)
    font = _Font()
    _init_font(C.byref(font), face, scale, scale, 0, thickness, 8)
    with _mat(image) as target:
        _put_text(target, text.encode("ascii"), _Point(*origin), C.byref(font),
                  _Scalar((C.c_double * 4)(*color, 0)))
    return image
