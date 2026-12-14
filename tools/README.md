# 构建 Windows x64 独立版

在 Windows x64 上使用 Git 克隆项目。在仓库根目录运行下列命令。构建机需要安装带 Tcl/Tk 的 python.org CPython 3.11.9 x64、7-Zip 和 .NET Framework 4.x 编译器。

1. 从 [LZMA SDK 26.06](https://github.com/ip7z/7zip/releases/download/26.06/lzma2606.7z) 提取 `bin/x64/7zdec.exe`，放在 `build/7zdec.exe`。构建脚本会核对解码器哈希。
2. 准备 Microsoft Visual C++ 14.51.36247 x64 Minimum 运行库的 `cab1.cab`。脚本会在系统安装缓存中查找，也可在第一条命令末尾添加 `--vc-cab 文件路径`。
3. 生成运行库，再打包。首次构建会联网下载依赖、第三方许可文本和 OCR 文件。

```powershell
py -3.11 tools/runtime.py build/runtime
py -3.11 tools/build_exe.py
```

输出为 `dist/maa-lanssiger-windows-x64.exe`。运行库目录须为空或尚未创建。若已有相同版本的干净运行库，可以跳过第一条命令并向第二条命令传入 `--runtime 目录路径`。

打包脚本在 Git 已跟踪的应用路径中读取工作区文件，将 `config.example.json` 作为默认配置，并补入已校验的模型。新增任务代码或模板须先加入 Git 索引。打包会跳过本机的 `config.json`、自定义预设和 `runs/`。
