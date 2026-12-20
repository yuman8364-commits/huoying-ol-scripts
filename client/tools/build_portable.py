"""Build a self-contained offline page and a multi-architecture Windows browser client."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hyol_app_paths import atomic_bytes
from hyol_browser import read_assets

# Only the pinned Python, runtime and wheel archives are unpacked. No installer
# or post-install hooks are executed, including when building on another OS.
ARCHIVES = {
    'x64': (
        ('https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip',
         '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964'),
        ('https://files.pythonhosted.org/packages/a3/2e/235b4d96619931192c91660805e5e49242389742a7a82c27665021db690c/'
         'numpy-2.3.5-cp314-cp314-win_amd64.whl',
         'e6a0bc88393d65807d751a614207b7129a310ca4fe76a74e5c7da5fa5671417e'),
        ('https://files.pythonhosted.org/packages/f1/e0/492879f69d94f91f60fc8cd05ba03650e9520afebb2fb7aa12777d7c7f38/'
         'pillow-12.3.0-cp314-cp314-win_amd64.whl',
         'fdafc9cce40277e0f7a0feabce0ee50dd2fa1800f3b38015e51296b5e814048d'),
        ('https://files.pythonhosted.org/packages/4a/90/b338326131ccb2aaa3c2c85d00f41822c0050139a4bfe723cfd95455bd2d/'
         'opencv_python_headless-4.13.0.92-cp37-abi3-win_amd64.whl',
         '77a82fe35ddcec0f62c15f2ba8a12ecc2ed4207c17b0902c7a3151ae29f37fb6'),
    ),
    'arm64': (
        ('https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-arm64.zip',
         'e3468b4af2bec7dd6390a271f347213b1a18658b0bf33a9d2b73554a2fba536e'),
        ('https://files.pythonhosted.org/packages/07/2b/29fd75ce45d22a39c61aad74f3d718e7ab67ccf839ca8b60866054eb15f8/'
         'numpy-2.3.5-cp314-cp314-win_arm64.whl',
         'aeffcab3d4b43712bb7a60b65f6044d444e75e563ff6180af8f98dd4b905dfd2'),
        ('https://files.pythonhosted.org/packages/c9/ac/6b11f2875f1c2ac040d84e1bbf9cf22a88038f901ca1037898b280b38365/'
         'pillow-12.3.0-cp314-cp314-win_arm64.whl',
         'e91206ee562682b51b98ef4b26a6ef48fd84e15fd4c4bc5ec768eb641d206838'),
    ),
    'x86': (
        ('https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-win32.zip',
         'f1543601436a99754e06c366269424551fe78fd204a17d08b159ff6e64ac0128'),
        ('https://files.pythonhosted.org/packages/40/79/f82f572bf44cf0023a2fe8588768e23e1592585020d638999f15158609e1/'
         'numpy-2.3.5-cp314-cp314-win32.whl',
         '66f85ce62c70b843bab1fb14a05d5737741e74e28c7b8b5a064de10142fad248'),
        ('https://files.pythonhosted.org/packages/a3/34/77f3f793fed8efc7d243f21b33c5a3f0d1c97ee70346d3db855587e155ff/'
         'pillow-12.3.0-cp314-cp314-win32.whl',
         'af8d94b0db561cf68b88a267c5c44b49e134f525d0dc2cb7ed413a66bc23559a'),
        ('https://files.pythonhosted.org/packages/fb/c3/52cfea47cd33e53e8c0fbd6e7c800b457245c1fda7d61660b4ffe9596a7f/'
         'opencv_python_headless-4.13.0.92-cp37-abi3-win32.whl',
         'a7cf08e5b191f4ebb530791acc0825a7986e0d0dee2a3c491184bd8599848a4b'),
        ('https://download.microsoft.com/download/4/7/c/47c6134b-d61f-4024-83bd-b9c9ea951c25/'
         'Microsoft.VCLibs.x86.14.00.Desktop.appx',
         'a7fb9d76e07b36d868179eb53ffd13740c25242176fa363f154798cf34edd4a9'),
    ),
}

GUIDE = r"""火影 OL 兼容版 · Windows 10/11

1. 完整解压到一个新文件夹。直接双击 Start.cmd，保留控制台窗口。
   自动选择 x64、x86 或 ARM64。使用本机浏览器，推荐新版 Edge 或 Chrome。
   自带 Python、NumPy、Pillow，x64 和 x86 另带 OpenCV。无需安装 WebView2 或 .NET。
   若默认浏览器未打开，先退出控制台，再双击 Manual.cmd，复制完整地址到本机浏览器。
