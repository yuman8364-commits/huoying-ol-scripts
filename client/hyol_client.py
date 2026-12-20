"""One desktop window for current Python task runners. No automatic game start."""
from __future__ import annotations

import os
from pathlib import Path

import hyol_scheduler as hs
from hyol_runtime import RuntimeController, RunRequest, VERSION
from hyol_task_progress import mail_cleanup_required
from hyol_daily_tasks import SOLO_OPTIONS, DEFAULT_SOLO_OPTIONS, LABELS as DAILY_LABELS
from hyol_team_six import TASKS as TEAM_TASKS, DEFAULT_TASKS, TASK_LABELS as TEAM_LABELS
from hyol_team_pipeline import TEAM_TASKS as PIPELINE_DEFAULTS, SUPPORTED_TEAM_TASKS
from hyol_ui_common import (BOND_STOPS, SOLO_LABELS, EventWindow, browse_table, button, checkboxes, checked,
                            choice, flags, packed, packed_frame, preflight_ok, scrolled_log, set_controls, sync_rows,
                            task_grid, theme, tk, ttk)
from hyol_log_messages import event_labels
from hyol_progress_view import ProgressView


PAGES = (
    ('单人 / 多账号', '选择账号范围和任务；开始后按设置执行。'),
    ('组队任务', '选择建队方式、队长与要执行的组队活动。'),
    ('独立任务', '每次只运行一个独立任务；参数显示在下方。'),
)
TAB_NUMBERS = tuple(map(str, range(1, 7)))
BOND_GOALS = {'固定场数': 'battles', '击杀数达标': 'kills', '积分降到指定值': 'score'}
FORMATIONS = {'保持不变': 'keep', '主力阵容': 'main', '速刷阵容': 'fast'}
PIPELINE = '已有队伍 → 多人单人'
PIPELINE_LABELS = dict(TEAM_LABELS, bond='多人完成后羁绊（仅二人）', arena_3v3=DAILY_LABELS['arena_3v3'])
ACCOUNT_HINT = '开始后显示本轮核实账号；未识别身份不会显示为在线。'
INDEPENDENT = {'竞技场': 'arena', '羁绊': 'bond', '周末任务': 'weekend', '挖宝（5分钟）': 'treasure',
               '忍者拼图（全部账号）': 'puzzle', '修行录目标（全部账号）': 'training_record'}
TASK_HINTS = {
    'weekend': '周末任务：拼图三难度＋达摩；仅在活动开放日执行。',
    'puzzle': '忍者拼图：逐账号完成简单、普通、困难并核实领奖；每日05:00刷新。',
    'training_record': '修行录：先领完奖励，再复扫缺项并定制各账号日常，每完成一项重新领取和计算。',
    'treasure': '挖宝：每账号固定 5 分钟，到时自动暂停并回村。',
    'daruma': '达摩：自动执行至奖励次数核实归零。',
    'quiz': '忍者测验：沿用现有规则，不增加额外参数。',
    'ranking': '排位赛：沿用现有规则，核实剩余次数后结束。',
}
SETTING_CODES = frozenset(('arena', 'arena_3v3', 'bond', *TASK_HINTS))
ACCOUNT_TASK_LABELS = dict(SOLO_LABELS, managed='托管', bond='羁绊')
_TASK_UPDATES = dict(started='任务开始', complete='任务与回村已确认')
_MANAGED_UPDATES = dict(complete='托管已确认', pending='托管待处理')
EVENT_LABELS = {
    **event_labels('daily_task', **_TASK_UPDATES, partial_complete='已核实部分进度', pending='任务待处理'),
    **event_labels('generic_team_task', started='组队任务开始', done='全队任务已确认', pending='组队任务待处理'),
    **event_labels('generic_team_managed', started='最后托管', **_MANAGED_UPDATES),
    **event_labels('multi_solo_managed', **_MANAGED_UPDATES),
    'account_disconnected_skipped': '账号掉线，已跳过',
    'navigation_step_verified': '退出与回村阶段已确认', 'navigation_pending': '回村待处理',
    **event_labels('combat',
        battle_start_requested='已发送开战请求，稍后轮询确认', battle_started='已确认进入战斗或匹配',
        slot_quarantined_after_pending='该账号状态待核实，已继续处理其他账号',
        battle_start_transition_pending='开战过渡中，稍后复查'),
    'multi_solo_arena_no_eligible_accounts': '没有可执行竞技场的账号',
    **event_labels('multi_solo_arena_stage', '竞技场', pending='部分账号待核实', elapsed='轮询阶段结束'),
    'arena_tickets_exhausted_verified': '战令次数已核实归零',
    'arena_victory_confirmed': '胜利已确认',
    'arena_defeat_confirmed': '失败，不计入胜场', 'treasure_started': '挖宝计时已开始',
    'treasure_complete': '挖宝已暂停并回村', 'bond_command_summary': '羁绊结果',
    **event_labels('puzzle', difficulty_complete='拼图该难度已通关并领奖', daily_complete='拼图三个难度今日已完成',
        daily_already_complete='今日拼图已有完成证据', script_configured='拼图自动识别已确认', script_started='正在自动解拼图'),
    'bond_identity_wait': '正在观察原战斗；等待身份恢复',
    'emergency_stop': 'F12停止，保留断点', 'daily_error': '任务待处理',
    **event_labels('pipeline',
        team_tick='轮换队长', team_pending='该队整体待续',
        battle_complete='队长本场已结算', team_dissolved='已完成队伍解散',
        solo_eligible='已确认无队，进入单人', solo_skipped='该账号本轮暂缓',
        navigation_retry='恢复活动入口', group_counter_recovered='原次数已核实'),
    'multi_solo_stage_started': '开始单人任务',
    **event_labels('multi_solo_task', **_TASK_UPDATES, pending='任务待处理',
        skip_done='已有完成证据，继续下一项', skipped_for_later='该任务保留待续'),
    **event_labels('pipeline',
        wanted_observed='已接续原通缉自动链', task_not_open='当前不在开放时间，继续下一项',
        reformed_teams='先执行当前已组好的队伍', group_remaining='继续多人副本',
        member_auto_verified='该账号自动战斗已确认', all_members_checked='全员已检查，已结束场次单独记录',
        wanted_observation_deferred='通缉降频，优先其他队伍', wanted_observation_resumed='恢复通缉检查',
        all_members_auto_verified='全队自动战斗已确认', leader_x2_verified='队长二倍速已确认',
        duo_warning_confirmed='已勾选不再提示，二人队继续', bond_complete='所选羁绊场次与退出已确认',
        team_released='羁绊已退出，恢复单人状态'),
    **event_labels('pipeline_round', started='两队开始本轮', focus='固定检查当前队伍', completed='两队本轮已完成'),
    'mail_backpack_full': '邮件附件未领：普通背包已满，需清理',
    'training_supported_task_started': '优先完成修行录中的已有任务',
    'training_goals_rechecked': '修行录目标已复查', 'training_task_preserved': '保留本轮已完成任务',
    'training_rewards_cleared': '修行录奖励已领完并复扫', 'training_plan_detected': '已更新本号日常计划',
    'training_account_pending': '本号保留待核实，其他可用账号继续',
}


