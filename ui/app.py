"""Tkinter UI. All game IO is confined to runner.session on a worker thread."""
import copy
import json
import os
from pathlib import Path
import queue
import re
import shutil
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from uuid import uuid4

from runner.catalog import capabilities, DAILY_OPERATIONS
from runner.clients import WINDOWS_DEVICE_ID
from runner.plan import PlanError, parse_plan, validate_mode, estimate, migrate_preset
from runner.targets import stage_options, DEFAULT_SWEEP_REQUEST
from runner.storage import ROOT, atomic_json, read_config, read_json
from runner.worker import QueueWorker
from runner.resources import history_text
from shared.resource_rules import RESOURCE_MODE
from .preferences import restore_drafts

CLIENT_LABELS = {"android": "安卓模拟器（雷电 14）", "windows": "Windows 游戏客户端"}
LAST_CONFIGURATION = ROOT / "configs/last-ui.json"

STATUS = {"completed": "本次计划完成", "completed_with_remainder": "队列结束，有未完成项或请求上限余量", "limited": "重复路径受限",
          "completed_with_errors": "队列已执行完，有失败项",
          "weekly_completed": "已完成本周试炼",
          "rewards_exhausted": "奖励已用完", "skipped": "已跳过", "previewed": "预览结束（未消费）",
          "stopped": "已停止", "failed": "失败", "not_executed": "未执行", "inspected": "连接检查结束"}
DAILY_HELP = {
    'friends_exchange': '世界地图/浮空城 → 好友。\n先点“全部赠送”，再点“全部领取”；两步都无弹窗。\n点左上返回世界地图/浮空城。',
    'friendship_summon': '世界地图/浮空城 → 召唤，右侧列表滑到底。\n友情券召唤 → 召唤1次 → 球体点击拖动。\n动画中点击中央至“确定”，确定后返回主页面。\n不读取友情券库存或核验消耗，不重复单抽。',
    'task_rewards': '世界地图/浮空城 → 任务 → 一键领取一次。\n点击奖励窗外关闭，再点左上返回。\n正常收尾共两次左上点击：先关奖励窗，再返回。',
}
DAILY_STEP_NAMES = {'gift_all': '全部赠送', 'claim_friends': '全部领取',
                    'summon_once': '召唤1次', 'activate_orb': '球体点击拖动', 'claim_tasks': '一键领取'}
REASONS = {"zero_rewards": "奖励为零", "zero_rewards_verified": "奖励为零",
           "free_challenges_exhausted": "每日免费挑战次数已用完，已返回主页面",
           "free_count_unreadable": "免费次数暂无法识别，已尝试返回恢复",
           "single_screen_exhausted_with_free_remaining": "当前屏幕已遍历，免费次数仍有剩余",
           "row_failures": "失败项已保留，恢复秘境后继续了后续任务",
           "weekly_trials_completed": "已完成本周试炼",
           "authorized_budget_checkpoint": "达到本次上限，已验证返回秘境", "user_stopped": "用户停止",
           "no_consumption": "未提交消费", "preview_no_consumption": "未提交消费",
           "preview_no_delegation_input": "预览停留委托内部页，出口未确认，队列停止",
           "plan_finished": "所有选中行已处理", "rewards_exhausted": "按真实奖励结束；未执行余量保留",
           "already_recorded_this_cycle": "本重置周期已有结算委托，不重复确认",
           "already_attempted_today": "今日已有委托确认记录，明日按钮未灰再执行",
           "gray_recorded_this_cycle": "委托按钮已灰，本周期停止，等下周一新周期",
           "insufficient_stamina_cancelled": "委托体力不足，已取消并返回秘境",
           "confirmation_accepted_by_user_rule": "委托已确认，已验证返回秘境",
           "new_cycle_rule_requires_confirmation_no_input": "每日委托规则未启用，已返回秘境并停止",
           "reward_cap": "奖励已达上限，本次未领取"}
REASONS["counter_out_of_reviewed_range"] = "奖励计数超出本项已验证范围，已停止"
REASONS["page_timeout: debug_confirmation"] = "等待扫荡确认页超时"
REASONS.update(unexecuted_remainder='逐行查看未完成原因：请求上限余量、每日奖励仍有、重复限制、无可用事件或资源不足',
               task_claim_button_disabled='任务页「一键领取」为灰色，本次未领取，已返回主页面',
               selected_stage_limit_reached='已按本次联调计划确认关卡结算并返回',
               treasure_sweep_disabled_zero_keys='宝藏关卡扫荡按钮为灰色，挑战钥匙为零',
               unchanged_free_count_after_unknown_input='扫荡结果未明且免费次数未变化，已停止本项',
               active_sweep_button_missing='未确认可用扫荡按钮，已停止继续扫荡',
               no_sweep_button='未完成：当前一屏没有可用扫荡按钮',
               empty_event_notice='游戏提示「没有发现任何事件」，本次未扫荡',
               resource_insufficient='未完成：资源不足',
               batch_reward_unverified='本批次结束后的每日奖励未确认，已停止',
               hamburger_inventory_empty='汉堡库存不足，未继续',
               hamburger_daily_limit_reached='今日汉堡已达20个，停止补充',
               stamina_refill_module_not_supported='体力不足；本项补充路径未接入，未继续',
               repeat_path_limit='当前仅支持单次安全路径；每日奖励仍有，未追加扫荡',
               zero_keys='无钥匙，正常跳过', insufficient_stamina_no_refill='体力不足，未执行；不自动补充',
               sweep_ticket_module_out_of_scope='本计划券范围不包含此任务，未用券',
               law_free_sweeps_exhausted_ticket_limit_reached='免费额度耗尽且队列券额度不足，未用券',
               sweep_ticket_inventory_empty='扫荡通行证库存空，未执行',
               law_ticket_inventory_empty='扫荡通行证库存空，未执行')
TREASURE_REASONS = {
    'zero_rewards': '挑战钥匙已用完',
    'zero_rewards_verified': '挑战钥匙已用完',
    'rewards_exhausted': '挑战钥匙已用完',
    'repeat_path_limit': '已达本次单次扫荡上限',
    'counter_out_of_reviewed_range': '挑战钥匙数超出已验证范围，已停止',
    'batch_reward_unverified': '本批次结束后的挑战钥匙数未确认，已停止',
}
TASK_ACTIONS = {
    "delegate": "每日委托", "claim": "状态检查", "fate_sweep": "免费挑战",
    "arena_quick": "快速战斗", "world_event": "扫荡 1 次",
    "friends_exchange": "赠送并领取", "friendship_summon": "单次召唤", "task_rewards": "一键领取",
}
BACKGROUND = "#f5f7fb"
INK = "#1e3048"
MUTED = "#546982"
BLUE = "#215fca"
BORDER = "#d6dfeb"
FONT = "Microsoft YaHei UI"
TASK_HINT = "双击任务修改配置，拖动任务调整顺序。"


def number(text):
    return int(text) if isinstance(text, str) and re.fullmatch(r"[0-9]+", text) else text


def queue_result_text(result, catalog=None):
    status, reason = result['status'], result['reason']
    if result.get('mode') == 'connection_check' and status == 'inspected':
        page = {'home': '浮空城', 'world': '世界地图', 'secret': '秘境日常'}.get(result.get('final_state'))
        return '连接和截图正常 · ' + (page or '未识别当前页面，请检查登录或弹窗') + ' · 未操作游戏'
    if catalog and status in ('completed_with_errors', 'completed_with_remainder'):
        # Keep the worker's verdict. A recovered navigation failure and an
        # incomplete task can both occur in the same run.
        problems = []
        for row in result.get('rows', ()):
            if row.get('status') not in ('failed', 'stopped', 'limited', 'completed_with_remainder'):
                continue
            cap = catalog.get(row.get('task_id'))
            name = cap.name if cap else row.get('task_id', '任务')
            label = '失败' if row['status'] == 'failed' else '未完成'
            remaining = row.get('daily_rewards_remaining')
            if row.get('outcome_uncertain'):
                label += '（结果未决）'
            elif row.get('failure_phase') == 'daily_list_entry':
                label += '（未确认日常列表，未扫荡）'
            elif row.get('reason') == 'resource_insufficient':
                label += '（资源不足）'
            elif row.get('verification_basis') == 'world_event_resource_notice':
                label += '（资源不足，返回异常）'
            elif row.get('operation') == 'fate_sweep' and row.get('free_challenges_remaining') is not None:
                label += f"（免费挑战余{row['free_challenges_remaining']}次）"
            elif 'android' in result and row.get('reason') == 'empty_event_notice':
                label += '（游戏未发现事件，本次未扫荡）'
            elif row.get('operation') == 'sweep' and remaining is not None and remaining > 0:
                label += f'（余{remaining}次）'
            problems.append(name + label)
        if problems:
            more = f'，另有{len(problems)-2}项，详见执行结果' if len(problems) > 2 else ''
            heading = '队列结束' if 'android' in result and status == 'completed_with_remainder' else STATUS[status]
            return heading + ' · ' + '、'.join(problems[:2]) + more
    if status == 'completed_with_remainder' and reason == 'unexecuted_remainder':
        unused = [row for row in result.get('rows', ()) if row.get('not_executed')]
        if unused and all(row.get('operation') == 'sweep' and row.get('status') in ('skipped','rewards_exhausted')
                          and row.get('daily_rewards_cleared') is True and not row.get('outcome_uncertain')
                          for row in unused):
            count = sum(row['not_executed'] for row in unused)
            return f'队列结束 · {len(unused)} 行扫荡已核实归零，合计比设置上限少执行 {count} 次'
    return STATUS.get(status, status) + " · " + REASONS.get(reason, reason or "")


