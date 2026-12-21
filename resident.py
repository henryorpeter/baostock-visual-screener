"""Native user background jobs, controlled by the existing auto switch."""
import base64
from contextlib import closing
import hashlib
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from app_paths import DATA_DIR

ROOT = DATA_DIR
PORT = 8506
TASK_NAME = "KLineRadar-8506-" + hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()[:10]
RUNTIME = ROOT / ".runtime"
_STATUS_LOCK = threading.Lock()
_STATUS_REFRESH_LOCK = threading.Lock()
_STATUS_CACHE = (0., None)

# An interactive-token task needs no saved password or administrator privileges.
# IgnoreNew plus binding the socket before starting any managers prevents duplicate traders.
_TASK_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$c = [Console]::In.ReadToEnd() | ConvertFrom-Json
$scheduler = New-Object -ComObject Schedule.Service
$scheduler.Connect()
$folder = $scheduler.GetFolder('\')
$task = $null
foreach ($candidate in $folder.GetTasks(1)) {
    if ($candidate.Name -eq $c.name) { $task = $candidate; break }
}
if ($task) {
    $actions = $task.Definition.Actions
    if ($actions.Count -ne 1 -or $actions.Item(1).Path -ne $c.python -or
        $actions.Item(1).Arguments -ne $c.arguments -or $actions.Item(1).WorkingDirectory -ne $c.root) {
        throw 'The existing task belongs to a different command; it was not changed.'
    }
}
if ($c.operation -eq 'enable') {
    $d = $scheduler.NewTask(0)
    $d.RegistrationInfo.Description = 'KLineRadar background trading; controlled by the Auto Run switch.'
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $d.Principal.UserId = $sid
    $d.Principal.LogonType = 3
    $d.Principal.RunLevel = 0
    $d.Settings.Enabled = $true
    $d.Settings.Hidden = $true
    $d.Settings.MultipleInstances = 2
    $d.Settings.StartWhenAvailable = $true
    $d.Settings.DisallowStartIfOnBatteries = $false
    $d.Settings.StopIfGoingOnBatteries = $false
    $d.Settings.ExecutionTimeLimit = 'PT0S'
    $d.Settings.RestartInterval = 'PT1M'
    $d.Settings.RestartCount = 3
    $login = $d.Triggers.Create(9)
    $login.UserId = $sid
    $login.Delay = 'PT5S'
    $retry = $d.Triggers.Create(1)
    $retry.StartBoundary = (Get-Date).AddMinutes(1).ToString('s')
    $retry.Repetition.Interval = 'PT1M'
    $action = $d.Actions.Create(0)
    $action.Path = $c.python
    $action.Arguments = $c.arguments
    $action.WorkingDirectory = $c.root
    $task = $folder.RegisterTaskDefinition($c.name, $d, 6, $null, $null, 3, $null)
} elseif ($c.operation -eq 'disable' -and $task) {
    # Disabling future launches leaves the website available to the user.
    $task.Enabled = $false
} elseif ($c.operation -eq 'run' -and $task -and $task.Enabled) {
    $null = $task.Run($null)
}
@{installed=($null -ne $task); enabled=($null -ne $task -and $task.Enabled)} | ConvertTo-Json -Compress
"""


def _task(operation):
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        raise RuntimeError("未找到当前环境的 pythonw.exe，请修复 Python 虚拟环境后重试")
    command = base64.b64encode(_TASK_SCRIPT.encode("utf-16-le")).decode("ascii")
    payload = {"operation": operation, "name": TASK_NAME, "root": str(ROOT), "python": str(pythonw),
               "arguments": subprocess.list2cmdline(["-X", "utf8", "-B", str(ROOT / "resident.py")])}
    try:
        result = subprocess.run(
            [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
            input=json.dumps(payload), encoding="utf-8", capture_output=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise RuntimeError("Windows 后台任务操作失败，请检查任务计划程序是否可用后重试")
        value = json.loads(result.stdout.lstrip("\ufeff"))
        if not isinstance(value, dict) or any(type(value.get(k)) is not bool for k in ("installed", "enabled")):
            raise ValueError("invalid task status")
        return dict(value, supported=True, recovery_seconds=60)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise RuntimeError("无法确认 Windows 后台任务状态，请稍后重试") from exc


def _run(args, allowed=(0,)):
    try:
        result = subprocess.run(args, capture_output=True, encoding="utf-8", timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("无法连接系统后台任务管理器，请检查当前用户会话后重试") from exc
    if allowed is not None and result.returncode not in allowed:
        raise RuntimeError("系统后台任务操作失败，请检查当前用户的服务权限后重试")
    return result


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _resident_command():
    return [sys.executable, "-X", "utf8", "-B", str(ROOT / "resident.py")]


def _launchagent(operation):
    command = shutil.which("launchctl")
    if not command:
        raise RuntimeError("当前系统未提供 launchctl，无法启用后台常驻")
    label = "com.klineradar." + TASK_NAME.lower()
    domain = f"gui/{os.getuid()}"
    target = domain + "/" + label
    path = Path.home() / "Library/LaunchAgents" / (label + ".plist")
    args = _resident_command()
    if path.exists():
        saved = plistlib.loads(path.read_bytes())
        if saved.get("Label") != label or saved.get("ProgramArguments") != args or saved.get("WorkingDirectory") != str(ROOT):
            raise RuntimeError("同名后台任务属于其他程序，未修改该任务")
    elif operation != "enable":
        return {"installed": False, "enabled": False}
    if operation == "enable":
        _write(path, plistlib.dumps({"Label": label, "ProgramArguments": args, "WorkingDirectory": str(ROOT),
            "RunAtLoad": True, "StartInterval": 60, "ProcessType": "Background"}))
        _run([command, "enable", target])
        if _run([command, "print", target], allowed=None).returncode:
            _run([command, "bootstrap", domain, str(path)])
    elif operation == "disable":
        # disable does not stop the running server; bootout would break this HTTP request.
        _run([command, "disable", target])
    elif operation == "run":
        _run([command, "kickstart", target])
    disabled = _run([command, "print-disabled", domain]).stdout
    match = re.search(r'"' + re.escape(label) + r'"\s*=>\s*(true|false)', disabled)
    return {"installed": True, "enabled": not (match and match[1] == "true")}


def _unit_quote(value, command=False):
    if any(c in str(value) for c in "\x00\n\r"):
        raise ValueError("安装路径不能包含换行或空字符")
    text = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    if command:
        text = text.replace("$", "$$")
    return '"' + text + '"'


def _systemd(operation):
    command = shutil.which("systemctl")
    if not command:
        raise RuntimeError("当前 Linux 未提供 systemd 用户服务，无法启用后台常驻")
    config = os.environ.get("XDG_CONFIG_HOME", "")
    directory = (Path(config) if config and Path(config).is_absolute() else Path.home() / ".config") / "systemd/user"
    name = TASK_NAME.lower()
    args = _resident_command()
    files = {
        directory / (name + ".service"): (
            "[Unit]\nDescription=KLineRadar background trading\n[Service]\nType=simple\n"
            + "WorkingDirectory=" + _unit_quote(ROOT) + "\nExecStart=" + " ".join(_unit_quote(a, command=True) for a in args)
            + "\nRestart=on-failure\nRestartSec=60s\n"),
        directory / (name + ".timer"): (
            "[Unit]\nDescription=KLineRadar background recovery\n[Timer]\nOnActiveSec=1s\n"
            "OnUnitInactiveSec=60s\nAccuracySec=1s\n[Install]\nWantedBy=timers.target\n"),
    }
    for path, content in files.items():
        if path.exists() and path.read_text(encoding="utf-8") != content:
            raise RuntimeError("同名后台任务属于其他程序，未修改该任务")
    if operation == "enable":
        for path, content in files.items():
            _write(path, content.encode("utf-8"))
        _run([command, "--user", "daemon-reload"])
        _run([command, "--user", "enable", "--now", name + ".timer"])
    elif not all(path.exists() for path in files):
        return {"installed": False, "enabled": False}
    elif operation == "disable":
        # Stop only the recovery timer; keep the dashboard and its HTTP response alive.
        _run([command, "--user", "disable", "--now", name + ".timer"])
    elif operation == "run":
        _run([command, "--user", "start", name + ".service"])
    result = _run([command, "--user", "is-enabled", name + ".timer"], allowed=(0, 1))
    return {"installed": True, "enabled": result.returncode == 0}


def _native(operation):
    try:
        if sys.platform == "win32":
            value = _task(operation)
        elif sys.platform == "darwin":
            value = _launchagent(operation)
        elif sys.platform.startswith("linux"):
            value = _systemd(operation)
        else:
            raise RuntimeError("当前系统不支持后台常驻")
    except (OSError, ValueError, plistlib.InvalidFileException) as exc:
        raise RuntimeError("后台任务文件不可用，请检查安装目录及当前用户的写入权限后重试") from exc
    return dict(value, supported=True, platform=sys.platform, recovery_seconds=60)


def _refresh_status_in_background():
    try:
        status(refresh=True)
    finally:
        _STATUS_REFRESH_LOCK.release()


def status(refresh=False, *, background=False):
    global _STATUS_CACHE
    if background and not refresh:
        stamp, value = _STATUS_CACHE
        pending = value is None or time.monotonic() - stamp >= 30
        if pending and _STATUS_REFRESH_LOCK.acquire(blocking=False):
            try:
                threading.Thread(target=_refresh_status_in_background, daemon=True, name="resident-status").start()
            except RuntimeError:
                _STATUS_REFRESH_LOCK.release()
                logging.exception("无法启动后台状态查询")
        return dict(value or {"supported": None, "installed": None, "enabled": None}, pending=pending)
    # State is read every second by the UI; query Windows at most once per 30 seconds.
    with _STATUS_LOCK:
        if refresh or _STATUS_CACHE[1] is None or time.monotonic() - _STATUS_CACHE[0] >= 30:
            try:
                value = _native("status")
            except RuntimeError as exc:
                value = {"supported": False, "installed": False, "enabled": False, "error": str(exc)}
            _STATUS_CACHE = (time.monotonic(), value)
        return dict(_STATUS_CACHE[1])


def set_enabled(enabled):
    global _STATUS_CACHE
    if type(enabled) is not bool:
        raise ValueError("自动运行状态必须为布尔值")
    with _STATUS_LOCK:
        # A failed native operation can still have changed the OS task.
        _STATUS_CACHE = (0., None)
        value = _native("enable" if enabled else "disable")
        if value["enabled"] != enabled or enabled and not value["installed"]:
            raise RuntimeError("后台任务未按要求更新，自动运行状态未修改，请重试")
        _STATUS_CACHE = (time.monotonic(), value)
        return dict(value)


def start():
    """Starting an already running task or server is harmless."""
    _native("run")


def _auto_enabled():
    # Scheduler probes must not import trading code or create a new database.
    db_file = ROOT / "stock_cache.sqlite3"
    if not db_file.exists():
        return False
    try:
        with closing(sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key='paper_config'").fetchone()
    except sqlite3.OperationalError:
        return False
    try:
        value = json.loads(row[0]) if row else {}
    except (ValueError, TypeError):
        return False
    return isinstance(value, dict) and any(value.get(key) is True for key in ("enabled", "tail_nextday_enabled"))


def _logging_config():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    return {
        "version": 1, "disable_existing_loggers": False,
        "formatters": {"service": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
        "handlers": {"service": {"class": "logging.handlers.RotatingFileHandler", "formatter": "service",
            "filename": str(RUNTIME / "resident.log"), "maxBytes": 2_000_000, "backupCount": 2, "encoding": "utf-8"}},
        "loggers": {"uvicorn": {"handlers": ["service"], "level": "WARNING", "propagate": False},
                    "uvicorn.error": {"level": "WARNING"}, "uvicorn.access": {"level": "WARNING"}},
        "root": {"handlers": ["service"], "level": "WARNING"},
    }


def main():
    import logging.config
    logging.config.dictConfig(_logging_config())
    try:
        if not _auto_enabled():
            return 0
        from launcher import running_instance, wait_for_instance
        instance = running_instance(PORT)
        if instance == "other":
            instance = wait_for_instance(PORT)
        if instance == "ours":
            return 0
        if instance == "other":
            raise RuntimeError("8506 端口被其他程序占用，未启动交易任务")
        from web_server import run_server
        # Already configured dictConfig above; avoid opening a duplicate RotatingFileHandler on Windows.
        run_server(port=PORT, open_browser=False, log_config=None)
        return 0
    except Exception:
        logging.exception("后台常驻启动失败；系统将自动重试")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
