"""User-selected desktop preferences; loading never starts a game task."""
from functools import cache
import json
from pathlib import Path

FILENAME='desktop_settings.json'
ENUMS=dict(section={'daily','team','independent','anniversary'},dailyMode={'manual','training_record'},
    scope={'current','multi'},teamMode={'auto','pipeline'},formation={'keep','main','fast'},
    arenaTargetMode={'tickets','wins'},bondStopMode={'endless','battles','wins'},
    bondTargetMode={'battles','kills','score'},trainingArenaStopPolicy={'auto','final_goal','tickets'})
CURRENT_TEAM_TASKS = ('group_instance','wanted','strong_approach','sealed','rescue_jinchuriki',
                      'team_pvp','bond','arena_3v3')
BOOLEANS={'friendShortcut','pipelineAuto','preformedDuos','newBondRound','finalManaged','escortPriorSettled','arenaSecondSkill'}
BOUNDS=dict(accountCount=(1,6),leader=(1,6),arenaWins=(1,10),bondCount=(1,99),
    bondKillTarget=(0,999),bondScoreTarget=(0,99999),escortRemaining=(0,2))
# Preserve historical 11..200 saves for correction without allowing new writes.
RESTORE_BOUNDS = dict(BOUNDS, arenaWins=(1,200))
ONE_SHOT={'newBondRound','escortPriorSettled'}


def _integer(value,low,high,name):
    if type(value) is not int or not low<=value<=high:raise ValueError('设置数值无效：'+name)
    return value


def _slots(value,limit,name,*,nullable=False):
    if not isinstance(value,list) or len(value)>limit:raise ValueError('账号标签列表无效：'+name)
    result = [None if nullable and slot in (None,'') else _integer(slot,1,6,name) for slot in value]
    chosen = [v for v in result if v is not None] if nullable else result
    if len(chosen)!=len(set(chosen)):raise ValueError('账号标签重复：'+name)
    if name == 'preformedPairs' and len(result) != 2:
        raise ValueError('二人队须保存两个不同标签')
    return result


@cache
def _catalogs():
    from hyol_runtime import CURRENT_TASKS, INDEPENDENT_MODES, PIPELINE_TEAM_TASKS, SOLO_OPTIONS
    from hyol_team_six import TASKS
    catalogs = dict(tasks=frozenset(SOLO_OPTIONS), teamTasks=frozenset(TASKS),
                    pipelineTasks=frozenset(PIPELINE_TEAM_TASKS), currentTeamTasks=frozenset(CURRENT_TEAM_TASKS),
                    currentTaskOrder=CURRENT_TASKS)
    allowed = ENUMS.keys() | BOOLEANS | BOUNDS.keys() | catalogs.keys() | {
        'independent','members','pipelineLeaders','preformedTrio','preformedPairs','bondTeamGoals','taskOrder','groceryItems'}
    return catalogs, allowed, INDEPENDENT_MODES


def validate(value,*,restoring=False):
    catalogs, allowed, modes = _catalogs()
    if not isinstance(value,dict) or not value.keys() <= allowed:raise ValueError('保存设置包含不支持的字段')
    # Each list and nested record is rebuilt during validation.
    if not value:
        return {}
    result = value.copy()
    if 'groceryItems' in result:
        from hyol_grocery import validate_items
        result['groceryItems']=list(validate_items(result['groceryItems']))
    for key,options in ENUMS.items():
        if key in result and (type(result[key]) is not str or result[key] not in options):raise ValueError('设置选项无效：'+key)
    if 'independent' in result and result['independent'] not in modes:raise ValueError('独立任务设置无效')
    for key in BOOLEANS:
        if key in result and type(result[key]) is not bool:raise ValueError('设置开关须为布尔值：'+key)
        if key in result and key in ONE_SHOT:
            result[key] = False
    for key,bounds in (RESTORE_BOUNDS if restoring else BOUNDS).items():
        if key in result:_integer(result[key],*bounds,key)
    for key,options in catalogs.items():
        if key not in result:
            continue
        tasks = result[key]
        if (not isinstance(tasks,list) or any(type(t) is not str or t not in options for t in tasks)
                or len(tasks)!=len(set(tasks))):
            raise ValueError('当前账号任务顺序无效' if key == 'currentTaskOrder' else '任务选择无效：'+key)
        if key == 'currentTaskOrder':
            from hyol_arena_3v3 import normalize_tasks
            tasks = normalize_tasks(tasks)
        result[key] = list(tasks)
    for key,limit,nullable in (('members',2,False),('pipelineLeaders',3,True),('preformedTrio',3,False)):
        if key in result:
            result[key]=_slots(result[key],limit,key,nullable=nullable)
            if key=='preformedTrio' and len(result[key])!=3:raise ValueError('3v3须保存三个不同标签')
    if 'preformedPairs' in result:
        pairs=result['preformedPairs']
        if not isinstance(pairs,list) or len(pairs)>3:raise ValueError('二人队设置无效')
        result['preformedPairs'] = [_slots(pair, 2, 'preformedPairs') for pair in pairs]
        if len({slot for pair in result['preformedPairs'] for slot in pair}) != 2 * len(pairs):
            raise ValueError('二人队标签不能重叠')
    if 'bondTeamGoals' in result:
        from hyol_bond_goals import MODES, TARGET_RANGES
        rows=result['bondTeamGoals'];leaders=[]
        if not isinstance(rows,list) or len(rows)>3:raise ValueError('分队羁绊目标无效')
        for row in rows:
            if not isinstance(row,list) or len(row)!=3:raise ValueError('分队羁绊目标格式无效')
            slot,mode,target=row;leaders.append(_integer(slot,1,6,'bondTeamGoals'))
            if mode not in MODES:raise ValueError('分队羁绊目标类型无效')
            limits = TARGET_RANGES[mode]
            _integer(target, limits[0], limits[-1], 'bondTeamGoals')
        if len(leaders)!=len(set(leaders)):raise ValueError('分队羁绊目标重复')
        result['bondTeamGoals'] = [row.copy() for row in rows]
    if 'taskOrder' in result:
        from hyol_task_order import validate as validate_order
        result['taskOrder'] = validate_order(result['taskOrder'], restoring=restoring)
    return result


def load(root):
    path=Path(root)/FILENAME
    if not path.exists():return dict(ok=True,saved=False,config={},warning='')
    try:
        value=json.loads(path.read_text('utf-8-sig'))
        if not isinstance(value,dict) or value.get('version')!=1:raise ValueError('保存设置的版本无效')
        config=validate(value['config'],restoring=True)
        return dict(ok=True,saved=True,config=config,updated_at=value.get('updated_at',''),warning='')
    except (OSError,ValueError,TypeError,KeyError) as exc:
        from hyol_log_messages import error_message
        message,suggestion=error_message(str(exc),'设置文件内容无法读取。')
        return dict(ok=True,saved=False,config={},warning='保存设置读取失败，原文件保留：'+message,
                    suggestion=suggestion,diagnostic=str(exc))


def save(root,value):
    from hyol_scheduler import atomic_json,now_iso
    config=validate(value);stamp=now_iso();path=Path(root)/FILENAME
    if 'taskOrder' in config:
        from hyol_task_order import save as save_order
        save_order(root,config['taskOrder'])
    atomic_json(path,dict(version=1,config=config,updated_at=stamp))
    return dict(ok=True,saved=True,config=config,updated_at=stamp,path=str(path))
