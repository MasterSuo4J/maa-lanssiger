"""Build the Windows x64 installer or a fully extracted, portable ZIP."""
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
PORTABLE_EXE = "梦幻模拟战助手.exe"
PORTABLE_GUIDE = r"""梦幻模拟战助手 · ZIP 绿色版   {release:%Y.%m.%d}
适用系统  Windows 10 / 11 x64

一、启动
把整个 ZIP 解压到可写的本地文件夹，例如 D:\Games\LangrisserHelper。
双击「梦幻模拟战助手.exe」。请保留旁边的 app 文件夹，不要在压缩包内运行。
助手已包含 Python、MaaFramework、中文识别模型和运行库，无需另装开发工具。
游戏客户端或模拟器需要自行安装。首次使用请先登录游戏，选好账号和区服。

二、选择客户端
Windows   普通权限运行助手。「开始执行」会直接启动游戏或连接已打开的唯一游戏窗口。
          若目录未识别，在「更多 → 连接设置 → 选择游戏程序」选择 Client\Langrisser.exe。
          保持窗口可见。助手沿用当前区服并处理已识别的登录弹窗。检查和预览不会启动游戏。
          若游戏已提权，按系统提示打开同权限助手，再在新窗口核对并重新点击操作。
雷电 14   基础分辨率 720 × 1280，DPI 320，游戏横屏 1280 × 720。
          在「更多 → 连接设置」刷新设备。找不到设备时请选择雷电目录中的 adb.exe。
          「开始执行」可启动所选雷电和游戏，按当前区服进入并处理已识别的登录弹窗。
          本次冷启动若在登录前卡住，助手会先尝试重启游戏。若再次停在同一加载画面，
          连续 45 秒无变化，确认仍是本次启动的实例后，最多重启一次雷电。
          跑完整个队列且没有未决消费后只关闭本次启动的实例。已开的实例会保留。
          登录失效或未知弹窗需要手动处理。预览和连接检查不会启动或关闭雷电。

三、选择任务
在「更多 → 连接设置」检查连接。勾选任务后可拖动排序，双击任务修改配置。
「更多 → 计划与预设」可以载入和保存预设、离线检查或设备预览。预览会切换游戏页面。
点击「开始执行」会消耗游戏内资源。支持补体力的任务会按需使用已有汉堡，
同一份账本按北京时间每天最多 20 个。助手不会购买资源或追加奖励次数。
运行时请勿手动操作游戏。需要中止时点击「停止」并等待结束。
点击「日志」查看运行日志与逐关结果。关闭界面日志后仍会保存执行结果及资源账本。

四、保留自己的数据
配置保存在 app\configs 和 app\config.json，运行记录及账本保存在 app\runs。
迁移时先关闭助手，再整体移动文件夹。同一账号请使用同一份数据目录，
避免同一天切换版本或副本造成重复操作。向他人分享请发送原始 ZIP，避免泄露个人记录。
若启动失败，请确认已完整解压并能写入目录。如有启动日志，可在 app\runs\launcher 中查看。
"""


def assembly_info(release, *, portable=False):
    version = f"{release.year}.{release.month}.{release.day}.0"
    title = "梦幻模拟战助手 · ZIP 绿色版" if portable else "梦幻模拟战助手"
    return f"""using System.Reflection;
[assembly: AssemblyTitle("{title}")]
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


def staged_files(staging):
    for file in sorted(staging.rglob("*")):
        name = file.relative_to(staging)
        if name.parts[0].lower() == "runs" or getattr(file.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Runtime data or linked content in staging: {name}")
        if file.is_file():
            yield file, name


def build_portable(staging, output, release, thumbprint, timestamp_url):
    """Ship the runtime beside the launcher, without an installation payload."""
    output = output.resolve()
    if output.suffix.lower() != ".zip" or output.is_relative_to(staging):
        raise ValueError("Choose an output .zip outside the staging directory")
    for name in ("runtime/python.exe", "runtime/python311._pth", "runtime/packages/maa/bin/MaaFramework.dll",
                 "runtime/tk86t.dll", "ui/__main__.py", "config.example.json"):
        if not (staging / name).is_file():
            raise ValueError(f"Missing portable file: {name}")
    check_compact_image_api(staging)
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="maa-portable-", dir=output.parent) as temporary:
        work = Path(temporary)
        (work / "AssemblyInfo.cs").write_text(assembly_info(release, portable=True), encoding="utf-8-sig")
        subprocess.run([compiler, "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                        "/debug-", "/define:PORTABLE", "/reference:System.IO.Compression.dll",
                        "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                        "/out:" + PORTABLE_EXE, LAUNCHER, "AssemblyInfo.cs"], cwd=work, check=True)
        if thumbprint:
            sign_and_verify(work / PORTABLE_EXE, thumbprint, timestamp_url)
        candidate = work / "portable.zip"
        with zipfile.ZipFile(candidate, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
            archive.write(work / PORTABLE_EXE, PORTABLE_EXE)
            guide = PORTABLE_GUIDE.format(release=release).replace("\n", "\r\n")
            archive.writestr("使用说明.txt", guide.encode("utf-8-sig"))
            for file, name in staged_files(staging):
                archive.write(file, "app/" + name.as_posix())
            files = len(archive.filelist)
        with zipfile.ZipFile(candidate) as archive:
            corrupt = archive.testzip()
            if corrupt:
                raise ValueError(f"Corrupt ZIP member: {corrupt}")
        with candidate.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        candidate.replace(output)
    print(json.dumps(dict(zip=str(output), version=release.strftime("%Y.%m.%d"),
                          signed=bool(thumbprint), files=files, bytes=output.stat().st_size,
                          sha256=digest), ensure_ascii=False))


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
            for file, name in staged_files(staging):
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


def package(runtime, output, decoder, release, thumbprint, timestamp_url, *, portable=False):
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
        # A portable update must not replace the user's saved ADB path.
        shutil.copyfile(ROOT / "config.example.json", staging / ("config.example.json" if portable else "config.json"))
        shutil.copytree(runtime, staging / "runtime")
        if portable:
            build_portable(staging, output, release, thumbprint, timestamp_url)
        else:
            build(staging, output, decoder, release, thumbprint, timestamp_url)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=ROOT / "build/runtime")
    parser.add_argument("--decoder", type=Path, default=ROOT / "build/7zdec.exe")
    parser.add_argument("--portable", action="store_true", help="Build an extract-and-run ZIP for Windows x64")
    parser.add_argument("--output", type=Path)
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
    name = f"梦幻模拟战助手-绿色版-{args.version:%Y.%m.%d}-Windows-x64.zip" if args.portable else EXE_NAME
    package(args.runtime, args.output or ROOT / "dist" / name, args.decoder, args.version,
            args.sign_thumbprint, args.timestamp_url, portable=args.portable)
