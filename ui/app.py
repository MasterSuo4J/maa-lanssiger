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
from runner.targets import FIXED, CURRENT_TASKS, stage_options, DEFAULT_SWEEP_REQUEST
from runner.storage import ROOT, atomic_json, read_config, read_json
from runner.worker import QueueWorker
from runner.resources import history_text
from shared.resource_rules import RESOURCE_MODE,RULES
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
REASONS.update(unexecuted_remainder='逐行查看未完成原因：请求上限余量、每日奖励仍有、重复限制、无可用事件或资源不足',
               task_claim_button_disabled='任务页「一键领取」为灰色，本次未领取，已返回主页面',
               selected_stage_limit_reached='已按本次联调计划确认关卡结算并返回',
               treasure_sweep_disabled_zero_keys='宝藏关卡扫荡按钮为灰色，挑战钥匙为零',
               unchanged_free_count_after_unknown_input='扫荡结果未明且免费次数未变化，已停止本项',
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
TICKET_SCOPES = {'05羁绊＋08律定（共享）': ('MOD-01-05', 'MOD-01-08'),
                 '仅08律定（旧预设范围）': ('MOD-01-08',), '仅05羁绊': ('MOD-01-05',), '不适用任何任务': ()}


def number(text):
    return int(text) if isinstance(text, str) and re.fullmatch(r"[0-9]+", text) else text


def queue_result_text(result):
    status, reason = result['status'], result['reason']
    if status == 'completed_with_remainder' and reason == 'unexecuted_remainder':
        unused = [row for row in result.get('rows', ()) if row.get('not_executed')]
        if unused and all(row.get('operation') == 'sweep' and row.get('status') in ('skipped','rewards_exhausted')
                          and row.get('daily_rewards_cleared') is True and not row.get('outcome_uncertain')
                          for row in unused):
            count = sum(row['not_executed'] for row in unused)
            return f'队列结束 · {len(unused)} 行扫荡已核实归零，合计比设置上限少执行 {count} 次'
    return STATUS.get(status, status) + " · " + REASONS.get(reason, reason or "")


class App:
    def __init__(self, root=None, worker=None, *, state_path=LAST_CONFIGURATION):
        self.root = root or tk.Tk()
        self.root.title("梦幻模拟战 · 本次任务与运行")
        self.root.geometry("1450x930")
        self.root.minsize(1180, 780)
        self.root.configure(bg="#eef2f7")
        self.catalog = capabilities()
        self.order = list(self.catalog)
        self.selected = set()
        self.drafts = {key: dict(task_id=key, operation=cap.operation, stages=[]) for key, cap in self.catalog.items()}
        self.current = self.order[0]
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
        self.state = tk.StringVar(value="未开始 · 勾选、保存、检查均不操作设备")
        self.stage_choice, self.count = tk.StringVar(), tk.StringVar(value=str(DEFAULT_SWEEP_REQUEST))
        self.auto_refill=tk.BooleanVar(value=True)
        self.hamburgers_per_refill=tk.StringVar(value='1')
        self.law_sweep_ticket_limit=tk.StringVar(value='0')
        self.sweep_ticket_limit=self.law_sweep_ticket_limit
        self.ticket_scope=tk.StringVar(value=next(iter(TICKET_SCOPES)))
        self.migration_note=''
        self._style()
        self._build()
        self.restore_last_configuration()
        self.sync_client()
        self.refresh_tasks()
        self.show_task()
        self.render_plan()
        self.last_saved = self.editor_value()
        self.autosave_ready = True
        self.name.trace_add("write", self.schedule_save)
        self.device.trace_add("write", self.schedule_save)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.poll)

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Microsoft YaHei UI", 10), background="#eef2f7", foreground="#203149")
        style.configure("TButton", padding=(10, 6), background="#ffffff")
        style.configure("Accent.TButton", background="#2563eb", foreground="white", padding=(14, 8))
        style.map("Accent.TButton", background=[("active", "#1d4ed8"), ("disabled", "#9eafc8")])
        style.configure("Danger.TButton", background="#c53030", foreground="white")
        style.configure("Treeview", background="white", fieldbackground="white", rowheight=30)
        style.configure("Treeview.Heading", padding=7, font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 18, "bold"))
        style.configure("Sub.TLabel", foreground="#526581")
        style.configure("TLabelframe", padding=12)
        style.configure("TLabelframe.Label", font=("Microsoft YaHei UI", 11, "bold"))

    def button(self, parent, text, command, **kw):
        b = ttk.Button(parent, text=text, command=lambda: self.safe(command), **kw)
        return b

    def safe(self, command):
        try:
            return command()
        except (ValueError, RuntimeError, OSError, tk.TclError) as error:
            self.log("操作未执行：" + str(error))
            messagebox.showerror("请检查", str(error), parent=self.root)

    def _build(self):
        head = ttk.Frame(self.root, padding=(20, 14))
        head.pack(fill="x")
        ttk.Label(head, text="本次秘境计划", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text="每日奖励 · 资源分项核销 · 验证范围独立展示", style="Sub.TLabel").pack(side="right")
        toolbar = ttk.Frame(self.root, padding=(20, 0, 20, 10))
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="客户端").pack(side="left")
        self.client_box = ttk.Combobox(toolbar, textvariable=self.client, values=list(CLIENT_LABELS.values()),
                                       state="readonly", width=22)
        self.client_box.pack(side="left", padx=7)
        self.client_box.bind("<<ComboboxSelected>>", self.change_client)
        target_slot = ttk.Frame(toolbar)
        target_slot.pack(side="left")
        self.devices = ttk.Combobox(target_slot, textvariable=self.device, width=20)
        self.window_target = ttk.Label(target_slot, text="梦幻模拟战 · Langrisser")
        self.refresh_button = self.button(toolbar, "刷新设备", self.refresh_devices)
        self.refresh_button.pack(side="left", padx=3)
        self.adb_button = self.button(toolbar, "选择 adb.exe", self.choose_adb)
        self.adb_button.pack(side="left", padx=3)
        self.connect_button = self.button(toolbar, "连接检查（无输入）", self.connection_check)
        self.connect_button.pack(side="left", padx=3)
        self.target_hint = ttk.Label(toolbar, style="Sub.TLabel")
        self.target_hint.pack(side="right")

        panes = ttk.Panedwindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=18)
        left = ttk.Labelframe(panes, text="1  选择任务 · 顺序可调整")
        middle = ttk.Labelframe(panes, text="2  当前任务与逐关次数")
        right = ttk.Labelframe(panes, text="3  本次计划与资源上限")
        panes.add(left, weight=3)
        panes.add(middle, weight=5)
        panes.add(right, weight=4)
        left=self.scroll_column(left)
        middle=self.scroll_column(middle)
        right=self.scroll_column(right)
        self.tasks = ttk.Treeview(left, columns=("check", "name", "state"), show="headings", selectmode="browse", height=9)
        for col, label, width in (("check", "选", 33), ("name", "任务", 140), ("state", "可用动作", 115)):
            self.tasks.heading(col, text=label)
            self.tasks.column(col, width=width, minwidth=30, stretch=col != "check")
        self.tree_scroller(self.tasks,left)
        self.tasks.tag_configure("limited", foreground="#916118")
        self.tasks.bind("<Button-1>", self.task_click)
        self.tasks.bind("<<TreeviewSelect>>", self.task_select)
        self.tasks.bind("<space>", lambda e: self.toggle_task(self.current))
        task_buttons = ttk.Frame(left)
        task_buttons.pack(fill="x", pady=(8, 0))
        self.button(task_buttons, "全选可执行", self.select_ready).pack(side="left")
        self.button(task_buttons, "清空", self.clear_selection).pack(side="left", padx=3)
        self.button(task_buttons, "↑", lambda: self.move_task(-1), width=3).pack(side="left")
        self.button(task_buttons, "↓", lambda: self.move_task(1), width=3).pack(side="left")
        ttk.Label(left, text="点击第一列勾选。仅可预览项也能保存草稿；\n开始前会一次列出所有阻断原因。", style="Sub.TLabel").pack(anchor="w", pady=(10, 0))
        self.button(left,'刷新能力（离线）',self.refresh_capabilities).pack(anchor='w',pady=5)
        self.button(left,'历史资源与未知记录',self.show_history).pack(anchor='w')

        self.task_title = ttk.Label(middle, font=("Microsoft YaHei UI", 13, "bold"))
        self.task_title.pack(anchor="w")
        self.limit_label = ttk.Label(middle, wraplength=440, justify="left", foreground="#80531c")
        self.limit_label.pack(fill="x", pady=(5, 8))
        self.editor = ttk.Frame(middle)
        self.editor.pack(fill="both", expand=True)
        self.operation_label = ttk.Label(self.editor, wraplength=420)
        self.stage_tools = ttk.Frame(self.editor)
        self.stage_box = ttk.Combobox(self.stage_tools, textvariable=self.stage_choice, state="readonly", width=28,height=13)
        self.stage_box.pack(side="left", fill="x", expand=True)
        self.button(self.stage_tools, "+ 添加关卡", self.add_stage).pack(side="left", padx=5)
        self.stages = ttk.Treeview(self.editor, columns=("name", "count", "level", "cost", "scope"), show="headings", height=4, selectmode="browse")
        for col, label, width in (("name", "目标（按行执行）", 160), ("count", "上限", 50), ("level", "等级", 55), ("cost", "体力", 50), ('scope','动作 / 验证',190)):
            self.stages.heading(col, text=label)
            self.stages.column(col, width=width, minwidth=45)
        self.stages.bind("<<TreeviewSelect>>", self.stage_select)
        self.stage_box.bind('<<ComboboxSelected>>',self.choice_changed)
        self.stage_scroll=ttk.Scrollbar(self.editor,orient='horizontal',command=self.stages.xview)
        self.stages.configure(xscrollcommand=self.stage_scroll.set)
        self.row_tools = ttk.Frame(self.editor)
        ttk.Label(self.row_tools, text="本次最多").pack(side="left")
        self.count_box = ttk.Spinbox(self.row_tools, textvariable=self.count, from_=1, to=999, width=6)
        self.count_box.pack(side="left", padx=5)
        self.button(self.row_tools, "↑", lambda: self.move_stage(-1), width=3).pack(side="left")
        self.button(self.row_tools, "↓", lambda: self.move_stage(1), width=3).pack(side="left")
        self.button(self.row_tools, "删除", self.remove_stage).pack(side="left", padx=3)
        self.count.trace_add("write", self.count_changed)
        self.stage_note = ttk.Label(self.editor, wraplength=430, style="Sub.TLabel")
        self.evidence_button=self.button(middle,'展开验证记录 / 限制',self.show_evidence)
        self.evidence_button.pack(fill='x',pady=(4,0))
        refill_controls=ttk.Frame(middle)
        refill_controls.pack(fill='x',pady=(10,0))
        self.refill=ttk.Label(refill_controls,text='体力不足自动使用汉堡 · 全局每天最多20个')
        self.refill.pack(anchor='w')
        quantity_controls=ttk.Frame(refill_controls)
        quantity_controls.pack(fill='x')
        self.refill_quantity=ttk.Label(quantity_controls,text='按需逐个使用；跨任务、关卡、队列与重启累计。')
        self.refill_quantity.pack(side='left')
        self.hamburgers_per_refill.trace_add('write',lambda *a:self.render_plan())
        ticket_controls=ttk.Frame(middle)
        ticket_controls.pack(fill='x',pady=(4,0))
        self.ticket_count=ttk.Label(ticket_controls,text='扫荡券不限量 · 所有关卡适用 · 不统计消耗')
        self.ticket_count.pack(side='left',padx=5)
        self.scope_box=ttk.Label(middle,text='旧券0、模块范围及补充关闭设置不再阻挡执行。',style='Sub.TLabel')
        self.scope_box.pack(fill='x',pady=3)
        self.ticket_scope.trace_add('write',lambda *a:self.render_plan())
        self.law_sweep_ticket_limit.trace_add('write',lambda *a:self.render_plan())

        preset = ttk.Frame(right)
        preset.pack(fill="x")
        ttk.Label(preset, text="预设名称").pack(side="left")
        ttk.Entry(preset, textvariable=self.name, width=18).pack(side="left", fill="x", expand=True, padx=5)
        self.plan_tree = ttk.Treeview(right, columns=("detail",), show="tree headings", height=4)
        self.plan_tree.heading("#0", text="任务 / 关卡")
        self.plan_tree.heading("detail", text="上限")
        self.plan_tree.column("#0", width=245)
        self.plan_tree.column("detail", width=70, stretch=False)
        self.tree_scroller(self.plan_tree,right)
        self.plan_notice=ttk.Label(right,text='仅执行每日奖励；次数是本次上限；奖励0正常跳过；宝藏无钥匙跳过；不补奖励次数、不购买资源。',wraplength=345,justify='left',foreground='#80531c')
        self.plan_notice.pack(fill='x',pady=5)
        self.resources = ttk.Label(right, wraplength=345, justify="left", foreground="#1e4d95")
        self.resources.pack(fill="x")
        preset_buttons = ttk.Frame(right)
        preset_buttons.pack(fill="x", pady=8)
        self.button(preset_buttons, "保存", self.save).pack(side="left")
        self.button(preset_buttons, "另存为", lambda: self.save(True)).pack(side="left", padx=3)
        self.button(preset_buttons, "载入", self.load).pack(side="left")
        self.button(right, "检查计划（离线）", self.check).pack(fill='x',pady=(0,4))
        self.validation = ttk.Label(right, text="尚未检查。修改配置不会操作设备。", wraplength=350, style="Sub.TLabel")
        self.validation.pack(fill="x")

        actionbar = ttk.Frame(self.root, padding=(20, 12))
        actionbar.pack(fill="x")
        self.preview_button = self.button(actionbar, "设备预览（不消费）", lambda: self.start("preview"))
        self.preview_button.pack(side="left")
        self.start_button = self.button(actionbar, "开始执行（按右侧上限）", lambda: self.start("execute"), style="Accent.TButton")
        self.start_button.pack(side="left", padx=8)
        self.stop_button = self.button(actionbar, "停止", self.stop, style="Danger.TButton", state="disabled")
        self.stop_button.pack(side="left")
        self.button(actionbar, "打开记录", self.open_records).pack(side="right")
        ttk.Label(actionbar, textvariable=self.state, wraplength=650).pack(side="left", padx=12)
        notebook = ttk.Notebook(self.root)
        notebook.pack(fill="both", padx=18, pady=(0, 14), expand=False)
        result_frame, log_frame = ttk.Frame(notebook), ttk.Frame(notebook)
        notebook.add(result_frame, text="逐关结果")
        notebook.add(log_frame, text="运行日志")
        columns = ("task", "stage", "status", "requested", "verified", "remaining", "attempts", "reason", "resources", "observed")
        self.results = ttk.Treeview(result_frame, columns=columns, show="headings", height=4)
        for col, label, width in zip(columns, ("任务", "实际 / 请求关卡", "结果", "请求", "已核销", "未执行", "输入尝试", "原因 / 证据", '资源（独立于扫荡）','最终页面 / 上次观察'), (130, 190, 150, 55, 65, 65, 75, 250, 350,280)):
            self.results.heading(col, text=label)
            self.results.column(col, width=width, minwidth=45)
        self.tree_scroller(self.results,result_frame)
        self.results.bind("<Double-1>", self.show_result)
        self.result_rows={}
        self.result_paths = {}
        self.logs = tk.Text(log_frame, height=7, wrap="word", font=("Consolas", 10), bg="white", fg="#263955", state="disabled")
        scroll = ttk.Scrollbar(log_frame, command=self.logs.yview)
        scroll.pack(side="right", fill="y")
        self.logs.configure(yscrollcommand=scroll.set)
        self.logs.pack(fill="both", expand=True)
        # Allocate the stop/results area before the scrollable configuration.
        # A tall form must never push Stop outside a small desktop window.
        panes.pack_forget();actionbar.pack_forget();notebook.pack_forget()
        notebook.pack(side='bottom',fill='x',padx=18,pady=(0,14))
        actionbar.pack(side='bottom',fill='x')
        panes.pack(fill='both',expand=True,padx=18)
        # Keep paragraphs readable at both supported window sizes.
        middle.bind('<Configure>',lambda e:self.rewrap(e.width,self.limit_label,self.stage_note))
        right.bind('<Configure>',lambda e:self.rewrap(e.width,self.resources,self.validation))

    def rewrap(self,width,*widgets):
        for widget in widgets:
            widget.configure(wraplength=max(200,width-30))

    def tree_scroller(self,tree,parent):
        frame=ttk.Frame(parent)
        frame.pack(fill='both',expand=True,pady=4)
        frame.rowconfigure(0,weight=1);frame.columnconfigure(0,weight=1)
        tree.grid(in_=frame,row=0,column=0,sticky='nsew')
        vertical=ttk.Scrollbar(frame,orient='vertical',command=tree.yview)
        vertical.grid(row=0,column=1,sticky='ns')
        horizontal=ttk.Scrollbar(frame,orient='horizontal',command=tree.xview)
        horizontal.grid(row=1,column=0,sticky='ew')
        tree.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
        tree.tk.call('raise',tree._w)

    def scroll_column(self,parent):
        canvas=tk.Canvas(parent,highlightthickness=0,bg='#eef2f7',width=390,height=360)
        scroll=ttk.Scrollbar(parent,orient='vertical',command=canvas.yview)
        scroll.pack(side='right',fill='y');canvas.pack(fill='both',expand=True)
        canvas.configure(yscrollcommand=scroll.set)
        inside=ttk.Frame(canvas)
        item=canvas.create_window((0,0),window=inside,anchor='nw')
        inside.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfigure(item,width=e.width))
        inside.scroll_canvas=canvas
        def wheel(event):
            if isinstance(event.widget,(ttk.Treeview,tk.Text,ttk.Combobox)):return
            widget=event.widget
            while widget is not None:
                if getattr(widget,'scroll_canvas',None) is canvas:
                    canvas.yview_scroll(-int(event.delta/120),'units');return
                widget=getattr(widget,'master',None)
        self.root.bind_all('<MouseWheel>',wheel,add='+')
        return inside

    def refresh_tasks(self):
        for item in self.tasks.get_children():
            self.tasks.delete(item)
        for i, key in enumerate(self.order, 1):
            cap = self.catalog[key]
            state = cap.display_state or ("可执行·待UI实测" if cap.can_execute else "仅可预览" if cap.can_preview else "未就绪")
            self.tasks.insert("", "end", iid=key, values=("☑" if key in self.selected else "☐", f"{i:02d} {cap.name}", state), tags=() if cap.can_execute else ("limited",))
        self.tasks.selection_set(self.current)

    def task_click(self, event):
        item = self.tasks.identify_row(event.y)
        if item and self.tasks.identify_column(event.x) == "#1":
            self.current = item
            self.toggle_task(item)
            self.show_task()
            return "break"

    def task_select(self, event=None):
        selected = self.tasks.selection()
        if selected and self.current != selected[0]:
            self.current = selected[0]
            self.show_task()
            self.schedule_save()

    def toggle_task(self, key):
        if key in self.selected:
            self.selected.remove(key)
        else:
            self.selected.add(key)
            cap = self.catalog[key]
            if cap.operation == "sweep":
                self.drafts[key].setdefault("max_sweeps", DEFAULT_SWEEP_REQUEST)
        self.refresh_tasks()
        self.show_task()
        self.render_plan()

    def select_ready(self):
        self.catalog = capabilities()
        for key, cap in self.catalog.items():
            if cap.can_execute and key not in self.selected:
                self.toggle_task(key)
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
            self.render_plan()

    def show_task(self):
        cap = self.catalog[self.current]
        sweep=cap.operation=='sweep'
        self.refill.configure(text='体力不足自动使用汉堡 · 全局每天最多20个' if sweep else
                              '体力不足仅取消并返回秘境' if cap.operation=='delegate' else '领取不适用补体力')
        self.refill_quantity.configure(text='按需逐个使用；跨任务、关卡、队列与重启累计。' if sweep else '本任务不使用汉堡、不购买资源。')
        self.ticket_count.configure(text='扫荡券不限量 · 所有关卡适用 · 不统计消耗' if sweep else '本任务不使用扫荡券。')
        self.scope_box.configure(text='旧券0、模块范围及补充关闭设置不再阻挡执行。' if sweep else
                                 '当日确认和本周期灰态记录跨重启保留；未决不重发。' if cap.operation=='delegate' else '灰态上限跳过；蓝态领取仍未开放。')
        if cap.operation == 'fate_sweep':
            self.refill.configure(text='命运之扉：耗尽每日免费挑战次数')
            self.refill_quantity.configure(text='体力弹框出现时按需逐个使用汉堡，共用每日20个上限；不购买、不增加次数。')
            self.ticket_count.configure(text='只读取加号前的免费次数；不统计扫荡券消耗。')
            self.scope_box.configure(text='非预期页面先返回世界地图/浮空城，再重新进入继续。')
        if cap.operation == 'arena_quick':
            self.refill.configure(text='竞技场：+3列快速战斗，直到门票不足')
            self.refill_quantity.configure(text='不购买门票、不补次数或资源。')
            self.ticket_count.configure(text='使用竞技场门票；不使用秘境扫荡券策略。')
            self.scope_box.configure(text='宝箱点击关闭后继续；门票不足返回世界地图/浮空城。')
        if cap.operation == 'world_event':
            self.refill.configure(text='世界地图事件：当前一屏扫荡一次')
            self.refill_quantity.configure(text='无可用按钮或资源不足时返回浮空城并记录未完成；不补充、不购买。')
            self.ticket_count.configure(text='不读取扫荡券库存，不统计券消耗。')
            self.scope_box.configure(text='优先森林巧遇；一屏找不到就任选可用扫荡，不上下滑动。')
        if cap.operation in DAILY_OPERATIONS:
            self.refill.configure(text=cap.action)
            self.refill_quantity.configure(text='固定步骤完成后返回世界地图或浮空城。')
            self.ticket_count.configure(text='友情券库存和消耗不读取、不核验。' if cap.operation == 'friendship_summon'
                                        else '按按钮流程领取；不清点逐项奖励。')
            self.scope_box.configure(text='三项独立启用；默认好友在召唤之前，可调整顺序。历史记录不阻挡新执行。')
        self.task_title.configure(text=cap.name)
        limits = [f'{cap.action} ｜ {cap.verification}',cap.refill_scope]
        if cap.operation == 'sweep':
            limits.append(self.count_limit_text(cap))
        if cap.blockers:
            limits.append('阻断：'+cap.blockers[0]+ ('（更多见验证记录）' if len(cap.blockers)>1 else ''))
        self.limit_label.configure(text="\n".join(limits))
        for widget in (self.operation_label, self.stage_tools, self.stages, self.stage_scroll, self.row_tools, self.stage_note):
            widget.pack_forget()
        self.editing_stage = True
        self.count_box.configure(to=cap.request_max_count)
        if cap.operation in DAILY_OPERATIONS:
            self.operation_label.configure(text=DAILY_HELP[cap.operation])
            self.operation_label.pack(anchor='w', pady=15)
        elif cap.operation == 'world_event':
            self.operation_label.configure(text='世界地图 → 事件列表，只检查当前一屏。\n优先森林巧遇，找不到则任选可用扫荡按钮。\n只扫荡一次；关闭奖励后返回浮空城。\n无可用按钮或资源不足也返回浮空城，记为未完成。')
            self.operation_label.pack(anchor='w', pady=15)
        elif cap.operation == 'arena_quick':
            self.operation_label.configure(text='普通竞技场 → 挑战+3列 → 快速战斗。\n关闭结算及宝箱后继续，门票不足即退出。\n无需配置对手、关卡或次数。')
            self.operation_label.pack(anchor='w', pady=15)
        elif cap.operation == 'fate_sweep':
            self.operation_label.configure(text='当前屏幕从左到右、从上到下；不滚动。\n勾选后扫荡，剩余1或2次照常执行，0次结束。\n不需要配置角色、关卡或次数；结束返回世界地图/浮空城。')
            self.operation_label.pack(anchor='w',pady=15)
        elif cap.operation != "sweep":
            self.operation_label.configure(text=("按钮未灰每日委托；变灰后本周期停止。\n下周一新周期恢复；体力不足仅取消返回。" if cap.action == '每日委托/灰态跳过' else
                                                 "检查委托状态；每日委托规则未启用。") if cap.operation == "delegate" else "检查领取状态；灰色上限则跳过。\n蓝色领取未开放，出现蓝态停止并说明。")
            self.operation_label.pack(anchor="w", pady=15)
        elif not cap.stages or cap.default_mode == 'fixed':
            text = (cap.default_stage.name + ' · 固定目标，无需添加关卡。' if cap.default_stage else
                    '不指定关卡，以本项实际钥匙挑战次数为依据。')
            self.operation_label.configure(text=text)
            self.operation_label.pack(anchor="w", pady=8)
            self.row_tools.pack(fill="x", pady=8)
            self.count.set(str(self.drafts[self.current].get("max_sweeps", DEFAULT_SWEEP_REQUEST)))
            for child in self.row_tools.winfo_children()[2:]:
                child.pack_forget()
        else:
            for child in self.row_tools.winfo_children():
                child.pack(side="left", padx=3)
            self.stage_box.configure(values=[self.stage_label(s) for s in cap.stages])
            self.stage_choice.set(self.stage_label(cap.stages[0]))
            self.stage_tools.pack(fill="x", pady=(0, 8))
            self.stages.pack(fill="both", expand=True)
            self.stage_scroll.pack(fill='x')
            self.row_tools.pack(fill="x", pady=8)
            self.stage_note.pack(fill="x")
            self.render_stages()
            if not self.drafts[self.current]['stages']:
                self.operation_label.configure(text='进入后当前关卡 · Lv75（进入后确定）\n不点击换关；添加关卡后只执行显式行。')
                self.operation_label.pack(anchor='w', before=self.stage_tools, pady=8)
                self.count.set(str(self.drafts[self.current].get('max_sweeps', DEFAULT_SWEEP_REQUEST)))
                for child in self.row_tools.winfo_children()[2:]:
                    child.pack_forget()
        self.editing_stage = False

    def count_limit_text(self, cap, stage=None):
        safe = min(cap.max_count, stage.max_count) if stage else cap.max_count
        if cap.task_id == 'MOD-01-07':
            return '新建请求默认3次；本项每日奖励仅1次，验证1→0即结束，其余为请求上限余量。'
        if safe < DEFAULT_SWEEP_REQUEST:
            return f'新建请求默认3次；当前路径最多{safe}次。奖励仍有时显示限制与余量，不自动追加。'
        return '新建请求默认3次；按开始奖励确定本批次数，整批结束再检测；奖励0跳过。'

    def stage_label(self, stage):
        scope='日常UI待验｜' if '日常非零UI待验' in stage.verification else ''
        return scope + stage.name + (f" · Lv{stage.level}" if stage.level else " · 等级未验证") + ' · ' + stage.action

    def render_stages(self, select=None):
        for item in self.stages.get_children():
            self.stages.delete(item)
        cap = self.catalog[self.current]
        by_key = {s.key: s for s in cap.stages}
        for i, row in enumerate(self.drafts[self.current]["stages"]):
            stage = by_key.get(row["stage_key"])
            self.stages.insert("", "end", iid=str(i), values=(stage.name if stage else row["stage_key"], row["max_sweeps"],
                               f"Lv{stage.level}" if stage and stage.level else "待验证", stage.cost if stage and stage.cost is not None else "未知",
                               (stage.action+' / '+stage.verification) if stage else '目录已移除'))
        children = self.stages.get_children()
        if children:
            self.stages.selection_set(str(min(select if select is not None else 0, len(children) - 1)))
            self.stage_select()
        else:
            self.stage_note.configure(text="使用上方目录添加目标。次数是上限，奖励用完后保留未执行余量。")

    def add_stage(self):
        cap = self.catalog[self.current]
        if cap.default_mode == "fixed":
            raise ValueError("固定等级目标无需添加关卡")
        stage = next((s for s in cap.stages if self.stage_label(s) == self.stage_choice.get()), None)
        if stage is None:
            raise ValueError("请选择目录中的关卡")
        rows = self.drafts[self.current]["stages"]
        if any(r["stage_key"] == stage.key for r in rows):
            raise ValueError("该关卡已添加，请直接修改次数")
        rows.append(dict(stage_key=stage.key, max_sweeps=DEFAULT_SWEEP_REQUEST))
        self.show_task()
        self.render_stages(len(rows) - 1)
        self.render_plan()

    def stage_select(self, event=None):
        selected = self.stages.selection()
        rows = self.drafts[self.current]["stages"]
        if not selected or int(selected[0]) >= len(rows):
            return
        row = rows[int(selected[0])]
        self.editing_stage = True
        self.count.set(str(row["max_sweeps"]))
        self.editing_stage = False
        stage = next((s for s in self.catalog[self.current].stages if s.key == row["stage_key"]), None)
        self.stage_note.configure(text=(f'{stage.action} / {stage.verification}；'+self.count_limit_text(self.catalog[self.current],stage) if stage else "目录项已移除") + "\n奖励0跳过；补体力遵循下方开关与模块支持。")

    def choice_changed(self,event=None):
        cap=self.catalog[self.current]
        stage=next((s for s in cap.stages if self.stage_label(s)==self.stage_choice.get()),None)
        if stage:
            self.stage_note.configure(text=f'{stage.verification}；单次体力{stage.cost if stage.cost is not None else "未知"}。\n{self.count_limit_text(cap,stage)}\n{stage.note}')

    def refresh_capabilities(self):
        self.catalog=capabilities()
        self.refresh_tasks();self.show_task();self.render_plan()
        self.log('能力已离线刷新；没有连接设备。')

    def detail_window(self,title,text,paths=()):
        window=tk.Toplevel(self.root)
        window.title(title);window.geometry('940x640');window.minsize(650,440)
        frame=ttk.Frame(window,padding=12);frame.pack(fill='both',expand=True)
        body=tk.Text(frame,wrap='word',font=('Microsoft YaHei UI',10),height=15)
        scroll=ttk.Scrollbar(frame,command=body.yview);scroll.pack(side='right',fill='y')
        body.configure(yscrollcommand=scroll.set);body.pack(fill='both',expand=True)
        body.insert('end',text);body.configure(state='disabled')
        choices=list(dict.fromkeys(str(p) for p in paths))
        path_choice=tk.StringVar(value=choices[0] if choices else '')
        ttk.Combobox(window,textvariable=path_choice,values=choices,state='readonly').pack(fill='x',padx=12,pady=5)
        def open_source():
            path=Path(path_choice.get())
            if not path.is_file() and not path.is_dir():raise ValueError('原记录已不存在：'+str(path))
            os.startfile(str(path))
        controls=ttk.Frame(window,padding=10);controls.pack(fill='x')
        self.button(controls,'打开所选原始记录',open_source).pack(side='left')
        self.button(controls,'收起',window.destroy).pack(side='right')
        return window

    def show_evidence(self):
        cap=self.catalog[self.current]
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
        cap = self.catalog[self.current]
        if cap.operation != "sweep":
            return
        if cap.stages and cap.default_mode != "fixed" and self.drafts[self.current]["stages"]:
            selected = self.stages.selection()
            if not selected:
                return
            i = int(selected[0])
            rows = self.drafts[self.current]["stages"]
            if i >= len(rows):
                return
            rows[i]["max_sweeps"] = number(self.count.get())
            self.stages.set(selected[0], "count", self.count.get())
        else:
            self.drafts[self.current]["max_sweeps"] = number(self.count.get())
        self.render_plan()

    def move_stage(self, delta):
        selected = self.stages.selection()
        if not selected:
            return
        i, rows = int(selected[0]), self.drafts[self.current]["stages"]
        j = i + delta
        if 0 <= j < len(rows):
            rows[i], rows[j] = rows[j], rows[i]
            self.render_stages(j)
            self.render_plan()

    def remove_stage(self):
        selected = self.stages.selection()
        if selected:
            del self.drafts[self.current]["stages"][int(selected[0])]
            self.show_task()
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
        (self.window_target if windows else self.devices).pack(side="left", padx=3)
        self.adb_button.configure(state="disabled" if windows else "normal")
        self.refresh_button.configure(text="查找游戏窗口" if windows else "刷新设备")
        self.target_hint.configure(text="启动时重新查找游戏客户区" if windows else "基础720×1280 / DPI320；游戏1280×720")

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
        return dict(version=1, client="windows" if self.is_windows() else "android",
                    android_address=self.device.get(), name=self.name.get(), current=self.current, tasks=tasks)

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
        self.state.set("已恢复上次配置")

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
            if self.preserve_unreadable_state and self.state_path.exists():
                backup = self.state_path.with_name(f"{self.state_path.stem}-unreadable-{uuid4().hex}.json")
                shutil.copyfile(self.state_path, backup)
                self.preserve_unreadable_state = False
                self.log(f"已保留读取失败的上次配置：{backup}")
            atomic_json(self.state_path, value)
        except OSError as error:
            self.state.set(f"自动保存失败：{error}")
            self.log(self.state.get())
            return
        self.last_saved = value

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

    def render_plan(self):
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
        self.validation.configure(text=self.migration_note+"配置已更新，需重新检查。运行中编辑仅影响下次。")
        self.schedule_save()

    def check(self, mode="execute"):
        self.selected_device()
        self.catalog = capabilities()
        self.refresh_tasks()
        self.show_task()
        plan = parse_plan(self.value(), self.catalog)
        try:
            validate_mode(plan, self.catalog, mode)
        except PlanError as error:
            self.validation.configure(text=f"结构有效；{len(error.issues)}项执行限制。详细原因见日志。")
            self.log("离线检查：\n" + str(error))
            raise
        self.validation.configure(text="离线检查通过。设备、出口和真实奖励将于开始时核验。")
        self.log("离线检查通过；没有连接设备或提交游戏输入。")
        for limit in estimate(plan,self.catalog)['execution_limits']:
            if limit['path_limited']:
                self.log(f"{self.catalog[limit['task_id']].name}：请求{limit['requested']}次，当前安全路径最多{limit['safe_sweep_limit']}次；剩余每日奖励将如实保留，不追加未知消费。")
        return plan

    def save(self, save_as=False):
        self.selected_device()
        plan = parse_plan(self.value(), self.catalog, allow_empty=True)
        path = None if save_as else self.preset_path
        if path is None:
            (ROOT / "configs/ui").mkdir(parents=True, exist_ok=True)
            chosen = filedialog.asksaveasfilename(parent=self.root, initialdir=ROOT / "configs/ui", initialfile="本次秘境.json",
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
        self.log(f"预设已保存：{path}；未连接设备。")

    def load(self, chosen=None):
        if chosen is None:
            chosen = filedialog.askopenfilename(parent=self.root, initialdir=ROOT / "configs/ui", filetypes=[("任务预设", "*.json")])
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
        self.auto_refill.set(True)
        self.hamburgers_per_refill.set('1')
        self.selected = {t.task_id for t in plan.tasks}
        self.order = [t.task_id for t in plan.tasks] + [key for key in catalog if key not in self.selected]
        self.drafts = {key: dict(task_id=key, operation=cap.operation, stages=[]) for key, cap in catalog.items()}
        for task in plan.to_dict()["tasks"]:
            self.drafts[task["task_id"]] = dict(task, stages=task.get("stages", []))
        self.current = self.order[0]
        self.readonly_preset = Path(chosen).resolve() if notes else None
        self.preset_path = None if notes else Path(chosen)
        self.migration_note = ''.join(notes) + limit_note + '当前资源规则：券不限且所有扫荡关卡适用；汉堡自动、全局每日20。旧资源限制不再执行。'
        if self.migration_note:
            self.log(self.migration_note)
        self.refresh_tasks()
        self.show_task()
        self.render_plan()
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
        if self.state_path is None or not self.state_path.is_file() or read_json(self.state_path) != current:
            raise RuntimeError("当前配置尚未保存，无法交给管理员窗口。请检查上次配置文件。")
        action = {"execute": "执行", "preview": "设备预览", "connect": "连接检查"}[mode]
        self.state.set("游戏以管理员身份运行，正在请求 Windows 打开同权限助手。")
        self.root.update_idletasks()
        if launch_elevated_ui(ROOT, self.root.winfo_id(), configuration_digest(current)):
            self.state.set(f"已请求打开管理员助手，请在新窗口重新点击“{action}”。")
            self.log(self.state.get())
            self.root.iconify()
        else:
            self.state.set("已取消管理员权限请求，配置已保存，队列尚未开始。")
            self.log(self.state.get())
        return True

    def start(self, mode):
        if self.discovering:
            raise RuntimeError("设备刷新中，请稍后启动")
        self.check(mode)
        if self.handoff_windows_permission(mode):
            return
        output = self.worker.start(self.value(), mode)
        self.state.set(("执行中" if mode == "execute" else "设备预览中（不消费）") + " · 本次计划已冻结")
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
        for widget in (self.start_button, self.preview_button, self.refresh_button, self.adb_button, self.connect_button):
            widget.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")
        self.client_box.configure(state="disabled" if running else "readonly")
        if self.is_windows():
            self.adb_button.configure(state="disabled")

    def choose_adb(self):
        path = filedialog.askopenfilename(parent=self.root, title="选择雷电模拟器目录中的 adb.exe",
                                          filetypes=[("Android Debug Bridge", "adb.exe")])
        if path:
            config_path = ROOT / "config.json"
            config = read_config()
            config["adb_path"] = path
            atomic_json(config_path, config)
            self.refresh_devices()

    def connection_check(self):
        if self.discovering:
            raise RuntimeError("设备刷新中")
        device = self.selected_device()
        if self.handoff_windows_permission('connect'):
            return
        self.worker.start_check(device)
        self.state.set("连接检查中 · 查询环境与截图，不导航")
        self.busy(True)

    def refresh_devices(self):
        if self.worker.running or self.discovering:
            raise RuntimeError("已有设备操作进行中")
        self.discovering = True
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
                    for row in result.get("rows", []):
                        self.add_result(row)
                    self.state.set(queue_result_text(result))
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
                            if not addresses:
                                self.state.set("未发现设备。请启动雷电，或选择模拟器目录中的 adb.exe。")
                        self.log("MaaFramework发现设备：" + json.dumps(event["devices"], ensure_ascii=False))
                    else:
                        self.log("设备刷新失败：" + event["reason"])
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
        self.root.after(100, self.poll)

    def result_reason(self, row):
        reason = row.get('reason')
        text = REASONS.get(reason, reason or '')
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
