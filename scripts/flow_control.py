"""Windows controller. Scheduled actions run with the caller's interpreter."""
import argparse
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import psutil
import win32com.client
import win32con
import win32gui
import win32process
import win32ts
import winreg

import flowinone_host as host

ROOT = host.ROOT
RUNTIME = ROOT / ".flowinone_local" / "host"
USER = psutil.Process().username()
KEY = hashlib.sha256(f"{USER}|{ROOT}".casefold().encode()).hexdigest()[:16]
PREFIX = f"Flowinone-{KEY}-"
STATE = RUNTIME / f"{KEY}.json"
ACTIONS = ("host", "open", "close")
S4U, INTERACTIVE = 2, 3
EAGLE_STILL_RUNNING = 20
EAGLE_EXIT_HINT = (
    "Eagle 仍在執行，未強制終止。請等背景工作完成，"
    "在 Windows 系統匣右鍵點選 Eagle，選「關閉 Eagle」，並處理確認視窗。"
    "可用 flow.cmd status 確認狀態。"
)


class Control:
    """A stop request belongs to exactly one supervisor lifetime."""
    def __init__(self):
        self.token = uuid.uuid4().hex

    def publish(self, processes):
        process = psutil.Process()
        data = dict(token=self.token, pid=process.pid, created=process.create_time(),
                    **{name: child.pid for name, child in processes.items()})
        temp = STATE.with_suffix(".tmp")
        temp.write_text(json.dumps(data), encoding="utf8")
        temp.replace(STATE)

    def stop_requested(self):
        return (RUNTIME / self.token).exists()

    def cleanup(self):
        if STATE.exists() and json.loads(STATE.read_text())["token"] == self.token:
            STATE.unlink(missing_ok=True)
        (RUNTIME / self.token).unlink(missing_ok=True)


def running():
    try:
        data = json.loads(STATE.read_text())
        process = psutil.Process(data["pid"])
        if process.create_time() == data["created"] and process.username() == USER:
            return data
    except (FileNotFoundError, psutil.NoSuchProcess):
        pass
    return None


def scheduler():
    service = win32com.client.Dispatch("Schedule.Service")
    service.Connect()
    return service, service.GetFolder("\\")


def tasks(folder):
    return {task.Name[len(PREFIX):]: task for task in folder.GetTasks(1)
            if task.Name.startswith(PREFIX)}


def register(action, s4u=False, existing=None):
    service, folder = scheduler()
    definition = service.NewTask(0)
    settings = definition.Settings
    settings.ExecutionTimeLimit = "PT0S"
    settings.DisallowStartIfOnBatteries = False
    settings.StopIfGoingOnBatteries = False
    settings.MultipleInstances = 2  # Ignore another run while active.
    command = definition.Actions.Create(0)
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    command.Path = str(pythonw if pythonw.exists() else sys.executable)
    command.WorkingDirectory = str(ROOT)
    command.Arguments = subprocess.list2cmdline(
        ["-X", "utf8", str(Path(__file__).resolve()), "_" + action])
    mode = S4U if action == "host" and s4u else INTERACTIVE
    if existing:
        saved = existing.Definition.Actions.Item(1)
        if (saved.Path, saved.WorkingDirectory, saved.Arguments) == (
                command.Path, command.WorkingDirectory, command.Arguments):
            return existing
    return folder.RegisterTaskDefinition(PREFIX + action, definition, 6, USER, None, mode)


def mode_of(registered):
    return "host" in registered and registered["host"].Definition.Principal.LogonType == S4U


def launch(action, ready):
    registered = tasks(scheduler()[1])
    s4u = mode_of(registered)
    if action != "host" or not s4u:
        desktop_session()
    # Rebind if the caller switched Python environments.
    task = register(action, s4u, registered.get(action))
    instance = task.Run("")
    if not instance:
        raise RuntimeError("無法啟動排程，請確認 Windows 桌面已登入。")
    deadline = time.monotonic() + 50
    while time.monotonic() < deadline:
        if ready():
            return
        if task.State not in (2, 4) and (result := task.LastTaskResult):
            if action == "close" and result == EAGLE_STILL_RUNNING:
                raise RuntimeError(EAGLE_EXIT_HINT)
            raise RuntimeError(f"{action} 排程失敗 ({result})，請查看 flow.cmd logs。")
        time.sleep(.5)
    raise RuntimeError(f"{action} 等候逾時，請查看 flow.cmd logs。")


def flow(action):
    data = running()
    if action == "stop":
        if data:
            process = psutil.Process(data["pid"])
            (RUNTIME / data["token"]).touch()
            process.wait(15)
        elif host.Host.port_busy():
            raise RuntimeError("5894 由其他程序或前景終端機使用，未停止。")
        print("Flowinone 已停止")
    else:
        if not data:
            if host.Host.port_busy():
                raise RuntimeError("5894 已被使用，未啟動第二組服務。")
            launch("host", running)
        if not host.Host.web_ready():
            raise RuntimeError("Web 未就緒，請查看 flow.cmd logs。")
        print("Flowinone Web + Worker 已就緒", host.URL)


def desktop_session():
    sessions = set()
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() != "explorer.exe":
            continue
        try:
            if process.username() == USER:
                sessions.add(win32ts.ProcessIdToSessionId(process.pid))
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            continue
    if len(sessions) != 1:
        raise RuntimeError("請確認目前帳戶已登入唯一的 Windows 桌面。")
    return sessions.pop()


