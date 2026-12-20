"""火影 OL 客户端 · Windows 任务控制与跨平台离线计划。"""
from __future__ import annotations

from hyol_environment import configure_numeric_runtime
configure_numeric_runtime()

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys
import threading
import time

from hyol_app_paths import application_root
from hyol_browser import asset_server, serve_browser
from hyol_compat import is_windows, missing_packages, offline, report as compatibility_report, write_report

PLAN_CONTROLS_READY = ('!!window.HYOL_NATIVE?.ready && '
                       '!!document.querySelector("[data-action=start]:not([disabled])") && '
                       '!!document.querySelector("[data-section=independent]:not([disabled])")')


def _save_acceptance_report(path, report):
    """Readers and Windows scanners may briefly deny replacing a report."""
    if path is not None:
        from hyol_scheduler import atomic_json
        atomic_json(path, report)


def _request_script(request):
    """Use the same visible controls as a person; preview before any start."""
    if request.mode == 'team':
        raise ValueError('This one-shot acceptance helper does not run team modes')
    return 'const desired='+json.dumps(asdict(request),ensure_ascii=False)+""";
    const control = selector => {
        const node = document.querySelector(selector);
        if (!node || node.disabled) throw new Error('Unavailable control: '+selector);
        return node;
    };
    const click = selector => control(selector).click();
    const change = (selector, value) => {
        const node = control(selector);
        if (node.value === String(value)) return;
        node.value = value;
        node.dispatchEvent(new Event('change',{bubbles:true}));
    };
    const toggle = (selector, value) => {
        const node = document.querySelector(selector);
        if (!node || node.checked !== value) click(selector);
    };
    const field = key => `[data-config="${key}"]`;
    const set = (key,value) => change(field(key),value);
    const select = code => click(`[data-action="select-task"][data-task-code="${code}"]`);
    const tasks = (group, items, chosen) => {
        const scope = `[data-task-group="${group}"]`;
        for (const {code} of items) toggle(`input${scope}[data-task-code="${code}"]`,chosen.includes(code));
        const up = '[data-action="task-up"]'+scope;
        const order = [...new Set([...document.querySelectorAll(up)].map(n=>n.dataset.taskCode))].filter(c=>chosen.includes(c));
        for (const [index,code] of chosen.entries()) {
            const position = order.indexOf(code);
            if (position<=index || code==='arena_3v3') continue;
            for (let i=position;i>index;i--) click(`${up}[data-task-code="${code}"]`);
            order.splice(index,0,...order.splice(position,1));
        }
    };
    const D = window.HYOL_DEMO, pipeline = desired.mode==='team_then_multi';
    const training = desired.tasks.length===1 && desired.tasks[0]==='training_record';
    click('[data-section="independent"]');
    click('[data-independent="arena"]');
    toggle(field('arenaSecondSkill'),desired.arena_second_skill);
    toggle('input[data-config="arenaTargetMode"][value="wins"]',true);
    set('arenaWins',desired.arena_wins);
    toggle(`input[data-config="arenaTargetMode"][value="${desired.arena_target_mode}"]`,true);
    set('formation',desired.formation);
    toggle(field('finalManaged'),desired.final_managed);
    if (desired.mode==='bond') {
        click('[data-independent="bond"]');
        set('bondStopMode',desired.bond_stop_mode);
        toggle(field('newBondRound'),desired.new_bond_round);
    }
    click('[data-section="daily"]');
    click('[data-daily-mode="training_record"]');
    set('trainingArenaStopPolicy',desired.training_arena_stop_policy);
    click('[data-daily-mode="manual"]');
    toggle('input[data-config="scope"][value="multi"]',true);
    const count = Number(document.querySelector('output[aria-label="账号数量"]').textContent.split('/')[0]);
    const delta = desired.account_count-count;
    for (let i=0;i<Math.abs(delta) && i<6;i++) click(delta<0?'[data-action="account-minus"]':'[data-action="account-plus"]');
    if (pipeline) {
        click('[data-section="team"]');
        click('[data-team-mode="pipeline"]');
        toggle(field('preformedDuos'),desired.preformed_duos);
        toggle(field('pipelineAuto'),!desired.leaders.length);
        if (desired.leaders.length) for (let i=0;i<3;i++) change(`[data-pipeline-leader="${i}"]`,desired.leaders[i]||'');
        for (const [leader,member] of desired.preformed_pairs) change(`[data-preformed-member="${leader}"]`,member);
        tasks('pipeline',D.PIPELINE_TASKS,desired.team_tasks);
        for (const [i,slot] of desired.preformed_trio.entries()) change(`[data-trio-index="${i}"]`,slot);
    }
    if (desired.mode==='solo' && !training) {
        click('input[data-config="scope"][value="current"]');
        tasks('current',D.CURRENT_TASKS,desired.tasks);
        if (desired.tasks.includes('escort')) {
            select('escort');
            set('escortRemaining',desired.escort_remaining);
            if (desired.escort_remaining) toggle(field('escortPriorSettled'),desired.escort_prior_settled);
        }
    } else {
        tasks('solo',D.SOLO_TASKS,desired.tasks);
        if (desired.mode==='anniversary') click('[data-section="anniversary"]');
        else if (['solo','multi'].includes(desired.mode)) {
            if (desired.mode==='solo') click('input[data-config="scope"][value="current"]');
            if (training) click('[data-daily-mode="training_record"]');
        } else if (!pipeline) {
            click('[data-section="independent"]');
            click(`[data-independent="${desired.mode}"]`);
        }
    }
    if (pipeline ? desired.team_tasks.includes('bond') : desired.mode==='solo' && desired.tasks.includes('bond')) {
        if (!pipeline) select('bond');
        for (const [mode,key,value] of [['battles','bondCount',desired.bond_count],['kills','bondKillTarget',desired.bond_kill_target],['score','bondScoreTarget',desired.bond_score_target]]) {
            if (!pipeline && desired.bond_target_mode!==mode) continue;
            set('bondTargetMode',mode);
            set(key,value);
        }
        set('bondTargetMode',desired.bond_target_mode);
        for (const [leader,mode,target] of desired.bond_team_goals) {
            change(`[data-bond-team-mode="${leader}"]`,mode);
            change(`[data-bond-team-target="${leader}"]`,target);
        }
    }
    if (desired.tasks.includes('grocery')) {
        select('grocery');
        for (const el of document.querySelectorAll('[data-grocery-item]')) {
            const key = el.dataset.groceryItem;
            toggle(`[data-grocery-item="${key}"]`,desired.grocery_items.includes(key));
        }
    }
    click('[data-action="show-request"]');
    """


