"""Conservative normalization: a process exit code is never a business result."""

from .targets import FIXED
from .catalog import DAILY_ACTIONS

PREVIEW_REASONS = {"preview_no_consumption", "no_consumption"}
RESOURCE_SKIPS = {'zero_keys', 'no_keys', 'no_challenge_keys', 'treasure_sweep_disabled_zero_keys','insufficient_stamina_no_refill',
                  'hamburger_daily_limit_reached',
                  'sweep_ticket_inventory_empty', 'law_ticket_inventory_empty',
                  'law_free_sweeps_exhausted_ticket_limit_reached', 'sweep_ticket_module_out_of_scope'}


def normalize(raw, task, row, mode):
    if task.task_id in DAILY_ACTIONS:
        return normalize_daily_actions(raw, task, mode)
    if task.task_id == 'MOD-02':
        return normalize_world_event(raw, task, mode)
    if task.task_id == 'MOD-05':
        return normalize_arena(raw, task, mode)
    if task.task_id == 'MOD-07':
        return normalize_fate(raw,task,mode)
    sweep = task.operation == "sweep"
    requested = (row.max_sweeps if row is not None else task.max_sweeps) if sweep else None
    verified = raw.get("sweeps") if sweep else None
    attempts = raw.get("consumption_input_attempts" if sweep else
                       "confirm_input_attempts" if task.operation == "delegate" else "claim_input_attempts")
    if type(verified) is not int or verified < 0:
        verified = None
    if type(attempts) is not int or attempts < 0:
        attempts = None
    blocked = raw.get('blocked_menu_attempts',0)
    effective_attempts = attempts - blocked if (type(attempts) is int and type(blocked) is int
                                                and 0<=blocked<=attempts) else attempts
    reason, original = raw.get("reason"), raw.get("status")
    observed_reward = raw.get('reward_after')
    daily_remaining = observed_reward.get('remaining') if isinstance(observed_reward,dict) else observed_reward
    if type(daily_remaining) is not int or daily_remaining < 0:
        daily_remaining = None
    reward_confirmed = sweep and daily_remaining is not None and raw.get('verification_basis')=='current_daily_reward'
    safe_limit = raw.get('safe_sweep_limit')
    exit_ok = raw.get("final_state") == "secret"
    status, proceed = "failed", False
    if original in ("failed", "stopped"):
        status = original
    if exit_ok:
        if mode == "preview":
            if original in ("previewed", "skipped") or (original == "stopped" and reason in PREVIEW_REASONS):
                status, proceed = "previewed" if original != "skipped" else "skipped", True
        elif sweep:
            # Only an adapter's verified safe return can allow a resource skip.
            # A port failure with unknown exit remains a queue stop.
            if original == 'skipped' and reason in RESOURCE_SKIPS and attempts == 0 and verified == 0:
                status, proceed = 'skipped', True
            if verified is not None and verified <= requested:
                if raw.get('verification_basis')=='selected_stage_settlements' and original=='completed':
                    if (reason=='selected_stage_limit_reached' and type(safe_limit) is int and safe_limit>0
                            and raw.get('actual_stage') and verified==effective_attempts==safe_limit
                            and raw.get('result_pages_seen')==raw.get('batch_planned')==safe_limit):
                        status,proceed=('completed' if safe_limit==requested else 'limited'),True
                elif original in ("completed", "skipped"):
                    # Business-completion below requested count needs observed
                    # zero rewards, not merely a module's optimistic status.
                    after = raw.get("reward_after")
                    remaining = after.get("remaining") if isinstance(after, dict) else after
                    if type(remaining) is int and remaining == 0:
                        status = "skipped" if original == "skipped" else "completed" if verified == requested else "rewards_exhausted"
                        proceed = True
                elif (original == "stopped" and reason == "authorized_budget_checkpoint"
                      and verified == requested):
                    status, proceed = "completed", True
                elif (original == 'stopped' and reason in ('authorized_budget_checkpoint','sweep_limit_reached')
                      and raw.get('execution_limited') is True and raw.get('requested_sweeps') == requested
                      and type(safe_limit) is int and 1 <= safe_limit < requested
                      and verified == effective_attempts == safe_limit
                      and daily_remaining is not None and daily_remaining > 0
                      and not any(raw.get('resources',{}).get(k) for k in
                                  ('hamburgers_unknown','tickets_unknown','error'))):
                    status, proceed, reason = 'limited', True, 'repeat_path_limit'
        elif original in ("completed", "skipped"):
            status, proceed = original, True
            if (task.task_id=='MOD-01-06' and task.operation=='delegate'
                    and original=='completed' and reason=='weekly_trials_completed' and attempts==0):
                status='weekly_completed'
    if sweep and verified is not None and verified > 0 and row is not None:
        if task.target_mode == 'current':
            binding = raw.get('target_binding') or {}
            if (binding.get('stage') != raw.get('actual_stage') or binding.get('level') != 75
                    or binding.get('target_mode') != 'current' or not binding.get('run_id')
                    or not binding.get('plan_hash') or raw.get('actual_level') != 75):
                status, proceed, reason = 'failed', False, 'current_target_binding_unverified'
        elif task.target_mode == 'fixed':
            expected = FIXED[task.task_id]
            if raw.get('actual_stage') != expected[1] or raw.get('actual_level') != expected[2]:
                status, proceed, reason = 'failed', False, 'fixed_level_target_unverified'
        else:
            # Fixed internal keys differ from original module OCR stage names.
            expected = {"current_verified_training_11": "魔物训练十一阶",
                        "lancer_training_11": "枪兵训练十一阶",
                        "cavalry_training_11": "骑兵训练十一阶",
                        "ice_dragon_75": "冰龙·艾辛迪斯",
                        "thunder_dragon_75": "雷龙·卡尔克萨",
                        "current_verified_lv70": "Lv70同排蓝色秘境祝福球",
                        "current_valkyrie_lv70": "瓦尔基里",
                        "leviathan_lv70": "利维艾尔",
                        "scylla_lv70": "斯库拉",
                        "current_verified_fafnir_75": "火龙·法夫尼尔"}.get(row.stage_key, row.stage_key)
            if raw.get("actual_stage") != expected:
                status, proceed, reason = "failed", False, "actual_stage_does_not_match_plan"
    if sweep and verified is not None and verified > requested:
        status, proceed, reason = "failed", False, "verified_count_exceeds_plan"
    pending = raw.get("pending_reasons", [])
    # Historical notes do not override a current successful game observation.
    if reward_confirmed:
        pending=[]
        if exit_ok and original=='stopped' and reason=='daily_reward_reconciled':
            status,proceed='stopped',True
    return dict(task_id=task.task_id, operation=task.operation,
                stage_key=row.stage_key if row else None, actual_stage=raw.get("actual_stage"),
                target_mode=task.target_mode, target_level=raw.get("target_level"), actual_level=raw.get("actual_level"), target_binding=raw.get("target_binding"),
                requested=requested, verified=verified,
                safe_sweep_limit=safe_limit, execution_limited=raw.get('execution_limited',False),
                daily_rewards_remaining=daily_remaining, daily_rewards_cleared=daily_remaining==0,
                original_status=original, original_reason=raw.get('reason'),
                verification_basis=raw.get('verification_basis'),batch_planned=raw.get('batch_planned'),
                blocked_menu_attempts=blocked,result_pages_seen=raw.get('result_pages_seen'),
                not_executed=None if requested is None or verified is None else max(0, requested - verified),
                input_attempts=attempts,
                outcome_uncertain=bool(pending or attempts is None or raw.get('resources',{}).get('hamburgers_unknown')
                                       or raw.get('resources',{}).get('tickets_unknown') or raw.get('resources',{}).get('error')
                                       or (not reward_confirmed and not proceed and sweep and verified is not None and effective_attempts > verified)),
                pending_reasons=pending,
                failure_phase=raw.get('failure_phase'),
                historical_notes=raw.get('historical_notes',[]),
                status=status, reason=reason, can_continue=proceed, final_state=raw.get("final_state", "unknown"),
                observed_at=raw.get("observed_at"), raw_result=raw.get("original_result"),
                verified_stamina_spent=raw.get("verified_stamina_spent"),
                stamina_cost_estimated=raw.get('stamina_cost_estimated'),
                resources=raw.get('resources', {}),
                reward_before=raw.get("reward_before"), reward_after=raw.get("reward_after"),
                evidence_links=([raw["evidence"]] if isinstance(raw.get("evidence"), str)
                                else raw.get("evidence") if isinstance(raw.get("evidence"), list) else []))


