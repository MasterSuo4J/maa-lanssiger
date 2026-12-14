"""Assemble an isolated CPython 3.11.9 x64 runtime for the offline Windows UI.

Run on Windows with the python.org 3.11.9 x64 installation (Tcl/Tk enabled).
Pass an empty runtime directory. Pinned PyPI wheels are cached in --wheel-cache.
The Microsoft x64 VC Minimum redistributable CAB can come from Microsoft's
redistributable layout or the machine's installer cache via --vc-cab.
"""
import argparse
import hashlib
import html
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile


WHEELS = {
    "maafw-5.12.3-py3-none-win_amd64.whl": "91d24bcac59fe39392fc8c56ffa50e5d8c88130da8f10c9b8d003521f592854c",
    "MaaAgentBinary-1.0.1-py3-none-any.whl": "d97bcc9f35b52add199b287932511ecfcddcb83930c6b532d1c7010b432ec8bf",
    "numpy-2.1.3-cp311-cp311-win_amd64.whl": "d89dd2b6da69c4fff5e39c28a382199ddedc3a5be5390115608345dec660b9e2",
    "opencv_python_headless-4.11.0.86-cp37-abi3-win_amd64.whl": "6c304df9caa7a6a5710b91709dd4786bf20a74d57672b3c31f7033cc638174ca",
    "StrEnum-0.4.15-py3-none-any.whl": "a30cda4af7cc6b5bf52c8055bc4bf4b2b6b14a93b574626da33df53cf7740659",
    "tzdata-2025.2-py2.py3-none-any.whl": "1a403fada01ff9221ca8044d701868fa132215d84beb92242d9acd2147f667a8",
}
VC_SHA256 = "6e8ee73933678c55973e83366e48e948b394c7a36743a36b7224c95de979b13f"
VC_DLLS = ("concrt140", "msvcp140", "msvcp140_1", "msvcp140_2", "msvcp140_atomic_wait",
           "msvcp140_codecvt_ids", "vcruntime140", "vcruntime140_1", "vcruntime140_threads")
UNUSED_STDLIB = {"ensurepip", "idlelib", "lib2to3", "site-packages", "test", "tests", "turtledemo", "venv"}
ORT_WHEEL = ("https://files.pythonhosted.org/packages/1e/f5/9d995a685f97508b3254f17015b4a78641b0625e79480a7aed7a7a105d7c/"
             "onnxruntime-1.19.2-cp311-cp311-win_amd64.whl")
