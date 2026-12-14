"""Strict immutable UI plans. Validation never imports the MaaFramework runtime."""
from dataclasses import asdict, dataclass
import json
from copy import deepcopy
from .targets import FIXED, CURRENT, CURRENT_TASKS, LEGACY_FIXED, stage_options, DEFAULT_SWEEP_REQUEST
from shared.resource_rules import RESOURCE_MODE,SWEEP_MODULES
from .catalog import DAILY_OPERATIONS


class PlanError(ValueError):
    def __init__(self, issues):
        self.issues = tuple(issues)
        super().__init__("\n".join(self.issues))


@dataclass(frozen=True)
class StagePlan:
    stage_key: str
    max_sweeps: int


@dataclass(frozen=True)
class TaskPlan:
    task_id: str
    operation: str
    stages: tuple[StagePlan, ...] = ()
    max_sweeps: int | None = None
    target_mode: str | None = None


@dataclass(frozen=True)
class ResourcePolicy:
    auto_refill: bool = False
    hamburgers_per_refill: int = 1
    sweep_ticket_limit: int | None = 0
    sweep_ticket_modules: tuple[str, ...] = ("MOD-01-05", "MOD-01-08")
    mode: str | None = None
    hamburger_daily_limit: int | None = None

    @property
    def law_sweep_ticket_limit(self):
        """Read compatibility for old integrations; serialized v3 uses neutral fields."""
        return self.sweep_ticket_limit


@dataclass(frozen=True)
class Plan:
    schema_version: int
    preset_name: str
    device_id: str
    tasks: tuple[TaskPlan, ...]
    resource_policy: ResourcePolicy = ResourcePolicy()

    def to_dict(self):
        result = asdict(self)
        if self.resource_policy.mode==RESOURCE_MODE:
            result['resource_policy']=dict(mode=RESOURCE_MODE,hamburger_daily_limit=20,hamburgers_per_refill=1)
        else:
            result['resource_policy'].pop('mode');result['resource_policy'].pop('hamburger_daily_limit')
            result["resource_policy"]["sweep_ticket_modules"] = list(self.resource_policy.sweep_ticket_modules)
        result["tasks"] = list(result["tasks"])
        for task in result["tasks"]:
            task["stages"] = list(task["stages"])
            if task['target_mode'] in ('fixed', 'current'):
                task['max_sweeps'] = task['stages'][0]['max_sweeps']
                del task['stages']
            elif task["max_sweeps"] is None:
                del task["max_sweeps"]
            if task['target_mode'] is None:
                del task['target_mode']
            if task["operation"] != "sweep":
                del task["stages"]
        return result


def migrate_preset(value, catalog):
    """Return an editable v3 draft; never rewrite the source file or clamp counts.

    Full parsing below validates every unmodified field. Migration only accepts
    known legacy row identities and explicit empty 01/08 drafts.
    """
    result = deepcopy(value)
    if not isinstance(result, dict) or type(result.get('schema_version')) is not int or result['schema_version'] not in (1, 2):
        return result, ()
    version = result['schema_version']
    notes = [f'旧v{version}只读迁移；保存须另存v3。']
    resource = result.get('resource_policy')
    if version == 1 and isinstance(resource, dict):
        if set(resource) - {'auto_refill', 'hamburgers_per_refill', 'law_sweep_ticket_limit'}:
            raise PlanError(['旧v1资源策略含冲突或未知字段'])
        resource['sweep_ticket_limit'] = resource.pop('law_sweep_ticket_limit', 0)
        resource['sweep_ticket_modules'] = ['MOD-01-08']
        notes.append('旧券额度仅08，未扩大到05。')
    for raw in result.get('tasks', []) if isinstance(result.get('tasks'), list) else []:
        if not isinstance(raw, dict):
            continue
        task_id = raw.get('task_id')
        if not isinstance(task_id, str):
            continue
        if 'target_mode' in raw:
            raise PlanError(['旧计划不得包含v3目标模式'])
        if task_id in FIXED:
            rows = raw.get('stages')
            if not isinstance(rows, list) or not rows or 'max_sweeps' in raw:
                raise PlanError([f'{task_id}：旧固定目标缺失/损坏'])
            counts, keys = [], set()
            allowed = (*LEGACY_FIXED[task_id], FIXED[task_id][0])
            for row in rows:
                if (not isinstance(row, dict) or set(row) != {'stage_key', 'max_sweeps'}
                        or row.get('stage_key') not in allowed or row['stage_key'] in keys
                        or type(row.get('max_sweeps')) is not int or not 1 <= row['max_sweeps'] <= 999):
                    raise PlanError([f'{task_id}：旧对象行未知、重复或次数非法'])
                keys.add(row['stage_key']); counts.append(row['max_sweeps'])
            raw.pop('stages')
            raw.update(target_mode='fixed', max_sweeps=sum(counts))
            notes.append(f'{catalog[task_id].name}：原次数{counts} → 固定等级合计{sum(counts)}次；保留当前上限。')
        elif task_id in CURRENT_TASKS:
            if not isinstance(raw.get('stages'), list) or 'max_sweeps' in raw:
                raise PlanError([f'{task_id}：旧显式关卡字段缺失/损坏'])
            if raw['stages']:
                raw['target_mode'] = 'explicit'
            else:
                raw.pop('stages')
                raw.update(target_mode='current', max_sweeps=DEFAULT_SWEEP_REQUEST)
                notes.append(f'{catalog[task_id].name}：空草稿 → 进入后当前关卡Lv75，默认3次请求；执行范围另行核验。')
    result['schema_version'] = 3
    return result, tuple(notes)


