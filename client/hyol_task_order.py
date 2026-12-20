"""Persist task order only; task selection and live ledgers remain separate."""
from __future__ import annotations

import json
from functools import cache
from pathlib import Path


@cache
def _catalog():
    from hyol_daily_tasks import DEFAULT_SOLO_OPTIONS, SOLO_OPTIONS
    from hyol_team_six import TASKS
    from hyol_team_pipeline import SUPPORTED_TEAM_TASKS
    solo = [t for t in DEFAULT_SOLO_OPTIONS if t != 'welfare']
    solo += [t for t in SOLO_OPTIONS if t not in solo and t not in ('welfare','anniversary','grocery')]
    return dict(solo=(*solo,'grocery','welfare'), team=tuple(TASKS), pipeline=tuple(SUPPORTED_TEAM_TASKS))


def defaults():
    # A caller can reorder its lists without changing future defaults.
    return {group: list(tasks) for group, tasks in _catalog().items()}


def validate(value, *, restoring=False):
    from hyol_arena_3v3 import normalize_tasks
    allowed = _catalog()
    if not isinstance(value, dict) or value.keys() != allowed.keys():
        raise ValueError('任务顺序须包含单人、组队和已有队伍三个列表')
    result = {}
    for group, expected in allowed.items():
        tasks = value[group]
        if (not isinstance(tasks, list) or not restoring and len(tasks) != len(expected)
                or any(type(t) is not str for t in tasks) or len(keys := set(tasks)) != len(tasks)
                or not keys.issubset(expected)):
            raise ValueError('任务顺序包含重复、缺失或不支持的任务：' + group)
        # Older builds could not save newer tasks. Preserve the order of all existing choices.
        ordered = tasks.copy() if len(keys) == len(expected) else tasks + [task for task in expected if task not in keys]
        if group == 'solo' and 'grocery' not in keys:
            ordered.remove('grocery')
            ordered.insert(ordered.index('welfare'), 'grocery')
        result[group] = list(normalize_tasks(ordered)) if group == 'pipeline' else ordered
    return result


def load(root):
    path = Path(root) / 'desktop_task_order.json'
    if not path.exists():
        return dict(ok=True, order=defaults(), warning='')
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        return dict(ok=True, order=validate(value, restoring=True), warning='')
    except (OSError, ValueError, TypeError) as exc:
        return dict(ok=True, order=defaults(), warning='任务顺序读取失败，已使用默认顺序：' + str(exc))


def save(root, value):
    from hyol_scheduler import atomic_json
    order = validate(value)
    atomic_json(Path(root) / 'desktop_task_order.json', order)
    return dict(ok=True, order=order)
