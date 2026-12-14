"""Editable UI state includes unchecked tasks and incomplete edits, unlike a runnable plan."""


def restore_drafts(value, catalog):
    if not isinstance(value, dict) or value.get("version") != 1:
        raise ValueError("界面配置版本不兼容")
    if value.get("client") not in ("android", "windows"):
        raise ValueError("未知客户端类型")
    if not all(isinstance(value.get(key), str) for key in ("name", "android_address", "current")):
        raise ValueError("界面配置字段损坏")
    tasks = value.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("界面任务列表损坏")

    order, selected, drafts = [], set(), {}
    for task in tasks:
        if not isinstance(task, dict) or not isinstance(task.get("task_id"), str):
            raise ValueError("界面任务字段损坏")
        key = task["task_id"]
        if key not in catalog or key in drafts or type(task.get("selected")) is not bool:
            raise ValueError(f"界面任务缺失、重复或勾选值损坏：{key}")
        rows = task.get("stages")
        if not isinstance(rows, list):
            raise ValueError(f"关卡列表损坏：{key}")
        draft = dict(task_id=key, operation=catalog[key].operation, stages=[])
        stage_keys = set()
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("stage_key"), str)
                    or row["stage_key"] in stage_keys or type(row.get("max_sweeps")) not in (int, str)):
                raise ValueError(f"关卡行损坏：{key}")
            stage_keys.add(row["stage_key"])
            draft["stages"].append(dict(stage_key=row["stage_key"], max_sweeps=row["max_sweeps"]))
        if "max_sweeps" in task:
            if type(task["max_sweeps"]) not in (int, str):
                raise ValueError(f"任务次数损坏：{key}")
            draft["max_sweeps"] = task["max_sweeps"]
        order.append(key)
        drafts[key] = draft
        if task["selected"]:
            selected.add(key)

    # New catalog entries are deliberately appended unchecked.
    for key, cap in catalog.items():
        if key not in drafts:
            order.append(key)
            drafts[key] = dict(task_id=key, operation=cap.operation, stages=[])
    return order, selected, drafts