2. 首次启动保持空闲。先阅读引导，登录自己的游戏微端并打开所需标签。
   保持一个可见、未遮挡的游戏窗口，标签从左到右排列。使用“检查并回木叶村”核对。
   点击“开始本轮”后才执行计划。使用 F12 或“停止本轮”，等待任务结束再关页面。
   刷新或关闭页面会中断连接。重新双击 Start.cmd 获取新会话，请勿分享会话地址。
3. 启动有问题时双击 Doctor.cmd 运行本机自检。自检不会操作游戏。
   双击 ScreenTest.cmd 可用合成画面复测不同分辨率，过程不截图、不操作游戏。
   双击 ScreenStress.cmd 运行完整压力测试。当前标准为正确定位 5292/5292，
   错位、遮挡误认、重复图标误认及缩放异常均为 0。纯 NumPy 环境会用时更长。
   OpenCV 加载失败时使用 NumPy，速度可能下降。部分活动仍需系统 OCR 或原拼图组件。
4. 个人设置和资源位于 %LOCALAPPDATA%\HYOLPortableClient\client，断点在同级 state 下。
   不会沿用其他发行版的断点。不要在未核实旧任务结果时跨版本续跑。
   升级时请解压到新目录。分享时请仅使用原始 ZIP，勿附带个人日志和状态。
5. 在其他电脑上直接打开 Offline.html，可离线编辑、保存、导出任务计划。
   在 Windows 客户端导入 JSON，核对设置后再运行。计划不包含账号、日志或断点。
