"""One read-only capability catalog for the UI, validator and real worker."""
from dataclasses import dataclass, asdict, replace
from functools import cache
import hashlib
import json
import re
from pathlib import Path
from shared.provenance import ProvenanceScan, asset_matches

from .audit import ledger_blocks, ledger_observations
from .targets import FIXED, CURRENT, CURRENT_TASKS, DEFAULT_SWEEP_REQUEST
from .storage import ROOT, read_json

NAMES = ("兄贵健身房", "安杰丽卡特训屋", "女神的试炼", "逃跑的宝藏", "羁绊之地",
         "超时空试炼", "永恒的神殿", "律定之途", "极星的国度")
GYM_STAGES = ("安东的魔鬼训练", "琼斯的秘技", "逆袭之魂巴兰", "自由的战士洛基", "疾风之萨姆森", "尼姆的慈爱之间")
DAILY_ACTIONS = {
    'MOD-10': ('好友友情值赠送领取', 'friends_exchange', '全部赠送 → 全部领取 → 返回'),
    'MOD-06': ('友情券召唤', 'friendship_summon', '友情券召唤1次 → 返回'),
    'MOD-11': ('任务奖励一键领取', 'task_rewards', '一键领取 → 关闭奖励窗 → 返回'),
}
DAILY_OPERATIONS = frozenset(value[1] for value in DAILY_ACTIONS.values())


@dataclass(frozen=True)
class Stage:
    key: str
    name: str
    level: int | None
    cost: int | None
    can_execute: bool = False
    can_preview: bool = False
    note: str = ""
    max_count: int = 999
    verification: str = "条件待验"
    sources: tuple = ()

    @property
    def request_max_count(self):
        return max(DEFAULT_SWEEP_REQUEST, self.max_count)

    @property
    def action(self):
        return '正式扫荡' if self.can_execute else '仅预览' if self.can_preview else '未就绪'


@dataclass(frozen=True)
class Capability:
    task_id: str
    name: str
    operation: str
    stages: tuple[Stage, ...]
    can_execute: bool
    can_preview: bool
    blockers: tuple[str, ...]
    pending: tuple[str, ...]
    warnings: tuple[str, ...]
    preview_returns: bool = True
    max_count: int = 999
    display_state: str = ''
    action: str = '未就绪'
    verification: str = '条件待验'
    sources: tuple = ()
    source_fingerprint: str = ''
    refill_scope: str = ''
    ticket_supported: bool = False
    stamina_cost: int | None = None
    default_stage: Stage | None = None
    default_mode: str | None = None

    @property
    def request_max_count(self):
        """User request ceiling; max_count still gates actual port execution."""
        if self.operation == 'world_event':
            return 1
        return max(DEFAULT_SWEEP_REQUEST, self.max_count)

    def to_dict(self):
        result = asdict(self)
        result['request_max_count'] = self.request_max_count
        for stage in result['stages']:
            stage['request_max_count'] = max(DEFAULT_SWEEP_REQUEST, stage['max_count'])
        if result['default_stage']:
            result['default_stage']['request_max_count'] = self.default_stage.request_max_count
        return result


def evidence_sources(root, data, kind, *, scan=None):
    """Read the owning object's evidence; never inherit another object's receipt."""
    if scan is None:
        scan = ProvenanceScan()
    sources = []
    def add(path, label, observed=None):
        if not path:
            return
        absolute = root / path
        date = None
        available = absolute.is_file()
        if available and absolute.suffix == '.json':
            try:
                raw = read_json(absolute)
                date = next((raw[k] for k in ('observed_at', 'ended_at', 'created_at') if raw.get(k)), None)
            except (ValueError, OSError, TypeError):
                pass
        match = re.search(r'20\d{6}', str(path))
        if not date and match:
            d = match[0]
            date = f'{d[:4]}-{d[4:6]}-{d[6:]}'
        sources.append(dict(kind=label, date=date or observed or '日期见原记录', path=str(scan.resolve(absolute)),
                            condition='上次观察；不代表实时开放', available=available))
    receipt = data.get('ui_verified_scope', {})
    add(receipt.get('result_path'), kind + '；' + receipt.get('scope', ''), data.get('observed_at'))
    for capture in data.get('material_evidence', data.get('captures', [])):
        add(capture.get('path'), '素材采样', data.get('observed_at'))
    add(data.get('source_index'), '素材索引')
    add(data.get('daily_adapter_receipt', {}).get('result_path'), 'UI适配器单项委托与返回；灰态/不足仍待验')
    extra = data.get('zero_bonus_observation') or data.get('extra_zero_bonus_observation')
    if extra:
        add(extra.get('result_path'), '额外零奖励观察，不计日常验收')
    return tuple(sources)