NOTICES = {
    "ONNX-Runtime-LICENSE": (ORT_WHEEL, "c250d6278f0b47a6439fb7592b08b58a55eb9f535aa49a1db63211c3f982b674"),
    "ONNX-Runtime-ThirdPartyNotices.txt": (ORT_WHEEL, "fac5bb85f568b38fd8f3a6aea32737985841f23a1a43e9ce952f79474f883aa9"),
    "Visual-C-V14-License-Redistributable_and_Runtime_ENU.docx": (
        "https://visualstudio.microsoft.com/wp-content/uploads/2025/10/Visual-C-V14-License-Redistributable_and_Runtime_ENU.docx",
        "08651651a7602fc7c0e2763de0fde1ff9f868df2780597cd1775ee9d6441c783"),
    "Tcl-LICENSE.txt": ("https://raw.githubusercontent.com/tcltk/tcl/core-8-6-13/license.terms",
                        "c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16"),
    "DirectML-1.15.4-License.txt": ("https://www.nuget.org/packages/Microsoft.AI.DirectML/1.15.4/License",
                                   "47cd08c9e376d674c1b4935d1ba846babf9a8470467d91be8b793260238ce2d1"),
    "OpenCV-4.12.0-LICENSE.txt": ("https://raw.githubusercontent.com/opencv/opencv/4.12.0/LICENSE",
                                "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
    "FastDeploy-LICENSE.txt": ("https://raw.githubusercontent.com/PaddlePaddle/FastDeploy/develop/LICENSE",
                               "e8b21073737fa3549e35708e35365424f3b86c521871cabe138429f03b62e424"),
}


def checked_file(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Download or source mismatch: {path.name}")


def install_notices(runtime, cache):
    output = runtime / "notices"
    output.mkdir()
    downloads = {}
    for name, (url, expected) in NOTICES.items():
        path = cache / name
        if not path.is_file():
            if url not in downloads:
                with urllib.request.urlopen(url, timeout=60) as response:
                    downloads[url] = response.read()
            data = downloads[url]
            if url == ORT_WHEEL:
                with zipfile.ZipFile(io.BytesIO(data)) as wheel:
                    data = wheel.read("onnxruntime/" + name.removeprefix("ONNX-Runtime-"))
            elif name.startswith("DirectML-"):
                contents = re.search(r'<pre class="license-file-contents custom-license-container">(.*?)</pre>',
                                     data.decode("utf-8"), flags=re.DOTALL)
                if not contents:
                    raise ValueError("NuGet did not return the DirectML license text.")
                data = html.unescape(contents[1]).replace("\r\n", "\n").lstrip("\ufeff").encode("utf-8")
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(f"Publisher notice mismatch: {name}")
            path.write_bytes(data)
        checked_file(path, expected)
        shutil.copyfile(path, output / name)


def install_wheels(runtime, wheel_cache, *, compact_opencv=True):
    packages = runtime / "packages"
    packages.mkdir()
    wheel_cache.mkdir(parents=True, exist_ok=True)
    for name, expected in WHEELS.items():
        if compact_opencv and name.startswith("opencv_python_headless-"):
            shutil.copyfile(Path(__file__).with_name("compact_opencv.py"), packages / "cv2.py")
            continue
        path = wheel_cache / name
        if not path.is_file():
            project, version = name.split("-")[:2]
            with urllib.request.urlopen(f"https://pypi.org/pypi/{project}/{version}/json", timeout=30) as response:
                files = json.load(response)["urls"]
            url = next(f["url"] for f in files if f["filename"] == name and f["digests"]["sha256"] == expected)
            with urllib.request.urlopen(url, timeout=90) as response:
                data = response.read()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError(f"Download mismatch: {name}")
            path.write_bytes(data)
        checked_file(path, expected)
        with zipfile.ZipFile(path) as wheel:
            for item in wheel.infolist():
                parts = Path(item.filename).parts
                if item.is_dir() or "__pycache__" in parts:
                    continue
                if parts[0] == "cv2" and (
                    item.filename.startswith("cv2/opencv_videoio_ffmpeg") or item.filename.endswith(".xml")
                ):
                    continue
                if parts[0] == "numpy" and ({"tests", "include"} & set(parts)):
                    continue
                wheel.extract(item, packages)


def install_cpython(runtime):
    if platform.machine().upper() != "AMD64" or os.name != "nt" or sys.version_info[:3] != (3, 11, 9):
        raise RuntimeError("Use python.org CPython 3.11.9 for Windows x64 with Tcl/Tk installed.")
    prefix = Path(sys.base_prefix)
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python311.dll", "LICENSE.txt"):
        shutil.copyfile(prefix / name, runtime / name)
    with zipfile.ZipFile(runtime / "python311.zip", "w", compression=zipfile.ZIP_STORED) as lib:
        stdlib = prefix / "Lib"
        for folder, dirs, files in os.walk(stdlib):
            dirs[:] = sorted(d for d in dirs if d not in UNUSED_STDLIB and d != "__pycache__")
            for name in sorted(files):
                if name.endswith(".py"):
                    path = Path(folder) / name
                    info = zipfile.ZipInfo(path.relative_to(stdlib).as_posix())
                    lib.writestr(info, path.read_bytes())
    # DLL search also covers the interpreter's directory for extension dependencies.
    for path in (prefix / "DLLs").iterdir():
        if path.suffix.lower() in {".pyd", ".dll"} and not path.name.startswith("_test") and path.name != "_ctypes_test.pyd":
            shutil.copyfile(path, runtime / path.name)
    for name in ("tcl8", "tcl8.6", "tk8.6"):
        shutil.copytree(prefix / "tcl" / name, runtime / "tcl" / name,
                        ignore=shutil.ignore_patterns("demos", "*.lib", "*.sh"))
    (runtime / "python311._pth").write_text("python311.zip\n.\npackages\n..\n", encoding="ascii")


def install_vc(runtime, cab):
    if not cab:
        cache = Path(os.environ["ProgramData"]) / "Package Cache"
        matches = sorted(cache.glob("*v14.51.36247/packages/vcRuntimeMinimum_amd64/cab1.cab"))
        if not matches:
            raise FileNotFoundError("Supply --vc-cab from the 14.51.36247 x64 VC Minimum redistributable.")
        cab = matches[0]
    checked_file(cab, VC_SHA256)
    with tempfile.TemporaryDirectory(prefix="langrisser-vc-") as work:
        subprocess.run(["expand.exe", str(cab), "-F:*", work], check=True, stdout=subprocess.DEVNULL)
        for name in VC_DLLS:
            shutil.copyfile(Path(work) / (name + ".dll_amd64"), runtime / (name + ".dll"))
    (runtime / "VC-Runtime-Notice.txt").write_text(
        "Microsoft Visual C++ Redistributable 14.51.36247 x64\n"
        "Microsoft Corporation. Microsoft Visual C++ Runtime license terms:\n"
        "https://aka.ms/VCRedistLicense\n", encoding="utf-8")


def build(runtime, wheel_cache, vc_cab, *, compact_opencv=True):
    runtime = runtime.resolve()
    if runtime.exists() and any(runtime.iterdir()):
        raise ValueError(f"Use an empty output directory: {runtime}")
    runtime.mkdir(parents=True, exist_ok=True)
    install_cpython(runtime)
    install_vc(runtime, vc_cab)
    install_wheels(runtime, wheel_cache, compact_opencv=compact_opencv)
    install_notices(runtime, wheel_cache)
    print(runtime)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--wheel-cache", type=Path, default=Path(tempfile.gettempdir()) / "langrisser-wheels")
    parser.add_argument("--vc-cab", type=Path)
    parser.add_argument("--compact-opencv", action=argparse.BooleanOptionalAction, default=True,
                        help="Bind assistant image operations to the OpenCV DLL bundled with MaaFramework (default)")
    options = parser.parse_args()
    build(options.runtime, options.wheel_cache, options.vc_cab, compact_opencv=options.compact_opencv)