"""


def offline_page(folder):
    assets = read_assets(folder)
    page = assets['index.html'].decode()
    css = assets['styles.css'].decode()
    page = page.replace('<link rel="stylesheet" href="styles.css">', '<style>'+css+'</style>')
    scripts = []
    for name in ('demo-data.js', 'native-adapter.js', 'app.js'):
        page = page.replace(f'<script src="{name}" defer></script>', '')
        if name != 'native-adapter.js':  # A standalone file has no live transport.
            scripts.append('<script>'+assets[name].decode()+'</script>')
    page = page.replace('</body>', '\n'.join(scripts)+'\n</body>')
    for name, data in assets.items():
        if name.endswith('.svg'):
            page = page.replace(name, 'data:image/svg+xml;base64,'+base64.b64encode(data).decode('ascii'))
    return page.encode()


def checked_archive(directory, url, checksum):
    path = Path(directory)/url.rsplit('/', 1)[1]
    if path.is_file():
        data = path.read_bytes()
    else:
        with urlopen(url, timeout=90) as handle:
            data = handle.read()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError('SHA256 校验失败：'+path.name)
    if not path.exists():
        atomic_bytes(path, data)
    return path


def check_binary(package, name, architecture):
    """The filename may advertise x86 even when the embedded DLL is x64."""
    with package.open(name) as entry:
        header = entry.read(1024)
    offset = int.from_bytes(header[60:64], 'little')
    machine = int.from_bytes(header[offset+4:offset+6], 'little')
    if (header[:2] == b'MZ' and header[offset:offset+4] == b'PE\0\0'
            and machine == {'x64':0x8664,'x86':0x14c,'arm64':0xaa64}[architecture]):
        return
    # CPython for ARM64 ships one ARM64EC support DLL with an x64 PE
    # machine field. Accept only the exact file from the pinned archive.
    if (architecture == 'arm64' and name == 'vcruntime140_1.dll' and
            hashlib.sha256(package.read(name)).hexdigest() ==
            '60c70e34e2e156f8bd214b92c2125c252e17d86ac8a25799ea1a4ecabde1d97c'):
        return
    raise ValueError('运行库架构不符：'+name)


def install_runtime(folder, cache, architecture):
    for url, checksum in ARCHIVES[architecture]:
        archive = checked_archive(cache, url, checksum)
        with ZipFile(archive) as package:
            target = folder/'Lib/site-packages' if archive.suffix == '.whl' else folder
            # 32-bit NumPy loads MSVCP140 by name. Use the single unmodified
            # DLL in this interpreter's folder, without installing the AppX.
            names = ['msvcp140.dll'] if archive.suffix == '.appx' else package.namelist()
            for name in names:
                if '/tests/' in name:
                    continue
                if name.lower().endswith(('.pyd', '.exe', '.dll')):
                    check_binary(package, name, architecture)
                package.extract(name, target)
    (folder/'python314._pth').write_bytes(b'python314.zip\r\n.\r\nLib\\site-packages\r\n..\\client\r\n')


def launcher(options, *, pause=False, entry=r'client\hyol_portable.py'):
    command = (r'@echo off', 'setlocal DisableDelayedExpansion', 'chcp 65001 >nul',
               'pushd "%~dp0" || exit /b 1',
               'set "cpu=%PROCESSOR_ARCHITECTURE%"',
               'if defined PROCESSOR_ARCHITEW6432 set "cpu=%PROCESSOR_ARCHITEW6432%"',
               'set "runtime=runtime"',
               'if /i "%cpu%"=="x86" set "runtime=runtime-x86"',
               'if /i "%cpu%"=="ARM64" set "runtime=runtime-arm64"',
               (r'"%runtime%\python.exe" -X utf8 -B '+entry+' '+options).rstrip(),
               'set "status=%errorlevel%"', 'popd',
               'pause' if pause else 'if not "%status%"=="0" pause',
               'exit /b %status%')
    return ('\r\n'.join(command)+'\r\n').encode('ascii')


def prepare_client(root, target, stage):
    from tools.build_shareable_exe import CONFIGS, clean_config, save_json, sha, stage_release
    source, bundle, samples, _ = stage_release(root, stage, 'portable')
    target.mkdir(parents=True)
    shutil.move(str(samples), source/'daruma_standalone/samples')
    shutil.move(str(source), target/'client')
    for name in CONFIGS:
        path = bundle/name
        content = clean_config(path.read_text('utf-8'), state_folder='HYOLPortableClient', disable_shadow=True)
        path.write_text(content, encoding='utf-8')
    (bundle/'使用说明.txt').write_text(GUIDE, encoding='utf-8-sig')
    manifest = json.loads((bundle/'manifest.json').read_bytes())
    manifest['edition'] = 'portable-browser'
    for item in manifest['files']:
        item['sha256'] = sha((bundle/item['path']).read_bytes())
    save_json(bundle/'manifest.json', manifest)
    shutil.move(str(bundle), target/'hyol_bundle')
    (target/'Start.cmd').write_bytes(launcher('--browser'))
    (target/'Manual.cmd').write_bytes(launcher('--browser --no-open'))
    (target/'Doctor.cmd').write_bytes(launcher('--doctor', pause=True))
    (target/'benchmarks').mkdir()
    shutil.copyfile(root.parent/'benchmarks/compatibility.py', target/'benchmarks/compatibility.py')
    for name, options in (('ScreenTest.cmd', ''), ('ScreenStress.cmd', '--stress')):
        (target/name).write_bytes(launcher(options, entry=r'benchmarks\compatibility.py', pause=True))
    (target/'Offline.html').write_bytes(offline_page(root/'web'))
    (target/'使用说明.txt').write_text(GUIDE, encoding='utf-8-sig')
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copyfile(root.parent/name, target/name)


def build_windows(destination, cache):
    with TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        target = work/'HYOL'
        prepare_client(ROOT, target, work/'staging')
        for architecture in ARCHIVES:
            folder = 'runtime' if architecture == 'x64' else 'runtime-'+architecture
            install_runtime(target/folder, cache, architecture)
        package = work/destination.name
        with ZipFile(package, 'w', ZIP_DEFLATED, compresslevel=6) as output:
            for path in sorted(target.rglob('*')):
                if path.is_file():
                    output.write(path, path.relative_to(work).as_posix())
        with ZipFile(package) as archive:
            if bad := archive.testzip():
                raise ValueError('ZIP 文件校验失败：'+bad)
        package.replace(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT.parent/'releases')
    parser.add_argument('--archives', type=Path, default=ROOT.parent/'build-portable'/'archives')
    parser.add_argument('--offline-only', action='store_true', help='No downloads or third-party packages')
    args = parser.parse_args()
    page = args.output/'HYOL-Offline.html'
    atomic_bytes(page, offline_page(ROOT/'web'))
    targets = [page]
    if not args.offline_only:
        windows = args.output/'HYOL-Windows.zip'
        build_windows(windows, args.archives)
        targets.append(windows)
    for path in targets:
        print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name, sep='  ')


if __name__ == '__main__':
    main()