def catalog_fingerprint(catalog, tasks):
    value = {t.task_id: catalog[t.task_id].to_dict() for t in tasks}
    for item in value.values():
        item.pop('pending',None)
        item.pop('warnings',None)
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode('utf8')).hexdigest()


def asset_errors(root, profile, *, scan=None):
    if scan is None:
        scan = ProvenanceScan()
    errors = []

    # Selectors and actions can reference the same template. Deduplicate
    # only within this profile read, and only for identical expected digests.
    @cache
    def require(path, digest=None):
        path = Path(path)
        valid = (asset_matches(root, path, digest, scan=scan) if digest
                 else asset_matches(root, path, scan=scan))
        if not valid:
            errors.append(f"素材哈希变化：{path.name}" if path.is_file() else f"素材缺失：{path.name}")

    def templates(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "template":
                    for name in child if isinstance(child, list) else [child]:
                        require(root / "resource/image" / name)
                else:
                    templates(child)
        elif isinstance(value, list):
            for child in value:
                templates(child)

    templates(profile)
    ticket_capture=profile.get('ticket_capture')
    if ticket_capture:
        require(root/ticket_capture['path'],ticket_capture['sha256'])
        require(root/'resource/image'/ticket_capture['template'],ticket_capture['template_sha256'])
    observations=list(profile.get('extra_zero_bonus_observations',{}).values())
    if profile.get('extra_zero_bonus_observation'):observations.append(profile['extra_zero_bonus_observation'])
    observations.extend(v['zero_bonus_observation'] for v in profile.get('stage_catalog',[]) if v.get('zero_bonus_observation'))
    for observation in observations:
        require(root/observation['result_path'],observation['sha256'])
    receipt=profile.get('ui_verified_scope')
    if receipt:
        require(root/receipt['result_path'],receipt['sha256'])
    for capture in profile.get("captures", []):
        require(root / capture["path"], capture.get("sha256"))
    for variant in profile.get('stage_variants', {}).values():
        receipt=variant.get('ui_verified_scope')
        if receipt:require(root/receipt['result_path'],receipt['sha256'])
        for capture in variant.get('captures', []):
            require(root / capture['path'], capture.get('sha256'))
    for receipt in profile.get('ui_stage_receipts',{}).values():
        require(root/receipt['result_path'],receipt['sha256'])
    for stage in profile.get('stage_catalog',[]):
        receipt=stage.get('ui_verified_scope')
        if receipt:
            require(root/receipt['result_path'],receipt['sha256'])
        for capture in stage.get('material_evidence',[]):
            require(root / capture['path'],capture.get('sha256'))
    for template in profile.get('production_templates',{}).values():
        require(root/'resource/image'/template)
    for asset in profile.get('derived_assets',[]):
        require(root/asset['path'],asset['sha256'])
        require(root/asset['source'],asset['source_sha256'])
    for path in profile.get("capture_evidence", []):
        require(root / path)
    source = profile.get("source_index")
    if source:
        require(root / source)
        if (root / source).is_file():
            index = read_json(root / source)
            for item in index.get("assets", []):
                for key in ("source", "template"):
                    require(root / item[key], item.get(key + "_sha256"))
            for key in ("capture", "entry_capture", "menu_capture", "confirm_capture", "result_capture"):
                if key in index:
                    require(root / index[key], index.get(key + "_sha256"))
            if isinstance(index.get("template"), str):
                require(root / "resource/image" / index["template"], index.get("template_sha256"))
            for key, group in index.items():
                if key.endswith("_templates") and isinstance(group, dict):
                    for item in group.values():
                        require(root / "resource/image" / item["path"], item.get("sha256"))
    return tuple(dict.fromkeys(errors))


def _secret_capabilities(root, only=None, *, scan):
    root = Path(root)
    catalog = {}
    # This diagnostic is shared by six rows in the same snapshot. A new
    # snapshot always reads the journal again. Refill inputs check it live.
    @cache
    def refill_warning():
        try:
            from shared.refill_journal import RefillJournal
            history = RefillJournal(root/'runs/shared_stamina/consumption.jsonl').unknown_history
            if history:
                return f'历史汉堡结果未知{len(history)}笔，按本次用户授权继续；历史不计核销'
        except Exception:
            return '公共汉堡账本无法核验；补充服务会停止'

    for n, name in enumerate(NAMES, 1):
        task_id = f"MOD-01-{n:02d}"
        if only is not None and task_id != only:
            continue
        blocks, warnings, assets = [], [], ()
        try:
            p = read_json(root / f"modules/mod_01_{n:02d}/profile.json")
            if task_id in FIXED:
                from .profiles import fixed_profile
                evidence_profile = fixed_profile(p)
                # Historical object receipts remain accessible as observations,
                # but do not gate a generic target on a per-object unlock.
                evidence_profile.pop('stage_variants', None)
                evidence_profile.pop('ui_verified_scope', None)
                assets = asset_errors(root, evidence_profile, scan=scan)
            else:
                assets = asset_errors(root, p, scan=scan)
        except (OSError, ValueError, KeyError, TypeError) as error:
            p = {}
            blocks.append(f"能力资料读取失败：{error}")
        blocks.extend(assets)
        pending = tuple(ledger_observations(root, n))
        if pending:warnings.append('历史记录仅供追溯；执行时读取当前游戏奖励/按钮状态，不锁定任务')
        max_count = 1 if n == 7 else 3 if n in (1, 2) else 999
        if n == 1:
            if not all(p.get(k) is True for k in ("ready", "list_ready")) or p.get("verified_stamina_cost") != 20:
                blocks.append("兄贵配置或20体力成本未就绪")
            stages = tuple(Stage(s, s, 75, 20, True, True,
                                 "正常UI多关路径已验；日期与范围见回执" if s in p.get('ui_verified_stages',[]) else
                                 "额外零奖励券扫记录已存；日常非零UI待条件，奖励0正常跳过" if s in p.get('extra_zero_bonus_observations',{}) else
                                 "安东正常连续路径已验证" if i == 0 else "仅有历史单次素材；UI正常多关待实测")
                           for i, s in enumerate(GYM_STAGES))
            preview = p.get("list_ready") is True
            warnings.append("已有回执的关卡通过正常UI共享余量与secret换关；其余关UI消费待验；灰态停止，不替换" if p.get('ui_verified_scope') else
                            "多关换关、正常次数上限及UI连续执行尚无本次实机证据；灰态停止，不替换关卡")
        elif n in (2, 3):
            if not p.get("consume_ready") or not p.get("preview_ready"):
                blocks.append("消费或预览配置未就绪")
            key, title, level, cost = FIXED[task_id]
            if p.get('stamina_cost') != cost:
                blocks.append('本项成本发生变化')
            stages = (Stage(key, title, level, cost, True, True,
                            '固定等级通用路径已实现；本次日常实机待自然条件'),)
            preview = p.get('preview_ready') is True
            warnings.append('不验证对象种类；以本次页面、等级同排入口、确认及新结算核销。历史对象回执不代替新路径实测。')
        elif n == 4:
            stages, preview = (), p.get("preview_ready") is True
            if not (p.get('single_sweep_ready') or p.get('consume_ready')):
                blocks.append('单次生产扫荡端口尚未就绪')
            if not p.get('repeat_ready'):
                max_count = 1
                warnings.append('仅开放一次有界扫荡；再次扫荡与大于1次待真实样本')
        elif n == 5:
            ready = p.get('single_sweep_ready') or p.get('consume_ready')
            stages = (Stage(FIXED[task_id][0], FIXED[task_id][1], 70, 20, bool(ready), True),)
            preview = p.get("preview_ready") is True
            if not ready:
                blocks.append('Lv70生产扫荡端口尚未就绪')
            if not p.get('repeat_ready'):
                max_count = 1
                warnings.append('仅开放一次有界扫荡；重复循环已接线，实机再次扫荡待验')
        elif n == 6:
            stages, preview = (), all(p.get(k) is True for k in ("card_ready", "page_ready", "gesture_verified"))
            if not p.get('cycle_skip_ready'):
                blocks.append('新周期判定尚未就绪；保留确认历史')
            daily_delegate = p.get('cycle_ready') is True and p.get('delegation_policy') == 'daily_until_gray_v1'
            daily_verified = False
            receipt = p.get('daily_adapter_receipt', {})
            if receipt:
                try:
                    receipt_path = root / receipt['result_path']
                    raw_receipt = read_json(receipt_path)
                    daily_verified = (hashlib.sha256(receipt_path.read_bytes()).hexdigest() == receipt.get('sha256')
                                      and raw_receipt.get('task_id') == task_id and raw_receipt.get('ui_mode') == 'execute'
                                      and raw_receipt.get('status') == 'completed' and raw_receipt.get('final_state') == 'secret'
                                      and raw_receipt.get('confirm_input_attempts') == 1)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            warnings.append('每日委托至按钮变灰；灰态本周期停止，下周一按可见倒计时恢复；当日已确认及未决不重发' if daily_delegate else
                            '新周期委托策略未启用，仅状态检查；保留原确认日志')
        elif n == 7:
            stages = (Stage(FIXED[task_id][0], FIXED[task_id][1], 70, 20,
                            all(p.get(k) is True for k in ('card_ready','page_ready','return_ready')), True,
                            '固定Lv70；不按神殿对象验证；新通用路径日常实机待验'),)
            preview = all(p.get(k) is True for k in ('card_ready', 'page_ready', 'return_ready'))
            if not all(p.get(k) is True for k in ('card_ready','page_ready','return_ready')):
                blocks.append('神殿通用扫荡端口缺少基础页面/返回配置')
        elif n == 8:
            try:
                from modules.mod_01_08.journal import PathJournal
                unknown=PathJournal(root/'runs/mod_01_08/consumption.jsonl').unknown_history
                if unknown:warnings.append(f'历史结果未知{len(unknown)}笔，已按用户授权继续；未记成成功或未消费')
            except Exception:
                pass  # ledger_blocks already reports corrupt business data.
            stages = tuple(Stage(item["name"], item["name"], item.get('level'),
                                 item.get('cost'),can_execute=item.get('production_ready') is True,
                                 can_preview=item.get('material_ready') is True,
                                 note=item.get('note','等级及端口未验证'))
                           for item in p.get("stage_catalog", []))
            preview = True
            if not p.get('production_port_ready'):
                blocks.append('生产端口已接线、非零实机待验' if p.get('production_port_implemented') else '非零生产端口未接通')
            if p.get('batch_reentry_ready'):
                max_count=3
                warnings.append('按初始真实奖励执行；结算关闭后复核原Lv75并重建确认；直接再次扫荡未开放')
            elif not p.get('repeat_ready'):
                max_count=1
                warnings.append('每关暂限1次；模块真实奖励共享，重复消费与多关非零实机待验')
        else:
            stages, preview = (), all(p.get(k) is True for k in ("card_ready", "page_ready", "gray_ready", "return_ready"))
            if not all(p.get(k) is True for k in ('available_ready', 'success_ready')):
                if preview and p.get('gray_skip_ready') and p.get('ui_verified_scope'):
                    warnings.append('仅灰态上限安全跳过已验；蓝色领取未验，出现蓝态会停止且不点击')
                else:blocks.append('蓝色领取素材及蓝转灰验证缺失')
        if p.get("verified_environment", {"width": 720, "height": 1280, "dpi": 320}) != {"width": 720, "height": 1280, "dpi": 320}:
            blocks.append("模块已验证环境不匹配")
        if n in (1,2,3,5,7,8) and (warning := refill_warning()):
            warnings.append(warning)
        operation = "delegate" if n == 6 else "claim" if n == 9 else "sweep"
        action = ('仅状态检查/跳过' if n in (6,9) else '正式扫荡') if not blocks else ('仅预览' if preview and not assets else '未就绪')
        if n == 6 and daily_delegate and not blocks:
            action = '每日委托/灰态跳过'
        verification = {1:'4关UI多关；2关日常待验', 2:'固定十一阶Lv65；新通用路径待日常实机',
                        3:'固定Lv75；新通用路径待日常实机', 4:'零钥匙跳过；非零待补验',
                        5:'单次日常；repeat未开放', 6:'同周期跳过；新周期未开放',
                        7:'固定Lv70；新通用路径待日常实机', 8:'13关素材；2关单次分段',
                        9:'灰态跳过；蓝态未开放'}[n]
        if n == 6 and daily_delegate:
            verification = ('UI适配器单项委托及返回已验；灰态/不足待验' if daily_verified else
                            '每日委托规则已实现；真实新流程及灰态待实机')
        if n in (1,8):
            verification += '；当前模式日常待验'
        enriched = []
        for stage in stages:
            if n == 1:
                receipt = p.get('ui_stage_receipts', {}).get(stage.key)
                if not receipt and stage.key in p.get('ui_verified_stages', []):
                    receipt = p.get('ui_verified_scope')
                data = dict(ui_verified_scope=receipt or {},
                            extra_zero_bonus_observation=p.get('extra_zero_bonus_observations', {}).get(stage.key))
                scope = 'UI多关日常' if receipt else '日常非零UI待验；额外观察不计验收'
            elif n == 8:
                data = next(item for item in p.get('stage_catalog', []) if item['name'] == stage.key)
                scope = '单次日常；分段接续' if data.get('production_ready') else '等级已采样；日常非零待验'
            elif stage.key in p.get('stage_variants', {}):
                data = p['stage_variants'][stage.key]
                scope = '连续日常' if n == 2 else '单次日常'
            elif n in (2,3,7):
                data = p
                scope = '通用等级路径日常实机待验；历史对象素材仅作回归样本'
            else:
                data, scope = p, '单次日常'
            enriched.append(replace(stage, can_execute=stage.can_execute and not blocks,
                                    can_preview=stage.can_preview and not assets and bool(p),
                                    max_count=max_count, verification=scope,
                                    sources=evidence_sources(root, data, scope, scan=scan)))
        stages = tuple(enriched)
        default_stage = None
        default_target_mode = 'fixed' if task_id in FIXED else 'current' if task_id in CURRENT_TASKS else None
        if task_id in FIXED:
            default_stage = stages[0]
        elif task_id in CURRENT_TASKS:
            default_stage = Stage(CURRENT, '进入后当前关卡 · Lv75', 75, 20, not blocks,
                                  bool(preview and not assets and p),
                                  '进入后只读绑定当前目标，不点击换关；消费前漂移即停止', max_count,
                                  '当前模式通用路径日常实机待验', evidence_sources(root,p,'历史素材回归', scan=scan))
        display = action
        profile_path = root / f'modules/mod_01_{n:02d}/profile.json'
        digest = hashlib.sha256(profile_path.read_bytes()).hexdigest() if profile_path.is_file() else 'missing'
        refill_scope = ('汉堡按需自动使用，全局每日最多20个；扫荡券不限量且不统计消耗' if operation=='sweep' else
                        '不足取消返回；独立规则，新周期待验' if n == 6 else '补体力不适用')
        catalog[task_id] = Capability(task_id, name, operation, stages, not blocks,
                                    bool(preview and not assets and p), tuple(blocks), pending,
                                    tuple(warnings), bool(p.get('return_ready', n != 6)), max_count,display,
                                    action, verification, evidence_sources(root,p,verification, scan=scan), digest,
                                    refill_scope, operation=='sweep', 20 if n == 4 else None, default_stage, default_target_mode)
    return catalog


def secret_capability(root, task_id):
    """Fresh per-row adapter check, after the worker's full-plan validation."""
    return _secret_capabilities(root, only=task_id, scan=ProvenanceScan())[task_id]


def capabilities(root=ROOT):
    root = Path(root)
    scan = ProvenanceScan()
    catalog = _secret_capabilities(root, scan=scan)
    # Top-level MOD-07 is not the numeric suffix 07 of a secret-dungeon task.
    fate_path = root/'modules/mod_07/profile.json'
    fate_blocks = []
    try:
        fate = read_json(fate_path)
        index = read_json(root/'modules/mod_07/assets.json')
        fate_blocks.extend(asset_errors(root, fate, scan=scan))
        for item in index['assets']:
            path = root/item['path']
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:
                fate_blocks.append('命运之扉素材缺失或变化：'+item['name'])
        digest = hashlib.sha256(fate_path.read_bytes()).hexdigest()
    except (OSError,ValueError,KeyError,TypeError) as error:
        fate, digest = {}, 'missing'
        fate_blocks.append('命运之扉配置读取失败：'+str(error))
    catalog['MOD-07'] = Capability(
        task_id='MOD-07', name='命运之扉扫荡', operation='fate_sweep', stages=(),
        can_execute=not fate_blocks, can_preview=not fate_blocks, blockers=tuple(fate_blocks), pending=(),
        warnings=('只按当前屏幕逐行扫荡；每次菜单读取免费次数，1/2次照常执行，0结束；非预期页面先返回主页面恢复。',),
        action='耗尽每日免费次数', display_state='耗尽每日免费次数',
        verification=fate.get('verification','待验证'), source_fingerprint=digest,
        sources=({'kind':'素材来源索引','path':str(root/'modules/mod_07/assets.json'),
                  'date':'2026-11-04','condition':'用户局部图及MaaFramework采样，非零结算待验','available':not fate_blocks},),
        refill_scope='真实体力弹框触发逐个使用汉堡，共用每日20个上限；不购买、不补次数；不统计扫荡券消耗', ticket_supported=False)
    arena_path = root/'modules/mod_05/profile.json'
    arena_blocks = []
    try:
        arena = read_json(arena_path)
        arena_blocks.extend(asset_errors(root, arena, scan=scan))
        index = read_json(root/'modules/mod_05/assets.json')
        for item in index['assets']:
            path = root/item['path']
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item['sha256']:
                arena_blocks.append('竞技场素材缺失或变化：'+item['name'])
        digest = hashlib.sha256(arena_path.read_bytes()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError) as error:
        arena, digest = {}, 'missing'
        arena_blocks.append('竞技场配置读取失败：'+str(error))
    catalog['MOD-05'] = Capability(
        task_id='MOD-05', name='竞技场挑战扫荡', operation='arena_quick', stages=(),
        can_execute=not arena_blocks, can_preview=not arena_blocks, blockers=tuple(arena_blocks), pending=(),
        warnings=('普通竞技场+3列快速战斗至门票不足；宝箱关闭后继续，不购买门票或资源。',),
        action='+3快速战斗至门票不足', display_state='+3快速战斗至门票不足',
        verification=arena.get('verification','待验证'), source_fingerprint=digest,
        sources=({'kind':'竞技场素材索引','path':str(root/'modules/mod_05/assets.json'),
                  'date':'2026-11-04','condition':'原生采样；非零速战和宝箱待实机验证','available':not arena_blocks},),
        refill_scope='门票不足退出；不购买、不补充，不使用秘境资源策略', ticket_supported=False)
    event_path = root/'modules/mod_02/profile.json'
    event_blocks = []
    try:
        from modules.mod_02.maa_port import validate_profile
        world_event = read_json(event_path)
        validate_profile(world_event, root)
        event_blocks.extend(asset_errors(root, world_event, scan=scan))
        digest = hashlib.sha256(event_path.read_bytes()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError) as error:
        world_event, digest = {}, 'missing'
        event_blocks.append('世界地图事件配置读取失败：'+str(error))
    catalog['MOD-02'] = Capability(
        task_id='MOD-02', name='世界地图事件扫荡', operation='world_event', stages=(),
        can_execute=not event_blocks, can_preview=not event_blocks, blockers=tuple(event_blocks), pending=(),
        warnings=('只检查当前一屏，优先森林巧遇，找不到则任选可用扫荡；一次后返回浮空城。',),
        max_count=1, action='单屏事件扫荡一次', display_state='单屏事件扫荡一次',
        verification=world_event.get('verification', '正常流程已实现；实机待验'), source_fingerprint=digest,
        sources=({'kind':'地图事件识别配置','path':str(event_path),
                  'date':'2026-11-06','condition':'实现及界面参考不代表实机闭环通过','available':event_path.is_file()},),
        refill_scope='无可用按钮或资源不足返回浮空城并记未完成；不购买、不补充资源', ticket_supported=False)
    # These are top-level fixed workflows, not secret-dungeon numeric suffixes.
    # Insertion order is the default UI order only; selections remain independent.
    for task_id, (name, operation, action) in DAILY_ACTIONS.items():
        profile_path = root/'modules'/task_id.lower().replace('-', '_')/'profile.json'
        index_path = root/'modules/daily_actions/assets.json'
        blocks = []
        try:
            from modules.daily_actions.maa_port import checked_template_hashes
            profile = read_json(profile_path)
            if profile.get('task_id') != task_id or profile.get('operation') != operation:
                blocks.append('任务编号或固定动作配置不匹配')
            # The shared daily index records runtime assets as path/sha256;
            # older dungeon indices use source/template pairs.
            blocks.extend(asset_errors(root, {key:value for key,value in profile.items()
                                               if key != 'source_index'}, scan=scan))
            index = read_json(index_path)
            hashes = checked_template_hashes(profile, root, index)
            digest = hashlib.sha256(profile_path.read_bytes()+json.dumps(hashes, sort_keys=True).encode()).hexdigest()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, ImportError) as error:
            profile, digest = {}, 'missing'
            blocks.append('日常操作配置读取失败：'+str(error))
        sources = [dict(kind='用户参考素材索引', path=str(scan.resolve(index_path)), date='2026-11-06',
                        condition='用户裁剪图；不代表完整设备流程已通过', available=index_path.is_file())]
        # Receipts describe verification, not execution eligibility. A missing
        # historical report remains visible without disabling current actions.
        for source in profile.get('verification_sources', []):
            if not isinstance(source, dict) or not isinstance(source.get('path'), str):
                continue
            path = scan.resolve(root/source['path'])
            sources.append(dict(source, path=str(path), available=path.is_file()))
        catalog[task_id] = Capability(
            task_id=task_id, name=name, operation=operation, stages=(),
            can_execute=not blocks, can_preview=not blocks, blockers=tuple(blocks), pending=(),
            warnings=('固定步骤执行一次；三项独立启用，历史记录不阻挡新执行。',),
            max_count=1, action=action, display_state=action,
            verification=profile.get('verification', '已实现；离线与设备验证分别记录'),
            source_fingerprint=digest,
            sources=tuple(sources),
            refill_scope=('不读取友情券库存、不核验消耗；按固定单次步骤返回'
                          if operation == 'friendship_summon' else '不使用秘境资源策略；按固定领取步骤返回'),
            ticket_supported=False)
    return catalog
