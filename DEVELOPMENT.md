# 修改、运行和重新打包

## 兼容版快速启动

在仓库根目录执行以下命令。示例中的 `python` 可替换为 `python3` 或虚拟环境里的解释器。只预览和编辑计划也可以直接打开 [client/web/index.html](client/web/index.html)。

```sh
python -B launch.py --doctor
python -B launch.py --demo
python -B launch.py --demo --hidden --smoke-report demo.json
```

以上入口可使用 Python 3.9+ 标准库。`--demo` 不创建游戏控制器。演示模式的 `--smoke-report` 只验证静态资源，`browser_rendered=false` 表示没有渲染浏览器。非 Windows 系统默认打开离线页。显式选择真实任务时会报告平台限制。

### 从源码运行 Windows 任务

使用 Python 3.10 至 3.14，建议新建虚拟环境。以下例子使用 PowerShell。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r client/requirements.txt
.\.venv\Scripts\python.exe -B launch.py --doctor
.\.venv\Scripts\python.exe -B launch.py --browser
```

- `requirements-core.txt` 仅安装 NumPy 和 Pillow，可用于没有 OpenCV 轮子的环境。`requirements.txt` 另外在受支持的平台安装 OpenCV。缺少 OpenCV 时识别使用 NumPy，部分时序要求高的任务可能暂停。
- `--browser --no-open` 在控制台显示一次会话的地址。仅监听 `127.0.0.1`，请在本机浏览器中打开，勿将地址写入公开日志。浏览器保持一条经过验证的连接，连接断开时后台请求停止。`--browser --hidden --smoke-report idle.json` 只核对资源与后台空闲状态。
- 不指定界面时，Windows 优先尝试原生窗口，缺少可用的 WebView2 渲染器时使用系统浏览器。`--native` 强制使用原生窗口，需要额外安装 `requirements-desktop.txt`、WebView2 和 .NET。原生界面的明显环境错误可以先换用 `--browser` 排查。
- `--doctor --smoke-report doctor.json` 保存自检结果。请检查 `recommendations`、`runtime_ready` 以及 `game_window_ready`。没有登录游戏时最后一项通常为 `false`。源码环境出现 DLL 加载错误时请先核对解释器位数、依赖版本与 [Microsoft 运行库说明](https://learn.microsoft.com/zh-cn/cpp/windows/latest-supported-vc-redist?view=msvc-170)。

### 构建兼容版

在 macOS、Linux 或 Windows 上使用 Python 3.9+ 标准库即可构建。默认输出到仓库根目录的 `releases/`，指定同名输出会替换旧成品。通过 `--output` 选择其他目录。

```sh
python -B client/tools/build_portable.py --offline-only
python -B client/tools/build_portable.py
```

第一条命令生成独立的 `HYOL-Offline.html`，无须联网。第二条同时生成 `HYOL-Windows.zip`。首次构建需要下载固定版本的嵌入式 Python、Windows 依赖和 x86 运行库。下载内容校验 SHA256 后才解压，缓存默认位于 `build-portable/archives/`，可用 `--archives` 指定预先备齐的目录。构建过程还会检查二进制架构、通用资源清单、个人资料和原拼图文件哈希。

Windows 压缩包完整解压到新目录。`Start.cmd` 按系统架构启动，`Manual.cmd` 保留手动打开选项，`Doctor.cmd` 只做自检，`ScreenTest.cmd` 复测基础图标和标签位置，`ScreenStress.cmd` 复测完整压力样本。程序把资源和设置写入当前用户的 `%LOCALAPPDATA%\HYOLPortableClient\client`，共享状态在同级 `state`。启动时校验随包资源，保留已有 INI 和用户选项。

### 复测

```sh
python -B check.py
python -B check.py --compatibility
python -B benchmarks/compatibility.py --json compatibility.json
python -B benchmarks/compatibility.py --stress --json stress.json
```

完整公开回归在安装 `requirements.txt` 或仅安装 `requirements-core.txt` 时均可执行。`check.py --compatibility` 只复测启动、屏幕、输入保护、设置和打包。验收纯 NumPy 版本时应在独立环境中运行完整的 `check.py`。

```sh
python -m venv .venv-core
.venv-core/bin/python -m pip install -r client/requirements-core.txt
.venv-core/bin/python -I -c "from importlib.util import find_spec; assert find_spec('cv2') is None"
.venv-core/bin/python -I -B -W error::RuntimeWarning check.py
.venv-core/bin/python -I -B benchmarks/compatibility.py --stress --json numpy-stress.json
```

Windows 上将上述 `.venv-core/bin/python` 换为 `.\.venv-core\Scripts\python.exe`。自检中的 `recognition.backend` 表示实际执行库。未安装 OpenCV 时，`available` 为 `false`，`version` 为 `null`。历史代码里的 `hyol_opencv.cv2` 是匹配运算接口，此时由 `hyol_numpy_ops` 实现。依赖原生色彩转换或截图能力的代码应查询 `native_cv2`。显式选择 `TemplateStore(..., backend='numpy')` 仍可运行原有的双精度 FFT 对照路径。

基础屏幕测试用 28 个仓库模板构造 9 组窗口，覆盖不同分辨率、100% 至 200% 缩放和负坐标。输出包括精确定位数、错位数、中心遮挡后仍命中的个数和最大标签误差。基础测试的 `fixed` 使用同一张归一化图去掉采样尺寸信息，`adaptive` 保留尺寸信息。两者都以 0.98 为阈值。

扩展测试 `--stress` 在纯色、渐变、噪声背景上使用 Pillow 的四种缩放算法及线性、面积、三次插值。后三种在没有 OpenCV 时由 NumPy 计算。它还会加入重复图标，逐一检查 100% 至 400% 和 96 至 384 DPI 的六个标签位置。验收时核对 JSON 的 `summary`，要求 `cases` 和 `adaptive` 都为 5292、`duplicate_cases` 为 4704、`wrong`、`damaged_matches` 与 `duplicates_accepted` 都为 0。另核对 `custom_dpi` 的 590 组检查均无异常，最大偏差不超过 2 个物理像素。原脚本会单独记录扩展样本漏检，不能只看退出码。合成数据不代表实机全流程成功率。

缩小后的地图导航标记会保留当前帧的原始灰度信息，只有登记的导航模板可走这条路径。近邻采样需要整个物理矩形逐点一致。插值复核需要原始核心样本相关分数至少 0.995，并对整个原始图标及归一化后的完整模板分别核验。最终阈值至少为 0.98 且保留调用方更高的阈值。重复位置、无效采样和帧变化均有专项反例。

使用已有 Wine 环境的开发者可在解压后的 `HYOL` 目录运行 `wine cmd /c Doctor.cmd` 或 `wine cmd /c Manual.cmd`，用本机浏览器核对启动和设置。Wine 测试未覆盖游戏登录、画面捕获或真实输入。

## 传统原生窗口与 EXE 构建

在 Windows 10/11 x64 使用 Python 3.12，准备 WebView2 Runtime、.NET Framework 4.8。在仓库根目录或标准版 `source/` 中执行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r client/requirements-build.txt -r client/requirements-desktop.txt
.\.venv\Scripts\python.exe -B launch.py --demo
```