class DesktopParser(argparse.ArgumentParser):
    def error(self, message):
        if is_windows() and getattr(sys, 'frozen', False) and sys.stderr is None:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, '火影OL 客户端', 0x10)
        super().error(message)


def window_size(work_area):
    """Convert physical work area to the logical pixels pywebview expects."""
    width, height, dpi = work_area
    width = min(1180, max(1, width*96//dpi - 16))
    height = min(820, max(1, height*96//dpi - 16))
    return width, height, (min(width,480), min(height,360))


def main(argv=None):
    parser=DesktopParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--demo', action='store_true', help='离线计划和演示，不连接游戏')
    mode.add_argument('--doctor', action='store_true', help='输出环境自检 JSON，不发送游戏输入')
    mode.add_argument('--browser', action='store_true', help='使用系统浏览器，在 Windows 上连接本机运行层')
    mode.add_argument('--native', action='store_true', help='仅使用 Windows WebView2')
    parser.add_argument('--no-open', action='store_true', help='与 --browser 一起使用，只在控制台输出本机会话地址')
    parser.add_argument('--smoke-report',type=Path,help='Developer idle startup check; exits without game input')
    parser.add_argument('--hidden',action='store_true',help='Hide the window during an idle startup check')
    parser.add_argument('--task',choices=('puzzle','training_record'),help='Preselect an existing multi-account activity')
    parser.add_argument('--account-count',type=int,choices=range(1,7),default=6)
    parser.add_argument('--start',action='store_true',help='Explicitly start the selected activity once through the UI')
    parser.add_argument('--acceptance-report',type=Path,help='Save the explicit one-shot UI run receipt and exit after its worker ends')
    parser.add_argument('--acceptance-request',type=Path,help='Preselect a validated non-team RunRequest through the existing UI controls')
    parser.add_argument('--acceptance-control',type=Path,help='Optional local one-shot stop request, consumed through the UI stop button')
    args=parser.parse_args(argv)
    if args.task and args.acceptance_request:
        parser.error('Choose --task or --acceptance-request')
    if args.start and not (args.task or args.acceptance_request):
        parser.error('--start requires an explicitly selected activity or request')
    automation = args.task or args.start or args.acceptance_report or args.acceptance_request
    if (args.demo or args.doctor or args.browser or args.smoke_report) and automation:
        parser.error('Demo, browser and idle checks cannot start game activities via command line')
    if args.no_open and not (args.browser and is_windows() and not args.smoke_report):
        parser.error('--no-open requires --browser in a Windows desktop session')
    if args.hidden and not args.smoke_report:
        parser.error('--hidden requires --smoke-report')
    if args.acceptance_report and not args.start:
        parser.error('--acceptance-report requires an explicit --task and --start')
    if args.acceptance_control and not args.acceptance_report:
        parser.error('--acceptance-control requires --acceptance-report')
    if args.doctor:
        info = compatibility_report(application_root())
        if args.smoke_report:
            write_report(args.smoke_report, info)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info['offline_ready'] else 1
    if not is_windows() and (automation or args.native):
        parser.error('真实游戏任务需要 Windows 桌面和微端。使用 --demo 打开离线计划。')
    if args.demo or not is_windows():
        return offline(application_root(), args.smoke_report)
    if sys.version_info < (3, 10):
        parser.error('游戏运行层需要 Python 3.10 或以上，建议使用随附的 Windows 便携版。')
    missing = missing_packages()
    if missing:
        parser.error('缺少 ' + ', '.join(missing) + '。请运行 python -m pip install -r client/requirements-core.txt 或使用 --demo。')
    try:
        from hyol_desktop_bridge import DesktopBridge, parse_request
        from hyol_scheduler import ROOT
    except (ImportError, OSError) as exc:
        parser.error(f'识别库或运行资源加载失败，请检查 Python 位数和运行库。{exc}')
    selected = None
    if args.task or args.acceptance_request:
        payload = json.loads(args.acceptance_request.read_text('utf-8-sig')) if args.acceptance_request else dict(mode=args.task,account_count=args.account_count,final_managed=False)
        selected = parse_request(payload)
        if selected.mode == 'team':
            parser.error('Team acceptance is outside this helper')
    if not args.browser:
        try:
            import webview
            from webview.platforms import winforms
            if winforms.renderer != 'edgechromium':
                raise RuntimeError('未找到 WebView2。')
        except Exception as exc:
            if args.native or selected:
                parser.error(f'WebView2 界面不可用。{exc}')
            args.browser = True
    if args.browser:
        api = DesktopBridge(ROOT)
        if args.smoke_report:
            try:
                from hyol_browser import read_assets
                read_assets(ROOT/'web')
                state = api.get_state()
                ok = state['status'] == 'idle' and not state['busy']
                write_report(args.smoke_report, dict(mode='browser', success=ok, browser_rendered=False,
                             game_task_started=False, game_input_count=0, backend=state))
                return 0 if ok else 1
            finally:
                api._close()
        return serve_browser(ROOT/'web', api, no_open=args.no_open)
    return native_window(args, selected, webview, DesktopBridge(ROOT), ROOT)


def native_window(args, selected, webview, api, root):
    server=asset_server(root/'web')
    try:
        return _run_webview(args, selected, webview, api, server)
    finally:
        server.shutdown()
        server.server_close()
        api._close()


def _run_webview(args, selected, webview, api, server):
    from hyol_runtime import VERSION, RELEASE_DATE, EDITION
    from hyol_opencv import backend_info
    from hyol_platform import Win32
    width, height, minimum = window_size(Win32.work_area())
    address=f'http://127.0.0.1:{server.server_port}/index.html?native=1'
    if selected:
        address += '&acceptance=1'
    webview.settings['OPEN_EXTERNAL_LINKS_IN_BROWSER']=False
    webview.settings['ALLOW_DOWNLOADS']=True  # explicitly exported plan files
    window=webview.create_window('火影OL 完整客户端 '+VERSION+' · '+RELEASE_DATE+' '+EDITION,
                                 url=address,js_api=api,width=width,height=height,min_size=minimum,
                                 background_color='#F2F5F3',hidden=args.hidden)
    window.events.closing += api._can_close
    if selected:
        started=threading.Event()
        def selected_activity():
            if started.is_set():
                return
            started.set()
            report={'version':VERSION,'mode':'native','task':selected.mode,'scope':'real RuntimeController through native UI',
                    'explicit_start':args.start,'ui_started':False,'success':False}
            def save():
                _save_acceptance_report(args.acceptance_report,report)
            try:
                deadline=time.monotonic()+25
                while time.monotonic()<deadline:
                    if window.evaluate_js(PLAN_CONTROLS_READY):
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError('Native UI did not become ready; no activity started')
                window.evaluate_js(_request_script(selected))
                configured=json.loads(window.evaluate_js('document.querySelector("#dialog-content pre").textContent'))
                if configured!=json.loads(json.dumps(asdict(selected))):
                    raise RuntimeError('Selected UI parameters do not match the explicit activity request')
                window.evaluate_js('document.querySelector(".dialog-close").click()')
                if not args.start:
                    return
                window.evaluate_js('document.querySelector("[data-action=start]").click()')
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    observed=api.get_state()
                    if observed.get('request') is not None:
                        break
                    time.sleep(.1)
                else:
                    raise RuntimeError('UI start was not accepted; no run receipt available')
                report['ui_started']=True
                report['request']=observed['request']
                if not args.acceptance_report:
                    return
                while True:
                    if args.acceptance_control and args.acceptance_control.is_file():
                        command=json.loads(args.acceptance_control.read_text('utf-8-sig'))
                        if command=={'action':'stop'}:
                            clicked=window.evaluate_js('(()=>{const b=document.querySelector("[data-action=stop]");if(!b||b.disabled)return false;b.click();return true})()')
                            if clicked:
                                report['stop_via_ui']=True
                                consumed=args.acceptance_control.with_suffix('.consumed.json')
                                consumed.unlink(missing_ok=True)
                                args.acceptance_control.rename(consumed)
                    observed=api.get_state()
                    report.update(state=observed,receipt=api._receipt)
                    save()
                    if not observed['busy']:
                        report['success']=observed['status']=='complete' and bool(api._receipt) and api._receipt.get('status')=='complete'
                        break
                    time.sleep(2)
            except Exception as exc:
                report['error']=str(exc)
                report['state']=api.get_state()
            finally:
                save()
                if args.acceptance_report and not api._controller.busy:
                    window.destroy()
        window.events.loaded += selected_activity
    if args.smoke_report:
        def inspect():
            result={'version':VERSION,'mode':'native','game_task_started':False,
                    'game_input_count':0,'success':False,'release_date':RELEASE_DATE,
                    'edition':EDITION,'recognition':backend_info()}
            try:
                deadline=time.monotonic()+25
                while time.monotonic()<deadline:
                    result['ui']=window.evaluate_js("JSON.stringify({title:document.title,native:!!window.HYOL_NATIVE?.enabled,ready:!!window.HYOL_NATIVE?.ready,banner:document.querySelector('.demo-strip')?.innerText,body:document.body.innerText.slice(-1200)})")
                    ui=json.loads(result['ui'])
                    if ui['ready']:
                        break
                    time.sleep(.2)
                result['ui']=json.loads(result['ui'])
                result['backend']=api.get_state()
                result['onboarding']=api.get_onboarding()
                result['success']=(result['ui']['native'] and result['ui']['ready']
                                               and result['backend']['status']=='idle' and not result['backend']['busy'])
            except Exception as exc:
                result['error']=str(exc)
            finally:
                args.smoke_report.parent.mkdir(parents=True,exist_ok=True)
                args.smoke_report.write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf-8')
                window.destroy()
        window.events.loaded += inspect
    webview.start(gui='edgechromium',debug=False,private_mode=True)
    return 0


def entrypoint():
    # Windows redirects pipes using the local ANSI code page by default.
    # Use a consistent encoding for reports and help even on non-Chinese PCs.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure') and not stream.isatty():
            stream.reconfigure(encoding='utf-8', errors='backslashreplace')
    try:
        return main()
    except Exception as exc:
        if getattr(sys,'frozen',False):
            import ctypes
            import tempfile
            import traceback
            import uuid
            from hyol_log_messages import error_message
            message, suggestion = error_message(exc, '客户端未能正常启动。')
            diagnostic = Path(tempfile.gettempdir()) / ('HYOL_startup_'+uuid.uuid4().hex+'.log')
            try:
                diagnostic.write_text(traceback.format_exc(),encoding='utf-8')
                suggestion += '\n启动诊断文件：'+str(diagnostic)
            except OSError:
                suggestion += '\n启动诊断未能保存，请检查临时目录权限和磁盘空间。'
            ctypes.windll.user32.MessageBoxW(None,
                '客户端启动失败：'+message+'\n'+suggestion+
                '\n若内嵌界面无法打开，请尝试 --browser 或使用完整解压的便携版。',
                '火影OL 客户端',0x10)
            raise SystemExit(1) from None
        raise


if __name__ == '__main__':
    raise SystemExit(entrypoint())