def parse_plan(value, catalog, *, allow_empty=False, allow_over_limit=False):
    value, _ = migrate_preset(value, catalog)
    issues = []

    def fields(obj, allowed, label):
        if not isinstance(obj, dict):
            issues.append(f"{label}：必须为对象")
            return False
        extra = set(obj) - set(allowed)
        if extra:
            issues.append(f"{label}：不支持字段 {','.join(sorted(extra))}")
        return True

    def positive(count, label, maximum=999):
        if type(count) is not int or not 1 <= count <= (9999 if allow_over_limit else maximum):
            issues.append(f"{label}：次数必须为1～{maximum}的整数")
            return False
        return True

    if not fields(value, ("schema_version", "preset_name", "device_id", "resource_policy", "tasks"), "计划"):
        raise PlanError(issues)
    version = value.get("schema_version")
    if type(version) is not int or version != 3:
        issues.append("计划版本不兼容：仅支持schema_version=3（v1/v2只读迁移）")
    name, device = value.get("preset_name"), value.get("device_id")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        issues.append("预设名称：请输入1～120字")
    if not isinstance(device, str) or not device.strip() or len(device) > 200 or any(ord(c) < 32 for c in device):
        issues.append("设备标识：请选择或填写有效设备")
    resource=value.get('resource_policy')
    modern=isinstance(resource,dict) and resource.get('mode')==RESOURCE_MODE
    if modern:
        if (set(resource)-{'mode','hamburger_daily_limit','hamburgers_per_refill'}
                or resource.get('hamburger_daily_limit')!=20 or type(resource.get('hamburger_daily_limit')) is not int
                or resource.get('hamburgers_per_refill',1)!=1 or type(resource.get('hamburgers_per_refill',1)) is not int):
            issues.append('自动资源策略：汉堡全局每日上限固定20，按需逐个使用；扫荡券不限量')
        resource=dict(auto_refill=True,hamburgers_per_refill=1,sweep_ticket_limit=0,
                      sweep_ticket_modules=['MOD-01-05','MOD-01-08'])
    allowed = {'auto_refill', 'hamburgers_per_refill'} | ({'law_sweep_ticket_limit'} if version == 1 else {'sweep_ticket_limit', 'sweep_ticket_modules'})
    if not isinstance(resource,dict) or set(resource)-allowed or type(resource.get('auto_refill')) is not bool:
        issues.append('资源策略：请选择是否补体力；不允许购买或未知字段')
        resource={}
    quantity=resource.get('hamburgers_per_refill',1)
    if type(quantity) is not int or not 1<=quantity<=10:
        issues.append('每次补体力的汉堡数量必须为1～10的整数')
    tickets=resource.get('law_sweep_ticket_limit' if version == 1 else 'sweep_ticket_limit',0)
    if type(tickets) is not int or not 0<=tickets<=99:
        issues.append('扫荡通行证上限必须为0～99的整数，默认0不使用')
    modules = ['MOD-01-08'] if version == 1 else resource.get('sweep_ticket_modules')
    if (not isinstance(modules, list) or any(type(m) is not str for m in modules)
            or len(set(modules)) != len(modules)
            or any(m not in catalog or not catalog[m].ticket_supported for m in modules)):
        issues.append('旧预设券范围字段损坏：应为已知扫荡任务且不可重复；实际执行统一不限券')
        modules = []
    raw_tasks = value.get("tasks")
    if not isinstance(raw_tasks, list):
        raise PlanError(issues + ["tasks必须为数组"])
    if not raw_tasks and not allow_empty:
        issues.append("请至少勾选一项任务")
    seen, tasks = set(), []
    for i, raw in enumerate(raw_tasks, 1):
        label = f"任务{i}"
        if not fields(raw, ("task_id", "operation", "stages", "max_sweeps", "target_mode"), label):
            continue
        task_id = raw.get("task_id")
        if not isinstance(task_id, str) or task_id not in catalog:
            issues.append(f"{label}：未知任务 {task_id!r}")
            continue
        cap = catalog[task_id]
        label = cap.name
        if task_id in seen:
            issues.append(f"{label}：任务重复")
        seen.add(task_id)
        if raw.get("operation") != cap.operation:
            issues.append(f"{label}：操作必须为 {cap.operation}")
        stages = []
        target_mode = raw.get("target_mode")
        if cap.operation != "sweep":
            if "stages" in raw or "max_sweeps" in raw or "target_mode" in raw:
                issues.append(f"{label}：本操作不接受关卡或扫荡次数字段")
        elif target_mode in ('fixed', 'current'):
            expected = 'fixed' if task_id in FIXED else 'current' if task_id in CURRENT_TASKS else None
            if target_mode != expected or cap.default_stage is None:
                issues.append(f'{label}：不支持目标模式 {target_mode}')
            if 'stages' in raw:
                issues.append(f'{label}：默认模式不能混入显式关卡')
            positive(raw.get('max_sweeps'), label, cap.request_max_count)
            if cap.default_stage:
                stages.append(StagePlan(cap.default_stage.key, raw.get('max_sweeps')))
        elif cap.stages:
            if target_mode != 'explicit' or task_id in FIXED:
                issues.append(f'{label}：必须明确指定合法目标模式')
            if "max_sweeps" in raw:
                issues.append(f"{label}：请在每关设置次数")
            source = raw.get("stages")
            if not isinstance(source, list) or not source:
                issues.append(f"{label}：请添加至少一个关卡")
            else:
                keys = {s.key for s in cap.stages}
                selected = set()
                for j, stage in enumerate(source, 1):
                    where = f"{label} 第{j}关"
                    if not fields(stage, ("stage_key", "max_sweeps"), where):
                        continue
                    key, count = stage.get("stage_key"), stage.get("max_sweeps")
                    if not isinstance(key, str) or key not in keys:
                        issues.append(f"{where}：未知/已移除关卡 {key!r}")
                    elif key in selected:
                        issues.append(f"{where}：关卡重复，请直接修改次数")
                    else:
                        selected.add(key)
                    stage_cap = next((s for s in cap.stages if s.key == key), None)
                    positive(count, where + (f" / {stage_cap.name}" if stage_cap else ""),
                             min(cap.request_max_count, stage_cap.request_max_count) if stage_cap else cap.request_max_count)
                    stages.append(StagePlan(key, count))
        else:
            if target_mode is not None:
                issues.append(f"{label}：不接受目标模式")
            if raw.get("stages", []) != []:
                issues.append(f"{label}：没有可配置关卡")
            positive(raw.get("max_sweeps"), label, cap.request_max_count)
        tasks.append(TaskPlan(task_id, cap.operation, tuple(stages), None if stages else raw.get("max_sweeps"), target_mode))
    if issues:
        raise PlanError(issues)
    policy=(ResourcePolicy(True,1,None,SWEEP_MODULES,RESOURCE_MODE,20) if modern else
            ResourcePolicy(resource.get('auto_refill',False),quantity,tickets,tuple(modules)))
    return Plan(3, name.strip(), device.strip(), tuple(tasks),policy)