def format_task_event(event, mode):
    account = str(event.get('account_label') or event.get('account') or '')
    if mode in ('team', 'team_then_multi') and (not account or account.startswith('当前窗口标签')):
        index = event.get('tab_index')
        account = f'标签{index}' if index is not None else ''
    task = SOLO_LABELS.get(event.get('task'), '')
    return ' '.join(filter(None, (account, task, EVENT_LABELS[event['event']], str(event.get('detail') or ''))))


def _team_selectors(parent, variables, *, leaders=False, trio=False):
    controls = []
    for i, variable in enumerate(variables, 1):
        if trio:
            label = ('队长标签', '队员一', '队员二')[i - 1]
            values = ('', *TAB_NUMBERS)
        else:
            optional = leaders and i > 1
            label = f'第{i}队' + ('队长' if leaders else '队员') + ('（可不选）' if optional else '')
            values = ('不选', *TAB_NUMBERS) if optional else TAB_NUMBERS
        controls.append(choice(parent, variable, 4, values, label=label, side='left', padx=(6 if leaders else 5, 12)))
    return controls


def _strings(*values):
    return tuple(tk.StringVar(value=value) for value in values)


def _task_selection(form):
    """Sample the active page once for both the controls and the run request."""
    page = form.tabs.index(form.tabs.select())
    pipeline = page == 1 and form.team_mode.get() == PIPELINE
    tasks = checked(form.task_vars) if page == 0 or pipeline else None
    return page, tasks, checked(form.pipeline_task_vars) if pipeline else None


def _radio(parent, variable, command, label, gap, value=None):
    return packed(ttk.Radiobutton(parent, text=label, variable=variable, command=command,
                                  value=label if value is None else value), side='left', padx=(0, gap))


