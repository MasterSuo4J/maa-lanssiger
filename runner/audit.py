"""Read-only audits of original module journals. Never creates or repairs a ledger."""
import hashlib
import json
from pathlib import Path


def rows(path):
    path = Path(path)
    if not path.exists():
        return []
    value = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if any(not isinstance(row, dict) for row in value):
        raise ValueError("账本格式错误")
    return value


def indexed_pending(path, *, temple=False, treasure=False, gym=False):
    pending = None
    records = rows(path)
    for index, row in enumerate(records):
        if type(row.get("id")) is not int or row["id"] != index:
            raise ValueError("账本序号错误")
        event = row.get("event")
        if event == "reserve":
            pending = index
        elif event == "verified" and pending is not None and row.get("reservation") == pending:
            before = records[pending]
            if row.get('verification_basis')=='daily_reward' and gym:
                from shared.rewards import reward_progress
                if not reward_progress(before['before']['reward'],row['after']['reward'],
                                       before['before']['total'],row['after']['total']):
                    raise ValueError('每日奖励核销错误')
            elif gym:
                if (row["after"]["reward"] != before["before"]["reward"] - 1
                        or before["before"]["stamina"] - row["after"]["stamina"] != before["cost"]
                        or row["after"]["total"] != before["before"]["total"]):
                    raise ValueError("兄贵账本核销差额错误")
            elif temple:
                if before["before"] != 1 or row["after"] != 0:
                    raise ValueError("神殿核销差额错误")
            elif treasure:
                if not 0 <= row["after"] < before["before"]:
                    raise ValueError("宝藏核销差额错误")
            elif isinstance(before["before"]["reward"], dict):
                b, a = before["before"], row["after"]
                if (a["reward"]["total"] != b["reward"]["total"]
                        or a["reward"]["remaining"] != b["reward"]["remaining"] - 1
                        or b["stamina"] - a["stamina"] != before["cost"]):
                    raise ValueError("奖励/体力核销差额错误")
            else:
                if (row["after"]["reward"] != before["before"]["reward"] - 1
                        or before["before"]["stamina"] - row["after"]["stamina"] != before["cost"]):
                    raise ValueError("特训屋核销差额错误")
            if isinstance(before['before'],dict) and 'tickets' in before['before'] and row['after'].get('tickets')!=before['before']['tickets']-1:
                raise ValueError('扫荡通行证核销差额错误')
            pending = None
        elif treasure and event == "review" and pending is not None and row.get("reservation") == pending:
            if row.get("observed_reward") != records[pending]["before"] or not row.get("evidence"):
                raise ValueError("宝藏复核记录错误")
        elif (treasure and event == "resolved_no_decrement" and pending is not None
              and row.get("reservation") == pending and row.get("authorization")
              and row.get("observed_reward") == records[pending]["before"]
              and any(r.get("event") == "review" and r.get("reservation") == pending for r in records[:index])):
            pending = None
        elif temple and event == "confirm_attempt" and pending is not None and row.get("reservation") == pending:
            pass
        else:
            raise ValueError("账本事件顺序错误")
    return [] if pending is None else [f"{Path(path).name}：历史预约 {pending} 未核销，仅供追溯"]


def round_pending(path):
    records = rows(path)
    head, reserved, verified = "0" * 64, set(), set()
    for index, row in enumerate(records):
        plain = {k: v for k, v in row.items() if k != "hash"}
        digest = hashlib.sha256(json.dumps(plain, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if row.get("seq") != index or row.get("previous") != head or row.get("hash") != digest:
            raise ValueError("原轮次账本哈希链错误")
        head = digest
        if row["event"] == "reserve":
            reserved.add(index)
        elif row["event"] == "verified":
            token = row["data"]["reservation"]
            if token not in reserved or token in verified:
                raise ValueError("原轮次账本核销错误")
            verified.add(token)
    return [] if reserved == verified else [f"{Path(path).name}：原轮次存在未决消费"]


def ledger_observations(root, number):
    """Read historical diagnostics. These are never execution requirements."""
    root = Path(root)
    directory = root / f"runs/mod_01_{number:02d}"
    try:
        from shared.sweep_journal import SweepJournal
        reward_max = 3
        if number == 4 and (directory/'batches.jsonl').is_file():
            profile_path = root/'modules/mod_01_04/profile.json'
            reward_max = json.loads(profile_path.read_text(encoding='utf8'))['reward_max']
        batches=SweepJournal(directory/'batches.jsonl', reward_max=reward_max)
        if batches.pending is not None:
            return [f'batches.jsonl：历史批次预约 {batches.pending} 未核销，仅供追溯']
        if number == 1:
            result = indexed_pending(directory / "consumption.jsonl", gym=True)
            for path in sorted((root / "runs/rounds").glob("*.jsonl")):
                result.extend(round_pending(path))
            return result
        if number in (2, 3, 4, 7):
            return indexed_pending(directory / "consumption.jsonl", temple=number == 7, treasure=number == 4)
        if number == 5:
            result = indexed_pending(directory / 'production.jsonl')
            for path in sorted(directory.glob("consumption*.jsonl")):
                result.extend(round_pending(path))
            return result
        if number == 6:
            if (directory / "confirmations.jsonl").exists():
                from modules.mod_01_06.journal import ConfirmationJournal
                ConfirmationJournal(directory / 'confirmations.jsonl').reconciled_runs()
            return []
        if number == 8:
            records = rows(directory / "consumption.jsonl")
            reserved, settled, released = set(), set(), set()
            for row in records:
                if row.get("event") == "reserve":
                    key = row.get("run_id")
                    if not key or key in reserved:
                        raise ValueError("律定预约错误")
                    reserved.add(key)
                elif row.get("event") == "settled":
                    key = row.get("run_id")
                    if key not in reserved or key in settled or key in released:
                        raise ValueError("律定核销错误")
                    settled.add(key)
                elif row.get('event')=='released_unknown':
                    from modules.mod_01_08.journal import PathJournal
                    key=row.get('run_id')
                    if key not in reserved or key in settled or key in released:
                        raise ValueError('律定未知结果放行记录错误')
                    PathJournal.validate_release(row)
                    released.add(key)
                elif row.get("event") not in ("confirm_input", "uncertain", "reconcile_observation"):
                    raise ValueError("律定未知账本事件")
            return [f"律定历史预约未核销：{key}，当前执行读取游戏奖励" for key in sorted(reserved - settled - released)]
        if number == 9:
            pending = None
            for row in rows(directory / "claims.jsonl"):
                if row.get("event") == "claim_reserved" and row.get("run_id"):
                    pending = row["run_id"]
                elif row.get("event") == "claim_verified" and pending and row.get("run_id") == pending:
                    pending = None
                else:
                    raise ValueError("领取账本顺序错误")
            return [] if pending is None else ["历史领取预约未核销，当前执行读取按钮状态"]
        return []
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        return [f"历史账本读取提示（不锁定任务）：{error}"]


def ledger_blocks(root, number):
    """Compatibility API: history cannot disable a task (user rule 2026-11-03)."""
    return []
