"""Serial worker, immutable snapshots, durable events and cooperative stop."""
import threading
import time
from dataclasses import replace
from uuid import uuid4

from .catalog import capabilities, catalog_fingerprint, DAILY_ACTIONS
from .resources import refill_rows, row_resources, historical_records
from .plan import PlanError, parse_plan, validate_mode, fingerprint, estimate, execution_count
from .results import normalize, not_run
from .storage import ROOT, atomic_json, append_event, now
from shared.resource_rules import RULES


class QueueWorker:
    def __init__(self, *, root=ROOT, catalog_provider=None, session_factory=None, adapter=None, on_event=None):
        self.root = root
        self.catalog_provider = catalog_provider or (lambda: capabilities(root))
        self.session_factory, self.adapter = session_factory, adapter
        self.on_event = on_event or (lambda event: None)
        self.stop_event = threading.Event()
        self.start_lock = threading.Lock()
        self.session_lock = threading.Lock()
        self.session = None
        self.thread = None
        self.output = None
        self.result = None
        self.running = False

    def emit(self, event, **data):
        row = append_event(self.output / "events.jsonl", event, **data)
        self.on_event(row)

    def start(self, value, mode, *, preview_only=(), close_windows=False):
        with self.start_lock:
            if self.running:
                raise RuntimeError("已有任务运行中；请等待停止和记录保存完成")
            catalog = self.catalog_provider()
            plan = parse_plan(value, catalog)
            validate_mode(plan, catalog, mode)
            # These overrides belong to this run only. Never edit the user's preset.
            preview_only = frozenset(preview_only)
            if preview_only:
                if not preview_only.issubset(t.task_id for t in plan.tasks):
                    raise PlanError(['本次核验项目与所选任务不一致'])
                validate_mode(replace(plan, tasks=tuple(t for t in plan.tasks if t.task_id in preview_only)),
                              catalog, 'preview')
            self.stop_event.clear()
            self.result = None
            self.output = self.root / "runs/ui" / (now()[:19].replace(":", "").replace("-", "").replace("T", "-") + "-" + uuid4().hex[:12])
            self.output.mkdir(parents=True, exist_ok=False)
            snapshot = dict(run_id=self.output.name, mode=mode, created_at=now(), plan=plan.to_dict(),
                            effective_resource_policy=RULES.to_dict(),
                            sweep_policy=dict(reward_check_mode='batch',reward_reads='start_and_end',
                                              verify_stamina_delta=False,refill_trigger='observed_hamburger_menu'),
                            plan_hash=fingerprint(plan), resources=estimate(plan, catalog,effective=True),
                            capabilities={k: catalog[k].to_dict() for k in (t.task_id for t in plan.tasks)})
            self.capability_hash = catalog_fingerprint(catalog, plan.tasks)
            snapshot['capability_hash'] = self.capability_hash
            if preview_only:
                snapshot['preview_only'] = [t.task_id for t in plan.tasks if t.task_id in preview_only]
            if close_windows:
                snapshot['close_windows_if_launched'] = True
            if any(t.task_id=='MOD-07' for t in plan.tasks):
                snapshot['module_policies'] = {'MOD-07': dict(goal='free_challenges_zero',
                    reward_reads='each_menu',order='row_major_single_screen',scroll=False,
                    refill=mode == 'execute' and 'MOD-07' not in preview_only and RULES.auto_refill,
                    refill_trigger='observed_hamburger_menu_after_sweep',
                    hamburgers_per_refill=RULES.hamburgers_per_refill,
                    hamburger_daily_limit=RULES.hamburger_daily_limit,timezone=RULES.timezone,
                    purchases=False,refill_resume='reread_current_menu',
                    normal_exits=['world','home'],unexpected_page='return_main_and_resume')}
            # Saved before the worker can connect, navigate or reserve anything.
            if any(t.task_id == 'MOD-05' for t in plan.tasks):
                snapshot.setdefault('module_policies', {})['MOD-05'] = dict(
                    goal='insufficient_arena_tickets', target='+3', action='quick_battle',
                    chest='dismiss_and_continue', purchases=False, refill=False,
                    normal_exits=['world', 'home'], unknown_result='fail_row_then_recover_navigation')
            if any(t.task_id == 'MOD-02' for t in plan.tasks):
                snapshot.setdefault('module_policies', {})['MOD-02'] = dict(
                    goal='one_world_event', preferred_event='森林巧遇', search='current_screen',
                    scroll=False, fallback='any_visible_sweep_button', max_sweeps=1,
                    purchases=False, refill=False, normal_exits=['home'],
                    no_button_or_resources='return_home_incomplete',
                    unknown_result='fail_row_then_recover_navigation_without_repeating_sweep')
            for task in plan.tasks:
                if task.task_id in DAILY_ACTIONS:
                    snapshot.setdefault('module_policies', {})[task.task_id] = dict(
                        goal='configured_actions_and_return', action=DAILY_ACTIONS[task.task_id][2],
                        resource_tracking=False, purchases=False, refill=False,
                        normal_exits=['world', 'home'], historical_execution_lock=False,
                        unknown_result='fail_row_then_recover_navigation_without_repeating_input')
            atomic_json(self.output / "plan.json", snapshot)
            self.running = True
            self.thread = threading.Thread(target=self._run, args=(plan, mode, preview_only, close_windows),
                                           daemon=False, name="UI-01-worker")
            self.thread.start()
            return self.output

    def request_stop(self):
        # Session request_stop sets the same flag under the dispatch gate lock.
        with self.session_lock:
            if self.session is not None:
                self.session.request_stop()
            else:
                self.stop_event.set()

    def _run(self, plan, mode, preview_only=frozenset(), close_windows=False):
        entries = [(task, row) for task in plan.tasks for row in (task.stages or (None,))]
        results, started = [], now()
        status, reason = "completed", "plan_finished"
        active = None
        android_report = None
        windows_report = None
        ticket_budget = None
        refill_start, ticket_start = 0, 0
        try:
            self.emit("started", mode=mode, run_id=self.output.name, tasks=len(plan.tasks))
            catalog = self.catalog_provider()
            # Re-read current gates, assets and original journals on every start.
            validate_mode(plan, catalog, mode)
            if catalog_fingerprint(catalog,plan.tasks) != self.capability_hash:
                raise RuntimeError('能力或证据已变化，请重新检查计划')
            if self.adapter is None:
                from .adapters import ModuleAdapter
                self.adapter = ModuleAdapter(self.root)
            for task in plan.tasks:
                self.adapter.preflight(task, 'preview' if task.task_id in preview_only else mode)
            if self.stop_event.is_set():
                raise KeyboardInterrupt("user_stopped_before_connection")
            if self.session_factory is None:
                from .session import MaaSession
                self.session_factory = MaaSession
            session = self.session_factory(plan.device_id, self.output / "connection", self.stop_event, self.emit)
            if mode == 'execute' and plan.device_id == 'windows:Langrisser':
                enable = getattr(session, 'enable_windows_startup', None)
                if enable is not None:
                    windows_report = enable()
            elif mode == 'execute':
                enable = getattr(session, 'enable_android_startup', None)
                if enable is not None:
                    android_report = enable()
            with self.session_lock:
                self.session = session
            with session:
                prepare_input = getattr(session, 'prepare_queue_input', None)
                if prepare_input is not None:
                    prepare_input()
                refill=None
                from shared.tickets import UnlimitedTickets
                ticket_budget=UnlimitedTickets()
                if mode=='execute':
                    from shared.refill import QueueRefill
                    refill=QueueRefill(getattr(session,'nav',None),RULES,self.output.name,fingerprint(plan),self.root)
                previous_task, previous_reward = None, None
                for index, (task, row) in enumerate(entries):
                    if self.stop_event.is_set():
                        raise KeyboardInterrupt("user_stopped")
                    # Refresh code/assets; historical journals are diagnostics.
                    fresh = self.catalog_provider()
                    validate_mode(plan, fresh, mode)
                    if catalog_fingerprint(fresh,plan.tasks) != self.capability_hash:
                        raise RuntimeError('能力或证据已变化，停止后续输入，请重新检查')
                    refill_start, ticket_start = len(refill_rows(self.root)), len(ticket_budget.entries)
                    active = (task, row)
                    row_start = time.monotonic()
                    row_mode = 'preview' if task.task_id in preview_only else mode
                    output = self.output / f"{index + 1:02d}-{task.task_id}"
                    self.emit("row_started", task_id=task.task_id, stage_key=row.stage_key if row else None,
                              requested=row.max_sweeps if row else task.max_sweeps, row=index + 1, rows=len(entries))
                    atomic_json(self.output / "active-row.json", dict(task_id=task.task_id,
                                row=row.__dict__ if row else None, max_sweeps=task.max_sweeps,
                                run_id=self.output.name, plan_hash=fingerprint(plan),
                                safe_sweep_limit=execution_count(task,row,fresh[task.task_id]), started_at=now()))
                    def bound_target(binding):
                        atomic_json(self.output / 'active-target.json', binding)
                        self.emit('target_bound', binding=binding)
                    context = dict(on_target_bound=bound_target, mode=row_mode, run_id=self.output.name, plan_hash=fingerprint(plan),
                                   windows_client=plan.device_id=='windows:Langrisser',
                                   previous_reward=previous_reward if previous_task == task.task_id else None,
                                   refill=refill if row_mode == 'execute' else None,
                                   reward_check_mode='batch' if task.operation=='sweep' else None,
                                   ticket_budget=ticket_budget)
                    try:
                        raw = self.adapter.run_row(task, row, session, output, context)
                    except Exception as error:
                        # A row exception is not a queue failure. Keep its
                        # unknown consumption evidence, then inspect the UI.
                        failure_path = output / 'adapter-failure.json'
                        if hasattr(getattr(session, 'nav', None), 'save_failure'):
                            session.nav.save_failure(str(error))
                        raw = dict(task_id=task.task_id, status='failed', reason=f'{type(error).__name__}: {error}',
                                   final_state='unknown', sweeps=None, consumption_input_attempts=None,
                                   observed_at=now(), original_result=str(failure_path), evidence=str(output))
                        atomic_json(failure_path,raw)
                    raw['resources'] = row_resources(self.root, refill_start, ticket_budget, ticket_start,
                                                     raw, run_id=self.output.name)
                    normalized = normalize(raw, task, row, row_mode)
                    normalized['mode'] = row_mode
                    results.append(normalized)
                    active = None
                    atomic_json(self.output / 'progress.json',results)
                    if self.stop_event.is_set():
                        raise KeyboardInterrupt('user_stopped')
                    if not normalized['can_continue']:
                        self.emit('row_recovery_started', task_id=task.task_id, reason=normalized['reason'])
                        recovery_output = self.output / f'{index + 1:02d}-{task.task_id}-recovery'
                        try:
                            recovery = session.recover_to_list(task.task_id,recovery_output)
                        except Exception as error:
                            recovery = dict(status='failed', reason=f'{type(error).__name__}: {error}',
                                            final_state='unknown', observed_at=now(), evidence=str(recovery_output))
                            atomic_json(recovery_output / 'recovery.json',recovery)
                        normalized['recovery'] = recovery
                        normalized['module_final_state'] = normalized['final_state']
                        if recovery.get('status') == 'recovered' and recovery.get('final_state') == 'secret':
                            normalized.update(can_continue=True, final_state='secret', observed_at=recovery['observed_at'])
                        normalized['evidence_links'].append(str(recovery_output))
                        self.emit('row_recovery_finished',task_id=task.task_id,recovery=recovery)
                    normalized['elapsed_seconds'] = round(time.monotonic() - row_start, 3)
                    atomic_json(self.output / "progress.json", results)
                    self.emit("row_finished", result=normalized)
                    previous_task, previous_reward = task.task_id, raw.get("reward_after")
                    if 'recovery' in normalized:
                        # A failed row's old reward is not a boundary for the
                        # next row (including another stage of the same task).
                        previous_task, previous_reward = None, None
                    if self.stop_event.is_set():
                        raise KeyboardInterrupt("user_stopped")
                    if not normalized["can_continue"]:
                        status, reason = normalized["status"], normalized["reason"] or "exit_or_result_not_verified"
                        break
                if android_report is not None or (windows_report is not None and close_windows):
                    session.queue_drained = (status == 'completed' and len(results) == len(entries)
                                             and not any(r.get('outcome_uncertain') for r in results))
                if close_windows and windows_report is not None and session.queue_drained and windows_report['launched']:
                    session.finish_windows_queue()
                if status == 'completed' and any('recovery' in r for r in results):
                    status,reason='completed_with_errors','row_failures'
                if status == "completed" and any(r["not_executed"] for r in results if r["task_id"] not in preview_only):
                    status, reason = "completed_with_remainder", "unexecuted_remainder"
                if mode == "preview" and status in ("completed", "completed_with_remainder"):
                    status, reason = "previewed", "no_consumption"
        except KeyboardInterrupt as error:
            status, reason = "stopped", str(error) or "user_stopped"
        except BaseException as error:
            status, reason = "failed", f"{type(error).__name__}: {error}"
        finally:
            if active is not None:
                task, row = active
                # Exception outside a module result: input outcome is unknown,
                # never fabricate zero. Module journals retain their reservation.
                failure_path = output / "adapter-failure.json"
                atomic_json(failure_path, dict(task_id=task.task_id, status=status, reason=reason,
                            final_state="unknown", sweeps=None, input_attempts=None, observed_at=now(),
                            note="适配器未返回模块结果；请核对原模块账本及本目录证据，不自动重试"))
                results.append(dict(not_run(task, row, reason), status=status, verified=None,
                                    not_executed=None, input_attempts=None, outcome_uncertain=True,
                                    final_state="unknown", raw_result=str(failure_path),
                                    resources=row_resources(self.root, refill_start, ticket_budget, ticket_start,
                                                            run_id=self.output.name)))
            for task, row in entries[len(results):]:
                results.append(not_run(task, row, "queue_stopped: " + reason))
            self.result = dict(run_id=self.output.name, mode=mode, status=status, reason=reason,
                               started_at=started, ended_at=now(), rows=results,
                               final_state=next((r["final_state"] for r in reversed(results)
                                                 if r["status"] != "not_executed"), "not_observed"),
                               evidence=str(self.output))
            if android_report is not None:
                self.result['android'] = android_report
            if windows_report is not None:
                self.result['windows'] = windows_report
            self.result['ticket_budget'] = ticket_budget.snapshot() if ticket_budget else None
            from .resources import refill_daily_status
            self.result['hamburger_daily_status']=refill_daily_status(self.root)
            self.result['historical_unknown'] = historical_records(self.root)
            try:
                atomic_json(self.output / "result.json", self.result)
                self.emit("finished", result=self.result)
            finally:
                with self.session_lock:
                    self.session = None
                with self.start_lock:
                    self.running = False

    def start_check(self, device_id):
        """Connection/environment/screenshot only; no navigation or consumption."""
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError("请先选择设备")
        with self.start_lock:
            if self.running:
                raise RuntimeError("已有设备操作运行中")
            self.stop_event.clear()
            self.result = None
            self.output = self.root / "runs/ui" / ("check-" + uuid4().hex)
            self.output.mkdir(parents=True, exist_ok=False)
            atomic_json(self.output / "plan.json", dict(mode="connection_check", device_id=device_id, created_at=now()))
            self.running = True
            self.thread = threading.Thread(target=self._check, args=(device_id,), daemon=False)
            self.thread.start()
            return self.output

    def _check(self, device_id):
        result = dict(mode="connection_check", status="failed", reason=None, final_state="unknown", rows=[], started_at=now())
        try:
            if self.session_factory is None:
                from .session import MaaSession
                self.session_factory = MaaSession
            session = self.session_factory(device_id, self.output / "connection", self.stop_event, self.emit)
            with self.session_lock:
                self.session = session
            with session:
                image = session.nav.capture("connection-check")
                result.update(status="inspected", reason="no_game_input", final_state=session.nav.recognize(image), observed_at=now())
        except KeyboardInterrupt:
            result.update(status="stopped", reason="user_stopped")
        except BaseException as error:
            result["reason"] = str(error)
        finally:
            result.update(ended_at=now(), evidence=str(self.output))
            self.result = result
            try:
                atomic_json(self.output / "result.json", result)
                self.emit("finished", result=result)
            finally:
                with self.session_lock:
                    self.session = None
                with self.start_lock:
                    self.running = False
