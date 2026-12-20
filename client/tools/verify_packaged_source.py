"""Read-only comparison of frozen Python modules against current project source."""
from __future__ import annotations

import argparse
import hashlib
import json
import marshal
from pathlib import Path
import types


def normalized_constant(value):
    if isinstance(value, types.CodeType):
        return normalized_code(value)
    if isinstance(value, tuple):
        return ('tuple', tuple(normalized_constant(item) for item in value))
    if isinstance(value, frozenset):
        return ('frozenset', tuple(sorted(repr(normalized_constant(item)) for item in value)))
    return (type(value).__name__, repr(value))


def normalized_code(code):
    """Exclude build-directory filenames, while retaining bytecode and all constants."""
    return (code.co_code.hex(), code.co_names, code.co_varnames, code.co_freevars,
            code.co_cellvars, code.co_argcount, code.co_posonlyargcount,
            code.co_kwonlyargcount, code.co_flags, code.co_name, getattr(code, 'co_qualname', code.co_name),
            code.co_firstlineno, code.co_linetable.hex(), getattr(code, 'co_exceptiontable', b'').hex(),
            tuple(normalized_constant(item) for item in code.co_consts))


def compare_source(root, module, embedded):
    base = Path(root).joinpath(*module.split('.'))
    path = base.with_suffix('.py')
    if not path.is_file() and base.is_dir():
        path = base/'__init__.py'
    if not path.is_file():
        return dict(module=module, source_path=str(path), source_exists=False,
                    code_matches_current_source=False)
    raw = path.read_bytes()
    current = compile(raw.decode('utf-8-sig'), embedded.co_filename, 'exec', dont_inherit=True, optimize=0)
    return dict(module=module, source_path=str(path), source_exists=True,
                source_sha256=hashlib.sha256(raw).hexdigest(),
                code_matches_current_source=normalized_code(embedded) == normalized_code(current))


def verify_package(root, executable, *, archive_factory=None, inspect_code=None, inspect_data=None):
    """Share decoded entries with privacy checks. Standalone checks read project code only."""
    if archive_factory is None:
        from PyInstaller.archive.readers import CArchiveReader
        archive_factory = CArchiveReader
    archive = archive_factory(str(executable))
    pyz = archive.open_embedded_archive('PYZ.pyz')
    checks = []

    def project(module):
        return (module.startswith(('hyol_', 'daruma_standalone.')) or
                module in ('tools.preflight_live', 'daruma_standalone_gui', 'daruma_standalone'))

    def check(module, code, location):
        own = project(module)
        if inspect_code:
            inspect_code(module, code, own, location)
        if own:
            checks.append(dict(compare_source(root, module, code), location=location))

    for module in sorted(pyz.toc):
        if inspect_code or project(module):
            check(module, pyz.extract(module), 'PYZ')
    for name, row in sorted(archive.toc.items()):
        script = row[-1] == 's' and (inspect_code or project(name))
        if script or inspect_data:
            raw = archive.extract(name)
            if inspect_data:
                inspect_data(name, raw)
            if script:
                check(name, marshal.loads(raw), 'entrypoint')
    if not any(row['location'] == 'entrypoint' for row in checks):
        raise ValueError('No project entrypoint found in frozen executable')
    return {'executable': str(executable), 'modules_checked': len(checks),
            'source_code_matches': all(row['code_matches_current_source'] for row in checks),
            'checks': checks, 'input_operations': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    result = verify_package(args.root, args.executable)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['source_code_matches'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
