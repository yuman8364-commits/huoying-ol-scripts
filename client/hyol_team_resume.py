"""Resume the exact native preformed-team request, including its original actions."""
from dataclasses import fields, is_dataclass
import json
from pathlib import Path
from hyol_run_context import read_run_cursor
from hyol_daily_common import SOLO_DEFAULTS


def request_key(request):
    def as_mapping(value):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    return json.loads(json.dumps(as_mapping(request), default=as_mapping))


def _standalone_trio(request):
    return getattr(request, 'preformed_trio', ()) and tuple(request.team_tasks) == ('arena_3v3',)


def cursor_path(directory,request):
    # A standalone limited-event request must not replace an unfinished daily
    # team pipeline. Its own cursor still blocks conflicting 3v3 requests.
    if _standalone_trio(request):
        slots = '_'.join(map(str, sorted(request.preformed_trio)))
        return Path(directory) / f'pipeline_arena3v3_{slots}_active_run.json'
    return Path(directory) / 'pipeline_active_run.json'


def read_candidate(directory, request, *, execution_day=None):
    import hyol_scheduler as hs
    path = cursor_path(directory, request)
    standalone = _standalone_trio(request)
    legacy = standalone and not path.exists()
    if legacy:
        path = Path(directory) / 'pipeline_arena3v3_active_run.json'
    value = read_run_cursor(path, '3v3' if legacy else '已有队伍')
    if value is None:
        return None
    if legacy:
        trio = value.get('request_key', {}).get('preformed_trio', ())
        if (not isinstance(trio, list) or len(trio) != 3
                or any(type(v) is not int or not 1 <= v <= 6 for v in trio)):
            raise hs.PendingError('原3v3队伍标签未确认，未开始另一队')
        if not set(trio).intersection(request.preformed_trio):
            return None
    historic = standalone and isinstance(execution_day, str) and value['execution_day'] < execution_day
    if not historic:
        selected = request_key(request)
        original = dict(SOLO_DEFAULTS, preformed_trio=[]) | value['request_key']
        # A bool or float comparing equal to an integer is not the original selection.
        tasks = selected['tasks']
        previous = original.get('tasks')
        if (not isinstance(previous, list) or tasks != [t for t in previous if t in tasks]
                or hs.checkpoint_bytes(dict(original, tasks=tasks)) != hs.checkpoint_bytes(selected)):
            raise hs.PendingError('已有队伍原轮次未结束，请保持原任务、账号与阵容选择后继续')
        if previous != tasks:
            value['deferred_tasks'] = [t for t in previous if t not in tasks]
    folder = Path(directory) / 'runs' / value['run_id']
    if not (folder/'team_pipeline_latest.json').is_file() or not (folder/'training_binding.json').is_file():
        raise hs.PendingError('历史3v3任务或身份凭据缺失，未开始当前任务' if historic else '已有队伍原任务或身份凭据缺失，未创建新轮次')
    if historic:
        # A separate activity day permits observation only. It does not grant a new claim or match.
        value.update(observe_new_scope=True, cursor_path=str(path), historical_outcome='unknown', counted_as_completed=False)
    return value


def save_cursor(context, request, *, status):
    import hyol_scheduler as hs
    from hyol_training_resume import persist_binding
    record = context.directory/'team_pipeline_latest.json'
    if isinstance(context.binding,dict):
        context.binding['training_prepared_accounts'] = list(context.binding['mapping'].values())
        persist_binding(context)
    original = getattr(context, 'pipeline_original_request_key', None)
    value = dict(version=1,run_id=context.identifier,execution_day=context.execution_day,
                 session_token=context.session_token,request_key=original if isinstance(original,dict) else request_key(request),status=status,
                 resumable=record.is_file() and status!='complete',updated_at=hs.now_iso())
    value['selected_tasks'] = list(request.tasks)
    hs.atomic_json(cursor_path(context.identity_directory,request),value)
    return value


def checkpoint_started(context):
    request = getattr(context,'pipeline_request',None)
    if is_dataclass(request) and getattr(request,'mode',None)=='team_then_multi':
        save_cursor(context,request,status='running')
