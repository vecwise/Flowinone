"""Opt-in smoke check on a signed-in Windows desktop, using isolated dummy services."""
from pathlib import Path
import json
import shutil
import socket
import subprocess
import sys
import tempfile

import flow_control as control


def check(root):
    scripts = root / "scripts"
    scripts.mkdir()
    shutil.copy(control.ROOT / "flow.cmd", root)
    for name in ("flow_control.py", "flowinone_host.py"):
        shutil.copy(control.ROOT / "scripts" / name, scripts)
    # Keep the real supervisor, job objects and lock. Never import the live application.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (root / "readyz").write_text("ok")
    launcher = scripts / "flowinone_host.py"
    source = launcher.read_text(encoding="utf8").replace("5894", str(port))
    launcher.write_text(source + f"""
preflight = report_chrome_bookmarks = report_eagle = lambda: None
def command(self, component):
    if component == 'web':
        return [sys.executable, '-m', 'http.server', '{port}', '--bind', '127.0.0.1']
    return [sys.executable, '-c', 'import time; time.sleep(120)']
Host.command = command
""", encoding="utf8")

    def run(*args):
        subprocess.run(["cmd", "/c", "flow.cmd", *args], cwd=root, check=True, timeout=65)

    prefix = subprocess.check_output([sys.executable, "-c", "import flow_control; print(flow_control.PREFIX)"],
                                     cwd=scripts, text=True).strip()
    assert prefix.startswith("Flowinone-") and prefix != control.PREFIX
    folder = control.scheduler()[1]
    assert not any(t.Name.startswith(prefix) for t in folder.GetTasks(1))
    state = root / ".flowinone_local" / "host" / (prefix.split("-")[1] + ".json")
    try:
        run("setup")
        run("start")
        first = json.loads(state.read_text())
        run("start")
        assert json.loads(state.read_text()) == first
        run("restart")
        assert json.loads(state.read_text())["token"] != first["token"]
        run("stop")
        assert not state.exists()
    except Exception:
        run("logs")
        raise
    finally:
        for task in folder.GetTasks(1):
            if task.Name.startswith(prefix):
                task.Stop(0)
                folder.DeleteTask(task.Name, 0)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="flow test ") as directory:
        check(Path(directory))