def eagle_path():
    candidates = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            base = r"Software\Microsoft\Windows\CurrentVersion"
            for key, value in ((r"App Paths\Eagle.exe", ""), (r"Uninstall\Eagle", "DisplayIcon")):
                try:
                    with winreg.OpenKey(hive, base + "\\" + key, 0, winreg.KEY_READ | view) as entry:
                        icon = winreg.QueryValueEx(entry, value)[0]
                        candidates.append(Path(os.path.expandvars(icon.rsplit(",", 1)[0].strip('"'))))
                except OSError:
                    pass
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if directory := os.getenv(variable):
            candidates.extend(Path(directory) / prefix / "Eagle/Eagle.exe"
                              for prefix in ("", "Programs"))
    for path in candidates:
        if path.name.lower() == "eagle.exe" and path.is_file():
            return path
    raise RuntimeError("找不到 Eagle.exe，請確認 Eagle 已安裝。")


def eagle_processes(session):
    owned = set()
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").lower() != "eagle.exe":
            continue
        try:
            if process.username() == USER and win32ts.ProcessIdToSessionId(process.pid) == session:
                if Path(process.exe()) == eagle_path():
                    owned.add(process.pid)
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            continue
    listeners = {c.pid for c in psutil.net_connections("tcp")
                 if c.status == "LISTEN" and c.laddr.port == 41595}
    if listeners - owned:
        raise RuntimeError("41595 由其他帳戶、工作階段或程式使用，未操作 Eagle。")
    return owned


def eagle_ready():
    connection = http.client.HTTPConnection("127.0.0.1", 41595, timeout=2)
    try:
        connection.request("GET", "/api/application/info")
        response = connection.getresponse()
        return response.status == 200 and json.load(response).get("status") == "success"
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        connection.close()


def desktop_action(action):
    session = desktop_session()
    if session != win32ts.ProcessIdToSessionId(os.getpid()):
        raise RuntimeError("Eagle 排程與桌面工作階段不同。")
    owned = eagle_processes(session)
    if action == "open":
        if not owned:
            subprocess.Popen([str(eagle_path())])
        return 0

    def close_window(hwnd, _):
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if pid in owned and win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return True

    win32gui.EnumWindows(close_window, None)
    for _ in range(20):
        if not eagle_processes(session):
            return 0
        time.sleep(.5)
    if not eagle_processes(session):
        return 0
    print(EAGLE_EXIT_HINT)
    return EAGLE_STILL_RUNNING


def eagle(action):
    session = desktop_session()
    owned = eagle_processes(session)
    if action == "status":
        print("Eagle", "執行中" if owned else "已停止",
              "API 已連線" if owned and eagle_ready() else "API 未連線")
    elif action == "start":
        if not (owned and eagle_ready()):
            launch("open", lambda: eagle_processes(session) and eagle_ready())
        print("Eagle API 已就緒")
    else:
        if owned:
            launch("close", lambda: not eagle_processes(session))
        print("Eagle 已停止")


def scheduled(action):
    with (RUNTIME / "control.log").open("a", encoding="utf8") as log, \
            redirect_stdout(log), redirect_stderr(log):
        try:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), action, flush=True)
            if action == "host":
                os.environ.update(FLOWINONE_HEADLESS="1", PYTHONUTF8="1")
                control = Control()
                try:
                    return host.main(control)
                finally:
                    control.cleanup()
            return desktop_action(action)
        except Exception as error:
            print(error)
            return 1


def show_status():
    data = running()
    if data:
        print("Web", "已就緒" if host.Host.web_ready() else "未就緒",
              "Worker", "執行中" if psutil.pid_exists(data["worker"]) else "已停止")
    else:
        print("Flowinone", "5894 已占用（前景或其他程序）" if host.Host.port_busy() else "已停止")
    registered = tasks(scheduler()[1])
    print("排程", ", ".join(sorted(registered)) or "尚未建立",
          "S4U" if mode_of(registered) else "桌面登入模式")
    try:
        eagle("status")
    except RuntimeError as error:
        print("Eagle", error)


def logs():
    for name in ("control", "web", "worker"):
        path = RUNTIME / f"{name}.log"
        if path.is_file():
            print(f"--- {path.name} ---")
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 8192))
                print("\n".join(stream.read().decode("utf8", "replace").splitlines()[-20:]))


def main():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    if len(sys.argv) == 2 and sys.argv[1] in {f"_{name}" for name in ACTIONS}:
        return scheduled(sys.argv[1][1:])
    parser = argparse.ArgumentParser(description="Flowinone Windows 控制台")
    parser.add_argument("target", nargs="?", default="status",
                        choices=["start", "stop", "restart", "status", "eagle", "all",
                                 "setup", "logs", "gui"])
    parser.add_argument("action", nargs="?", choices=["start", "stop", "restart", "status"])
    parser.add_argument("--s4u", action="store_true", help="setup 時允許背景服務在登出後執行")
    args = parser.parse_args()
    if args.s4u and args.target != "setup":
        parser.error("--s4u 只適用於 setup")
    if args.action and args.target not in ("eagle", "all"):
        parser.error("只有 eagle 和 all 接受第二個指令")
    if args.target == "gui":
        return subprocess.call(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy",
                                "Bypass", "-File", str(ROOT / "scripts/flow_gui.ps1"), sys.executable])
    if args.target == "setup":
        for action in ACTIONS:
            register(action, args.s4u)
        print("已設定排程", PREFIX, "S4U" if args.s4u else "桌面登入模式", sys.executable)
    elif args.target == "logs":
        logs()
    elif args.target == "eagle" and args.action in (None, "status"):
        eagle("status")
    elif args.target == "status" or (args.target == "all" and args.action in (None, "status")):
        show_status()
    else:
        verb = args.action or args.target
        services = {"all": [eagle, flow], "eagle": [eagle]}.get(args.target, [flow])
        if verb in ("stop", "restart"):
            for service in reversed(services):
                service("stop")
        if verb in ("start", "restart"):
            for service in services:
                service("start")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"操作失敗：{error}", file=sys.stderr)
        sys.exit(1)
