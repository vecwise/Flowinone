"""Foreground lifecycle regressions, including a real controlling terminal."""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time

import pytest

if sys.platform == "darwin":
    import pty

from scripts import flowinone_host
from scripts.flowinone_host import Host, preflight, report_chrome_bookmarks


pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "win32"), reason="desktop launcher")


@pytest.fixture
def host(tmp_path, monkeypatch):
    instance = Host(tmp_path)
    monkeypatch.setattr(instance, "port_busy", lambda: False)
    monkeypatch.setattr(instance, "web_ready", lambda: True)
    monkeypatch.setattr(instance, "command", lambda _: [
        sys.executable, "-c", "import time; time.sleep(60)",
    ])
    return instance


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_occupied_port_leaves_other_services_alone(host, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(host, "port_busy", lambda: True)
    monkeypatch.setattr(host, "load", lambda _: pytest.fail("must not start"))
    with pytest.raises(RuntimeError, match="5894") as error:
        host.run(open_browser=False)
    assert host.processes == {}
    if platform == "darwin":
        assert "lsof -nP -iTCP:5894 -sTCP:LISTEN" in str(error.value)
        assert "SSH" in str(error.value)


def test_failed_worker_start_reaps_web(host, monkeypatch):
    started = []
    load = host.load

    def load_component(name):
        if name == "worker":
            raise RuntimeError("worker spawn failed")
        load(name)
        started.append(host.processes[name])

    monkeypatch.setattr(host, "load", load_component)
    with pytest.raises(RuntimeError, match="worker spawn failed"):
        host.run(open_browser=False)
    assert started[0].poll() is not None
    assert host.processes == {}


def test_exited_worker_stops_web_even_with_zero_exit_code(host, monkeypatch):
    started = []
    load = host.load
    command = host.command
    monkeypatch.setattr(host, "command", lambda name: (
        [sys.executable, "-c", "pass"] if name == "worker" else command(name)
    ))

    def load_component(name):
        load(name)
        started.append(host.processes[name])

    monkeypatch.setattr(host, "load", load_component)
    with pytest.raises(RuntimeError, match="worker 已退出"):
        host.run(open_browser=False)
    assert all(process.poll() is not None for process in started)
    assert host.processes == {}


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows Job Objects")
def test_windows_host_exit_reaps_both_services(tmp_path):
    import win32api
    import win32con
    import win32event

    # A closed terminal can end the supervisor without running Host.stop().
    script = """
import sys, time
from pathlib import Path
from scripts.flowinone_host import Host
host = Host(Path(sys.argv[1]))
host.command = lambda name: [sys.executable, '-c', 'import time; time.sleep(30)']
for name in ('web', 'worker'):
    host.load(name)
    print(host.processes[name].pid, flush=True)
time.sleep(30)
"""
    with subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=flowinone_host.ROOT, stdout=subprocess.PIPE, text=True,
    ) as supervisor:
        try:
            services = [
                win32api.OpenProcess(win32con.SYNCHRONIZE, False, int(supervisor.stdout.readline()))
                for _ in range(2)
            ]
            assert win32event.WaitForMultipleObjects(services, False, 0) == win32event.WAIT_TIMEOUT
        finally:
            supervisor.kill()
        assert win32event.WaitForMultipleObjects(services, True, 5000) == win32event.WAIT_OBJECT_0


def _read_until(fd, expected, timeout=10):
    output = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Large suites can allocate descriptors beyond select()'s macOS limit.
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            readable = selector.select(0.1)
        if readable:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
            if expected.encode() in output:
                return output.decode(errors="replace")
    pytest.fail(f"terminal did not show {expected!r}: {output.decode(errors='replace')}")