class UnifiedClient(EventWindow):
    _settings_key = None
    _active_worker = _active_run_id = None
    _running = False
    trio_controls = ()
    timestamp_gap = '  '
    trim = True

    def __init__(self, *, root=hs.ROOT):
        super().__init__('火影OL 完整客户端 ' + VERSION, '1180x820+35+45', (1000, 720))
        self.root_path = Path(root)
        self.controller = RuntimeController(self._enqueue, self.root_path)
        self.active_mode = 'solo'
        self.active_request = None
        self.scope, self.account_count = _strings('当前账号', '6')
        self.formation, self.arena_wins = _strings('保持不变', '5')
        self.arena_use_win_target = tk.BooleanVar(value=False)
        self.bond_count, self.bond_target_mode = _strings('5', '固定场数')
        self.bond_kill_target, self.bond_score_target = _strings('160', '100')
        self.bond_team_modes = {i: tk.StringVar(value='沿用默认') for i in range(3)}
        self.bond_team_targets = {i: tk.StringVar(value='100') for i in range(3)}
        self.new_bond_round = tk.BooleanVar(value=False)
        self.bond_stop_mode = tk.StringVar(value='打5次')
        self.leader, self.team_mode = _strings('1', '自动建队')
        self.pipeline_leaders = _strings('1', '3', '不选')
        self.preformed_members = _strings('2', '4', '6')
        self.preformed_trio = _strings('', '', '')
        self.pipeline_auto = tk.BooleanVar(value=True)
        self.preformed_duos = tk.BooleanVar(value=False)
        self.pipeline_task_vars = flags(SUPPORTED_TEAM_TASKS, PIPELINE_DEFAULTS)
        self.friend_shortcut = tk.BooleanVar(value=False)
        self.member_vars = flags(range(1, 7), (2, 3))
        self.task_vars = flags(SOLO_OPTIONS, DEFAULT_SOLO_OPTIONS)
        self.team_vars = flags(TEAM_TASKS, DEFAULT_TASKS)
        self.independent = tk.StringVar(value='竞技场')
        self.final_managed = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value='就绪。选择任务后点击开始；F12立即结束本轮。')
        self.result = tk.StringVar(value='尚未开始。未实测功能保留待验，活动未开放或掉线均不算完成。')
        self._build()
        self.after(self.interval, self._drain)
        self.protocol('WM_DELETE_WINDOW', self._close)

    def _build(self):
        style = theme(self, 'clam')
        light, dark, muted = '#FFFFFF', '#202124', '#374151'
        normal = dict(background=light, foreground=dark)
        font = ('Microsoft YaHei UI', 10)
        bold = (*font, 'bold')
        self.configure(background=light)
        style.configure('.', font=font, **normal)
        style.configure('TFrame', background=light)
        for control in ('TLabel', 'TCheckbutton', 'TRadiobutton'):
            style.configure(control, **normal)
        style.configure('Muted.TLabel', foreground='#6B7280')
        style.configure('TLabelframe', background=light, bordercolor='#E5E7EB', relief='solid')
        style.configure('TLabelframe.Label', font=bold, **normal)
        style.configure('TButton', bordercolor='#D1D5DB', padding=(9, 5), **normal)
        style.configure('Primary.TButton', background=dark, foreground=light,
                        bordercolor=dark, padding=(14, 7), font=bold)
        style.map('TButton', background=[('active', '#F3F4F6'), ('disabled', '#F9FAFB')],
                  foreground=[('disabled', '#9CA3AF')])
        style.map('Primary.TButton', background=[('active', '#111827'), ('disabled', '#D1D5DB')],
                  foreground=[('disabled', light)])
        for name, options in (
                ('Nav.TButton', dict(background=light, foreground=muted, bordercolor=light)),
                ('Selected.Nav.TButton', dict(background='#F3F4F6', foreground='#111827',
                                             bordercolor='#E5E7EB', font=bold))):
            style.configure(name, anchor='w', padding=(10, 8), **options)
            style.map(name, background=[('active', '#F3F4F6')])
        style.configure('TCombobox', fieldbackground=light, arrowcolor=muted, **normal)
        style.map('TCombobox', fieldbackground=[('readonly', light)],
                  selectbackground=[('readonly', light)], selectforeground=[('readonly', dark)])
        style.configure('TSpinbox', fieldbackground=light, foreground=dark)
        style.configure('Treeview', fieldbackground=light, rowheight=25, borderwidth=0, **normal)
        style.configure('Treeview.Heading', background='#F9FAFB', foreground=muted, relief='flat', padding=(5, 5))
        style.map('Treeview', background=[('selected', '#E5E7EB')], foreground=[('selected', '#111827')])
        try:
            style.layout('Hidden.TNotebook', [('Notebook.client', {'sticky': 'nswe'})])
            style.layout('Hidden.TNotebook.Tab', [])
        except tk.TclError:
            pass
        style.configure('Hidden.TNotebook', background='#FFFFFF', borderwidth=0, tabmargins=0)
        style.configure('Hidden.TNotebook.Tab', padding=0, borderwidth=0)

        shell = packed_frame(self, fill='both', expand=True)

        sidebar = packed_frame(shell, width=158, padding=(12, 14), side='left', fill='y')
        sidebar.pack_propagate(False)
        ttk.Label(sidebar, text='火影OL', font=('Microsoft YaHei UI', 16, 'bold')).pack(anchor='w')
        ttk.Label(sidebar, text='完整客户端', style='Muted.TLabel').pack(anchor='w', pady=(1, 16))
        ttk.Separator(sidebar, orient='horizontal').pack(fill='x', pady=(0, 10))
        self.nav_buttons = []
        for index, (label, _) in enumerate(PAGES):
            self.nav_buttons.append(button(sidebar, label, lambda page=index: self._show_page(page),
                                           style='Nav.TButton', fill='x', pady=2))
        ttk.Separator(sidebar, orient='horizontal').pack(fill='x', pady=10)
        button(sidebar, '运行日志', self._focus_log, style='Nav.TButton', fill='x', pady=2)
        ttk.Label(sidebar, text=VERSION, style='Muted.TLabel').pack(side='bottom', anchor='w')

        content = packed_frame(shell, padding=(16, 12), side='left', fill='both', expand=True)
        self.page_title, self.page_description = _strings(*PAGES[0])
        header = packed_frame(content, pady=(0, 10))
        ttk.Label(header, textvariable=self.page_title,
                  font=('Microsoft YaHei UI', 16, 'bold')).pack(anchor='w')
        ttk.Label(header, textvariable=self.page_description, style='Muted.TLabel').pack(anchor='w', pady=(3, 0))

        workspace = packed_frame(content, fill='both', expand=True)
        left = packed_frame(workspace, side='left', fill='both', expand=True, padx=(0, 12))
        right = packed_frame(workspace, width=325, side='right', fill='both')
        right.pack_propagate(False)

        self.tabs = packed(ttk.Notebook(left, style='Hidden.TNotebook'), fill='both', expand=True)
        pages = [ttk.Frame(self.tabs, padding=(0, 2)) for _ in PAGES]
        for page, (label, _) in zip(pages, PAGES):
            self.tabs.add(page, text=label)
        daily, team, independent = pages

        def hint(parent, text, top=8):
            layout = {'pady': (top, 0)} if top else {}
            ttk.Label(parent, text=text, style='Muted.TLabel', wraplength=560).pack(anchor='w', **layout)

        scope_box = packed_frame(daily, '账号范围', padding=10, pady=(0, 10))
        line = packed_frame(scope_box)
        for name in ('当前账号', '多个账号'):
            _radio(line, self.scope, self._refresh_task_settings, name, 14)
        ttk.Label(line, text='最多账号数').pack(side='left', padx=(8, 4))
        ttk.Spinbox(line, from_=1, to=6, width=4, textvariable=self.account_count).pack(side='left')
        hint(scope_box, '多账号按当前配置顺序执行；账号身份会在运行时重新核实。', 7)

        task_box = packed_frame(daily, '任务选择', padding=10, pady=(0, 8))
        task_grid(task_box, self.task_vars, SOLO_LABELS, padx=12, pady=5, command=self._refresh_task_settings)
        hint(daily, '周末任务、达摩和挖宝默认不选；活动开放状态由运行时核实。', 2)

        mode_line = packed_frame(team, pady=(0, 8))
        for mode in ('自动建队', PIPELINE):
            _radio(mode_line, self.team_mode, self._team_mode_changed, mode, 16)
        self.legacy_team_box = ttk.LabelFrame(team, text='自动建队设置', padding=9)
        line = packed_frame(self.legacy_team_box)
        choice(line, self.leader, 4, TAB_NUMBERS, label='队长标签', side='left', padx=8)
        ttk.Checkbutton(line, text='按好友列表邀请两名队员', variable=self.friend_shortcut,
                        command=self._friend_changed).pack(side='left', padx=12)
        line = packed_frame(self.legacy_team_box, pady=8)
        ttk.Label(line, text='队员标签（选1名或2名）').pack(side='left')
        self.member_controls = checkboxes(line, self.member_vars, {i: str(i) for i in self.member_vars},
                                          side='left', padx=6)
        team_tasks = packed_frame(self.legacy_team_box, '组队任务', padding=8)
        task_grid(team_tasks, self.team_vars, TEAM_LABELS, padx=14, pady=4)
        hint(self.legacy_team_box, '完成后核实奖励与回村；未确认的操作保留待处理。')

        self.pipeline_box = ttk.LabelFrame(team, text='已有队伍 → 多人单人设置', padding=9)
        line = packed_frame(self.pipeline_box)
        self.pipeline_leader_controls = _team_selectors(line, self.pipeline_leaders, leaders=True)
        auto = ttk.Checkbutton(line, text='自动发现当前队伍', variable=self.pipeline_auto, command=self._pipeline_auto_changed)
        self.pipeline_auto_control = packed(auto, side='left', padx=(0, 8))
        self._pipeline_auto_changed()
        self.detect_leaders_button = button(line, '查看当前队长', self._detect_leaders, side='left')
        line = packed_frame(self.pipeline_box, pady=8)
        ttk.Checkbutton(line, text='已组好二人队，按队长和下方队员标签直接执行',
                        variable=self.preformed_duos).pack(anchor='w')
        pair_line = packed_frame(self.pipeline_box, pady=4)
        self.preformed_member_controls = _team_selectors(pair_line, self.preformed_members)
        checkboxes(line, self.pipeline_task_vars, PIPELINE_LABELS, command=self._refresh_task_settings,
                   side='left', padx=(0, 12))
        hint(self.pipeline_box, '支持三支二人队轮换。多人完成后可打羁绊；现成二人队直接执行，全部场次结束才退出，退出即单人。', 0)
        next_tasks = packed_frame(self.pipeline_box, '解散后执行的单人任务', padding=7, pady=(8, 0))
        task_grid(next_tasks, self.task_vars, SOLO_LABELS, padx=10, pady=3, command=self._refresh_task_settings)

        independent_box = packed_frame(independent, '独立任务', padding=10, pady=(0, 8))
        line = packed_frame(independent_box)
        self.independent_combo = choice(line, self.independent, 22, INDEPENDENT, label='任务类型', side='left', padx=10)
        self.independent_combo.bind('<<ComboboxSelected>>', lambda _event: self._refresh_task_settings())
        hint(independent_box, '独立任务仅支持当前一个游戏窗口。羁绊请先手动进入准备页，目标可选一直打、打5次、5场胜利；不领取宝箱。')

        self.task_settings_frame = packed_frame(left, '独立任务设置', padding=10, pady=(9, 0))
        self.task_specific_box = packed_frame(self.task_settings_frame)
        common = packed_frame(self.task_settings_frame, pady=(8, 0))
        ttk.Separator(common, orient='horizontal').pack(fill='x', pady=(0, 8))
        self.formation_label = packed(ttk.Label(common, text='阵容'), side='left')
        self.formation_control = choice(common, self.formation, 12, FORMATIONS, side='left', padx=(8, 18))
        self.managed_control = packed(ttk.Checkbutton(common, text='最后进入托管', variable=self.final_managed), side='right')

        account_box = packed_frame(right, '账号列表', padding=8)
        account_actions = packed_frame(account_box)
        button(account_actions, '刷新', self._refresh_account_list, side='right')
        button(account_actions, '详细进度', self._open_progress_window, side='right', padx=(0, 6))
        account_table = packed_frame(account_box, pady=(6, 0))
        self.account_tree = browse_table(account_table)
        columns = {'account': ('账号', 82), 'status': ('状态', 62), 'task': ('当前任务', 98), 'progress': ('进度', 48)}
        self.account_tree.configure(columns=tuple(columns))
        for column, (title, width) in columns.items():
            self.account_tree.heading(column, text=title)
            self.account_tree.column(column, width=width, minwidth=48, anchor='w', stretch=column in ('account', 'task'))
        self.account_hint = tk.StringVar(value=ACCOUNT_HINT)
        ttk.Label(account_box, textvariable=self.account_hint, style='Muted.TLabel',
                  wraplength=290).pack(anchor='w', pady=(6, 0))

        log_box = packed_frame(right, '运行日志', padding=8, fill='both', expand=True, pady=(10, 0))
        log_actions = packed_frame(log_box, pady=(0, 6))
        button(log_actions, '清空', self._clear_log, side='right')
        button(log_actions, '打开目录', self._open_logs, side='right', padx=(0, 6))
        log_body = packed_frame(log_box, fill='both', expand=True)
        self.log = scrolled_log(log_body, height=10, wrap='word', font=('Microsoft YaHei UI', 9),
                                bg=light, fg=dark, insertbackground=dark, relief='solid', borderwidth=1,
                                highlightthickness=1, highlightbackground='#E5E7EB')

        status_frame = packed_frame(content, pady=(8, 0))
        ttk.Label(status_frame, textvariable=self.status,
                  font=bold, wraplength=850).pack(anchor='w')
        ttk.Label(status_frame, textvariable=self.result, style='Muted.TLabel',
                  wraplength=850).pack(anchor='w', pady=(3, 0))
        controls = packed_frame(content, pady=(8, 0))
        self.start_button = button(controls, '开始', self._start, style='Primary.TButton', side='left', ipadx=12, ipady=3)
        self.stop_button = button(controls, '停止', self._stop, disabled=True, side='left', padx=8, ipadx=8, ipady=3)
        self.check_button = button(controls, '检查窗口', self._check, side='left', ipadx=4, ipady=3)
        ttk.Label(controls, text='运行中可按 F12 紧急停止', style='Muted.TLabel').pack(side='right')

        self.progress_window = tk.Toplevel(self)
        self.progress_window.title('详细进度')
        self.progress_window.geometry('1020x600')
        self.progress_window.withdraw()
        self.progress_view = ProgressView(self.progress_window, self.root_path, current_only=True, auto_refresh=False)
        self.progress_view.pack(fill='both', expand=True)
        self.progress_window.protocol('WM_DELETE_WINDOW', self.progress_window.withdraw)
        self.tabs.bind('<<NotebookTabChanged>>', self._on_page_changed)
        self._team_mode_changed()
        self._on_page_changed()
        self.after(1000, self._tick_account_list)

    def request(self):
        selection = _task_selection(self)
        self._refresh_task_settings(selection)
        page, tasks, pipeline_tasks = selection
        pipeline = pipeline_tasks is not None
        if page == 0:
            mode = 'multi' if self.scope.get() == '多个账号' else 'solo'
        elif page == 1:
            mode = 'team_then_multi' if pipeline else 'team'
        else:
            mode = INDEPENDENT[self.independent.get()]
        team_tasks = pipeline_tasks if pipeline else checked(self.team_vars)
        trio = pipeline and 'arena_3v3' in team_tasks
        manual = pipeline and not trio and not self.pipeline_auto.get()
        duos = pipeline and self.preformed_duos.get()
        leaders = {i: value for i, var in enumerate(self.pipeline_leaders)
                   if pipeline and not trio and (value := var.get()) != '不选'}
        # Missing slots intentionally fail RunRequest's three-distinct-tabs check.
        slots = tuple(int(n) for var in self.preformed_trio if (n := var.get()) in TAB_NUMBERS) if trio else ()
        return RunRequest(
            mode=mode, tasks=tasks if tasks is not None else checked(self.task_vars),
            account_count=1 if page == 2 else 6 if pipeline else int(self.account_count.get()),
            arena_wins=int(self.arena_wins.get()), arena_target_mode='wins' if self.arena_use_win_target.get() else 'tickets',
            formation=FORMATIONS[self.formation.get()], leader=int(self.leader.get()), members=checked(self.member_vars),
            leaders=tuple(map(int, leaders.values())) if manual else (), preformed_duos=duos,
            preformed_pairs=tuple((int(leader), int(self.preformed_members[i].get()))
                                  for i, leader in leaders.items()) if duos and manual else (),
            friend_shortcut=self.friend_shortcut.get(), team_tasks=team_tasks, preformed_trio=slots,
            bond_count=5 if mode == 'bond' else int(self.bond_count.get()),
            bond_stop_mode=BOND_STOPS[self.bond_stop_mode.get()] if mode == 'bond' else 'battles',
            new_bond_round=mode == 'bond' and self.new_bond_round.get(),
            bond_target_mode=BOND_GOALS[self.bond_target_mode.get()] if pipeline else 'battles',
            bond_kill_target=int(self.bond_kill_target.get()), bond_score_target=int(self.bond_score_target.get()),
            bond_team_goals=tuple((int(leaders[i]), BOND_GOALS[goal], int(self.bond_team_targets[i].get()))
                                  for i in leaders if (goal := self.bond_team_modes[i].get()) != '沿用默认'),
            final_managed=mode != 'bond' and self.final_managed.get())

    def _show_page(self, page):
        self.tabs.select(page)
        self._on_page_changed()

    def _on_page_changed(self, _event=None):
        selection = _task_selection(self)
        page = selection[0]
        self.page_title.set(PAGES[page][0])
        self.page_description.set(PAGES[page][1])
        for index, button in enumerate(self.nav_buttons):
            button.configure(style='Selected.Nav.TButton' if index == page else 'Nav.TButton')
        self._refresh_task_settings(selection)

    def _refresh_task_settings(self, selection=None):
        if not hasattr(self, 'task_specific_box') or not hasattr(self, 'tabs'):
            return
        page, tasks, pipeline_tasks = selection or _task_selection(self)
        codes = (INDEPENDENT.get(self.independent.get(), 'arena'),) if page == 2 else tasks or ()
        if pipeline_tasks:
            codes += tuple(task for task in pipeline_tasks if task in ('bond', 'arena_3v3'))
        self.current_setting_codes = codes
        # Only tasks with visible settings invalidate focused controls.
        key = page, SETTING_CODES.intersection(codes)
        if self._settings_key == key:
            self._arena_target_changed()
            return
        self._settings_key = None
        for child in self.task_specific_box.winfo_children():
            child.destroy()
        self.arena_target_control = self.arena_wins_control = None
        row = 0

        def place(widget, sticky='w'):
            nonlocal row
            widget.grid(row=row, column=0, sticky=sticky, pady=(0, 5))
            row += 1
            return widget

        trio = 'arena_3v3' in codes
        if trio != bool(self.trio_controls):
            set_controls(trio, self.pipeline_auto_control,
                         readonly=(*self.preformed_member_controls, self.formation_control))
            set_controls(trio or self._running, self.detect_leaders_button)
            set_controls(trio or self.pipeline_auto.get(), readonly=self.pipeline_leader_controls)
        self.trio_controls = ()
        if trio:
            box = place(ttk.LabelFrame(self.task_specific_box, padding=7,
                        text='已有三人队 · 3v3 固定最后执行，保持阵容，不与二人队或羁绊混选'), 'ew')
            self.trio_controls = _team_selectors(box, self.preformed_trio, trio=True)
            set_controls(self._running, readonly=self.trio_controls)
        if 'arena' in codes:
            arena_box = place(ttk.LabelFrame(self.task_specific_box, text='竞技场（按实际战令或所选目标结束）', padding=7), 'ew')
            self.task_specific_box.columnconfigure(0, weight=1)
            ttk.Label(arena_box, text='结束条件').pack(side='left', padx=(0, 8))
            target = self.arena_use_win_target
            self.arena_tickets_control = _radio(arena_box, target, self._arena_target_changed, '战令归零（默认）', 10, False)
            self.arena_target_control = _radio(arena_box, target, self._arena_target_changed, '指定胜场（辅助）', 8, True)
            ttk.Label(arena_box, text='胜场').pack(side='left')
            self.arena_wins_control = ttk.Spinbox(
                arena_box, from_=1, to=10, width=4, textvariable=self.arena_wins,
                state='normal' if self.arena_use_win_target.get() else 'disabled')
            self.arena_wins_control.pack(side='left', padx=(5, 0))
        if 'bond' in codes:
            bond_box = place(ttk.Frame(self.task_specific_box))
            ttk.Label(bond_box, text='羁绊目标' if page == 2 else '羁绊场数').pack(side='left')
            self.bond_count_control = (ttk.Combobox(bond_box, values=tuple(BOND_STOPS),
                state='readonly', width=12, textvariable=self.bond_stop_mode) if page == 2 else ttk.Spinbox(
                bond_box, from_=1, to=99, width=5, textvariable=self.bond_count))
            self.bond_count_control.pack(side='left', padx=8)
            new_round = ttk.Checkbutton(bond_box, text='开始新一轮羁绊', variable=self.new_bond_round)
            self.new_bond_round_control = packed(new_round, side='left', padx=8)
            if page == 1:
                goals = place(ttk.Frame(self.task_specific_box))
                ttk.Label(goals, text='羁绊默认结束条件').grid(row=0,column=0,sticky='w')
                ttk.Combobox(goals, values=tuple(BOND_GOALS), state='readonly',
                             textvariable=self.bond_target_mode, width=17).grid(row=0,column=1,padx=8)
                for index, (label, var, maximum) in enumerate((
                        ('击杀宝箱领取至（打满160人档）', self.bond_kill_target, 999),
                        ('积分降至此值及以下', self.bond_score_target, 99999)), 1):
                    ttk.Label(goals, text=label).grid(row=index, column=0, sticky='w')
                    ttk.Spinbox(goals, from_=0, to=maximum, textvariable=var, width=6).grid(row=index, column=1, sticky='w', padx=8)
                for n,i in enumerate(range(3),3):
                    ttk.Label(goals,text=f'第{i+1}队单队目标').grid(row=n,column=0,sticky='w')
                    ttk.Combobox(goals,values=('沿用默认', *BOND_GOALS),state='readonly',
                        textvariable=self.bond_team_modes[i],width=17).grid(row=n,column=1,padx=8)
                    ttk.Spinbox(goals,from_=0,to=99999,textvariable=self.bond_team_targets[i],width=6).grid(row=n,column=2)
        for code, message in TASK_HINTS.items():
            if code in codes:
                place(ttk.Label(self.task_specific_box, text=message, style='Muted.TLabel', wraplength=560))
        if not row:
            ttk.Label(self.task_specific_box, text='当前所选任务无需额外参数。',
                      style='Muted.TLabel').grid(row=0, column=0, sticky='w')
        for widget, options in ((self.formation_label, dict(side='left')),
                                (self.formation_control, dict(side='left', padx=(8, 18))),
                                (self.managed_control, dict(side='right'))):
            if page == 2 and codes == ('bond',):
                widget.pack_forget()
            elif not widget.winfo_manager():
                widget.pack(**options)
        self._settings_key = key

    def _arena_target_changed(self):
        if self.arena_wins_control is not None and self.arena_wins_control.winfo_exists():
            self.arena_wins_control.configure(
                state='normal' if self.arena_use_win_target.get() else 'disabled')

    def _team_mode_changed(self):
        pipeline = self.team_mode.get() == PIPELINE
        self.legacy_team_box.pack_forget()
        self.pipeline_box.pack_forget()
        (self.pipeline_box if pipeline else self.legacy_team_box).pack(fill='x')
        self._refresh_task_settings()

    def _pipeline_auto_changed(self):
        set_controls(bool(self.trio_controls) or self.pipeline_auto.get(), readonly=self.pipeline_leader_controls)

    def _active_task_codes(self):
        request = self.active_request
        if request is None or request.mode in ('bond', 'team'):
            return ()
        codes = (request.tasks if request.mode in ('solo', 'multi', 'team_then_multi') else
                 (request.mode,) if request.mode in INDEPENDENT.values() else ())
        return (*codes, 'managed') if request.final_managed else tuple(codes)

    def _refresh_account_list(self, *, reload=True):
        if not hasattr(self, 'account_tree') or not hasattr(self, 'progress_view'):
            return
        try:
            if reload:
                self.progress_view.refresh()
            rows = self.progress_view.snapshot.get('rows') or ()
            display = {}
            selected = self._active_task_codes()
            mode = self.active_request.mode if self.active_request else None
            hint = f'本轮账号：{len(rows)} 个；状态仅来自已记录的识别与任务证据。' if rows else ACCOUNT_HINT
            if not rows and mode in ('solo', *INDEPENDENT.values()):
                tasks = [key for key in selected if key != 'managed']
                task = '羁绊' if mode == 'bond' else tasks[0] if len(tasks) == 1 else '多项任务'
                run_status = str(self.status.get())
                status = '运行中' if self.controller.busy else next((
                    text for token, text in (('待处理项', '待处理'), ('已确认完成', '已完成'), ('已停止', '已停止'))
                    if token in run_status), '待核验')
                display['current-window'] = ('当前窗口', status, SOLO_LABELS.get(task, task), '—')
                hint = '单窗口任务；账号身份与完成情况以日志和任务证据为准。'
            for row in rows:
                index = str(row.get('index', ''))
                if not index:
                    continue
                account = str(row.get('account') or row.get('label') or f'账号{index}')
                if account.startswith('当前窗口标签') or (account.startswith('account_') and len(account)==40):
                    account = str(row.get('label') or f'标签{index}')
                tasks = row.get('tasks', {})
                total = done = 0
                pending = running = next_task = None
                for task in selected:
                    if task not in tasks:
                        continue
                    total += 1
                    state = tasks[task].get('status')
                    if state == 'done':
                        done += 1
                    elif state in ('pending', 'offline'):
                        pending = pending or task
                    elif state == 'running':
                        running = running or task
                    elif state != 'unselected':
                        next_task = next_task or task
                health = row.get('health')
                if health and health != '已绑定':
                    status, task = ('待核验' if health == '身份待核实' else '离线'), '—'
                elif 'mail' in selected and mail_cleanup_required(tasks.get('mail', {})):
                    status, task = '背包满需清理', 'mail'
                elif pending or running:
                    status, task = ('待处理', pending) if pending else ('运行中', running)
                elif total and done == total:
                    status, task = '已完成', '—'
                elif mode == 'team':
                    status, task = ('运行中' if self.controller.busy else '待核验'), '组队任务'
                elif not done and mode == 'team_then_multi' and self.controller.busy:
                    status, task = '运行中', '组队阶段'
                else:
                    status, task = ('进行中' if done else '待开始'), next_task or '—'
                label = ACCOUNT_TASK_LABELS.get(task, task)
                display[index] = (account, status, label, f'{done}/{total}' if total else '—')
            sync_rows(self.account_tree, display)
            self.account_hint.set(hint)
        except (tk.TclError, OSError, ValueError, TypeError, KeyError):
            return

    def _tick_account_list(self):
        self._refresh_account_list()
        try:
            self.after(1000, self._tick_account_list)
        except tk.TclError:
            pass

    def _open_progress_window(self):
        if self.controller.busy:
            self.status.set('运行中暂不打开详细进度，避免抢占游戏前台。')
            return
        self.progress_window.deiconify()
        self.progress_window.lift()

    def _focus_log(self):
        self.log.focus_set()

    def _clear_log(self):
        self.log.configure(state='normal')
        self.log.delete('1.0', 'end')
        self.log.configure(state='disabled')

    def _enqueue(self, event):
        # A resumed run may reuse its predecessor's id. Tag queued events with
        # the worker that produced them, even before start() returns to Tk.
        self.events.put((self.controller.worker, event))

    def _launch(self, operation, *args):
        try:
            if not operation(*args):
                return False
        except (RuntimeError, OSError, ValueError) as exc:
            if self._running and not self.controller.busy:
                self._active_worker = None
                self._busy(False)
            self.status.set(str(exc))
            return False
        self._active_worker = self.controller.worker
        self._active_run_id = self.controller.identifier
        self._busy()
        return True

    def _detect_leaders(self):
        if self._launch(self.controller.detect_team_leaders):
            self.status.set('只读识别各标签当前角色头像中的队长标记……')

    def _busy(self, running=True):
        self._running = running
        set_controls(running, self.start_button, self.check_button, stop=self.stop_button, readonly=self.trio_controls)
        set_controls(running or bool(self.trio_controls), self.detect_leaders_button)

    def _start(self):
        try:
            request = self.request()
            if self._launch(self.controller.start, request):
                self.new_bond_round.set(False)
                self.progress_view.set_run(self._active_run_id)
                self.active_request = request
                self._refresh_account_list(reload=False)  # set_run already refreshed this snapshot.
                self._clear_log()
                self.active_mode = request.mode
        except (ValueError, tk.TclError) as exc:
            self.status.set(str(exc))

    def _check(self):
        if self._launch(self.controller.check_window):
            self.status.set('正在检查游戏窗口；不执行任务点击。')

    def _stop(self):
        try:
            self.controller.stop()
        except Exception as exc:
            self.status.set('停止已请求；暂停记录保存失败：'+str(exc))

    def _friend_changed(self):
        set_controls(self.friend_shortcut.get(), *self.member_controls)

    _append = EventWindow.append

    def _drain(self):
        self.dispatch(self._drain)

    def handle_event(self, event):
        if isinstance(event, tuple):
            worker, event = event
            if worker is not self._active_worker:
                return
        name, owner = event.get('event', ''), event.get('run_id')
        if not name.startswith('unified_'):
            updates_status = name in ('pipeline_group_remaining', 'pipeline_battle_complete')
            if name not in EVENT_LABELS or updates_status and owner and owner != self.controller.identifier:
                return
            message = format_task_event(event, self.active_mode)
            self._append(message)
            if updates_status:
                self.status.set(message)
            return
        # A resumed run can change the controller's identifier inside the worker.
        if not owner or owner != self.controller.identifier:
            return
        if name == 'unified_idle':
            self._active_worker = None
            return self._busy(False)
        if name == 'unified_leaders_detected':
            leaders = event['check'].get('leaders', [])
            for variable, index in zip(self.pipeline_leaders, leaders or ()):
                variable.set(str(index))
            status = detail = ('已识别队长标签：' + '、'.join(map(str, leaders)) + '。' if leaders
                               else '当前未确认队长标记；先在游戏中完成组队。')
        elif name == 'unified_finished':
            managed = event.get('request', {}).get('final_managed', True)
            if event['status'] == 'complete':
                status = '本轮所选任务、回村与最后托管已确认完成。' if managed else '本轮所选任务与回村已确认完成。'
            else:
                status = '本轮已停止。再次开始将创建新运行。' if event['status'] == 'stopped' else '本轮仍有待处理项。'
            detail = event.get('detail') or status
        elif name == 'unified_window_check':
            check = event['check']
            ready = preflight_ok(check)
            status = '窗口健康、只读检查通过。' if ready else '窗口检查待处理。'
            detail = ('主界面已确认。' if ready and check.get('main_ready') else
                      str(check.get('reason') or '当前主界面尚未确认；开始后核实当前页面。'))
        else:
            if name == 'unified_run_started' and owner != self._active_run_id:
                self._active_run_id = owner
                self.progress_view.set_run(owner)
            self.status.set(event.get('detail', '处理中'))
            return self._append(self.status.get())
        self.status.set(status)
        self.result.set(detail)
        self._append(f'{status} {detail}' if name == 'unified_window_check' else detail)

    def _open_logs(self):
        path = self.root_path/'logs'
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))

    def _close(self):
        if self.controller.busy:
            self.status.set('任务运行中；请先点击立即停止或按F12，结束本轮后再关闭。')
            return
        self.destroy()


def main():
    import argparse
    parser=argparse.ArgumentParser(description='火影OL完整客户端')
    parser.add_argument('--task',choices=('puzzle','training_record'))
    parser.add_argument('--account-count',type=int,choices=range(1,7),default=6)
    parser.add_argument('--start',action='store_true',help='直接开始指定任务')
    args=parser.parse_args()
    app=UnifiedClient()
    if args.task:
        app.independent.set(next(label for label,code in INDEPENDENT.items() if code==args.task))
        app.account_count.set(str(args.account_count))
        app._show_page(2)
        if args.start:app.after(750,app._start)
    app.mainloop()


if __name__ == '__main__':
    main()
