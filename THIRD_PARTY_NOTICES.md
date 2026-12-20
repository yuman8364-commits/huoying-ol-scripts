# 第三方组件与素材

根目录 MIT 许可适用于本项目自有脚本源码及自有文档；不改变第三方组件、库和游戏素材的许可或权利归属。

- `client/assets/puzzle_backend/拼图 忍术训练V2.1.exe` 是原有第三方二进制组件，源代码未包含在本仓库，不属于本项目 MIT 授权范围。其 SHA256 为 `ffa2ca6cd1eb8c3cc4185bd8cd52b5d85e3d9ad6864d779e1295a548db3425be`。仅对原始哈希和已知标识做了核对，内部加密脚本未恢复。
- `client/assets/` 中的游戏画面模板和达摩样本来自游戏界面，相关游戏内容归各自权利人；它们不因脚本采用 MIT 而转为 MIT 素材。
- Python、NumPy、Pillow、OpenCV、pywebview、pythonnet、PyInstaller 等依赖分别适用其自身许可。成品中保留依赖附带的许可文件；完整依赖版本见 `client/requirements*.txt`。
- 系统 Microsoft Edge WebView2 Runtime 与 .NET Framework 由使用者的 Windows 环境提供。

## 兼容版便携包

- Windows 便携包内含 [CPython 3.14.11 嵌入版](https://www.python.org/downloads/release/python-31411/)、NumPy 2.3.5 和 Pillow 12.3.0，分别为 x64、x86 和 ARM64 架构。x64 和 x86 还含 opencv-python-headless 4.13.0.92。随附许可位于各运行目录的 `LICENSE.txt` 及 `Lib/site-packages/` 内对应的 `.dist-info` 目录。
- x86 目录另含 Microsoft 的 `msvcp140.dll`，取自 [Microsoft.VCLibs.x86.14.00.Desktop.appx](https://download.microsoft.com/download/4/7/c/47c6134b-d61f-4024-83bd-b9c9ea951c25/Microsoft.VCLibs.x86.14.00.Desktop.appx) 14.0.33321.0。该文件适用 Microsoft 许可，分发前请查看 [Visual Studio 再分发说明](https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution)。
- 所有下载地址与 SHA256 固定在 `client/tools/build_portable.py` 的 `ARCHIVES` 中。便携版使用系统浏览器，不附带也无需启动 WebView2、pywebview 或 .NET。独立离线 HTML 仅含界面脚本、样式和内嵌图标示例。
