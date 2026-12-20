"""Create a portable clean release without local account material or runtime data."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import zipfile


CONFIGS = ('HYOL_Daily.ini', 'DAILY_Client.ini', 'TEAM_Client.ini', 'ARENA_Client.ini')


def runtime_file(name):
    path = Path(str(name).replace('\\', '/').lower())
    return (path.name in ('desktop_settings.json', 'desktop_task_order.json')
            or any(part in ('logs','state','accounts','fixtures','tests','references','__pycache__') for part in path.parts)
            or path.name.endswith(('_state.json','_result.json','_failure.json')))


def personal_asset(path):
    path = Path(str(path).replace('\\', '/').lower())
    return ('accounts' in path.parts or path.name.endswith('.source.json')
            or bool(re.match(r'friend_.+_row\.',path.name))
            or bool(re.match(r'team\d+_(two|three)_member_anchor\.',path.name))
            or path.name.startswith('team_invite_from_'))


def clean_config(text, *, state_folder='HYOLClient', disable_shadow=False):
    updates = dict(AccountDiscovery='automatic',PortableAccounts='1',HistoricalPendingPolicy='isolate_inactive',
                   SharedStateDirectory=rf'%LOCALAPPDATA%\{state_folder}\state',
                   AllowMarketPurchase='0',MarketDirectBuyVerified='0')
    if disable_shadow:
        updates['EnableShadowDetection'] = '0'
    lines = []
    for line in text.splitlines():
        key = line.partition('=')[0].strip()
        if (key in updates or key in ('TabAccountNames','PanelCurrentAccount','PanelCurrentTabX')
                or re.match(r'Team\d+(?:$|Verified|Friend|Invite|Member)',key)):
            continue
        lines.append(line)
    lines.extend(key+'='+value for key,value in updates.items())
    return '\n'.join(lines)+'\n'


def copy_resource(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


def sync_assets(source,destination,backup):
    source,destination,backup = Path(source).resolve(),Path(destination).resolve(),Path(backup).resolve()
    destination.mkdir(parents=True,exist_ok=True)
    for path in list(destination.rglob('*')):
        if path.is_file() and personal_asset(path.relative_to(destination)):
            target = copy_resource(path, backup/path.relative_to(destination))
            if hashlib.sha256(path.read_bytes()).digest() != hashlib.sha256(target.read_bytes()).digest():
                raise ValueError('Personal asset archive failed; original preserved')
            path.unlink()
    count = 0
    for path in source.rglob('*'):
        relative = path.relative_to(source)
        if path.is_file() and not personal_asset(relative):
            copy_resource(path, destination/relative)
            count += 1
    return dict(generic_assets=count,personal_assets_archived=True)


def prepare(root, package, output):
    root,package,output = Path(root).resolve(),Path(package).resolve(),Path(output).resolve()
    if output.exists():
        raise ValueError('Use a new release output directory; existing files are preserved')
    if output == package or package in output.parents or output in package.parents:
        raise ValueError('Clean release and installed package must be separate')
    destination = output/package.name
    destination.mkdir(parents=True)
    for path in package.rglob('*'):
        relative = path.relative_to(package)
        if (not path.is_file() or runtime_file(relative) or path.suffix.lower() in ('.ini', '.md')
                or 'assets' in (part.lower() for part in relative.parts) and personal_asset(relative)):
            continue
        copy_resource(path, destination/relative)
    for name in CONFIGS:
        content = clean_config((root/name).read_text(encoding='utf-8-sig'))
        (destination/name).write_text(content,encoding='utf-8')
    guide = root/'README_通用客户端.md'
    shutil.copy2(guide if guide.is_file() else root/'README_DESKTOP.md', destination/'README.md')
    paths = [p for p in destination.rglob('*') if p.is_file()]
    files = [dict(path=str(p.relative_to(destination)),sha256=hashlib.sha256(p.read_bytes()).hexdigest())
             for p in sorted(paths)]
    (output/'manifest.json').write_text(json.dumps(dict(files=files,personal_account_material=False,
        runtime_data_included=False,shared_state='per_user',live_acceptance='pending'),
        ensure_ascii=False,indent=2),encoding='utf-8')
    archive = output/(package.name+'.zip')
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as bundle:
        for path in paths:
            bundle.write(path,path.relative_to(output))
    return dict(folder=str(destination),archive=str(archive),files=len(files),
                personal_account_material=False,runtime_data_included=False)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('package',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--assets-only',action='store_true')
    parser.add_argument('--backup',type=Path)
    args = parser.parse_args()
    if args.assets_only:
        if args.backup is None: parser.error('--assets-only requires --backup')
        result = sync_assets(args.package,args.output,args.backup)
    else:
        result = prepare(args.root,args.package,args.output)
    print(json.dumps(result,ensure_ascii=False))