def normalize_daily_actions(raw, task, mode):
    """Fixed workflow steps are not sweep counts, rewards or resource usage."""
    original, reason = raw.get('status'), raw.get('reason')
    attempts = raw.get('input_attempts')
    valid_attempts = type(attempts) is int and attempts >= 0
    uncertain = bool(raw.get('outcome_uncertain', True)) or not valid_attempts
    exit_ok = raw.get('final_state') in ('home', 'world')
    proceed = exit_ok and not uncertain and (
        (mode == 'preview' and original == 'previewed' and attempts == 0) or
        (mode == 'execute' and original in ('completed', 'skipped') and
         raw.get('verification_basis') == 'configured_actions_and_return'))
    return dict(task_id=task.task_id, operation=task.operation, stage_key=None,
                actual_stage=None, target_mode=None, requested=None, verified=None,
                not_executed=None, input_attempts=attempts,
                completed_actions=raw.get('completed_actions', []),
                completed_steps=raw.get('completed_steps', []), input_actions=raw.get('input_actions', []),
                verification_basis=raw.get('verification_basis'),
                daily_rewards_remaining=None, daily_rewards_cleared=False,
                original_status=original, original_reason=reason,
                status=original if proceed or original in ('failed', 'stopped') else 'failed',
                reason=reason, can_continue=proceed, final_state=raw.get('final_state', 'unknown'),
                outcome_uncertain=uncertain, pending_reasons=[], resources={},
                observed_at=raw.get('observed_at'), raw_result=raw.get('original_result'),
                evidence_links=[raw['evidence']] if raw.get('evidence') else [])


