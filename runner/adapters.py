"""Direct module integration using a shared Navigator. No CLI or sampler calls."""
from importlib import import_module
from dataclasses import asdict, replace

from .storage import ROOT, atomic_json, read_json, now
from .audit import ledger_blocks
from .profiles import stage_profile, fixed_profile
from .targets import stage_options, FIXED
from .refill import attach_refill
from .plan import execution_count
from .catalog import DAILY_ACTIONS, secret_capability


class ModuleAdapter:
    def __init__(self, root=ROOT):
        self.root = root

    def profile(self, task_id):
        return read_json(self.root / "modules" / task_id.lower().replace("-", "_") / "profile.json")

    def preflight(self, task, mode):
        """Actual module profile checks, before opening the device session."""
        if task.task_id in DAILY_ACTIONS:
            from modules.daily_actions.maa_port import validate_profile
            if (task.operation != DAILY_ACTIONS[task.task_id][1] or task.stages
                    or task.max_sweeps is not None or task.target_mode is not None
                    or mode not in ('execute', 'preview')):
                raise RuntimeError('daily_actions_plan_mismatch')
            validate_profile(self.profile(task.task_id), self.root)
            return
        if task.task_id == 'MOD-02':
            from modules.mod_02.maa_port import validate_profile
            if (task.operation != 'world_event' or task.stages or task.max_sweeps is not None
                    or task.target_mode is not None or mode not in ('execute', 'preview')):
                raise RuntimeError('world_event_plan_mismatch')
            validate_profile(self.profile(task.task_id), self.root)
            return
        if task.task_id == 'MOD-05':
            from modules.mod_05.maa_port import validate_profile
            if task.operation != 'arena_quick' or task.stages or task.max_sweeps is not None or task.target_mode is not None:
                raise RuntimeError('arena_plan_mismatch')
            validate_profile(self.profile(task.task_id), self.root)
            return
        if task.task_id == 'MOD-07':
            from modules.mod_07.maa_port import validate_profile
            if task.operation != 'fate_sweep' or task.stages or task.max_sweeps is not None:
                raise RuntimeError('fate_plan_mismatch')
            validate_profile(self.profile(task.task_id),self.root)
            return
        number = int(task.task_id[-2:])
        profile = self.profile(task.task_id)
        if task.target_mode == "fixed":
            profile = fixed_profile(profile)
        if task.stages and number in (2, 3, 7):
            for row in task.stages:
                candidate = stage_profile(profile, row.stage_key)
                if number == 2:
                    from modules.mod_01_02.maa_port import MaaTrainingPort
                    MaaTrainingPort(None, candidate, None).validate_rules(False)
                elif number == 3:
                    from modules.mod_01_03.maa_port import validate_profile
                    validate_profile(candidate, mode == 'execute')
                else:
                    from modules.mod_01_07.maa_port import validate_profile
                    validate_profile(candidate,mode)
            if number == 7:
                return
        module = import_module(f"modules.mod_01_{number:02d}.maa_port") if number != 8 else None
        if number == 1:
            port = module.MaaGymPort.__new__(module.MaaGymPort)
            port.profile = profile
            port.validate_profile()
        elif number == 2:
            module.MaaTrainingPort(None, profile, None).validate_rules(False)
            if mode == "execute" and not profile.get("consume_ready"):
                raise RuntimeError("training_consumption_not_ready")
        elif number in (3, 4):
            module.validate_profile(profile, mode == "execute")
        elif number == 5:
            module.validate_profile(profile, consuming=mode == 'execute')
        elif number in (6, 7, 9):
            module.validate_profile(profile, mode)
        elif number == 8:
            from modules.mod_01_08.maa_port import MaaPathPort
            from modules.mod_01_08.engine import Policy
            cap = secret_capability(self.root, task.task_id)
            for row in task.stages:
                MaaPathPort(None,profile,'preflight').preflight(Policy(stage=None if task.target_mode=='current' else row.stage_key,
                    max_sweeps=execution_count(task,row,cap),mode=mode,target_mode=task.target_mode or 'explicit'))

    def run_row(self, task, row, session, output, context):
        if task.task_id in DAILY_ACTIONS:
            from modules.daily_actions.engine import DailyActionsEngine
            from modules.daily_actions.maa_port import MaaDailyActionsPort
            self.preflight(task, context['mode'])
            session.set_output(output)
            result = DailyActionsEngine(MaaDailyActionsPort(session.nav, self.profile(task.task_id)),
                                        task.task_id, context['mode']).run()
            result.update(observed_at=now(), ui_mode=context['mode'], evidence=str(output),
                          original_result=str(output/'result.json'))
            if result['status'] in ('failed', 'stopped'):
                session.nav.save_failure(result['reason'])
            session.nav.evidence_store.flush()
            atomic_json(output/'result.json', result)
            return result
        if task.task_id == 'MOD-02':
            from modules.mod_02.engine import WorldEventRunner
            from modules.mod_02.maa_port import MaaWorldEventPort
            self.preflight(task, context['mode'])
            session.set_output(output)
            result = asdict(WorldEventRunner(MaaWorldEventPort(session.nav, self.profile(task.task_id)),
                                            mode=context['mode']).run())
            attempts, completed = result['input_attempts'], result['completed']
            rejected = result['resource_insufficient'] and attempts == 1 and completed == 0
            basis = ('world_event_reward_page' if completed == 1 else
                     'world_event_resource_notice' if rejected else
                     'world_event_empty_notice' if result['reason'] == 'empty_event_notice' else
                     'world_event_no_sweep_button' if result['reason'] == 'no_sweep_button' else None)
            result.update(task_id=task.task_id, sweeps=completed, consumption_input_attempts=attempts,
                          actual_stage=result['target'], verification_basis=basis,
                          outcome_uncertain=attempts > completed and not rejected,
                          observed_at=now(), ui_mode=context['mode'], evidence=str(output),
                          original_result=str(output/'result.json'))
            if result['status'] in ('failed', 'stopped'):
                session.nav.save_failure(result['reason'])
            session.nav.evidence_store.flush()
            atomic_json(output/'result.json', result)
            return result
        if task.task_id == 'MOD-05':
            from modules.mod_05.engine import ArenaEngine
            from modules.mod_05.maa_port import MaaArenaPort
            self.preflight(task, context['mode'])
            session.set_output(output)
            result = ArenaEngine(MaaArenaPort(session.nav, self.profile(task.task_id)), context['mode']).run()
            result.update(observed_at=now(), ui_mode=context['mode'], evidence=str(output), original_result=str(output/'result.json'))
            if result['status'] in ('failed', 'stopped'):
                session.nav.save_failure(result['reason'])
            session.nav.evidence_store.flush()
            atomic_json(output/'result.json', result)
            return result
        if task.task_id == 'MOD-07':
            from modules.mod_07.engine import FateEngine
            from modules.mod_07.maa_port import MaaFatePort
            self.preflight(task,context['mode'])
            session.set_output(output)
            profile = self.profile(task.task_id)
            # Only an observed stamina rejection can explain an unchanged
            # counter safely. Never repeat a sweep with an unknown outcome.
            result = FateEngine(MaaFatePort(session.nav,profile,refill=context.get('refill')),
                                context['mode'],profile['max_recoveries'],unresolved_stops=True).run()
            result.update(observed_at=now(),ui_mode=context['mode'],evidence=str(output),original_result=str(output/'result.json'))
            if result['status'] in ('failed','stopped'):
                session.nav.save_failure(result['reason'])
            session.nav.evidence_store.flush()
            atomic_json(output/'result.json',result)
            return result
        n = int(task.task_id[-2:])
        execute = context["mode"] == "execute"
        capability=secret_capability(self.root, task.task_id)
        safe_count = execution_count(task,row,capability)
        # The new law reentry path belongs to the reward-boundary UI batch
        # adapter. The historical per-sweep engine still has no direct repeat.
        if n == 8 and type(safe_count) is int and context.get('reward_check_mode') != 'batch':
            safe_count = min(safe_count,1)
        safe_row = replace(row,max_sweeps=safe_count) if row else None
        if execute:
            if task.operation == "sweep" and (type(safe_count) is not int or safe_count < 1):
                raise RuntimeError("production_adapter_closed: invalid_sweep_count")
            if not capability.can_execute:
                raise RuntimeError('production_adapter_closed: '+'; '.join(capability.blockers))
            if task.operation!=capability.operation:
                raise RuntimeError('production_adapter_closed: operation_mismatch')
            if capability.stages and (row is None or row.stage_key not in stage_options(capability) or not stage_options(capability)[row.stage_key].can_execute):
                raise RuntimeError('production_adapter_closed: selected_stage_not_ready')
        profile = self.profile(task.task_id)
        if task.target_mode == "fixed":
            profile = fixed_profile(profile)
        if row is not None and n in (2, 3, 7):
            profile = stage_profile(profile, row.stage_key)
        session.set_output(output)
        nav, stopped = session.nav, session.stopped
        # Only the first three cards use fixed top-of-list coordinates.
        # The lower modules locate their own card on the current viewport.
        if n == 1 and context.get('windows_client'):
            from .gym import ensure_windows_gym_list
            ensure_windows_gym_list(nav, stopped)
        else:
            from navigation import NavigationError
            try:
                nav.ensure_daily_list(reset_top=n in (1, 2, 3))
            except NavigationError as error:
                # Only navigation has run here. Do not infer zero attempts
                # from the text of an exception raised later by a module.
                if context.get('windows_client') or task.operation != 'sweep':
                    raise
                nav.save_failure(str(error))
                path = output / 'adapter-failure.json'
                failure = dict(task_id=task.task_id, status='failed', reason=f'NavigationError: {error}',
                               failure_phase='daily_list_entry', final_state='unknown', sweeps=0,
                               consumption_input_attempts=0, observed_at=now(), ui_mode=context['mode'],
                               original_result=str(path), evidence=str(output))
                atomic_json(path, failure)
                return failure
        mode = "execute" if execute else "preview"
        port = None
        stage_key = None if task.target_mode == 'current' else row.stage_key if row else None
        binding = None
        def bind_target(observed):
            nonlocal binding
            binding = dict(observed, run_id=context['run_id'], plan_hash=context['plan_hash'],
                           task_id=task.task_id, target_mode=task.target_mode, observed_at=now())
            atomic_json(output / 'runtime-target.json', binding)
            callback = context.get('on_target_bound')
            if callback:
                callback(binding)
            return binding

        if execute and context.get('reward_check_mode') == 'batch':
            from .batch import execute_module_batch
            # NAV-02 just verified this daily list. A subsequent batch restart
            # must establish its own list and reward from current game frames.
            batch_context = dict(context, daily_list_verified=True)
            result=execute_module_batch(self.root,n,nav,profile,stopped,task,row,safe_count,batch_context,bind_target)
        elif n == 1:
            from modules.mod_01_01.engine import Policy, SweepEngine, parse_reward
            from .gym import GymJournal, PlannedGymPort
            journal = GymJournal(self.root / "runs/mod_01_01/consumption.jsonl") if execute else None
            expected = context.get("previous_reward")
            port = PlannedGymPort(nav, profile, stopped, journal, stage_key,
                                  context["run_id"], context["plan_hash"],
                                  parse_reward(f"{expected['remaining']}/{expected['total']}") if expected else None)
            port.on_target_bound = bind_target
            attach_refill(port,n,safe_row,context.get('refill'))
            if execute:
                result = SweepEngine(port, Policy(stage=stage_key, max_sweeps=safe_count,
                                     verified_stamina_cost=20, bounded_plan=True,
                                     exact_stage=task.target_mode != "current", journal_consumption=True), stopped).run()
            else:
                port.ensure_list()
                reward = parse_reward(port.read_list_reward())
                actual = None
                if reward.remaining:
                    port.enter_gym()
                    selection = port.select_stage(stage_key)
                    if (stage_key is not None and selection.actual != stage_key) or selection.fallback:
                        raise RuntimeError("configured_stage_unavailable_no_substitution")
                    actual = selection.actual
                    port.leave_gym()
                    if parse_reward(port.read_list_reward()) != reward:
                        raise RuntimeError("preview_changed_reward")
                port.verify_list()
                result = dict(status="skipped" if reward.remaining == 0 else "previewed",
                              reason="zero_rewards" if reward.remaining == 0 else "no_consumption", final_state="secret",
                              sweeps=0, consumption_input_attempts=0, actual_stage=actual,
                              reward_before=reward.__dict__, reward_after=reward.__dict__)
        elif n == 2:
            from modules.mod_01_02.engine import Policy, TrainingEngine
            from modules.mod_01_02.maa_port import Journal, MaaTrainingPort
            journal = Journal(self.root / "runs/mod_01_02/consumption.jsonl") if execute else None
            port = MaaTrainingPort(nav, profile, stopped, journal)
            attach_refill(port,n,safe_row,context.get('refill'))
            # Engine's reviewed range is <=3. Requests above it remain visible;
            # observed rewards still terminate the row at zero.
            count = safe_count if execute else 0
            result = TrainingEngine(port, Policy(execute=execute, max_sweeps=count,
                                   stamina_budget=count * 10, target=profile['target']), stopped).run()
        elif n == 3:
            from modules.mod_01_03.engine import Policy, TrialEngine
            from modules.mod_01_03.maa_port import MaaTrialPort
            from modules.mod_01_03.journal import Journal
            journal = Journal(self.root / "runs/mod_01_03/consumption.jsonl") if execute else None
            port = MaaTrialPort(nav, profile, stopped, journal)
            attach_refill(port,n,safe_row,context.get('refill'))
            count = safe_count if execute else 0
            result = TrialEngine(port, Policy(execute=execute, max_sweeps=count,
                                stamina_budget=count * 30), stopped).run()
        elif n == 4:
            from modules.mod_01_04.engine import Policy, TreasureEngine
            from modules.mod_01_04.maa_port import MaaTreasurePort
            from modules.mod_01_04.journal import Journal
            journal = Journal(self.root / 'runs/mod_01_04/consumption.jsonl') if execute else None
            result = TreasureEngine(MaaTreasurePort(nav, profile, stopped, journal),
                                    Policy(mode=mode, max_sweeps=safe_count if execute else 0), stopped).run()
        elif n == 5:
            from modules.mod_01_05.engine import Policy, BondEngine
            from modules.mod_01_05.maa_port import MaaBondPort
            from modules.mod_01_05.journal import BondJournal
            journal = BondJournal(self.root / 'runs/mod_01_05/production.jsonl') if execute else None
            result = BondEngine(attach_refill(MaaBondPort(nav, profile, stopped, journal,context.get('ticket_budget')),n,safe_row,context.get('refill')),
                                Policy(mode=mode, max_sweeps=safe_count if execute else 0), stopped).run()
        elif n == 6:
            from modules.mod_01_06.engine import Policy, TrialEngine
            from modules.mod_01_06.maa_port import MaaTrialPort
            result = TrialEngine(MaaTrialPort(nav, profile, context["run_id"]), Policy(mode=mode), stopped).run()
            # The reviewed return path is also required for a preview queue.
        elif n == 7:
            from modules.mod_01_07.engine import Policy, TempleEngine
            from modules.mod_01_07.maa_port import MaaTemplePort
            authorization=(context['run_id']+':'+row.stage_key) if execute else None
            result = TempleEngine(attach_refill(MaaTemplePort(nav, profile, context["run_id"], authorization),n,safe_row,context.get('refill')), Policy(mode=mode), stopped).run()
        elif n == 8:
            from modules.mod_01_08.engine import PathEngine,Policy
            from modules.mod_01_08.maa_port import MaaPathPort
            port=MaaPathPort(nav,profile,context['run_id'],context.get('previous_reward'),context.get('ticket_budget'))
            port.on_target_bound = bind_target
            attach_refill(port,n,safe_row,context.get('refill'))
            result=PathEngine(port, Policy(stage=stage_key,max_sweeps=safe_count,mode=mode,
                                          target_mode=task.target_mode or 'explicit'),stopped).run()
        elif n == 9:
            from modules.mod_01_09.engine import Policy, PolarEngine
            from modules.mod_01_09.maa_port import MaaPolarPort
            result = PolarEngine(MaaPolarPort(nav, profile, context["run_id"]), Policy(mode=mode), stopped).run()
        else:
            raise RuntimeError("adapter_missing")
        if task.operation == 'sweep':
            result['requested_sweeps'] = row.max_sweeps if row else task.max_sweeps
            result['safe_sweep_limit'] = safe_count
            result['execution_limited'] = (type(safe_count) is int and type(result['requested_sweeps']) is int
                                           and safe_count < result['requested_sweeps'])
        result['target_mode'] = task.target_mode
        if task.target_mode == 'current':
            result['target_level'] = 75
        if binding:
            result['target_binding'] = binding
            result['actual_level'] = binding['level']
        if task.target_mode == 'fixed':
            result['target_level'] = FIXED[task.task_id][2]
            if n == 5 and result.get('actual_stage') == 'Lv70同排蓝色秘境祝福球':
                result.update(actual_stage=FIXED[task.task_id][1], actual_level=70)
            if n == 7 and result.get('sweeps') == 1 and result.get('verification_basis') not in ('daily_reward_batch','selected_stage_settlements'):
                result['verified_stamina_spent'] = 20
        if execute:
            result["pending_reasons"] = ledger_blocks(self.root, n)
            if n in (1,5,8) and type(result.get('sweeps')) is int and result.get('verification_basis') not in ('daily_reward_batch','selected_stage_settlements'):
                # These engines increment only after durable, exact 20-stamina
                # settlement. 04/07 do not supply that same proof contract.
                result["verified_stamina_spent"] = result["sweeps"] * 20
        if row is not None:
            result['planned_actual_stage'] = (FIXED[task.task_id][1] if task.target_mode=='fixed' else
                                              None if task.target_mode=='current' else row.stage_key)
        result.update(task_id=task.task_id, observed_at=now(), ui_mode=mode,
                      evidence=result.get("evidence", str(output)), original_result=str(output / "result.json"))
        if result.get('status') in ('failed','stopped') and hasattr(nav, 'save_failure'):
            nav.save_failure(result.get('reason'))
        if getattr(nav, 'evidence_store', None) is not None:
            nav.evidence_store.flush()
        atomic_json(output / "result.json", result)
        return result