def _wait_exited(pid, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result, status = os.waitpid(pid, os.WNOHANG)
        if result:
            return os.waitstatus_to_exitcode(status)
        time.sleep(0.05)
    pytest.fail("supervisor survived terminal shutdown")


@contextmanager
def _terminal_supervisor(tmp_path):
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "from pathlib import Path\n"
        "from scripts.flowinone_host import Host\n"
        f"host = Host(Path({str(tmp_path)!r}))\n"
        "def command(name):\n"
        f"    path = str(Path({str(tmp_path)!r}) / (name + '.pid'))\n"
        "    child = 'import os, time; from pathlib import Path; ' + "
        "f'Path({path!r}).write_text(str(os.getpid())); time.sleep(60)'\n"
        "    return [sys.executable, '-u', '-c', child]\n"
        "host.command = command\n"
        "host.port_busy = lambda: False\n"
        "host.web_ready = lambda: True\n"
        "host.run(open_browser=False)\n",
        encoding="utf-8",
    )
    pid, master = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, str(runner)])
    child_pids = []
    reaped = False
    try:
        _read_until(master, "Flowinone 已啟動")
        child_pids = [int((tmp_path / f"{name}.pid").read_text()) for name in ("web", "worker")]
        yield pid, master, child_pids
        exit_code = _wait_exited(pid)
        reaped = True
        assert exit_code == 0
        for child in child_pids:
            with pytest.raises(ProcessLookupError):
                os.kill(child, 0)
    finally:
        try:
            os.close(master)
        except OSError:
            pass
        if not reaped:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        for child in child_pids:
            try:
                os.killpg(child, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.skipif(sys.platform != "darwin", reason="requires a POSIX terminal")
@pytest.mark.parametrize("shutdown", ["close-terminal", "ctrl-c", "terminate"])
def test_terminal_shutdown_reaps_both_services(tmp_path, shutdown):
    with _terminal_supervisor(tmp_path) as (pid, master, children):
        assert all(os.getsid(child) == pid for child in children)
        if shutdown == "close-terminal":
            os.close(master)  # Kernel sends SIGHUP when the controlling terminal closes.
        elif shutdown == "ctrl-c":
            os.write(master, b"\x03")
        else:
            os.kill(pid, signal.SIGTERM)


@pytest.mark.skipif(sys.platform != "darwin", reason="requires POSIX process groups")
@pytest.mark.parametrize("stubborn_leader", [False, True])
def test_shutdown_also_kills_stubborn_service_subprocesses(host, tmp_path, monkeypatch, stubborn_leader):
    descendant_file = tmp_path / "descendant.pid"
    descendant_code = (
        "import os, signal, time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"Path({str(descendant_file)!r}).write_text(str(os.getpid())); time.sleep(60)"
    )
    service_code = (
        "import signal, subprocess, sys, time; "
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN); " if stubborn_leader else "")
        + f"subprocess.Popen([sys.executable, '-c', {descendant_code!r}]); time.sleep(60)"
    )
    monkeypatch.setattr(host, "command", lambda _: [sys.executable, "-c", service_code])
    host.load("worker")
    process = host.processes["worker"]
    try:
        deadline = time.monotonic() + 3
        while not descendant_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        descendant = int(descendant_file.read_text())
        host.stop()
        assert process.poll() is not None
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.kill(descendant, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("service descendant survived shutdown")
    finally:
        Host.signal_process_group(process, signal.SIGKILL)
        process.wait(timeout=3)


def test_non_terminal_start_never_launches_services(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["flowinone_host.py", "--no-browser"])
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(flowinone_host, "preflight", lambda: pytest.fail("requires terminal"))
    assert flowinone_host.main() == 1
    assert "請在終端機執行" in capsys.readouterr().err


def test_preflight_passes_selected_roots_to_child_services(tmp_path, monkeypatch):
    import config
    from src.flowinone.resource_library import database

    monkeypatch.setenv("FLOWINONE_DB_ROUTE_EXTERNAL", "/missing/external")
    monkeypatch.setenv("FLOWINONE_DB_ROUTE_INTERNAL", "/missing/internal")

    def select_folder(*, interactive):
        assert interactive is True
        monkeypatch.setattr(config, "DB_route_external", str(tmp_path))
        monkeypatch.setattr(config, "DB_route_internal", str(tmp_path))

    monkeypatch.setattr(config, "ensure_db_routes", select_folder)
    monkeypatch.setattr(database, "ensure_database_current", lambda _: None)
    preflight()
    assert os.environ["FLOWINONE_DB_ROUTE_EXTERNAL"] == str(tmp_path)
    assert os.environ["FLOWINONE_DB_ROUTE_INTERNAL"] == str(tmp_path)


def test_chrome_check_reads_configured_file(tmp_path, monkeypatch, capsys):
    from src.file_handler import chrome_bookmarks

    bookmarks = tmp_path / "AccountBookmarks"
    bookmarks.write_text('{"roots":{"bookmark_bar":{"type":"folder","children":['
                         '{"type":"url","name":"Article","url":"https://example.com"}'
                         ']}}}', encoding="utf-8")
    monkeypatch.setattr(chrome_bookmarks, "CHROME_BOOKMARK_PATH", str(bookmarks))
    report_chrome_bookmarks()
    assert "Chrome 書籤讀取成功（1 筆）" in capsys.readouterr().out


def test_chrome_permission_denied_does_not_abort_startup(tmp_path, monkeypatch, capsys):
    from src.file_handler import chrome_bookmarks

    bookmarks = tmp_path / "AccountBookmarks"
    bookmarks.touch()
    monkeypatch.setattr(chrome_bookmarks, "CHROME_BOOKMARK_PATH", str(bookmarks))

    def denied(*args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(chrome_bookmarks, "open", denied, raising=False)
    report_chrome_bookmarks()
    assert "Chrome 書籤暫時無法讀取" in capsys.readouterr().out


@pytest.mark.parametrize('ready_status, expected', [(200, True), (503, False), (404, False), (302, False)])
def test_web_ready_requires_the_readiness_endpoint(monkeypatch, ready_status, expected):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    requested_paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested_paths.append(self.path)
            self.send_response(ready_status if self.path == '/readyz' else 200)
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    original_connection = flowinone_host.http.client.HTTPConnection
    monkeypatch.setattr(flowinone_host.http.client, 'HTTPConnection',
                        lambda _host, _port, **kwargs: original_connection('127.0.0.1', server.server_port, **kwargs))
    thread.start()
    try:
        assert Host.web_ready() is expected
        assert requested_paths == ['/readyz']
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