def validate_mode(plan, catalog, mode):
    if mode not in ("execute", "preview"):
        raise PlanError(["模式必须为execute或preview"])
    issues = []
    for task in plan.tasks:
        if task.task_id not in catalog:
            issues.append(f'{task.task_id}：能力目录项已移除')
            continue
        cap = catalog[task.task_id]
        if mode == "execute" and not cap.can_execute:
            issues.extend(f"{cap.name}：{s}" for s in cap.blockers)
        elif mode == "preview" and not cap.can_preview:
            issues.append(f"{cap.name}：没有可用的非消费预览端口/素材")
        stages = stage_options(cap)
        for row in task.stages:
            if row.stage_key not in stages:
                issues.append(f'{cap.name}：关卡已移除 {row.stage_key}')
                continue
            stage = stages[row.stage_key]
            if row.max_sweeps > min(cap.request_max_count, stage.request_max_count):
                issues.append(f'{cap.name} / {stage.name}：请求上限{min(cap.request_max_count, stage.request_max_count)}次')
            if not getattr(stage, "can_" + mode):
                issues.append(f"{cap.name} / {stage.name}：{stage.note or '该关卡仅可保存草稿'}")
        if task.max_sweeps is not None and task.max_sweeps > cap.request_max_count:
            issues.append(f'{cap.name}：请求上限{cap.request_max_count}次')
    if issues:
        raise PlanError(issues)


