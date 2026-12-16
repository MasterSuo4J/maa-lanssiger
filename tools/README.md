# 构建 Windows x64 绿色版 ZIP

在 Windows x64 上使用 Git 克隆项目。在仓库根目录运行下列命令。构建机需要带 Tcl/Tk 的 python.org CPython 3.11.9 x64 和 .NET Framework 4.x 编译器。绿色版使用标准 Deflate 压缩，不需要另装 7-Zip。

准备 Microsoft Visual C++ 14.51.36247 x64 Minimum 运行库的 `cab1.cab`。脚本会在系统安装缓存中查找，也可在第一条命令末尾添加 `--vc-cab 文件路径`。首次构建会联网下载依赖、第三方许可文本和 OCR 文件。已有同版本的干净运行库时可跳过第一条命令。

```powershell
py -3.11 tools/runtime.py build/runtime
py -3.11 tools/build_exe.py --portable --output dist/maa-lanssiger-windows-x64.zip
Get-FileHash .\dist\maa-lanssiger-windows-x64.zip -Algorithm SHA256
```

在 GitHub Releases 中上传 `maa-lanssiger-windows-x64.zip` 和对应的 `SHA256SUMS.txt`，保持首页的下载链接有效。校验文件每行使用 SHA-256 十六进制摘要、两个空格和 ZIP 文件名。保留每个已发布版本的原始 ZIP，避免重新编译改变摘要。

省略 `--output` 时，绿色版输出为 `dist/梦幻模拟战助手-绿色版-YYYY.MM.DD-Windows-x64.zip`。完整解压到可写目录后，双击根目录下的 `梦幻模拟战助手.exe`。启动器直接使用同目录的 `app/runtime`，提升权限时仍从该目录启动。绿色版使用 `app/config.example.json` 作为默认设置，用户选择 ADB 后生成 `app/config.json`。分发时请发送原始 ZIP，避免带上自己的预设、截图或账本。

## 构建内容

打包脚本在 Git 已跟踪的应用路径中读取工作区文件，将 `config.example.json` 作为默认配置，并补入已校验的模型。新增任务代码或模板须先加入 Git 索引。打包会跳过本机的 `config.json`、自定义预设和 `runs/`。

## 版本与代码签名

`--version YYYY.MM.DD` 指定文件版本，默认取构建机当天日期。未指定签名参数时，构建结果会标记为 `"signed": false`。产品名和版本号方便核对文件，无法证明发布者身份。

正式签名需要已验证的代码签名证书和 Windows SDK 的 [SignTool](https://learn.microsoft.com/dotnet/framework/tools/signtool-exe)。在开发者 PowerShell 中使用当前用户「个人」证书存储中对应的 40 位十六进制指纹和签名服务商提供的 RFC 3161 时间戳地址。私钥留在原密钥设备或证书提供程序中。

```powershell
$thumbprint = Read-Host '代码签名证书指纹'
$timestamp = Read-Host 'RFC 3161 时间戳服务地址'
py -3.11 tools/build_exe.py --portable --output dist/maa-lanssiger-windows-x64.zip --sign-thumbprint $thumbprint --timestamp-url $timestamp
if ($LASTEXITCODE -ne 0) { throw '构建或签名失败，输出目录可能仍有旧版本' }
$check = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
Expand-Archive .\dist\maa-lanssiger-windows-x64.zip -DestinationPath $check
Get-AuthenticodeSignature (Join-Path $check '梦幻模拟战助手.exe') |
    Format-List Status,SignerCertificate,TimeStamperCertificate
```

签名和时间戳均使用 SHA-256。脚本会先验证签名和时间戳，再替换目标文件并计算最终 SHA-256。签名失败、验证失败或缺少时间戳时会中止。发布前核对签名者、时间戳和本次构建输出的摘要，再更新 Release 校验文件。只要仍在分发同一版本，就保留相同的二进制文件。

微软在 [SmartScreen 信誉说明](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation) 中解释了发布者信誉和文件信誉。可信签名可以显示经过验证的发布者，首次分发的新文件仍可能出现信誉提示。

## 旧安装版的兼容构建

仅在复核旧安装流程时省略 `--portable`。这种构建还需要 7-Zip 和 [LZMA SDK 26.06](https://github.com/ip7z/7zip/releases/download/26.06/lzma2606.7z) 中的 `bin/x64/7zdec.exe`。将解码器放在 `build/7zdec.exe`，构建脚本会核对其哈希。