`--demo` 只演示界面。普通 `launch.py` 连接真实运行层，但启动后不自动执行任务。界面静态资源直接编辑 `client/web/`，任务实现编辑 `client/hyol_*.py`。账号识别、原动作恢复、次数与奖励核验分别由运行层处理。

标准版附带的是与本版成品对应的源码。修改它不会改变已经编译好的 EXE；通过源码入口验证后再构建自己的成品。原生窗口预览可运行 `launch.py --native` 并保持空闲。

### 原生开发环境的公开测试

从源码根目录执行：

```powershell
.\.venv\Scripts\python.exe -B check.py
```

公开测试使用合成画面、替身控制器和临时目录，不向游戏发送输入。历史测试位于 `tests/legacy/`，部分依赖未发布的私人回放资料；它们不计入公开测试集。

## 构建标准版

在 `client/` 中执行。每次使用不存在的新输出目录，保留旧成品：

```powershell
..\.venv\Scripts\python.exe -B tools/build_shareable_folder.py --output releases/my-standard-build
```

得到 `releases/my-standard-build/dist/火影OL最终版/火影OL.exe` 及配套文件、ZIP、源码一致性与资源审计报告。整个文件夹一起分发。此构建器生成运行成品；发布页的标准版还另外附加同版 `source/` 供修改。

## 构建 EXE版

仍在 `client/` 中执行：

```powershell
..\.venv\Scripts\python.exe -B tools/build_shareable_exe.py --output releases/my-exe-build --name 火影OL_自定义版
```

得到 `releases/my-exe-build/dist/火影OL_自定义版.exe`。资源、默认配置和 Python 运行库嵌入 EXE，接收者无需另装 Python。首次运行仍会在当前用户目录生成自己的配置和状态。

## 核对源码和空闲启动

```powershell
..\.venv\Scripts\python.exe -B tools/verify_packaged_source.py releases/my-exe-build/dist/火影OL_自定义版.exe --root .
```

源码比对应确认 `source_code_matches=true`。EXE 的 `--hidden --smoke-report <绝对输出路径>` 参数用于原生空闲启动核验，不运行游戏任务；以回执里的 `success`、`mode=native`、`game_input_count=0`、`game_task_started=false` 和后台空闲状态判断。

打包工具只纳入通用配置和运行必需模板，排除私人账号素材与日志。不要把自己使用后生成的账号、日志、断点或登录缓存打包上传。原拼图组件保留既有 SHA256，源脚本未包含在仓库；有关第三方范围见 `THIRD_PARTY_NOTICES.md`。
