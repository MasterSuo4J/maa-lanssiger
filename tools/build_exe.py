"""Build a self-contained Windows x64 launcher from a prepared application + runtime."""
import argparse
import ast
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import shutil
import stat
import subprocess
import tempfile
import zipfile


LIMIT = 100_000_000
ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "tools/launcher/Program.cs"
DECODER_SHA256 = "adf62bfb345ea21e32eafc14d9aedc6fe064cfab2a0bcb972b28c435f1ef1dc4"
MODELS = {"resource/model/ocr/det.onnx", "resource/model/ocr/rec.onnx"}
EXE_NAME = "maa-lanssiger-windows-x64.exe"


def assembly_info(release):
    version = f"{release.year}.{release.month}.{release.day}.0"
    return f"""using System.Reflection;
[assembly: AssemblyTitle("梦幻模拟战助手")]
[assembly: AssemblyDescription("MaaFramework 日常任务助手")]
[assembly: AssemblyProduct("梦幻模拟战助手")]
[assembly: AssemblyVersion("{version}")]
[assembly: AssemblyFileVersion("{version}")]
[assembly: AssemblyInformationalVersion("{release:%Y.%m.%d}")]
"""


def sign_and_verify(candidate, thumbprint, timestamp_url):
    """Use an existing code-signing identity in the current user's Windows store."""
    tool = shutil.which("signtool.exe")
    if not tool:
        raise FileNotFoundError("Run from a Windows SDK developer shell with SignTool on PATH.")
    subprocess.run([tool, "sign", "/s", "My", "/sha1", thumbprint, "/fd", "SHA256",
                    "/tr", timestamp_url, "/td", "SHA256", str(candidate)], check=True)
    # SignTool also returns a nonzero code for warnings such as a missing timestamp.
    subprocess.run([tool, "verify", "/pa", "/all", "/tw", str(candidate)], check=True)


def check_compact_image_api(staging):
    binding = staging / "runtime/packages/cv2.py"
    if not binding.is_file():
        return
    expected = Path(__file__).with_name("compact_opencv.py")
    if binding.read_bytes() != expected.read_bytes():
        raise ValueError("Compact image binding differs from the current source")
    definitions = ast.parse(binding.read_bytes()).body
    supported = {node.name for node in definitions if isinstance(node, ast.FunctionDef)
                 and not node.name.startswith("_")}
    for statement in definitions:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                supported.update(node.id for node in ast.walk(target) if isinstance(node, ast.Name)
                                 and node.id.isupper() and not node.id.startswith("_"))
    for source in staging.rglob("*.py"):
        if source.is_relative_to(staging / "runtime"):
            continue
        tree = ast.parse(source.read_bytes())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.asname or "cv2" for alias in node.names if alias.name == "cv2")
            elif isinstance(node, ast.ImportFrom) and node.module == "cv2":
                if any(alias.name not in supported for alias in node.names):
                    raise ValueError(f"Unsupported compact OpenCV import in {source}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in names:
                if node.attr not in supported:
                    raise ValueError(f"Unsupported compact OpenCV operation in {source}: {node.attr}")


def build(staging, output, decoder, release, thumbprint, timestamp_url):
    staging, output = staging.resolve(strict=True), output.resolve()
    if output.suffix.lower() != ".exe" or output.is_relative_to(staging):
        raise ValueError("Choose an output .exe outside the staging directory")
    for name in ("runtime/python.exe", "config.json", "ui/__main__.py"):
        if not (staging / name).is_file():
            raise ValueError(f"Missing staged file: {name}")
    check_compact_image_api(staging)
    windows = Path(os.environ["SystemRoot"])
    compiler = windows / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="maa-friend-build-", dir=output.parent) as temporary:
        temp = Path(temporary)
        payload = temp / "payload.zip"
        contents = []
        with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            for file in sorted(staging.rglob("*")):
                name = file.relative_to(staging)
                if name.parts[0].lower() == "runs" or getattr(file.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError(f"Runtime data or linked content in staging: {name}")
                if file.is_file():
                    contents.append(name)
                    member = name.as_posix()
                    data = file.read_bytes()
                    if member in MODELS:
                        # Put bytes from corresponding positions in float weights together for LZMA.
                        # This is reversible for the whole protobuf, including its unaligned tail.
                        aligned = len(data) - len(data) % 4
                        data = b"".join(data[i:aligned:4] for i in range(4)) + data[aligned:]
                        member += ".byteplanes"
                    info = zipfile.ZipInfo(member, (1980, 1, 1, 0, 0, 0))
                    archive.writestr(info, data)
        # All release members share one compression dictionary; the outer archive has one ASCII name.
        archiver = shutil.which("7z.exe") or str(Path(os.environ["ProgramFiles"]) / "7-Zip/7z.exe")
        subprocess.run([archiver, "a", "-t7z", "-mx=9", "-m0=BCJ", "-m1=LZMA2:d=128m:fb=273", "-mmt=4",
                        "-mtm=off", "-mta=off", "-mtc=off", "payload.7z", "payload.zip"],
                       cwd=temp, check=True, stdout=subprocess.DEVNULL)
        compressed = temp / "payload.7z"
        with compressed.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with payload.open("rb") as stream:
            zip_digest = hashlib.file_digest(stream, "sha256").hexdigest()
        decoder = decoder.resolve(strict=True)
        if hashlib.sha256(decoder.read_bytes()).hexdigest() != DECODER_SHA256:
            raise ValueError("Bundled LZMA SDK decoder mismatch")
        (temp / "PayloadId.cs").write_text(
            'internal static class PayloadId { public const string Sha256 = "' + digest
            + '", ZipSha256 = "' + zip_digest + '", DecoderSha256 = "' + DECODER_SHA256 + '"; }\n',
            encoding="ascii")
        (temp / "AssemblyInfo.cs").write_text(assembly_info(release), encoding="utf-8-sig")
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                        "/debug-", "/reference:System.IO.Compression.dll",
                        "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                        "/resource:payload.7z,application.7z", f"/resource:{decoder},decoder.exe",
                        f"/resource:{LAUNCHER.with_name('LZMA-SDK.txt').resolve()},LZMA-SDK.txt", "/out:" + EXE_NAME,
                        str(LAUNCHER.resolve()), "PayloadId.cs", "AssemblyInfo.cs"], cwd=temp, check=True)
        candidate = temp / EXE_NAME
        if thumbprint:
            sign_and_verify(candidate, thumbprint, timestamp_url)
        size = candidate.stat().st_size
        if size > LIMIT:
            raise ValueError(f"EXE is {size:,} bytes, exceeding the {LIMIT:,} byte limit")
        with candidate.open("rb") as stream:
            executable_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        candidate.replace(output)
    print(json.dumps(dict(exe=str(output), version=release.strftime("%Y.%m.%d"),
                          signed=bool(thumbprint), files=len(contents), bytes=size, limit=LIMIT,
                          sha256=executable_hash), ensure_ascii=False))


