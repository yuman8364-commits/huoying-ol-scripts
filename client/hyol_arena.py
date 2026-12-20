"""Standalone, local arena client for whichever configured account is visible."""
from __future__ import annotations

import json
import threading  # Shared by the standalone worker and historical test adapters.

import hyol_scheduler as hs
from hyol_ui_common import StandaloneClient, failure_detail, read_record, tk, ttk

VERSION = '2026.10.20.1'
RESULT_PATH = hs.ROOT / "arena_client_result.json"
CONFIG_PATH = hs.ROOT / "ARENA_Client.ini"


def explain_failure(detail: object) -> str:
    return failure_detail(detail, (
        ("expected one healthy game window", "未找到唯一可用的火影OL窗口。请打开要测试的账号并停留在主界面。"),
        ("visible account does not positively match", "当前画面无法确认账号身份。请回到要测试账号的主界面，再点击开始。"),
        ("game geometry changed", "游戏窗口尺寸变化，已停止点击。请恢复1920×1032窗口，再点击开始。"),
        ("位置或尺寸不符", "游戏窗口位置或尺寸不符合要求。请恢复到左上角1920×1032后重试。"),
        ("游戏窗口未取得前台焦点", "游戏窗口没有保持前台焦点，请点击游戏主界面后重试。"),
        ("game lost foreground", "无法取得游戏窗口焦点，请恢复游戏窗口后重试。"),
        ("no positive battle/page anchor", "战斗画面等待后仍无法识别。请检查掉线、遮挡或加载情况。"),
        ("auto-battle", "自动战斗未能确认开启，请检查游戏画面。"),
        ("arena casual battle button did not stabilize", "结算或领奖动画后，休闲战斗按钮未在30秒内稳定恢复。请保持竞技场页面可见后继续。"),
        ("arena casual action unavailable", "休闲战斗按钮在点击前发生刷新。新版会自动等待稳定画面并重试。"),
        ("another scheduler owns", "已有其他脚本正在运行。请等它结束后再开始。"),
        ("missing assets", "客户端缺少图像资源。请使用完整解压的客户端文件夹。"),
        ("offline", "当前账号掉线。请手动登录回主界面后重试。"),
        ("F12_or_keyboard_interrupt", "已按紧急停止键，本轮尚未完成。"),
    ))


def arena_command(wins: int) -> hs.SchedulerCommand:
    return hs.SchedulerCommand("arena", arena_victory_target=wins,
                               arena_additional_victories=True,
                               generic_current_window=True)


class ArenaClient(StandaloneClient):
    task_name = "竞技场"
    version = VERSION
    thread_name = "GenericArena"
    show_diagnostics = True
    heading = "竞技场 · 当前窗口通用版"
    intro = "无需登记角色名或身份图片；脚本只操作当前高亮标签。请把要运行的账号停留在主界面。"
    hint = "每次成功后再次点击会开始新一轮；中途失败则续接本轮。日常奖励只领一次。"
    initial_message = "等待开始。完整任务结束后，结果和失败原因会保留在这里。"
    invalid_target = f"胜利场数必须是1到{hs.ARENA_MAX_REQUESTED_WINS}的整数。请修改后重新点击开始。"
    running_status = "正在执行，请勿切换游戏账号"
    running_message = "正在核对窗口和账号；只有胜利目标、每日奖励及返回主界面均核实后才算完成。"
    start_message = "你点击了开始；自动识别当前可见账号，不发送标签切换点击。"
    failed_status = "未完成，请按下方原因处理后重试"
    labels = {
        "window_bound": "游戏窗口核对通过", "generic_current_window_bound": "当前高亮标签核对通过",
        "combat_battle_started": "已进入休闲战斗", "arena_auto_enabled": "自动战斗已开启，取消按钮核对通过",
        "arena_victory_confirmed": "本场胜利已确认", "arena_defeat_confirmed": "本场失败，不计入胜利数",
        "arena_daily_reward_claimed": "一项每日奖励已确认领取", "arena_daily_rewards_verified": "两项每日奖励均已核实",
        "combat_module_done": "胜利目标和奖励已完成，已返回主界面", "combat_transition_wait": "等待战斗画面加载",
        "arena_request_ready": lambda event: str(event.get("detail")),
        "command_pending": lambda event: "未完成：" + explain_failure(event.get("detail")),
    }

    @property
    def current_summary(self):
        return self.summary

    @current_summary.setter
    def current_summary(self, value):
        self.summary = value

    def result_path(self):
        return RESULT_PATH

    def previous_result(self):
        return read_record(RESULT_PATH)

    def init_target(self):
        self.wins = tk.IntVar(value=1)

    def target_control(self, parent):
        ttk.Label(parent, text="本轮新增胜利场数：").pack(side="left")
        return ttk.Spinbox(parent, from_=1, to=hs.ARENA_MAX_REQUESTED_WINS, width=5, textvariable=self.wins)

    def read_target(self):
        return arena_command(self.wins.get())

    def prepare_worker(self, command):
        hs.LOGS.mkdir(parents=True, exist_ok=True)
        with (hs.LOGS / "arena_client_ui.jsonl").open("a", encoding="utf-8") as handle:
            event = dict(event="user_start", account="auto_visible", wins=command.arena_victory_target, ts=hs.now_iso())
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

        def run():
            self.scheduler = hs.Scheduler(hs.read_config(CONFIG_PATH), "panel", False, False, event_sink=self.events.put)
            return self.scheduler.execute_command(command)
        return run

    def result_message(self, ok):
        return ("本轮完成：胜利目标已达到、每日奖励已核实、已返回主界面。\n再次点击可开始新一轮；已领取的每日奖励不会重复领取。"
                if ok else "本轮未完成：" + explain_failure(self.summary.get("detail")))


if __name__ == "__main__":
    ArenaClient().mainloop()