def normalize_world_event(raw, task, mode):
    """A single observed reward and home exit; no secret reward counter."""
    attempts = raw.get('consumption_input_attempts')
    completed = raw.get('sweeps')
    counts_ok = (type(attempts) is int and type(completed) is int
                 and 0 <= completed <= attempts <= 1)
    original, reason = raw.get('status'), raw.get('reason')
    basis = raw.get('verification_basis')
    uncertain = raw.get('outcome_uncertain', True) or not counts_ok
    success = (original == 'completed' and completed == attempts == 1
               and basis == 'world_event_reward_page')
    incomplete = (original == 'completed_with_remainder' and completed == 0 and (
        (reason == 'empty_event_notice' and attempts == 0 and basis == 'world_event_empty_notice') or
        (reason == 'no_sweep_button' and attempts == 0 and basis == 'world_event_no_sweep_button') or
        (reason == 'resource_insufficient' and attempts == 1 and basis == 'world_event_resource_notice')))
    preview = original == 'previewed' and attempts == completed == 0
    proceed = (raw.get('final_state') == 'home' and counts_ok and not uncertain
               and ((mode == 'preview' and preview) or (mode == 'execute' and (success or incomplete))))
    verified = completed if type(completed) is int and 0 <= completed <= 1 else None
    return dict(task_id=task.task_id, operation=task.operation, stage_key=None,
                actual_stage=raw.get('actual_stage', raw.get('target')), target_mode=None,
                requested=1, verified=verified,
                not_executed=(None if mode == 'preview' or verified is None or uncertain else 1-verified),
                input_attempts=attempts, used_fallback=raw.get('used_fallback', False),
                daily_rewards_remaining=None, daily_rewards_cleared=False,
                verification_basis=basis, original_status=original, original_reason=reason,
                status=original if proceed or original in ('failed', 'stopped') else 'failed',
                reason=reason, can_continue=proceed, final_state=raw.get('final_state', 'unknown'),
                outcome_uncertain=uncertain, pending_reasons=[], resources=raw.get('resources', {}),
                observed_at=raw.get('observed_at'), raw_result=raw.get('original_result'),
                evidence_links=[raw['evidence']] if raw.get('evidence') else [])