def execution_count(task, row, cap):
    """Bound the port without changing the user's immutable requested count."""
    if task.operation != 'sweep':
        return None
    requested = row.max_sweeps if row else task.max_sweeps
    if type(requested) is not int:
        return None
    stage = stage_options(cap).get(row.stage_key) if row else None
    return min(requested, cap.max_count, stage.max_count if stage else cap.max_count)


def estimate(plan, catalog, *, effective=False):
    """Known maxima are separate from unknown costs; no reward quota assumption."""
    result, total, unknown = [], 0, False
    limits = []
    for task in plan.tasks:
        cap = catalog[task.task_id]
        stages = stage_options(cap)
        if task.operation == 'sweep':
            for row in task.stages or (None,):
                requested = row.max_sweeps if row else task.max_sweeps
                safe = execution_count(task, row, cap)
                limits.append(dict(task_id=task.task_id, stage_key=row.stage_key if row else None,
                                   requested=requested, safe_sweep_limit=safe,
                                   path_limited=safe < requested))
        cost = sum(stages[s.stage_key].cost * s.max_sweeps for s in task.stages
                   if stages[s.stage_key].cost is not None)
        if not task.stages and cap.operation == 'sweep' and cap.stamina_cost is not None:
            cost = cap.stamina_cost * task.max_sweeps
        missing = task.operation in ('fate_sweep', 'arena_quick', 'world_event') or (task.operation == "sweep" and ((not task.stages and cap.stamina_cost is None) or any(stages[s.stage_key].cost is None for s in task.stages)))
        item = dict(task_id=task.task_id, known_stamina_max=cost, unknown_cost=missing)
        if task.operation in DAILY_OPERATIONS:
            item['resource_tracking'] = 'not_requested'
        result.append(item)
        total += cost
        unknown |= missing
    budget=dict(tasks=result, execution_limits=limits, known_stamina_max=total, unknown_cost=unknown,
                hamburger_limit=None if plan.resource_policy.auto_refill else 0,
                auto_refill=plan.resource_policy.auto_refill,hamburgers_per_refill=plan.resource_policy.hamburgers_per_refill,
                sweep_ticket_limit=plan.resource_policy.sweep_ticket_limit,
                sweep_ticket_modules=list(plan.resource_policy.sweep_ticket_modules),
                ticket_tasks=[t.task_id for t in plan.tasks if t.task_id in plan.resource_policy.sweep_ticket_modules],purchases=False)
    if effective or plan.resource_policy.mode==RESOURCE_MODE:
        budget.update(auto_refill=True,hamburgers_per_refill=1,hamburger_limit=20,hamburger_daily_limit=20,
                      sweep_ticket_limit=None,sweep_ticket_modules=list(SWEEP_MODULES),tickets_unlimited=True,
                      ticket_tasks=[t.task_id for t in plan.tasks if t.operation=='sweep'],resource_mode=RESOURCE_MODE)
    if plan.tasks and all(task.operation in DAILY_OPERATIONS for task in plan.tasks):
        budget.update(auto_refill=False, hamburger_limit=0, sweep_ticket_limit=0,
                      sweep_ticket_modules=[], ticket_tasks=[], tickets_unlimited=False,
                      resources_applicable=False)
    return budget


def fingerprint(plan):
    import hashlib
    return hashlib.sha256(json.dumps(plan.to_dict(), sort_keys=True, ensure_ascii=False).encode("utf8")).hexdigest()
