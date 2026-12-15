"""Offline Windows launcher and control panel contracts."""
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows control panel")


@pytest.fixture
def ctl(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("flow_control")
    monkeypatch.setattr(module, "RUNTIME", tmp_path)
    monkeypatch.setattr(module, "STATE", tmp_path / "state.json")
    return module


def test_all_restart_order(ctl, monkeypatch):
    calls = []
    monkeypatch.setattr(ctl, "flow", lambda action: calls.append(("flow", action)))
    monkeypatch.setattr(ctl, "eagle", lambda action: calls.append(("eagle", action)))
    monkeypatch.setattr(sys, "argv", ["flow.cmd", "all", "restart"])
    assert ctl.main() == 0
    assert calls == [("flow", "stop"), ("eagle", "stop"), ("eagle", "start"), ("flow", "start")]


def test_stop_token_is_scoped_to_current_host(ctl):
    first, second = ctl.Control(), ctl.Control()
    first.publish({"worker": SimpleNamespace(pid=1)})
    (ctl.RUNTIME / ctl.running()["token"]).touch()
    assert first.stop_requested()
    second.publish({"worker": SimpleNamespace(pid=2)})
    first.cleanup()
    assert not second.stop_requested()
    assert ctl.running()["worker"] == 2
    second.cleanup()
    assert ctl.running() is None


@pytest.mark.parametrize("user,session", [("other", 5), (None, 6)])
def test_foreign_listener_never_receives_close(ctl, monkeypatch, user, session):
    proc = SimpleNamespace(info={"name": "Eagle.exe"}, pid=88, username=lambda: user or ctl.USER)
    listener = SimpleNamespace(status="LISTEN", laddr=SimpleNamespace(port=41595), pid=88)
    monkeypatch.setattr(ctl.psutil, "process_iter", lambda _: [proc])
    monkeypatch.setattr(ctl.psutil, "net_connections", lambda _: [listener])
    monkeypatch.setattr(ctl.win32ts, "ProcessIdToSessionId", lambda _: session)
    monkeypatch.setattr(ctl, "desktop_session", lambda: 5)
    monkeypatch.setattr(ctl, "launch", lambda *_: pytest.fail("must not start task"))
    with pytest.raises(RuntimeError, match="41595"):
        ctl.eagle("stop")


def test_eagle_start_waits_for_api_and_does_not_duplicate(ctl, monkeypatch, tmp_path):
    commands = []
    owned = set()
    executable = tmp_path / "Eagle.exe"
    monkeypatch.setattr(ctl, "desktop_session", lambda: 2)
    monkeypatch.setattr(ctl.win32ts, "ProcessIdToSessionId", lambda _: 2)
    monkeypatch.setattr(ctl, "eagle_processes", lambda _: owned)
    monkeypatch.setattr(ctl, "eagle_path", lambda: executable)
    monkeypatch.setattr(ctl.subprocess, "Popen", commands.append)
    responses = iter([False, True, True])
    monkeypatch.setattr(ctl, "eagle_ready", lambda: next(responses))

    def launch(action, ready):
        assert action == "open"
        ctl.desktop_action(action)
        owned.add(42)
        assert not ready()
        assert ready()

    monkeypatch.setattr(ctl, "launch", launch)
    ctl.eagle("start")
    ctl.eagle("start")
    assert commands == [[str(executable)]]


@pytest.mark.parametrize("visible", [True, False])
def test_tray_process_is_not_reported_as_stopped(ctl, monkeypatch, capsys, visible):
    messages = []
    monkeypatch.setattr(ctl, "desktop_session", lambda: 2)
    monkeypatch.setattr(ctl.win32ts, "ProcessIdToSessionId", lambda _: 2)
    monkeypatch.setattr(ctl, "eagle_processes", lambda _: {42})
    monkeypatch.setattr(ctl.win32gui, "EnumWindows", lambda fn, arg: [fn(n, arg) for n in (42, 43)])
    monkeypatch.setattr(ctl.win32process, "GetWindowThreadProcessId", lambda n: (1, n))
    monkeypatch.setattr(ctl.win32gui, "IsWindowVisible", lambda _: visible)
    monkeypatch.setattr(ctl.win32gui, "GetWindowText", lambda _: "Eagle")
    monkeypatch.setattr(ctl.win32gui, "PostMessage", lambda *args: messages.append(args))
    monkeypatch.setattr(ctl.time, "sleep", lambda _: None)
    task = SimpleNamespace(State=3)

    def run(_):
        task.LastTaskResult = ctl.scheduled("close")
        return True

    task.Run = run
    monkeypatch.setattr(ctl, "scheduler", lambda: (None, None))
    monkeypatch.setattr(ctl, "tasks", lambda _: {})
    monkeypatch.setattr(ctl, "register", lambda action, *_: task if action == "close" else pytest.fail())
    monkeypatch.setattr(ctl.host.Host, "port_busy", lambda: False)
    monkeypatch.setattr(sys, "argv", ["flow.cmd", "all", "stop"])
    with pytest.raises(RuntimeError, match="Eagle 仍在執行.*系統匣.*關閉 Eagle"):
        ctl.main()
    output = capsys.readouterr().out
    assert "Flowinone 已停止" in output
    assert "Eagle 已停止" not in output
    assert messages == ([(42, ctl.win32con.WM_CLOSE, 0, 0)] if visible else [])


def test_cmd_uses_callers_python_in_renamed_checkout(tmp_path):
    root = tmp_path / "renamed 專案"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for cmd, script in [("flow.cmd", "flow_control.py"), ("啟動 Flowinone.cmd", "flowinone_host.py")]:
        shutil.copy(ROOT / cmd, root)
        (scripts / script).write_text(
            "import sys; print(sys.executable); print(sys.argv[1])", encoding="utf8")
        result = subprocess.check_output(["cmd", "/c", cmd, "--no-browser"], cwd=root, text=True)
        assert result.splitlines() == [sys.executable, "--no-browser"]


def test_all_start_uses_active_conda_when_path_is_shadowed(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(ROOT / "flow.cmd", tmp_path)
    shutil.copy(ROOT / "scripts/flow_control.py", scripts / "controller.py")
    shutil.copy(ROOT / "scripts/flowinone_host.py", scripts)
    (scripts / "flow_control.py").write_text(
        "import controller as ctl\n"
        "ctl.eagle = lambda action: print('eagle', action)\n"
        "ctl.flow = lambda action: print('flow', action)\n"
        "raise SystemExit(ctl.main())\n", encoding="utf8")
    shadow = tmp_path / "other"
    shadow.mkdir()
    (shadow / "python.cmd").write_text("@exit /b 77\n", encoding="ascii")
    monkeypatch.setenv("PATH", str(shadow), prepend=os.pathsep)
    monkeypatch.setenv("CONDA_PREFIX", str(Path(sys.executable).parent))
    result = subprocess.run(["cmd", "/d", "/c", "flow.cmd", "all", "start"],
                            cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["eagle start", "flow start"]


def test_powershell_activation_without_profile():
    # The CI runner already activated Conda. Start a fresh shell and leave
    # inherited environments before checking that activation changes this shell.
    script = r"""
$ErrorActionPreference = 'Stop'
(& $env:CONDA_EXE shell.powershell hook) | Out-String | Invoke-Expression
while ([int]$env:CONDA_SHLVL -gt 0) {
    $level = [int]$env:CONDA_SHLVL
    conda deactivate
    if ([int]$env:CONDA_SHLVL -ge $level) { throw 'Conda deactivate failed' }
}
conda activate py3.11
if ($env:CONDA_PREFIX -ne $env:EXPECTED_PREFIX) { throw 'Conda prefix did not change' }
if ((Get-Command python).Source -ne "$env:EXPECTED_PREFIX\python.exe") { throw 'Wrong Python' }
python -c "import win32com.client"
exit $LASTEXITCODE
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   env=dict(os.environ, EXPECTED_PREFIX=sys.prefix), check=True, timeout=60)


@pytest.mark.parametrize("width", [1280, 1440])
def test_windows_forms_status_and_click(tmp_path, width):
    panel = tmp_path / "flow_gui.ps1"
    shutil.copy(ROOT / "scripts/flow_gui.ps1", panel)
    (tmp_path / "flow_control.py").write_text(
        'import sys; print("result", *sys.argv[1:])', encoding="utf8")
    # Run the real form's message loop with a synthetic backend.
    driver = tmp_path / "driver.ps1"
    driver.write_text(r"""
param($Python, [int]$Width)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$probe = New-Object Windows.Forms.Timer
$probe.Interval = 100
$probe.Add_Tick({
    if (!$form.Visible -or $script:pending) { return }
    if ($form.Width -gt $Width -or $form.Height -gt 900) { exit 2 }
    if ($status.Text -ne 'result status') { exit 3 }
    if (!$script:clicked) {
        $script:clicked = $true
        ($form.Controls | Where-Object Tag -eq 'eagle restart').PerformClick()
    } else {
        if ($output.Text -ne 'result eagle restart') { exit 4 }
        $form.Close()
    }
})
$probe.Start()
. "$PSScriptRoot\flow_gui.ps1" -Python $Python
if (!$script:clicked) { exit 5 }
""", encoding="utf-8-sig")
    subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass",
                    "-File", str(driver), sys.executable, str(width)], check=True, timeout=20)
