"""Resolve the Windows game itself without running its elevated launcher."""
from pathlib import Path
import winreg


_UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
_CLIENT = "Langrisser.exe"
_CHOOSE = "请在「连接设置」中选择游戏目录内的 Client\\Langrisser.exe。"


def _installed_clients():
    # The publisher registers the launcher, with the game in a sibling folder.
    for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _UNINSTALL, 0, winreg.KEY_READ | view) as apps:
                for index in range(winreg.QueryInfoKey(apps)[0]):
                    try:
                        with winreg.OpenKey(apps, winreg.EnumKey(apps, index)) as app:
                            if winreg.QueryValueEx(app, "DisplayName")[0] != "紫龙游戏启动器":
                                continue
                            location = winreg.QueryValueEx(app, "InstallLocation")[0]
                            if isinstance(location, str) and Path(location).name.lower() == "launcher":
                                yield Path(location).parent / "Client" / _CLIENT
                    except OSError:
                        continue
        except OSError:
            continue


def _client(path):
    if not path.is_absolute() or len(path.drive) != 2 or path.name.lower() != _CLIENT.lower():
        return None
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if (len(path.drive) == 2 and path.name.lower() == _CLIENT.lower() and path.is_file()
            and (path.parent / "Langrisser_Data").is_dir() and (path.parent / "UnityPlayer.dll").is_file()):
        return path
    return None


def resolve_client(config):
    selected = config.get("windows_client_path")
    if selected:
        client = _client(Path(selected)) if isinstance(selected, (str, Path)) else None
        if not client:
            raise ValueError("已选游戏客户端无效。" + _CHOOSE)
        return client
    clients = {client for path in _installed_clients() if (client := _client(path))}
    if len(clients) != 1:
        raise ValueError(("发现多个游戏客户端。" if clients else "未找到游戏客户端。") + _CHOOSE)
    return clients.pop()
