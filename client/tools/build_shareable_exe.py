"""Build and audit the clean Windows single-file desktop edition."""
from __future__ import annotations

import argparse
from functools import lru_cache, partial
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import types

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.prepare_generic_release import CONFIGS, clean_config, personal_asset, runtime_file
from tools.verify_packaged_source import verify_package
from hyol_browser import WEB_FILES
from hyol_version import VERSION, RELEASE_DATE

DIGITS = ('bond_kill_digits_20261030.json', 'bond_score_digits_20261030.json',
          'survival_counter_glyphs.json', 'arena3v3_counter_glyphs.json', 'grocery_number_glyphs.json')
PUZZLE_NAME = '拼图 忍术训练V2.1.exe'
PUZZLE_SHA256 = 'ffa2ca6cd1eb8c3cc4185bd8cd52b5d85e3d9ad6864d779e1295a548db3425be'


def sha(content):
    return hashlib.sha256(content).hexdigest()


def save_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')


def encoded_prefixes(prefixes):
    return tuple(p.encode(enc).lower() for p in prefixes for enc in ('utf-8', 'utf-16-le'))


def contains_local_path(data, prefixes):
    folded = data.lower()
    return any(p in folded for p in prefixes)


def shareable_asset(relative):
    relative = Path(relative)
    name = relative.name.lower()
    if (personal_asset(relative) or any(part.startswith('_') for part in relative.parts)
            or name.startswith('acceptance_') or name.startswith('friend_') and name != 'friend_invite_team.bmp'
            or 'friend_name' in name):
        return False
    if len(relative.parts) == 1:
        return relative.suffix.lower() in ('.bmp', '.png') or relative.name == 'windows_ocr.ps1'
    return relative.as_posix() == 'puzzle_backend/'+PUZZLE_NAME


def clean_digit_material(value):
    variants = []
    for row in value['variants']:
        if not re.fullmatch(r'[0-9/]', str(row['digit'])) or not all(
                re.fullmatch(r'[01]+', line) for line in row['rows']):
            raise ValueError('Invalid digit material')
        variants.append(dict(digit=row['digit'], rows=row['rows']))
    return dict(variants=variants)


def known_labels(root):
    path = root/'tests/fixtures/legacy_identity_labels.json'
    return json.loads(path.read_text(encoding='utf-8'))['labels'] if path.is_file() else []


_PRIVATE_TEXT = {
    'literal_user_profile_path': re.compile(r'(?i)[a-z]:[\\/]+Users[\\/]+'),
    'private_key': re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'),
    'service_token': re.compile(r'(?:gh[pousr]_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{30,}|sk-[A-Za-z0-9_-]{25,})'),
    'credential_literal': re.compile(r'(?i)(?:password|passwd|api_key|access_token|refresh_token|secret)\s*[:=]\s*[\"\x27][^\"\x27\s]{8,}'),
}


def text_issues(content, labels):
    issues = ['known_personal_identifier'] if any(label and label in content for label in labels) else []
    return issues + [issue for issue, pattern in _PRIVATE_TEXT.items() if pattern.search(content)]