def normalize_arena(raw, task, mode):
    attempts, completed = raw.get('consumption_input_attempts'), raw.get('quick_battles')
    rejected = raw.get('rejected_input_attempts')
    counts_ok = all(type(v) is int and v >= 0 for v in (attempts, completed, rejected))
    consistent = counts_ok and attempts == completed + rejected
    original = raw.get('status')
    exit_ok = raw.get('final_state') in ('home', 'world')
    terminal = (raw.get('tickets_exhausted') is True and rejected == 1
                and raw.get('reason') == 'arena_tickets_exhausted'
                and raw.get('verification_basis') == 'arena_settlement_and_ticket_notice')
    proceed = exit_ok and consistent and not raw.get('outcome_uncertain', True) and (
        (mode == 'preview' and original == 'previewed' and attempts == 0) or
        (mode == 'execute' and terminal and
         ((original == 'skipped' and completed == 0) or (original == 'completed' and completed > 0))))
    return dict(task_id=task.task_id, operation=task.operation, stage_key=None, actual_stage='+3',
                target_mode=None, requested=None, verified=completed, quick_battles=completed,
                not_executed=None, input_attempts=attempts, rejected_input_attempts=rejected,
                chest_pages_seen=raw.get('chest_pages_seen'), result_pages_seen=raw.get('result_pages_seen'),
                tickets_exhausted=raw.get('tickets_exhausted', False),
                verification_basis=raw.get('verification_basis'),
                daily_rewards_remaining=None, daily_rewards_cleared=False,
                status=original if proceed or original in ('failed', 'stopped') else 'failed',
                original_status=original, original_reason=raw.get('reason'), reason=raw.get('reason'),
                can_continue=proceed, final_state=raw.get('final_state','unknown'),
                outcome_uncertain=raw.get('outcome_uncertain', True) or not counts_ok,
                pending_reasons=[], resources=raw.get('resources',{}),
                observed_at=raw.get('observed_at'), raw_result=raw.get('original_result'),
                evidence_links=[raw['evidence']] if raw.get('evidence') else [])


def normalize_fate(raw, task, mode):
    # A fresh free-count read can settle the sweep but cannot settle a
    # pending hamburger. Preserve both outcomes for the queue's exit check.
    resources = raw.get('resources', {})
    uncertain = bool(raw.get('outcome_uncertain', True) or resources.get('hamburgers_unknown')
                     or resources.get('error'))
    remaining = raw.get('reward_after')
    remaining = remaining if type(remaining) is int and remaining >= 0 else None
    attempts = raw.get('consumption_input_attempts')
    exit_ok = raw.get('final_state') in ('home','world')
    original = raw.get('status')
    proceed = exit_ok and ((mode=='preview' and original in ('previewed','skipped') and attempts==0) or
                           (mode=='execute' and original in ('completed','skipped') and remaining==0
                            and raw.get('verification_basis')=='current_free_challenges'))
    return dict(task_id=task.task_id,operation=task.operation,stage_key=None,actual_stage=None,target_mode=None,
                requested=None,verified=None,not_executed=None,input_attempts=attempts,
                free_challenges_remaining=remaining,free_challenges_used=raw.get('free_used'),
                daily_rewards_remaining=None,daily_rewards_cleared=False,
                reward_before=raw.get('reward_before'),reward_after=remaining,
                verification_basis=raw.get('verification_basis'),result_pages_seen=raw.get('result_pages_seen'),
                recovery_attempts=raw.get('recovery_attempts'),anomalies=raw.get('anomalies',[]),
                status=(original if proceed or original in ('failed','stopped') else 'failed'),
                original_status=original,original_reason=raw.get('reason'),reason=raw.get('reason'),
                outcome_uncertain=uncertain,pending_reasons=[],
                can_continue=proceed,final_state=raw.get('final_state','unknown'),
                observed_at=raw.get('observed_at'),raw_result=raw.get('original_result'),
                resources=resources,evidence_links=[raw['evidence']] if raw.get('evidence') else [])


def not_run(task, row, reason):
    requested = (row.max_sweeps if row else task.max_sweeps) if task.operation == "sweep" else None
    if task.operation == 'world_event':
        requested = 1
    return dict(task_id=task.task_id, operation=task.operation, stage_key=row.stage_key if row else None,
                actual_stage=None, target_mode=task.target_mode, requested=requested, verified=0 if requested is not None else None,
                not_executed=requested, input_attempts=0, outcome_uncertain=False,
                status="not_executed", reason=reason, can_continue=False, final_state="not_observed")