def android_run_log(result):
    """Keep startup recovery and this run's receipts out of the compact status line."""
    android = result.get('android')
    if not android:
        return ''
    details = []
    actions = android.get('actions', ())
    if 'restart_stalled_game' in actions or 'restart_after_anr' in actions:
        issue = '加载停滞' if 'restart_stalled_game' in actions else '游戏无响应'
        details.append(issue + ('后已自动重启游戏' if actions.count('launch_game') > 1 else '，已尝试重启游戏'))
    if 'restart_stalled_host' in actions:
        details.append('已重启雷电并重新连接' if android.get('host_restarted') else '已尝试重启雷电')
    if (not android.get('closed') and not android.get('close_error')
            and any(row.get('outcome_uncertain') for row in result.get('rows', ()))):
        details.append('有操作结果未决，未发送雷电关闭命令')
    # A reservation with unknown outcome counts against the daily cap, never as verified here.
    resources = [row.get('resources') or {} for row in result.get('rows', ())
                 if row.get('operation') in ('sweep', 'fate_sweep') and row.get('status') != 'not_executed']
    if any(r.get('hamburgers_verified') is None or r.get('hamburgers_unknown') is None for r in resources):
        details.append('本次汉堡记录不完整，请查看逐项结果')
    else:
        verified = sum(r['hamburgers_verified'] for r in resources)
        unknown = sum(r['hamburgers_unknown'] for r in resources)
        if verified or unknown:
            details.append(f'本次汉堡已核销{verified}个，未决{unknown}个')
    return ' · '.join(details)