def stage_release(root, output, name):
    root, output = Path(root).resolve(), Path(output).resolve()
    stage, bundle = output/'source', output/'hyol_bundle'
    stage.mkdir(parents=True)
    bundle.mkdir()
    inputs = {}

    def original(path):
        content = path.read_bytes()
        inputs[path.relative_to(root).as_posix()] = sha(content)
        return content

    def copy(path, target):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(original(path))

    sources = sorted(root.glob('hyol_*.py')) + [root/'daruma_standalone_gui.py']
    sources += sorted((root/'daruma_standalone').glob('*.py'))
    sources += [root/'tools/preflight_live.py']
    if (root/'tools/__init__.py').is_file():
        sources.append(root/'tools/__init__.py')
    for path in sources:
        copy(path, stage/path.relative_to(root))
    excluded = []
    for path in sorted((root/'assets').rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(root/'assets')
        if not shareable_asset(relative):
            excluded.append(relative.as_posix())
            continue
        # The older disconnect capture includes a role name at its bottom edge.
        # Use the already enrolled clean variant; the runtime also uses this
        # same variant and the text-only fallback for disconnect recognition.
        safe_path = root/'assets/offline_login_prompt_current.bmp' if relative.as_posix() == 'offline_login_prompt.bmp' else path
        copy(safe_path, bundle/'assets'/relative)
    # Only machine-independent glyph pixels are needed at runtime.
    for name_part in DIGITS:
        value = json.loads(original(root/'assets'/name_part).decode('utf-8-sig'))
        if name_part.startswith('bond_'):
            value = clean_digit_material(value)
        save_json(bundle/'assets'/name_part, value)
    (bundle/'assets/puzzle_backend/uservar.ini').write_text(
        '[44f3a72e-6be2-445e-92bc-4c380f16b66d]\nForm1.MSXZ.ListIndex=-1\n'
        'Form1.JSXZ.ListIndex=1\nForm1.ndxz.ListIndex=1\nForm1.OptionBox1.Value=1\n'
        'Form1.OptionBox2.Value=0\nForm1.zdsb.Value=1\n', encoding='utf-8')
    for filename in CONFIGS:
        content = clean_config(original(root/filename).decode('utf-8-sig'),
                               state_folder='HYOLShareClient', disable_shadow=True)
        (bundle/filename).write_text(content, encoding='utf-8')
    for filename in WEB_FILES:
        copy(root/'web'/filename, bundle/'web'/filename)
    samples = output/'daruma_samples'
    samples.mkdir()
    for path in sorted((root/'daruma_standalone/samples').glob('*.bmp')):
        copy(path, samples/path.name)
    (bundle/'使用说明.txt').write_text(
        '火影OL 单文件分享版 '+VERSION+'\n\n'
        '只需转发这一个EXE，不需要安装Python。Windows 10/11 64位，需系统WebView2和.NET Framework 4.8。\n'
        '先登录自己的游戏并打开所需账号标签，再双击EXE；选择任务、账号范围后点击开始。F12或停止按钮停止本轮。\n'
        '打开程序保持空闲，不自动启动游戏任务。首次使用按当前标签自动识别账号。\n'
        '标签按游戏窗口从左到右编号；选择四个账号只操作前四个标签，不用修改角色名为数字。\n'
        '单人页的组队任务只控制当前账号，使用现有队伍；新增组队项目默认只选组队副本和强者。\n'
        '修行录按最终灰色已完成状态核实；竞技场可手动选择最终目标或战令用完。\n'
        '分享包不携带制作者账号素材、日志、运行断点、浏览器登录数据或个人配置。\n'
        '个人设置和断点保存在当前Windows用户的%LOCALAPPDATA%\\HYOLShareClient；完整中文日志在桌面“火影OL日志”，原始记录同时保留。\n'
        '再次分享时只转发原始EXE；不要附带自己的运行数据目录。\n', encoding='utf-8')
    manifest = dict(format=1, edition='shareable-onefile', build=VERSION,
                    files=[dict(path=p.relative_to(bundle).as_posix(), sha256=sha(p.read_bytes()))
                           for p in sorted(bundle.rglob('*')) if p.is_file()])
    if dict(path='assets/puzzle_backend/'+PUZZLE_NAME, sha256=PUZZLE_SHA256) not in manifest['files']:
        raise ValueError('Original puzzle engine hash mismatch')
    save_json(bundle/'manifest.json', manifest)
    save_json(output/'source-baseline.json', inputs)
    labels, issues = known_labels(root), []
    for folder in (stage, bundle):
        for path in folder.rglob('*'):
            if path.is_file() and path.suffix in ('.py', '.ini', '.json', '.js', '.html', '.css', '.svg', '.ps1', '.txt'):
                for issue in text_issues(path.read_text(encoding='utf-8-sig'), labels):
                    issues.append(dict(path=path.relative_to(output).as_posix(), issue=issue))
    report = dict(result='PASS' if not issues else 'FAIL', files=len(manifest['files']),
                  excluded_assets=excluded, findings=issues, source_files=len(sources),
                  replaced_assets={'offline_login_prompt.bmp': 'offline_login_prompt_current.bmp'},
                  personal_state=False, browser_data=False, recipient_state='HYOLShareClient')
    save_json(output/'privacy-before-build.json', report)
    if issues:
        raise ValueError('Staged privacy audit failed; see privacy-before-build.json')
    return stage, bundle, samples, inputs


def code_strings(code):
    if isinstance(code, str):
        yield code
    elif isinstance(code, types.CodeType):
        yield code.co_filename
        yield from code_strings(code.co_consts)
    elif isinstance(code, (tuple, frozenset)):
        for item in code:
            yield from code_strings(item)


class ReleaseAudit:
    """Record privacy and source checks from the same snapshot of each entry."""

    def __init__(self, root, *, folder=False):
        self.labels, self.findings, self.checked = known_labels(root), [], 0
        self.entries, self.puzzle_sha = 0, None
        self.puzzle_path = ('' if folder else 'hyol_bundle/')+'assets/puzzle_backend/'+PUZZLE_NAME
        paths = str(Path.home()), str(Path(root).resolve())
        self.paths, self.prefixes, self.folder = tuple(map(str.casefold, paths)), encoded_prefixes(paths), folder
        self.issues = lru_cache(maxsize=2048)(partial(text_issues, labels=self.labels))

    def inspect(self, name, code, project=False, location=None):
        if location == 'PYZ' and (self.folder or isinstance(code, types.CodeType)):
            self.checked += 1
        label = {'path' if self.folder else 'module': name}
        for value in code_strings(code):
            folded = value.casefold()
            if any(prefix in folded for prefix in self.paths):
                self.findings.append(dict(label, issue='literal_local_path'))
            if project or name.startswith('daruma_standalone'):
                self.findings.extend(dict(label, issue=issue) for issue in self.issues(value))

    def scan(self, name, content, *, text=False, digest=None):
        self.entries += 1
        if runtime_file(name):
            self.findings.append(dict(path=name, issue='runtime_data' if self.folder else 'forbidden_runtime_data'))
        if isinstance(content, bytes) and contains_local_path(content, self.prefixes):
            self.findings.append(dict(path=name, issue='literal_local_path'))
        if text and Path(name.replace('\\','/')).suffix.lower() in ('.ini','.json','.js','.html','.css','.svg','.txt','.ps1'):
            self.findings.extend(dict(path=name, issue=issue)
                                 for issue in text_issues(content.decode('utf-8-sig'), self.labels))

        if name.replace('\\','/') == self.puzzle_path:
            self.puzzle_sha = digest or sha(content)
            for label in self.labels:
                if label and any(label.encode(enc) in content for enc in ('utf-8','utf-16-le','gb18030')):
                    issue = 'identifier_in_puzzle_binary' if self.folder else 'identifier_in_original_puzzle_binary'
                    self.findings.append(dict(issue=issue))

    def report(self, source, **fields):
        if self.puzzle_sha != PUZZLE_SHA256:
            self.findings.append(dict(issue='puzzle_original_hash'))
        if not source['source_code_matches']:
            self.findings.append(dict(issue='embedded_source_mismatch'))
        return dict(result='FAIL' if self.findings else 'PASS', findings=self.findings, source=source, **fields)


def sanitize_native_binaries(binaries, output):
    """Redact compiler diagnostic paths in copies, retaining executable sections."""
    import pefile
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    prefix = str(Path.home()).encode('utf-8')
    replacement = b'C:\\build\\portable'
    if len(replacement) > len(prefix):
        raise ValueError('Build profile path is too short for fixed-size redaction')
    replacement = replacement.ljust(len(prefix), b'_')
    result, changes = [], []
    for destination, source, kind in binaries:
        path = Path(source)
        content = path.read_bytes() if path.suffix.lower() in ('.pyd', '.dll') else b''
        matches = list(re.finditer(re.escape(prefix), content, re.I)) if content else []
        if not matches:
            result.append((destination, source, kind))
            continue
        pe = pefile.PE(data=content, fast_load=True)
        text_before = [(s.Name, sha(s.get_data())) for s in pe.sections
                       if s.Characteristics & 0x20000000]
        for match in matches:
            section = next((s for s in pe.sections if s.PointerToRawData <= match.start()
                            < s.PointerToRawData+s.SizeOfRawData), None)
            end = content.find(b'\0', match.start())
            diagnostic = content[match.start():end] if end != -1 else b''
            if (section is None or section.Characteristics & 0x20000000
                    or len(diagnostic) > 1024 or not diagnostic.lower().endswith((b'.c', b'.h', b'.pdb', b'.inc'))):
                raise ValueError('Refuse to alter a non-diagnostic native path: '+destination)
            pe.set_bytes_at_offset(match.start(), replacement)
        # An altered binary must not retain a misleading original signature.
        security = pe.OPTIONAL_HEADER.DATA_DIRECTORY[4]
        certificate_offset, certificate_size = security.VirtualAddress, security.Size
        security.VirtualAddress, security.Size = 0, 0
        modified = pe.write()
        if certificate_size and certificate_offset+certificate_size == len(modified):
            modified = modified[:certificate_offset]
        updated = pefile.PE(data=modified, fast_load=True)
        updated.OPTIONAL_HEADER.CheckSum = updated.generate_checksum()
        modified = updated.write()
        text_after = [(s.Name, sha(s.get_data())) for s in pefile.PE(data=modified).sections
                      if s.Characteristics & 0x20000000]
        if text_before != text_after or re.search(re.escape(prefix), modified, re.I):
            raise ValueError('Native diagnostic redaction validation failed: '+destination)
        target = output/sha(str(source).encode())[:16]/path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(modified)
        changes.append(dict(file=destination, diagnostic_paths=len(matches),
                            source_sha256=sha(content), cleaned_sha256=sha(modified),
                            executable_sections_unchanged=True,
                            original_signature_removed=bool(certificate_size)))
        result.append((destination, str(target), kind))
    save_json(output/'native-cleaning-report.json', dict(files=changes, count=len(changes)))
    return result


def audit_executable(root, executable, bundle, samples):
    audit = ReleaseAudit(root)
    expected = {'hyol_bundle/'+p.relative_to(bundle).as_posix():p for p in bundle.rglob('*') if p.is_file()}
    expected.update(('daruma_standalone/samples/'+p.name,p) for p in samples.glob('*.bmp'))
    total = len(expected)

    def inspect(name, raw):
        relative = name.replace('\\', '/')
        path = expected.pop(relative, None)
        audit.scan(name, raw, text=path is not None)
        if path is not None:
            if raw != path.read_bytes():
                audit.findings.append(dict(path=relative, issue='embedded_resource_changed'))
        elif relative.startswith('hyol_bundle/'):
            audit.findings.append(dict(issue='resource_manifest_mismatch'))

    source = verify_package(root, executable, inspect_code=audit.inspect, inspect_data=inspect)
    if expected:
        audit.findings.append(dict(issue='resource_manifest_mismatch'))
    return audit.report(source, python_modules_checked=source['modules_checked'],
                embedded_resources_checked=total-len(expected), all_python_modules_checked=audit.checked,
                archive_entries_checked=audit.entries, original_puzzle_sha256=audit.puzzle_sha,
                original_puzzle_audit='Exact hash and encoded identifier scan; encrypted script not recovered',
                sha256=sha(executable.read_bytes()), bytes=executable.stat().st_size)


def run_pyinstaller(stage, output, bundle, samples, name, *, folder=False):
    """Use one analysis and hook configuration for the two Windows layouts."""
    target = (
        "exe=EXE(pyz,a.scripts,[],exclude_binaries=True,name='火影OL',debug=False,"
        'bootloader_ignore_signals=False,strip=False,upx=False,console=False,disable_windowed_traceback=False)\n'
        "coll=COLLECT(exe,a.binaries,a.datas,strip=False,upx=False,name='火影OL最终版')\n"
    ) if folder else (
        f'exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name={name!r}, debug=False, '
        'bootloader_ignore_signals=False, strip=False, upx=False, upx_exclude=[], '
        'runtime_tmpdir=None, console=False, disable_windowed_traceback=False, '
        'argv_emulation=False, target_arch=None, codesign_identity=None, entitlements_file=None)\n'
    )
    excluded_modules = ['PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'cefpython3', 'gi', 'onnxruntime',
                        'setuptools', 'sitecustomize', 'cffi.setuptools_ext', 'cffi.recompiler', 'cffi.verifier']
    (output/'build').mkdir()
    spec = output/'build'/('folder.spec' if folder else name+'.spec')
    resources = [(str(samples), "daruma_standalone/samples")]
    if not folder:
        resources.insert(0, (str(bundle), "hyol_bundle"))
    spec.write_text(
        '# -*- mode: python ; coding: utf-8 -*-\n'
        f'a = Analysis([{str(stage/"hyol_desktop.py")!r}], pathex=[], binaries=[], '
        f'datas={resources!r}, '
        "hiddenimports=['webview.platforms.edgechromium', 'webview.platforms.winforms'], "
        f'hookspath=[], hooksconfig={{}}, runtime_hooks=[], excludes={excluded_modules!r}, '
        'noarchive=False, optimize=0)\n'
        'import sys\n'
        f'sys.path.insert(0, {str(ROOT)!r})\n'
        'from tools.build_shareable_exe import sanitize_native_binaries\n'
        f'a.binaries = sanitize_native_binaries(a.binaries, {str(output/"clean-native")!r})\n'
        'pyz = PYZ(a.pure)\n'
        + target, encoding='utf-8')
    options = ['--clean', '--noconfirm'] if folder else ['--noconfirm', '--clean']
    command = [sys.executable, '-B', '-m', 'PyInstaller', *options,
               '--distpath', str(output/'dist'), '--workpath', str(output/'build'), str(spec)]
    save_json(output/'build-command.json', command)
    with (output/'build.log').open('w', encoding='utf-8') as stream:
        subprocess.run(command, cwd=stage, stdout=stream, stderr=subprocess.STDOUT, check=True)


def build(output, name):
    output = Path(output).resolve()
    if output.exists():
        raise ValueError('Choose a new build directory; preserve existing releases')
    output.mkdir(parents=True)
    stage, bundle, samples, inputs = stage_release(ROOT, output, name)
    run_pyinstaller(stage, output, bundle, samples, name)
    changed = [name for name, digest in inputs.items() if sha((ROOT/name).read_bytes()) != digest]
    if changed:
        save_json(output/'baseline-drift.json', changed)
        raise ValueError('Build inputs changed; rebuild the final baseline')
    executable = output/'dist'/(name+'.exe')
    report = audit_executable(ROOT, executable, bundle, samples)
    save_json(output/'singlefile-audit.json', report)
    save_json(output/'embedded-source-report.json', report['source'])
    if report['result'] != 'PASS':
        raise ValueError('Final executable audit failed; see singlefile-audit.json')
    print(json.dumps(dict(executable=str(executable), result=report['result'],
                         bytes=report['bytes'], sha256=report['sha256'],
                         modules=report['python_modules_checked'],
                         resources=report['embedded_resources_checked']), ensure_ascii=False))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--name', default='火影OL_分享版_'+RELEASE_DATE)
    arguments = parser.parse_args()
    build(arguments.output, arguments.name)
