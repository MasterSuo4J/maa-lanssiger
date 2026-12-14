"""python -m ui; --check PRESET is entirely offline."""
import argparse
import json


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", metavar="PRESET", help="离线检查预设的结构及执行门槛，不连接设备")
    parser.add_argument("--mode", choices=("execute", "preview"), default="execute")
    parser.add_argument("--smoke-test", action="store_true", help="创建实际Tk窗口后关闭；不操作设备")
    parser.add_argument("--permission-restart", metavar="SHA256", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.check:
        from runner.catalog import capabilities
        from runner.plan import parse_plan, validate_mode, estimate, migrate_preset
        from runner.storage import read_json
        try:
            catalog = capabilities()
            source, notes = migrate_preset(read_json(args.check), catalog)
            plan = parse_plan(source, catalog)
            validate_mode(plan, catalog, args.mode)
            print(json.dumps(dict(status="checked_offline", plan=plan.to_dict(), migration_notes=notes, resources=estimate(plan, catalog,effective=True)), ensure_ascii=False))
            return 0
        except (OSError, ValueError) as error:
            print(str(error))
            return 2
    from .app import App
    app = App()
    if args.permission_restart:
        from .windows_permission import configuration_digest
        if configuration_digest(app.editor_value()) == args.permission_restart:
            notice = "已恢复启动前的配置。请在此窗口重新点击需要的“执行”“设备预览”或“连接检查”。"
        else:
            notice = "当前配置与启动前不同，请先核对客户端与任务，再开始。"
        app.state.set(notice)
        app.log(notice)
    if args.smoke_test:
        app.root.after(700, app.root.destroy)
    app.root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