class App:
    def __init__(self, root=None, worker=None, *, state_path=LAST_CONFIGURATION):
        self.root = root or tk.Tk()
        self.root.title("梦幻模拟战助手")
        self.root.configure(bg=BACKGROUND)
        self.scale = self.root.winfo_fpixels("1i") / 96
        self.size_window(self.root, 432, 642, 390, 350)
        self.catalog = capabilities()
        self.order = list(self.catalog)
        self.selected = set()
        self.drafts = {key: dict(task_id=key, operation=cap.operation, stages=[]) for key, cap in self.catalog.items()}
        self.current = self.order[0]
        self.task_key = self.current
        self.drag_key = None
        self.events = queue.Queue()
        self.worker = worker or QueueWorker(on_event=self.events.put)
        self.closing = False
        self.discovering = False
        self.preset_path = None
        self.readonly_preset = None
        self.editing_stage = False
        self.state_path = Path(state_path) if state_path is not None else None
        self.save_timer = None
        self.autosave_ready = False
        self.preserve_unreadable_state = False
        self.client = tk.StringVar(value=CLIENT_LABELS["android"])
        self.name = tk.StringVar(value="本次秘境")
        self.device = tk.StringVar(value=read_config()["address"])
        self.state = tk.StringVar(value=TASK_HINT)
        self.stage_choice, self.count = tk.StringVar(), tk.StringVar(value=str(DEFAULT_SWEEP_REQUEST))
        self.log_enabled = tk.BooleanVar(value=True)
        self.migration_note=''
        self._style()
        self._build()
        self.saved_on_disk = self.restore_last_configuration()
        self.sync_client()
        self.refresh_tasks()
        self.show_task()
        self.render_plan()
        self.last_saved = self.editor_value()
        self.autosave_ready = True
        self.name.trace_add("write", self.plan_field_changed)
        self.device.trace_add("write", self.plan_field_changed)
        self.log_enabled.trace_add("write", self.schedule_save)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.poll_timer = self.root.after(100, self.poll)
        self.root.bind("<Destroy>", self.cancel_timers, add="+")

    def cancel_timers(self, event):
        if event.widget is self.root:
            for timer in (self.poll_timer, self.save_timer):
                if timer is not None:
                    self.root.after_cancel(timer)

    def px(self, value):
        return round(value * self.scale)

    def size_window(self, window, width, height, min_width, min_height):
        width = min(self.px(width), self.root.winfo_screenwidth() - self.px(32))
        height = min(self.px(height), self.root.winfo_screenheight() - self.px(100))
        window.geometry(f"{width}x{height}")
        window.minsize(min(width, self.px(min_width)), min(height, self.px(min_height)))
        return width, height

    def panel(self, title, width, height, min_width, min_height):
        # Keep the main Stop button usable while a panel is open.
        window = tk.Toplevel(self.root, bg=BACKGROUND)
        window.withdraw()
        window.title(title)
        self.size_window(window, width, height, min_width, min_height)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        window.bind("<Escape>", lambda event: window.withdraw())
        return window

    def show_panel(self, window, size=None):
        if window.state() == "withdrawn":
            self.root.update_idletasks()
            width, height = size or (window.winfo_width(), window.winfo_height())
            x = self.root.winfo_rootx() + self.root.winfo_width() + self.px(16)
            if x + width > self.root.winfo_screenwidth():
                x = max(0, self.root.winfo_rootx() - width - self.px(16))
            y = min(self.root.winfo_rooty(), self.root.winfo_screenheight() - height - self.px(70))
            window.geometry(f"+{x}+{max(self.px(32), y)}")
        window.deiconify()
        window.lift()
        window.focus_set()

    def hide_panels(self):
        for window in self.root.winfo_children():
            if isinstance(window, tk.Toplevel):
                window.withdraw()

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=(FONT, 10), background=BACKGROUND, foreground=INK,
                        bordercolor=BORDER, focuscolor=BLUE)
        style.configure("TButton", padding=(self.px(10), self.px(6)), background="white",
                        lightcolor="white", darkcolor="white", bordercolor=BORDER, width=0)
        style.map("TButton", background=[("pressed", "#dae8fb"), ("active", "#edf4ff")],
                  foreground=[("disabled", "#8d9bae")], bordercolor=[("active", "#8daee5")])
        for name, color, hover in (("Accent", BLUE, "#194faa"), ("Danger", "#bd3844", "#a42435")):
            key = name + ".TButton"
            style.configure(key, background=color, foreground="white", bordercolor=color,
                            lightcolor=color, darkcolor=color, font=(FONT, 10, "bold"))
            colors = [("disabled", "#e6ebf3"), ("active", hover)]
            style.map(key, background=colors, lightcolor=colors, darkcolor=colors, bordercolor=colors,
                      foreground=[("disabled", "#8392a7")])
        style.configure("Tool.TButton", background=BACKGROUND, foreground=BLUE, padding=(self.px(6), 4),
                        borderwidth=0, font=(FONT, 10))
        style.configure("TMenubutton", background="white", padding=(self.px(10), self.px(6)),
                        lightcolor="white", darkcolor="white")
        style.configure("TCombobox", padding=self.px(5), arrowsize=self.px(14), arrowcolor=MUTED)
        style.map("TCombobox", fieldbackground=[("readonly", "white")],
                  foreground=[("readonly", INK)], selectbackground=[("readonly", "white")],
                  selectforeground=[("readonly", INK)])
        style.configure("TSpinbox", padding=4, arrowsize=self.px(14))
        style.configure("TEntry", padding=5)
        style.configure("Treeview", background="white", fieldbackground="white", rowheight=self.px(30),
                        bordercolor=BORDER, lightcolor="white", darkcolor="white")
        style.configure("Tasks.Treeview", rowheight=self.px(28))
        style.layout("Tasks.Treeview.Item", [("Treeitem.image", {"sticky": ""})])
        style.map("Treeview", background=[("selected", "#e3efff")], foreground=[("selected", "#134692")])
        style.configure("Treeview.Heading", padding=5, font=(FONT, 10, "bold"))
        style.configure("Title.TLabel", font=(FONT, 13, "bold"))
        style.configure("Sub.TLabel", foreground=MUTED, font=(FONT, 9))
        style.configure("Count.TLabel", foreground=BLUE, font=(FONT, 10, "bold"))
        style.configure("TNotebook.Tab", padding=(12, 6))
        style.map("TNotebook.Tab", background=[("selected", "white"), ("!selected", "#e9eef6")],
                  foreground=[("selected", BLUE), ("!selected", MUTED)])
        style.layout("Log.TCheckbutton", [("Checkbutton.focus", {"children": [
            ("Checkbutton.label", {"sticky": "nswe"})]})])

    def check_icon(self, checked):
        # Keep the check mark legible at each Tk scale, independent of symbol fonts.
        image = tk.PhotoImage(master=self.root, width=self.px(36), height=self.px(16))

        def fill(color, x, y, w, h):
            image.put(color, to=(self.px(10 + x), self.px(y), self.px(10 + x + w), self.px(y + h)))

        edge = BLUE if checked else "#8fa4bd"
        fill(edge, 1, 0, 14, 16)
        fill(edge, 0, 1, 16, 14)
        if checked:
            for i, y in enumerate((7, 8, 9, 10, 9, 8, 7, 6, 5, 4)):
                fill("white", 3 + i, y, 2, 2)
        else:
            fill("white", 1, 1, 14, 14)
        return image

    def button(self, parent, text, command, **kw):
        return ttk.Button(parent, text=text, command=lambda: self.safe(command), cursor="hand2", **kw)

    def safe(self, command):
        try:
            return command()
        except (ValueError, RuntimeError, OSError, tk.TclError) as error:
            self.log("操作未执行：" + str(error))
            owner = self.root.focus_get() or self.root
            messagebox.showerror("请检查", str(error), parent=owner.winfo_toplevel())

    def _build(self):
        margin = self.px(16)
        main = ttk.Frame(self.root, padding=margin)
        main.pack(fill="both", expand=True)
        toolbar = ttk.Frame(main)
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="客户端").pack(side="left", padx=(0, 10))
        more = ttk.Menubutton(toolbar, text="更多", cursor="hand2", width=5)
        more.pack(side="right", padx=(10, 0))
        menu = tk.Menu(more, tearoff=False, font=(FONT, 10))
        menu.add_command(label="连接设置…", command=lambda: self.show_panel(self.connection_window))
        menu.add_command(label="计划与预设…", command=self.open_plan)
        menu.add_separator()
        menu.add_command(label="刷新任务状态（离线）", command=lambda: self.safe(self.refresh_capabilities))
        more.configure(menu=menu)
        self.client_box = ttk.Combobox(toolbar, textvariable=self.client, values=list(CLIENT_LABELS.values()),
                                       state="readonly", width=18, font=(FONT, 10))
        self.client_box.pack(side="left", fill="x", expand=True)
        self.client_box.bind("<<ComboboxSelected>>", self.change_client)

        tools = ttk.Frame(main)
        tools.pack(fill="x", pady=(self.px(12), self.px(6)))
        ttk.Label(tools, text="任务列表", style="Title.TLabel").pack(side="left")
        self.selected_count = ttk.Label(tools, style="Count.TLabel")
        self.selected_count.pack(side="left", padx=8)
        self.down_button = self.button(tools, "↓ 下移", lambda: self.move_task(1), style="Tool.TButton")
        self.down_button.pack(side="right")
        self.up_button = self.button(tools, "↑ 上移", lambda: self.move_task(-1), style="Tool.TButton")
        self.up_button.pack(side="right")
        ttk.Separator(tools, orient="vertical").pack(side="right", fill="y", padx=5, pady=6)
        self.button(tools, "清空", self.clear_selection, style="Tool.TButton").pack(side="right")
        self.button(tools, "全选", self.select_ready, style="Tool.TButton").pack(side="right")

        # Reserve the controls first, even with a long error message or a small desktop.
        actions = ttk.Frame(main)
        actions.pack(side="bottom", fill="x")
        self.log_button = self.button(actions, "日志", self.toggle_log, width=6)
        self.log_button.pack(side="left", ipady=self.px(3))
        self.stop_button = self.button(actions, "停止", self.stop, style="Danger.TButton", state="disabled", width=7)
        self.stop_button.pack(side="right", ipady=self.px(3))
        self.start_button = self.button(actions, "开始执行", lambda: self.start("execute"), style="Accent.TButton")
        self.start_button.pack(side="left", fill="x", expand=True, padx=10, ipady=self.px(3))
        status = ttk.Label(main, textvariable=self.state, style="Sub.TLabel", wraplength=self.px(380), justify="left")
        status.pack(side="bottom", fill="x", pady=self.px(10))
        status.bind("<Configure>", lambda e: status.configure(wraplength=max(100, e.width - 4)))

        table = ttk.Frame(main)
        table.pack(fill="both", expand=True)
        self.check_icons = (self.check_icon(False), self.check_icon(True))
        self.tasks = ttk.Treeview(table, columns=("name", "summary", "arrow"), style="Tasks.Treeview",
                                  show="tree", selectmode="browse", height=len(self.order))
        for col, width, anchor in (("#0", 36, "center"), ("name", 170, "w"),
                                   ("summary", 98, "e"), ("arrow", 28, "center")):
            self.tasks.column(col, width=self.px(width), minwidth=self.px(width), stretch=col == "name", anchor=anchor)
        self.tree_scroller(self.tasks, table, horizontal=False)
        self.tasks.tag_configure("limited", foreground="#936114")
        self.tasks.tag_configure("unchecked", foreground=MUTED)
        self.tasks.tag_configure("stripe", background="#f8fafd")
        self.tasks.bind("<Button-1>", self.task_click)
        self.tasks.bind("<Double-1>", self.task_double_click)
        self.tasks.bind("<B1-Motion>", self.task_drag)
        self.tasks.bind("<ButtonRelease-1>", self.task_release)
        self.tasks.bind("<<TreeviewSelect>>", self.task_select)
        self.tasks.bind("<space>", lambda e: self.toggle_task(self.current))
        self.tasks.bind("<Return>", lambda e: self.open_task())
        self._build_connection()
        self._build_task_editor()
        self._build_plan()
        self._build_logs()
        for field in (self.client_box, self.devices, self.count_box, self.stage_box):
            field.bind("<MouseWheel>", lambda e: "break")

    def _build_connection(self):
        self.connection_window = self.panel("连接设置", 444, 264, 398, 242)
        pane = ttk.Frame(self.connection_window, padding=self.px(16))
        pane.pack(fill="both", expand=True)
        ttk.Label(pane, textvariable=self.client, style="Title.TLabel").pack(anchor="w")
        self.target_hint = ttk.Label(pane, style="Sub.TLabel")
        self.target_hint.pack(anchor="w", pady=(4, 12))
        target_slot = ttk.Frame(pane)
        target_slot.pack(fill="x")
        self.devices = ttk.Combobox(target_slot, textvariable=self.device, width=20)
        self.window_target = ttk.Label(target_slot, text="梦幻模拟战 · Langrisser.exe")
        self.refresh_button = self.button(target_slot, "刷新设备", self.refresh_devices)
        self.refresh_button.pack(side="right", padx=(8, 0))
        buttons = ttk.Frame(pane)
        buttons.pack(fill="x", pady=10)
        self.path_button = self.button(buttons, "选择 adb.exe", self.choose_client_path)
        self.path_button.pack(side="left")
        self.connect_button = self.button(buttons, "连接检查（无输入）", self.connection_check, style="Accent.TButton")
        self.connect_button.pack(side="right")
        self.connection_state = tk.StringVar()
        ttk.Label(pane, textvariable=self.connection_state, wraplength=self.px(360), style="Sub.TLabel").pack(fill="x")

    def _build_task_editor(self):
        self.task_window = self.panel("任务配置", 570, 510, 416, 290)
        footer = ttk.Frame(self.task_window, padding=self.px(14))
        footer.pack(side="bottom", fill="x")
        self.button(footer, "查看验证记录", self.show_evidence).pack(side="left")
        self.button(footer, "完成", self.task_window.withdraw, style="Accent.TButton", width=7).pack(side="right")
        ttk.Label(footer, text="修改自动保存", style="Sub.TLabel").pack(side="right", padx=12)
        middle = self.scroll_column(self.task_window)
        self.task_canvas = middle.master
        self.task_title = ttk.Label(middle, style="Title.TLabel")
        self.task_title.pack(anchor="w", pady=(0, 10))
        self.editor = ttk.Frame(middle)
        self.editor.pack(fill="x")
        self.operation_label = ttk.Label(self.editor, justify="left")
        self.stage_tools = ttk.Frame(self.editor)
        self.stage_box = ttk.Combobox(self.stage_tools, textvariable=self.stage_choice, state="readonly",
                                      width=22, height=13)
        self.stage_box.pack(side="left", fill="x", expand=True)
        self.button(self.stage_tools, "添加关卡", self.add_stage).pack(side="left", padx=(8, 0))
        self.stage_box.bind("<<ComboboxSelected>>", self.choice_changed)
        self.stage_table = ttk.Frame(self.editor, height=self.px(170))
        self.stage_table.pack_propagate(False)
        self.stages = ttk.Treeview(self.stage_table, columns=("name", "count", "level", "cost", "scope"),
                                   show="headings", height=4, selectmode="browse")
        for col, label, width in (("name", "按顺序执行", 150), ("count", "上限", 52),
                                  ("level", "等级", 58), ("cost", "体力", 52), ("scope", "可用动作", 100)):
            self.stages.heading(col, text=label)
            self.stages.column(col, width=self.px(width), minwidth=self.px(width),
                               stretch=col == "name", anchor="w" if col == "name" else "center")
        self.stages.bind("<<TreeviewSelect>>", self.stage_select)
        self.tree_scroller(self.stages, self.stage_table)
        self.row_tools = ttk.Frame(self.editor)
        ttk.Label(self.row_tools, text="本次上限").pack(side="left")
        self.count_box = ttk.Spinbox(self.row_tools, textvariable=self.count, from_=1, to=999, width=5)
        self.count_box.pack(side="left", padx=6)
        ttk.Label(self.row_tools, text="次").pack(side="left")
        self.stage_actions = ttk.Frame(self.row_tools)
        self.button(self.stage_actions, "上移", lambda: self.move_stage(-1)).pack(side="left")
        self.button(self.stage_actions, "下移", lambda: self.move_stage(1)).pack(side="left", padx=4)
        self.button(self.stage_actions, "删除", self.remove_stage).pack(side="left")
        self.count.trace_add("write", self.count_changed)
        self.stage_note = ttk.Label(self.editor, style="Sub.TLabel", justify="left")
        ttk.Separator(middle).pack(fill="x", pady=10)
        self.limit_label = ttk.Label(middle, style="Sub.TLabel", justify="left")
        self.limit_label.pack(fill="x")
        middle.bind("<Configure>", lambda e: self.rewrap(e.width, self.operation_label,
                                                         self.limit_label, self.stage_note), add="+")

    def _build_plan(self):
        self.plan_window = self.panel("计划与预设", 570, 594, 434, 350)
        footer = ttk.Frame(self.plan_window, padding=self.px(14))
        footer.pack(side="bottom", fill="x")
        self.button(footer, "检查计划（离线）", self.check).pack(side="left")
        self.preview_button = self.button(footer, "设备预览（不消费）", lambda: self.start("preview"))
        self.preview_button.pack(side="right")
        right = self.scroll_column(self.plan_window)
        preset = ttk.Frame(right)
        preset.pack(fill="x")
        ttk.Label(preset, text="预设名称").pack(side="left")
        ttk.Entry(preset, textvariable=self.name, width=12).pack(side="left", fill="x", expand=True, padx=6)
        self.button(preset, "载入", self.load).pack(side="left")
        self.button(preset, "保存", self.save).pack(side="left", padx=4)
        self.button(preset, "另存为", lambda: self.save(True)).pack(side="left")
        self.plan_tree = ttk.Treeview(right, columns=("detail",), show="tree headings", height=6)
        self.plan_tree.heading("#0", text="任务 / 关卡")
        self.plan_tree.heading("detail", text="上限")
        self.plan_tree.column("#0", width=self.px(340))
        self.plan_tree.column("detail", width=self.px(102), stretch=False, anchor="center")
        self.tree_scroller(self.plan_tree, right)
        self.validation = ttk.Label(right, foreground=BLUE, justify="left")
        self.validation.pack(fill="x", pady=6)
        self.plan_notice = ttk.Label(right, justify="left")
        self.plan_notice.pack(fill="x", pady=5)
        self.resources = ttk.Label(right, style="Sub.TLabel", justify="left")
        self.resources.pack(fill="x")
        right.bind("<Configure>", lambda e: self.rewrap(e.width, self.resources, self.validation,
                                                        self.plan_notice), add="+")

    def open_plan(self):
        self.render_plan(show=True)
        self.show_panel(self.plan_window)

    def _build_logs(self):
        self.log_window = self.panel("运行日志与结果", 790, 462, 464, 300)
        actions = ttk.Frame(self.log_window, padding=self.px(12))
        actions.pack(fill="x")
        ttk.Checkbutton(actions, text="记录界面日志", variable=self.log_enabled, style="Log.TCheckbutton",
                        image=(self.check_icons[0], "selected", self.check_icons[1]),
                        compound="left", cursor="hand2").pack(side="left")
        self.button(actions, "打开记录目录", self.open_records).pack(side="right")
        self.button(actions, "历史资源与未知记录", self.show_history).pack(side="right", padx=6)
        notebook = ttk.Notebook(self.log_window)
        notebook.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        log_frame, result_frame = ttk.Frame(notebook), ttk.Frame(notebook)
        notebook.add(log_frame, text="运行日志")
        notebook.add(result_frame, text="逐关结果")
        ttk.Label(log_frame, text="关闭记录后停止追加界面日志，执行结果和资源账本仍会保存。",
                  style="Sub.TLabel").pack(fill="x", padx=8, pady=6)
        self.logs = tk.Text(log_frame, height=7, wrap="word", font=("Consolas", 10), fg=INK, bg="white",
                            state="disabled", relief="flat", padx=10, pady=8, spacing3=4)
        scroll = ttk.Scrollbar(log_frame, command=self.logs.yview)
        scroll.pack(side="right", fill="y")
        self.logs.configure(yscrollcommand=scroll.set)
        self.logs.pack(fill="both", expand=True)
        ttk.Label(result_frame, text="双击结果查看执行详情和原始记录。", style="Sub.TLabel").pack(anchor="w", padx=8, pady=6)
        columns = ("task", "stage", "status", "requested", "verified", "remaining", "attempts", "reason", "resources", "observed")
        self.results = ttk.Treeview(result_frame, columns=columns, show="headings", height=5)
        labels = ("任务", "实际 / 请求关卡", "结果", "请求", "已核销", "未执行", "输入尝试", "原因 / 证据", "资源", "最终页面 / 上次观察")
        for col, label, width in zip(columns, labels, (140, 188, 136, 62, 65, 65, 86, 250, 350, 280)):
            self.results.heading(col, text=label)
            self.results.column(col, width=self.px(width), minwidth=45)
        self.tree_scroller(self.results, result_frame)
        self.results.bind("<Double-1>", self.show_result)
        self.result_rows = {}
        self.result_paths = {}

    def toggle_log(self):
        if self.log_window.state() in ("normal", "zoomed"):
            self.log_window.withdraw()
        else:
            self.show_panel(self.log_window)

    def rewrap(self, width, *widgets):
        for widget in widgets:
            widget.configure(wraplength=max(200, width - self.px(32)))

    def tree_scroller(self, tree, parent, *, horizontal=True):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        tree.grid(in_=frame, row=0, column=0, sticky="nsew")
        tree.tk.call("raise", tree._w)

        def scrollbar(orient, command, **grid):
            bar = ttk.Scrollbar(frame, orient=orient, command=command)

            def update(first, last):
                bar.set(first, last)
                if float(first) <= 0 and float(last) >= 1:
                    bar.grid_remove()
                elif not bar.winfo_manager():
                    bar.grid(**grid)

            return update

        tree.configure(yscrollcommand=scrollbar("vertical", tree.yview, row=0, column=1, sticky="ns"))
        if horizontal:
            tree.configure(xscrollcommand=scrollbar("horizontal", tree.xview, row=1, column=0, sticky="ew"))

    def scroll_column(self, parent):
        canvas = tk.Canvas(parent, highlightthickness=0, bg=BACKGROUND)
        scroll = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.pack(fill="both", expand=True)

        def update_scroll(first, last):
            scroll.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                scroll.pack_forget()
            else:
                scroll.pack(side="right", fill="y", before=canvas)

        canvas.configure(yscrollcommand=update_scroll)
        inside = ttk.Frame(canvas, padding=(self.px(16), self.px(16), self.px(16), 0))
        item = canvas.create_window((0, 0), window=inside, anchor="nw")
        inside.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(item, width=e.width))

        def wheel(event):
            if scroll.winfo_ismapped() and not isinstance(event.widget, (ttk.Treeview, ttk.Combobox, ttk.Spinbox)):
                canvas.yview_scroll(-int(event.delta / 120), "units")

        parent.bind("<MouseWheel>", wheel)
        return inside

    def task_summary(self, key):
        cap, draft = self.catalog[key], self.drafts[key]
        if not cap.can_execute:
            return "仅预览" if cap.can_preview else "未就绪"
        if cap.operation != "sweep":
            return TASK_ACTIONS.get(cap.operation, cap.action)
        if draft["stages"]:
            return f"{len(draft['stages'])} 个关卡"
        count = draft.get("max_sweeps", DEFAULT_SWEEP_REQUEST)
        return f"最多 {count} 次" if isinstance(count, int) else "待配置"

    def refresh_tasks(self):
        for i, key in enumerate(self.order, 1):
            checked = key in self.selected
            tags = ["stripe"] if i % 2 == 0 else []
            if not self.catalog[key].can_execute:
                tags.append("limited")
            elif not checked:
                tags.append("unchecked")
            values = (f"{i:02d}    {self.catalog[key].name}", self.task_summary(key), "›")
            icon = self.check_icons[checked]
            if self.tasks.exists(key):
                self.tasks.item(key, values=values, image=icon, tags=tags)
                self.tasks.move(key, "", i - 1)
            else:
                self.tasks.insert("", "end", iid=key, values=values, image=icon, tags=tags)
        self.selected_count.configure(text=f"已选 {len(self.selected)}/{len(self.order)}")
        self.tasks.selection_set(self.current)
        self.tasks.focus(self.current)
        self.update_arrows()

    def update_arrows(self):
        self.up_button.configure(state="disabled" if self.current == self.order[0] else "normal")
        self.down_button.configure(state="disabled" if self.current == self.order[-1] else "normal")

    def task_click(self, event):
        self.drag_key = None
        item = self.tasks.identify_row(event.y)
        if not item:
            return "break"
        column = self.tasks.identify_column(event.x)
        if column == "#0":
            self.tasks.focus_set()
            self.current = item
            self.toggle_task(item)
            return "break"
        if column == "#3":
            return self.task_double_click(event)
        self.drag_key = item

    def task_double_click(self, event):
        self.drag_key = None
        item = self.tasks.identify_row(event.y)
        if item and self.tasks.identify_column(event.x) != "#0":
            self.tasks.selection_set(item)
            self.tasks.focus(item)
            self.task_select()
            self.open_task()
        return "break"

    def task_drag(self, event):
        if self.drag_key:
            if event.y < 0 or event.y > self.tasks.winfo_height():
                self.tasks.yview_scroll(-1 if event.y < 0 else 1, "units")
            target = self.tasks.identify_row(event.y)
            if target and target != self.drag_key:
                self.tasks.move(self.drag_key, "", self.tasks.index(target))
                self.tasks.configure(cursor="fleur")
        return "break"

    def task_release(self, event):
        if self.drag_key:
            self.drag_key = None
            self.tasks.configure(cursor="")
            order = list(self.tasks.get_children())
            if order != self.order:
                self.order = order
                self.refresh_tasks()
                self.render_plan()

    def task_select(self, event=None):
        selected = self.tasks.selection()
        if selected and self.current != selected[0]:
            self.current = selected[0]
            self.update_arrows()
            self.schedule_save()

    def toggle_task(self, key):
        if key in self.selected:
            self.selected.remove(key)
        else:
            self.selected.add(key)
            if self.catalog[key].operation == "sweep":
                self.drafts[key].setdefault("max_sweeps", DEFAULT_SWEEP_REQUEST)
        self.refresh_tasks()
        if self.task_window.state() == "withdrawn":
            self.show_task()
        self.render_plan()

    def select_ready(self):
        self.catalog = capabilities()
        for key, cap in self.catalog.items():
            if cap.can_execute:
                self.selected.add(key)
                if cap.operation == "sweep":
                    self.drafts[key].setdefault("max_sweeps", DEFAULT_SWEEP_REQUEST)
        self.refresh_tasks()
        self.render_plan()

    def clear_selection(self):
        self.selected.clear()
        self.refresh_tasks()
        self.render_plan()

    def move_task(self, delta):
        i = self.order.index(self.current)
        j = i + delta
        if 0 <= j < len(self.order):
            self.order[i], self.order[j] = self.order[j], self.order[i]
            self.refresh_tasks()
            self.tasks.see(self.current)
            self.render_plan()

    def open_task(self):
        self.show_task()
        size = self.size_task_window()
        self.task_canvas.yview_moveto(0)
        self.show_panel(self.task_window, size)

    def size_task_window(self):
        cap = self.catalog[self.task_key]
        if cap.default_mode == "current":
            height = 496 if self.drafts[self.task_key]["stages"] else 332
            size = self.size_window(self.task_window, 548, height, 414, 252)
            # Adding the first stage expands the dialog. Keep the footer on screen.
            bottom = self.root.winfo_screenheight() - size[1] - self.px(64)
            if self.task_window.winfo_viewable() and self.task_window.winfo_y() > bottom:
                self.task_window.geometry(f"+{self.task_window.winfo_x()}+{bottom}")
            return size
        return self.size_window(self.task_window, 454, 282 if cap.operation == "sweep" else 260, 414, 232)

    def show_task(self, key=None, select=None):
        # A click in the main list must not redirect an open editor to a different draft.
        self.task_key = key or self.current
        cap = self.catalog[self.task_key]
        draft = self.drafts[self.task_key]
        self.task_window.title(f"{cap.name} · 任务配置")
        self.task_title.configure(text=cap.name)
        for widget in self.editor.winfo_children():
            widget.pack_forget()
        self.stage_actions.pack_forget()
        self.stages.grid_remove()
        self.stages.delete(*self.stages.get_children())
        self.show_limits(cap)
        if cap.operation != "sweep":
            descriptions = {
                **DAILY_HELP,
                "world_event": "只检查地图事件的当前一屏，优先选择森林巧遇，否则选择其他可扫荡事件。\n扫荡一次后返回浮空城。没有可用事件或资源不足时记为未完成。",
                "arena_quick": "在普通竞技场选择 +3 列快速战斗。关闭结算和宝箱后继续，门票不足时退出并返回主页面。",
                "fate_sweep": "按从左到右、从上到下的顺序扫荡当前一屏，直到每日免费挑战次数用完。无需配置角色或次数。",
                "delegate": ("每天委托一次，按钮变灰后本周期停止，下周一恢复。体力不足时取消并返回秘境。"
                             if cap.action == "每日委托/灰态跳过" else "仅检查委托状态，当前未启用每日委托。"),
                "claim": "检查领取状态。灰色上限正常跳过，遇到尚未开放的蓝色领取状态时停止并说明。",
            }
            self.operation_label.configure(text=descriptions.get(cap.operation, cap.action))
            self.operation_label.pack(fill="x", pady=6)
            return

        self.count_box.configure(to=cap.request_max_count)
        multiple = cap.default_mode == "current"
        if multiple:
            options = [self.stage_label(s) for s in cap.stages]
            self.stage_box.configure(values=options)
            if self.stage_choice.get() not in options or not draft["stages"]:
                self.stage_choice.set(options[0] if options else "")
            self.stage_tools.pack(fill="x", pady=(0, 6))
        if multiple and draft["stages"]:
            self.stage_table.pack(fill="x")
            self.stages.grid()
            self.stage_actions.pack(side="right")
            self.render_stages(select)
            self.stage_note.pack(side="bottom", fill="x")
        else:
            if multiple:
                description = "当前关卡 · Lv75（进入后确定）。添加关卡后只按列表执行。"
            elif cap.default_stage:
                description = "固定目标 · " + cap.default_stage.name
            else:
                description = "根据剩余挑战钥匙扫荡，无需指定关卡。"
            self.operation_label.configure(text=description)
            self.operation_label.pack(fill="x", pady=8)
            self.editing_stage = True
            self.count.set(str(draft.get("max_sweeps", DEFAULT_SWEEP_REQUEST)))
            self.editing_stage = False
        self.row_tools.pack(fill="x", pady=8)

    def show_limits(self, cap, stage=None):
        limits = []
        if cap.blockers:
            limits.append("暂不可执行：" + cap.blockers[0])
        if cap.operation == "sweep":
            limits.append(self.count_limit_text(cap, stage))
        limits.append(cap.refill_scope)
        self.limit_label.configure(text="\n".join(filter(None, limits)))

    def count_limit_text(self, cap, stage=None):
        safe = min(cap.max_count, stage.max_count) if stage else cap.max_count
        if cap.task_id == "MOD-01-04":
            return f"默认上限 3次，当前最多扫荡 {safe} 次。没有挑战钥匙时跳过。"
        if cap.task_id == "MOD-01-07":
            return "默认上限 3次，每日奖励仅 1 次。确认奖励归零后结束。"
        if safe < DEFAULT_SWEEP_REQUEST:
            return f"默认上限 3次，当前最多扫荡 {safe} 次。剩余每日奖励会在结果中列出。"
        return "默认上限 3次。按实际每日奖励扫荡，批末核对余量，奖励为零时跳过。"

    def stage_label(self, stage):
        scope='日常UI待验｜' if '日常非零UI待验' in stage.verification else ''
        return scope + stage.name + (f" · Lv{stage.level}" if stage.level else " · 等级未验证") + ' · ' + stage.action

    def render_stages(self, select=None):
        for item in self.stages.get_children():
            self.stages.delete(item)
        cap = self.catalog[self.task_key]
        by_key = {s.key: s for s in cap.stages}
        for i, row in enumerate(self.drafts[self.task_key]["stages"]):
            stage = by_key.get(row["stage_key"])
            self.stages.insert("", "end", iid=str(i), values=(stage.name if stage else row["stage_key"], row["max_sweeps"],
                               f"Lv{stage.level}" if stage and stage.level else "待验证", stage.cost if stage and stage.cost is not None else "未知",
                               stage.action if stage else '目录已移除'))
        children = self.stages.get_children()
        if children:
            item = children[min(select or 0, len(children) - 1)]
            self.stages.selection_set(item)
            self.stages.focus(item)
            self.stages.see(item)
            self.stage_select()

    def add_stage(self):
        cap = self.catalog[self.task_key]
        if cap.default_mode == "fixed":
            raise ValueError("固定等级目标无需添加关卡")
        stage = next((s for s in cap.stages if self.stage_label(s) == self.stage_choice.get()), None)
        if stage is None:
            raise ValueError("请选择目录中的关卡")
        rows = self.drafts[self.task_key]["stages"]
        if any(r["stage_key"] == stage.key for r in rows):
            raise ValueError("该关卡已添加，请直接修改次数")
        rows.append(dict(stage_key=stage.key, max_sweeps=DEFAULT_SWEEP_REQUEST))
        self.show_task(self.task_key, len(rows) - 1)
        if len(rows) == 1:
            self.size_task_window()
        self.render_plan()

    def stage_select(self, event=None):
        selected = self.stages.selection()
        rows = self.drafts[self.task_key]["stages"]
        if not selected or int(selected[0]) >= len(rows):
            return
        row = rows[int(selected[0])]
        self.editing_stage = True
        self.count.set(str(row["max_sweeps"]))
        self.editing_stage = False
        stage = next((s for s in self.catalog[self.task_key].stages if s.key == row["stage_key"]), None)
        self.count_box.configure(to=min(self.catalog[self.task_key].request_max_count, stage.request_max_count)
                                 if stage else self.catalog[self.task_key].request_max_count)
        self.stage_note.configure(text=f"{stage.name} · {stage.verification}。{stage.note}" if stage else "目录项已移除")
        self.show_limits(self.catalog[self.task_key], stage)

    def choice_changed(self, event=None):
        cap = self.catalog[self.task_key]
        stage = next((s for s in cap.stages if self.stage_label(s) == self.stage_choice.get()), None)
        if stage:
            cost = stage.cost if stage.cost is not None else "未知"
            self.stage_note.configure(text=f"待添加 · {stage.name} · 单次体力 {cost} · {stage.verification}")
            self.stage_note.pack(side="bottom", fill="x")

    def refresh_capabilities(self):
        self.catalog=capabilities()
        self.refresh_tasks()
        self.show_task(self.task_key)
        self.render_plan()
        if not self.worker.running:
            self.state.set("已离线刷新任务状态。")
        self.log('能力已离线刷新；没有连接设备。')

    def detail_window(self,title,text,paths=()):
        window=tk.Toplevel(self.root)
        window.title(title)
        self.size_window(window, 840, 560, 440, 300)
        window.bind("<Escape>", lambda e: window.destroy())
        frame=ttk.Frame(window,padding=12);frame.pack(fill='both',expand=True)
        body=tk.Text(frame,wrap='word',font=('Microsoft YaHei UI',10),height=15)
        scroll=ttk.Scrollbar(frame,command=body.yview);scroll.pack(side='right',fill='y')
        body.configure(yscrollcommand=scroll.set);body.pack(fill='both',expand=True)
        body.insert('end',text);body.configure(state='disabled')
        choices=list(dict.fromkeys(str(p) for p in paths))
        path_choice=tk.StringVar(value=choices[0] if choices else '')
        if choices:
            ttk.Combobox(window,textvariable=path_choice,values=choices,state='readonly').pack(fill='x',padx=12,pady=5)
        def open_source():
            path=Path(path_choice.get())
            if not path.is_file() and not path.is_dir():raise ValueError('原记录已不存在：'+str(path))
            os.startfile(str(path))
        controls=ttk.Frame(window,padding=10);controls.pack(fill='x')
        if choices:
            self.button(controls,'打开所选原始记录',open_source).pack(side='left')
        self.button(controls,'收起',window.destroy).pack(side='right')
        return window

    def show_evidence(self):
        cap=self.catalog[self.task_key]
        lines=[f'{cap.name}：{cap.action}', '验证范围：'+cap.verification,cap.refill_scope,
               '运行前会重读能力、素材和原账本；上次观察不代表实时开放。']
        lines += list(cap.blockers)+list(cap.warnings)
        paths=[]
        for title,sources in [(cap.name,cap.sources)]+[(f'{s.name} / Lv{s.level} / {s.action} / {s.verification} / 单次体力{s.cost if s.cost is not None else "未知"} / 上限{s.max_count}',s.sources) for s in (*cap.stages, *((cap.default_stage,) if cap.default_mode=='current' else ()))]:
            lines.append('\n'+title)
            for source in sources:
                lines.append(f"{source['date']} · {source['kind']}\n{source['condition']}；{'可访问' if source['available'] else '来源失效'}\n{source['path']}")
                paths.append(source['path'])
        lines += ['\n'+s.name+'：'+s.note for s in cap.stages if s.note]
        self.detail_window(cap.name+' · 验证记录 / 限制','\n'.join(lines),paths)

    def show_history(self):
        text,paths=history_text(ROOT)
        self.detail_window('历史资源与未知记录',text,paths)

    def count_changed(self, *args):
        if self.editing_stage:
            return
        cap = self.catalog[self.task_key]
        if cap.operation != "sweep":
            return
        if cap.stages and cap.default_mode != "fixed" and self.drafts[self.task_key]["stages"]:
            selected = self.stages.selection()
            if not selected:
                return
            i = int(selected[0])
            rows = self.drafts[self.task_key]["stages"]
            if i >= len(rows):
                return
            rows[i]["max_sweeps"] = number(self.count.get())
            self.stages.set(selected[0], "count", self.count.get())
        else:
            self.drafts[self.task_key]["max_sweeps"] = number(self.count.get())
        self.render_plan()

    def move_stage(self, delta):
        selected = self.stages.selection()
        if not selected:
            return
        i, rows = int(selected[0]), self.drafts[self.task_key]["stages"]
        j = i + delta
        if 0 <= j < len(rows):
            rows[i], rows[j] = rows[j], rows[i]
            self.render_stages(j)
            self.render_plan()

    def remove_stage(self):
        selected = self.stages.selection()
        if selected:
            del self.drafts[self.task_key]["stages"][int(selected[0])]
            self.show_task(self.task_key)
            if not self.drafts[self.task_key]["stages"]:
                self.size_task_window()
            self.render_plan()

    def is_windows(self):
        return self.client.get() == CLIENT_LABELS["windows"]

    def selected_device(self):
        if self.is_windows():
            return WINDOWS_DEVICE_ID
        address = self.device.get()
        if address.strip().lower().startswith("windows:"):
            raise ValueError("安卓设备请输入雷电的 ADB 地址")
        return address

    def sync_client(self):
        windows = self.is_windows()
        self.devices.pack_forget()
        self.window_target.pack_forget()
        (self.window_target if windows else self.devices).pack(side="left", fill="x", expand=True)
        self.path_button.configure(text="选择游戏程序" if windows else "选择 adb.exe")
        self.refresh_button.configure(text="查找游戏窗口" if windows else "刷新设备")
        self.target_hint.configure(text="执行时自动以普通权限启动游戏，连接检查不会启动游戏。" if windows else
                                   "雷电 14 · 720 × 1280，DPI 320。执行时可自动启动，保留已开的实例。")
        self.connection_state.set("连接检查只查询环境和截图，不会进行游戏操作。")

    def change_client(self, event=None):
        self.sync_client()
        self.render_plan()

    def editor_value(self):
        tasks = []
        for key in self.order:
            draft = self.drafts[key]
            item = dict(task_id=key, selected=key in self.selected, stages=copy.deepcopy(draft["stages"]))
            if "max_sweeps" in draft:
                item["max_sweeps"] = draft["max_sweeps"]
            tasks.append(item)
        value = dict(version=1, client="windows" if self.is_windows() else "android",
                     android_address=self.device.get(), name=self.name.get(), current=self.current, tasks=tasks)
        # Preserve the exact v1 representation for existing permission handoffs.
        if not self.log_enabled.get():
            value["log_enabled"] = False
        return value

    def restore_last_configuration(self):
        if self.state_path is None or not self.state_path.is_file():
            return
        try:
            value = read_json(self.state_path)
            order, selected, drafts = restore_drafts(value, self.catalog)
        except (OSError, ValueError) as error:
            self.preserve_unreadable_state = True
            self.state.set(f"上次配置读取失败：{error}")
            self.log(self.state.get())
            return
        self.order, self.selected, self.drafts = order, selected, drafts
        self.current = value["current"] if value["current"] in drafts else order[0]
        self.client.set(CLIENT_LABELS[value["client"]])
        self.name.set(value["name"])
        self.device.set(value["android_address"])
        self.log_enabled.set(value.get("log_enabled") is not False)
        self.state.set("已恢复上次配置 · 双击任务配置，拖动排序。")
        return value

    def schedule_save(self, *args):
        if not self.autosave_ready or self.state_path is None:
            return
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
        self.save_timer = self.root.after(200, self.save_last_configuration)

    def save_last_configuration(self):
        if self.save_timer is not None:
            self.root.after_cancel(self.save_timer)
            self.save_timer = None
        if self.state_path is None:
            return
        value = self.editor_value()
        if value == self.last_saved:
            return
        try:
            self.write_configuration(value)
        except (OSError, ValueError, RuntimeError) as error:
            self.state.set(f"自动保存失败：{error}")
            self.log(self.state.get())

    def write_configuration(self, value):
        # A second (elevated) window may have saved while our timer was pending.
        if self.preserve_unreadable_state and self.state_path.exists():
            backup = self.state_path.with_name(f"{self.state_path.stem}-unreadable-{uuid4().hex}.json")
            shutil.copyfile(self.state_path, backup)
            self.log(f"已保留读取失败的上次配置：{backup}")
        elif self.state_path.is_file() and read_json(self.state_path) not in (self.saved_on_disk, value):
            raise RuntimeError("配置文件已变更，请重新打开助手核对配置后再试。")
        atomic_json(self.state_path, value)
        self.preserve_unreadable_state = False
        self.saved_on_disk = self.last_saved = value

    def value(self):
        tasks = []
        for key in self.order:
            if key not in self.selected:
                continue
            raw = copy.deepcopy(self.drafts[key])
            cap = self.catalog[key]
            if cap.default_mode == 'fixed' or (cap.default_mode == 'current' and not raw['stages']):
                raw.pop('stages')
                raw['target_mode'] = cap.default_mode
                raw.setdefault('max_sweeps', DEFAULT_SWEEP_REQUEST)
            elif cap.stages:
                raw['target_mode'] = 'explicit'
                raw.pop('max_sweeps', None)
            elif raw["operation"] != "sweep":
                raw.pop("stages", None)
                raw.pop('max_sweeps', None)
                raw.pop('target_mode', None)
            tasks.append(raw)
        return dict(schema_version=3, preset_name=self.name.get(),
                    device_id=WINDOWS_DEVICE_ID if self.is_windows() else self.device.get(),
                    resource_policy=dict(mode=RESOURCE_MODE,hamburger_daily_limit=20,hamburgers_per_refill=1),tasks=tasks)

    def plan_field_changed(self, *args):
        self.schedule_save()
        self.validation.configure(text=self.migration_note + "修改后可重新检查计划。运行中编辑仅影响下次。")

    def render_plan(self, *, show=False):
        if not show:
            self.plan_field_changed()
        self.tasks.set(self.task_key, "summary", self.task_summary(self.task_key))
        if not show and self.plan_window.state() == "withdrawn":
            return
        for item in self.plan_tree.get_children():
            self.plan_tree.delete(item)
        value = self.value()
        has_sweep=any(t['operation']=='sweep' for t in value['tasks'])
        delegate_only=bool(value['tasks']) and all(t['operation']=='delegate' for t in value['tasks'])
        self.plan_notice.configure(text='超时空按每日/灰态规则执行；体力不足只取消返回；不购买资源。' if delegate_only else
                                   '扫荡仅执行每日奖励；次数是本次上限；奖励0或无钥匙跳过；不补奖励次数、不购买资源。')
        if any(t['operation']=='fate_sweep' for t in value['tasks']):
            self.plan_notice.configure(text='命运之扉耗尽每日免费次数（加号前）；其余任务按各自奖励规则执行。不购买、不增加次数。')
        if any(t['operation']=='arena_quick' for t in value['tasks']):
            self.plan_notice.configure(text='竞技场+3快速战斗至门票不足；其余任务各按自身规则执行。不购买门票或资源。')
        if any(t['operation']=='world_event' for t in value['tasks']):
            self.plan_notice.configure(text='地图事件只看当前一屏，优先森林巧遇，仅扫荡一次并返回浮空城；其余任务各按自身规则执行。')
        if value['tasks'] and all(t['operation'] in DAILY_OPERATIONS for t in value['tasks']):
            self.plan_notice.configure(text='按勾选顺序执行固定步骤；三项独立启用，完成后返回世界地图/浮空城。友情券不核验消耗。')
        for raw in value["tasks"]:
            cap = self.catalog[raw["task_id"]]
            item = self.plan_tree.insert("", "end", text=cap.name+' · '+cap.action, values=("",), open=True)
            stages = stage_options(cap)
            for row in raw.get("stages", []):
                stage=stages.get(row['stage_key'])
                label=f'{stage.name} · Lv{stage.level} · {stage.action} / {stage.verification}' if stage else row['stage_key']
                self.plan_tree.insert(item, "end", text=label, values=(f"{row['max_sweeps']}次",))
            if raw.get('target_mode') in ('fixed', 'current'):
                self.plan_tree.insert(item, 'end', text=cap.default_stage.name +
                                      ('（进入后确定）' if raw['target_mode']=='current' else ''),
                                      values=(f"{raw['max_sweeps']}次",))
            elif cap.operation in DAILY_OPERATIONS:
                self.plan_tree.insert(item, 'end', text=cap.action, values=('一次流程',))
            elif cap.operation == 'world_event':
                self.plan_tree.insert(item, 'end', text='当前一屏优先森林巧遇；无按钮/不足返回记未完成', values=('一次',))
            elif cap.operation == 'arena_quick':
                self.plan_tree.insert(item, 'end', text='+3列快速战斗；宝箱关闭后继续', values=('至门票不足',))
            elif cap.operation == 'fate_sweep':
                self.plan_tree.insert(item,'end',text='单屏逐行扫荡；免费次数0结束',values=('耗尽免费次数',))
            elif not cap.stages:
                self.plan_tree.insert(item, "end", text="最多扫荡（20体力/次＋钥匙）" if cap.operation == "sweep" else ("每日委托至灰态；当日不重复" if cap.action == '每日委托/灰态跳过' else "检查委托状态") if cap.operation == "delegate" else "检查灰态上限，蓝态停止",
                                      values=(raw.get("max_sweeps", "—"),))
        try:
            plan = parse_plan(value, self.catalog, allow_empty=True)
            budget = estimate(plan, self.catalog)
            from runner.resources import refill_daily_status
            daily=refill_daily_status(ROOT);occupied=daily.get('occupied')
            refill=f"汉堡自动补充：今日已占用{occupied if occupied is not None else '未知'}/20个；跨任务与重启累计"
            limits = '；'.join(self.catalog[x['task_id']].name+f"：请求{x['requested']}次，当前安全路径最多{x['safe_sweep_limit']}次" for x in budget['execution_limits'] if x['path_limited'])
            self.resources.configure(text=f"已知体力预计最多 {budget['known_stamina_max']}" + ("；另有未知成本" if budget["unknown_cost"] else "") + f"\n{refill}\n扫荡券不限量，所有扫荡关卡适用；不检查或核销券消耗。\n每日奖励批次与扫荡上限保持；不购买资源。" + ('\n'+limits+'；不追加未就绪重复路径。' if limits else ''))
            if value['tasks'] and not has_sweep:
                self.resources.configure(text='委托不足只取消返回，不补充体力；领取不适用补体力。\n不使用扫荡券、不购买资源。')
                if any(t['operation']=='fate_sweep' for t in value['tasks']):
                    self.resources.configure(text='命运之扉按菜单实际免费次数执行；体力不足时按需逐个使用汉堡，共用每日20个上限。\n不增加次数、不购买；不统计扫荡券消耗。')
                if any(t['operation']=='arena_quick' for t in value['tasks']):
                    self.resources.configure(text='竞技场使用现有门票，直到提示不足；不购买、不补充。\n不把速战次数作为门票消耗；其他任务各按自身资源规则执行。')
            if any(t['operation']=='world_event' for t in value['tasks']):
                if all(t['operation']=='world_event' for t in value['tasks']):
                    self.resources.configure(text='地图事件仅扫荡一次，实际资源成本按游戏显示；不足时返回浮空城并记未完成。\n不补充、不购买；不读取扫荡券库存、不统计券消耗。')
                else:
                    self.resources.configure(text=self.resources.cget('text')+'\n地图事件独立执行一次；资源不足即返回浮空城，不使用上述汉堡补充。')
            if any(t['operation'] in DAILY_OPERATIONS for t in value['tasks']):
                detail = '好友赠领、友情券召唤和任务领奖按固定步骤执行；友情券库存与消耗不读取、不核验。'
                if all(t['operation'] in DAILY_OPERATIONS for t in value['tasks']):
                    self.resources.configure(text=detail+'\n不购买资源；实际步骤和返回情况单独记录。')
                else:
                    self.resources.configure(text=self.resources.cget('text')+'\n'+detail)
        except PlanError:
            self.resources.configure(text="参数尚未完整或存在非法次数，请检查计划。")

    def check(self, mode="execute"):
        self.selected_device()
        self.catalog = capabilities()
        self.refresh_tasks()
        self.show_task(self.task_key)
        plan = parse_plan(self.value(), self.catalog)
        try:
            validate_mode(plan, self.catalog, mode)
        except PlanError as error:
            self.validation.configure(text=f"有 {len(error.issues)} 项执行限制。{error.issues[0]}")
            self.log("离线检查：\n" + str(error))
            raise
        self.validation.configure(text="离线检查通过。设备、出口和真实奖励将于开始时核验。")
        self.log("计划检查通过，检查阶段未连接设备或操作游戏。")
        for limit in estimate(plan,self.catalog)['execution_limits']:
            if limit['path_limited']:
                counter = '挑战钥匙' if limit['task_id'] == 'MOD-01-04' else '每日奖励'
                self.log(f"{self.catalog[limit['task_id']].name}设置上限{limit['requested']}次，"
                         f"当前路径最多{limit['safe_sweep_limit']}次，执行时核对剩余{counter}。")
        return plan

    def save(self, save_as=False):
        self.selected_device()
        plan = parse_plan(self.value(), self.catalog, allow_empty=True)
        path = None if save_as else self.preset_path
        if path is None:
            (ROOT / "configs/ui").mkdir(parents=True, exist_ok=True)
            chosen = filedialog.asksaveasfilename(parent=self.plan_window, initialdir=ROOT / "configs/ui", initialfile="本次秘境.json",
                                                defaultextension=".json", filetypes=[("任务预设", "*.json")])
            if not chosen:
                return
            path = Path(chosen)
        if self.readonly_preset and Path(path).resolve() == self.readonly_preset:
            raise ValueError('旧预设只读保留，请另选v3文件名')
        if Path(path).exists():
            existing = read_json(path)
            if not isinstance(existing, dict) or existing.get('schema_version') != 3 or 'tasks' not in existing:
                raise ValueError('只能覆盖v3任务预设；旧预设、冻结快照及历史证据请保留，另存新文件')
        atomic_json(path, plan.to_dict())
        self.preset_path = path
        self.validation.configure(text=f"已保存预设 · {Path(path).name}")
        self.log(f"预设已保存：{path}；未连接设备。")

    def load(self, chosen=None):
        if chosen is None:
            chosen = filedialog.askopenfilename(parent=self.plan_window, initialdir=ROOT / "configs/ui", filetypes=[("任务预设", "*.json")])
        if not chosen:
            return
        catalog = capabilities()
        original=read_json(chosen)
        migrated, notes = migrate_preset(original, catalog)
        # Counts over the current ceiling stay visible as a non-runnable draft.
        # All other structure, identities and resource fields remain strict.
        plan = parse_plan(migrated, catalog, allow_empty=True, allow_over_limit=bool(notes))
        limit_note = ''
        try:
            parse_plan(migrated, catalog, allow_empty=True)
        except PlanError as error:
            limit_note = '待调整草稿：' + str(error) + '。'

        # Apply only after the whole file validates; a corrupt preset changes nothing.
        self.catalog = catalog
        self.name.set(plan.preset_name)
        windows = plan.device_id == WINDOWS_DEVICE_ID
        self.client.set(CLIENT_LABELS["windows" if windows else "android"])
        if not windows:
            self.device.set(plan.device_id)
        self.sync_client()
        self.task_window.withdraw()
        self.selected = {t.task_id for t in plan.tasks}
        self.order = [t.task_id for t in plan.tasks] + [key for key in catalog if key not in self.selected]
        self.drafts = {key: dict(task_id=key, operation=cap.operation, stages=[]) for key, cap in catalog.items()}
        for task in plan.to_dict()["tasks"]:
            self.drafts[task["task_id"]] = dict(task, stages=task.get("stages", []))
        self.current = self.order[0]
        self.readonly_preset = Path(chosen).resolve() if notes else None
        self.preset_path = None if notes else Path(chosen)
        self.migration_note = ''.join(notes) + limit_note
        if self.migration_note:
            self.log(self.migration_note)
        self.refresh_tasks()
        self.show_task()
        self.render_plan()
        self.validation.configure(text="预设已载入，未自动运行。" + self.migration_note)
        self.log("预设已载入，未自动运行。")

    def handoff_windows_permission(self, mode):
        if not self.is_windows():
            return False
        from .windows_permission import configuration_digest, launch_elevated_ui, needs_elevation
        if not needs_elevation():
            return False
        if self.worker.running:
            raise RuntimeError("已有任务运行中，请先等待当前任务结束。")
        self.save_last_configuration()
        current = self.editor_value()
        # A valid older file can normalize on restore without a user edit.
        if current == self.last_saved and self.saved_on_disk is not None and current != self.saved_on_disk:
            self.write_configuration(current)
        if self.state_path is None or not self.state_path.is_file() or read_json(self.state_path) != current:
            raise RuntimeError("当前配置尚未保存，无法交给管理员窗口。请检查上次配置文件。")
        action = {"execute": "执行", "preview": "设备预览", "connect": "连接检查"}[mode]
        self.state.set("游戏以管理员身份运行，正在请求 Windows 打开同权限助手。")
        self.root.update_idletasks()
        if launch_elevated_ui(ROOT, self.root.winfo_id(), configuration_digest(current)):
            self.state.set(f"已请求打开管理员助手，请在新窗口重新点击“{action}”。")
            self.log(self.state.get())
            self.hide_panels()
            self.root.iconify()
        else:
            self.state.set("已取消管理员权限请求，配置已保存，队列尚未开始。")
            self.log(self.state.get())
        if mode == "connect":
            self.connection_state.set(self.state.get())
        elif mode == "preview":
            self.validation.configure(text=self.state.get())
        return True

    def start(self, mode):
        if self.discovering:
            raise RuntimeError("设备刷新中，请稍后启动")
        self.check(mode)
        if self.handoff_windows_permission(mode):
            return
        output = self.worker.start(self.value(), mode)
        self.state.set(("执行中" if mode == "execute" else "设备预览中（不消费）") + " · 修改仅影响下次运行")
        if mode == "preview":
            self.plan_window.withdraw()
            self.root.lift()
        self.busy(True)
        self.results.delete(*self.results.get_children())
        self.result_paths.clear()
        self.result_rows.clear()
        self.log(f"启动{mode}：{output}")

    def stop(self):
        if self.worker.running:
            self.state.set("正在停止 · 已阻止新动作，等待原生停止与记录保存")
            self.worker.request_stop()
            self.stop_button.configure(state="disabled")

    def busy(self, running):
        for widget in (self.start_button, self.preview_button, self.refresh_button, self.path_button,
                       self.connect_button, self.devices):
            widget.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        self.client_box.configure(state="disabled" if running else "readonly")

    def choose_client_path(self):
        windows = self.is_windows()
        path = filedialog.askopenfilename(
            parent=self.connection_window,
            title="选择游戏目录内的 Client\\Langrisser.exe" if windows else "选择雷电模拟器目录中的 adb.exe",
            filetypes=[("梦幻模拟战", "Langrisser.exe") if windows else ("Android Debug Bridge", "adb.exe")])
        if not path:
            return
        config = read_config()
        if windows:
            from shared.windows_path import resolve_client
            config["windows_client_path"] = str(resolve_client({"windows_client_path": path}))
        else:
            config["adb_path"] = path
        atomic_json(ROOT / "config.json", config)
        if windows:
            self.connection_state.set("已保存游戏程序路径，执行时生效。")
        else:
            self.refresh_devices()

    def connection_check(self):
        if self.discovering:
            raise RuntimeError("设备刷新中")
        device = self.selected_device()
        if self.handoff_windows_permission('connect'):
            return
        self.worker.start_check(device)
        self.state.set("连接检查中 · 查询环境与截图，不导航")
        self.connection_state.set(self.state.get())
        self.busy(True)

    def refresh_devices(self):
        if self.worker.running or self.discovering:
            raise RuntimeError("已有设备操作进行中")
        self.discovering = True
        self.connection_state.set("正在查找游戏窗口…" if self.is_windows() else "正在刷新设备…")
        self.busy(True)
        self.stop_button.configure(state="disabled")
        client_type = "windows" if self.is_windows() else "android"

        def refresh():
            try:
                from runner.session import discover_devices
                self.events.put(dict(event="devices", client=client_type, devices=discover_devices(client_type)))
            except Exception as error:
                self.events.put(dict(event="devices_error", reason=str(error)))
        threading.Thread(target=refresh, daemon=True).start()

    def poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event["event"]
                if kind == "row_started":
                    cap = self.catalog[event["task_id"]]
                    self.state.set(f"{event['row']}/{event['rows']} · {cap.name} · {event.get('stage_key') or '本次操作'}")
                    self.log(self.state.get())
                elif kind in ("android_status", "windows_status"):
                    self.state.set(event["message"])
                    self.log(self.state.get())
                elif kind == "progress":
                    data = event["data"]
                    if 'batch_done' in data:
                        self.state.set(f"{self.catalog.get(data.get('task_id'), self.catalog[self.current]).name} · 本批动作 {data['batch_done']}/{data['batch_planned']} · 批次结束后检测奖励")
                    elif "sweeps" in data:
                        self.state.set(f"{self.catalog.get(data.get('task_id'), self.catalog[self.current]).name} · 已核销 {data['sweeps']} 次 · 余量 {data.get('reward_after')}")
                    self.log("进度：" + json.dumps(data, ensure_ascii=False))
                elif kind == "row_finished":
                    self.add_result(event["result"])
                elif kind == 'row_recovery_started':
                    self.state.set(f"{self.catalog[event['task_id']].name}异常 · 正在识别页面并返回秘境")
                    self.log(self.state.get())
                elif kind == 'row_recovery_finished':
                    recovered=event['recovery'].get('status')=='recovered'
                    self.log('已确认返回秘境，继续后续任务' if recovered else
                             '未能确认返回秘境：'+event['recovery'].get('reason','未知'))
                elif kind == "finished":
                    result = event["result"]
                    self.results.delete(*self.results.get_children())
                    self.result_paths.clear()
                    self.result_rows.clear()
                    for row in result.get("rows", []):
                        self.add_result(row)
                    summary = queue_result_text(result, self.catalog)
                    android = result.get("android", {})
                    if android.get("close_error"):
                        summary += " · 雷电关闭未确认"
                    elif android.get("closed"):
                        summary += " · 雷电已关闭"
                    self.state.set(summary)
                    if result.get("mode") == "connection_check":
                        self.connection_state.set(self.state.get())
                    details = android_run_log(result)
                    if details:
                        self.log(details)
                    self.log(self.state.get() + f"\n记录：{result['evidence']}\n最后观察：{result['final_state']}（{result['ended_at']}，非实时状态）")
                elif kind in ("devices", "devices_error"):
                    self.discovering = False
                    if kind == "devices":
                        addresses = list(dict.fromkeys(d["device_id"] for d in event["devices"]))
                        if event.get("client") == "windows":
                            self.state.set(f"已发现 {len(event['devices'])} 个匹配的游戏窗口" if addresses else
                                           "未发现「梦幻模拟战」窗口。请打开 Windows 游戏客户端。")
                        else:
                            self.devices.configure(values=addresses)
                            if len(addresses) == 1 and self.device.get() not in addresses:
                                self.device.set(addresses[0])
                            self.state.set(f"发现 {len(addresses)} 个设备，请核对连接地址。" if addresses else
                                           "未发现设备。请启动雷电，或选择模拟器目录中的 adb.exe。")
                        self.log("MaaFramework发现设备：" + json.dumps(event["devices"], ensure_ascii=False))
                    else:
                        self.state.set("设备刷新失败：" + event["reason"])
                        self.log(self.state.get())
                    self.connection_state.set(self.state.get())
                elif kind == "stop_wait":
                    self.state.set("正在停止 · " + event["reason"])
                else:
                    self.log(kind + " " + json.dumps({k: v for k, v in event.items() if k not in ("time", "event")}, ensure_ascii=False))
        except queue.Empty:
            pass
        if not self.worker.running and not self.discovering:
            self.busy(False)
            if self.closing:
                self.save_last_configuration()
                self.root.destroy()
                return
        self.poll_timer = self.root.after(100, self.poll)

    def result_reason(self, row):
        reason = row.get('reason')
        text = REASONS.get(reason, reason or '')
        if row.get('failure_phase') == 'daily_list_entry':
            text = '进入秘境列表失败，未发出扫荡操作 · ' + text
        is_treasure = row.get('task_id') == 'MOD-01-04'
        if is_treasure:
            text = TREASURE_REASONS.get(reason, text)
        if row.get('operation') in DAILY_OPERATIONS:
            if row.get('status') == 'completed':
                text = '已完成固定步骤并返回主页面'
            elif row.get('status') == 'previewed':
                text = '已预览入口并返回，未赠送、领取或召唤'
            actions = row.get('completed_actions', [])
            if actions:
                text += '；已执行：'+'、'.join(DAILY_STEP_NAMES.get(action, action) for action in actions)
        if row.get('operation') == 'world_event':
            if row.get('status') == 'completed':
                text = '已确认一次扫荡奖励并返回浮空城'
            elif row.get('status') == 'previewed':
                text = '已检查当前一屏并返回浮空城，未扫荡'
            elif (row.get('verification_basis') == 'world_event_resource_notice'
                  and row.get('status') in ('failed', 'stopped')):
                text = '已确认资源不足，未结算，返回异常 · ' + text
            if row.get('used_fallback'):
                text += '；当前一屏未找到森林巧遇，使用其他可用事件'
        if row.get('operation') == 'arena_quick':
            text = ('竞技场门票不足，已退出' if row.get('reason') == 'arena_tickets_exhausted' else text)
            count = row.get('quick_battles')
            text += '；已确认速战'+('未知' if count is None else str(count))+'次'
            if row.get('chest_pages_seen'):
                text += f"；宝箱奖励关闭{row['chest_pages_seen']}次"
        if row.get('operation') == 'fate_sweep':
            remaining = row.get('free_challenges_remaining')
            text += '；免费次数剩余'+('未知' if remaining is None else str(remaining))
            if row.get('recovery_attempts'):
                text += f"；模块内恢复{row['recovery_attempts']}次"
        if row.get('recovery',{}).get('status')=='recovered':
            text += '；已恢复秘境，继续后续任务'
        elif row.get('recovery'):
            text += '；返回秘境失败：'+row['recovery'].get('reason','未知')
        remaining = row.get('daily_rewards_remaining')
        if remaining is not None:
            counter_label = '累计挑战钥匙' if is_treasure else '每日奖励'
            text += f'；{counter_label}剩余{remaining}'
            if remaining == 0 and row.get('not_executed'):
                text += '（未执行数字是请求上限余量）'
        return text

    def add_result(self, row):
        def show(value):
            return "未知" if value is None else value
        stage = row.get("actual_stage") or row.get("stage_key") or "—"
        cap = self.catalog[row["task_id"]]
        mode = row.get('target_mode')
        if mode in ('fixed', 'current'):
            stage = (('进入后当前 · ' + row['actual_stage'] + ' · Lv75') if mode=='current' and row.get('actual_stage') else
                     cap.default_stage.name + ('（未读取）' if mode=='current' and not row.get('actual_stage') else ''))
        requested = row.get("requested")
        values = [cap.name, stage, STATUS.get(row["status"], row["status"]),
                  "—" if requested is None else requested,
                  "—" if requested is None else show(row.get("verified")),
                  "—" if requested is None else show(row.get("not_executed")), show(row.get("input_attempts")),
                  ("结果未决；" if row.get("outcome_uncertain") else "") + self.result_reason(row),
                  self.resource_text(row.get('resources',{}),cap.operation),
                  f"{row.get('final_state','未知')} / {row.get('observed_at') or '未观察'}"]
        if cap.operation == 'arena_quick':
            values[3:6] = ['至门票不足', show(row.get('quick_battles')), '—']
        if cap.operation == 'world_event' and row['status'] == 'completed_with_remainder':
            values[2] = '未完成'
        if row['task_id'] == 'MOD-01-04' and row['status'] == 'rewards_exhausted':
            values[2] = '挑战钥匙已用完'
        item = self.results.insert("", "end", values=values)
        self.result_rows[item]=row
        if row.get("raw_result"):
            self.result_paths[item] = Path(row["raw_result"]).parent

    def resource_text(self,r,operation='sweep'):
        if operation in DAILY_OPERATIONS:
            return '友情券不读取库存、不核验消耗' if operation == 'friendship_summon' else '记录操作步骤，不核算奖励或资源数量'
        if operation == 'world_event':
            return '地图事件资源；未核算支出，不补充、不购买；券消耗不统计'
        if operation == 'arena_quick':
            return '竞技场门票；未统计扣减，不购买、不补充'
        if operation=='delegate':
            return '委托；体力不足只取消，不补体力'
        if not r:return '未知 / 未提供资源记录'
        val=lambda k:'未知' if r.get(k) is None else str(r[k])
        spending=(f"扫荡预计{val('sweep_stamina_estimated')}体力" if r.get('sweep_stamina_estimated') is not None
                  else f"扫荡支出{val('sweep_stamina_verified')}")
        tickets=('券不限、不统计消耗' if r.get('ticket_usage_tracked') is False else f"券{val('tickets_verified')}（未决{val('tickets_unknown')}）")
        return f"汉堡{val('hamburgers_verified')}（未决{val('hamburgers_unknown')}） / {spending} / {tickets}"

    def show_result(self,event=None):
        selected=self.results.selection()
        if selected and selected[0] in self.result_rows:
            row=self.result_rows[selected[0]]
            paths=[row['raw_result']] if row.get('raw_result') else []
            paths += row.get('resources',{}).get('sources',[])
            summary = self.resource_text(row.get('resources', {}), row.get('operation'))
            if row['task_id'] == 'MOD-01-04':
                summary = self.result_reason(row) + '\n' + summary
            self.detail_window('逐关结果与资源明细',summary+'\n\n'+json.dumps(row,ensure_ascii=False,indent=2),paths)

    def log(self, text):
        if not self.log_enabled.get():
            return
        self.logs.configure(state="normal")
        self.logs.insert("end", text + "\n")
        self.logs.see("end")
        self.logs.configure(state="disabled")

    def open_records(self):
        path = self.worker.output or ROOT / "runs/ui"
        path.mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))

    def open_row_evidence(self, event=None):
        selected = self.results.selection()
        if selected and selected[0] in self.result_paths:
            os.startfile(str(self.result_paths[selected[0]]))

    def close(self):
        self.save_last_configuration()
        if self.worker.running:
            self.closing = True
            self.stop()
        elif self.discovering:
            self.closing = True
            self.state.set("等待设备发现结束后退出")
        else:
            self.root.destroy()