def package(runtime, output, decoder, release, thumbprint, timestamp_url):
    """Use tracked app files and the verified OCR data. Never stage personal settings."""
    subprocess.run([sys.executable, str(ROOT / "setup_ocr.py")], check=True)
    paths = subprocess.check_output([
        "git", "ls-files", "-z", "--", "licenses", "resource", "modules", "runner",
        "shared", "ui", "verification", "configs/ui/example-default-three-v3.json",
        "capture-provenance.json", "framework_runtime.py", "navigation.py", "start_ui.pyw",
    ], cwd=ROOT).decode("utf-8").strip("\0").split("\0")
    paths.extend(sorted(MODELS | {"resource/model/ocr/keys.txt"}))
    with tempfile.TemporaryDirectory(prefix="maa-build-") as directory:
        staging = Path(directory)
        for name in paths:
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        shutil.copyfile(ROOT / "config.example.json", staging / "config.json")
        shutil.copytree(runtime, staging / "runtime")
        build(staging, output, decoder, release, thumbprint, timestamp_url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=ROOT / "build/runtime")
    parser.add_argument("--decoder", type=Path, default=ROOT / "build/7zdec.exe")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / EXE_NAME)
    parser.add_argument("--version", type=lambda s: datetime.strptime(s, "%Y.%m.%d").date(),
                        default=date.today(), metavar="YYYY.MM.DD")
    parser.add_argument("--sign-thumbprint", help="Windows code signing certificate thumbprint")
    parser.add_argument("--timestamp-url", help="RFC 3161 timestamp service URL")
    args = parser.parse_args()
    if args.sign_thumbprint is not None or args.timestamp_url is not None:
        if not re.fullmatch(r"[0-9A-Fa-f]{40}", args.sign_thumbprint or ""):
            parser.error("Specify the 40-digit hexadecimal certificate thumbprint.")
        if not re.fullmatch(r"https?://[^\s]+", args.timestamp_url or ""):
            parser.error("Signing requires --timestamp-url with an RFC 3161 service URL.")
    package(args.runtime, args.output, args.decoder, args.version, args.sign_thumbprint, args.timestamp_url)
