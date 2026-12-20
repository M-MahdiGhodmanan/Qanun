"""Windows Firewall helpers for the Qanun manager server.

The main GUI never changes firewall rules silently. It checks the two inbound
rules first and, when missing, asks the user before launching the same
executable with ``--firewall-helper`` through the standard Windows UAC prompt.
All functions are safe to import on non-Windows systems.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path


DEFAULT_TCP_PORT = 8765
DEFAULT_UDP_PORT = 8766
DEFAULT_PROFILES = "private,domain"
DEFAULT_REMOTE_IP = "localsubnet"
DEFAULT_RULE_PREFIX = "Qanun"


def is_windows():
    """Return whether this process is running on Windows."""
    return os.name == "nt"


def _port(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError(f"{field} is invalid")
    return value


def normalize_profiles(profiles=DEFAULT_PROFILES, include_public=False):
    """Return a safe comma-separated Windows Firewall profile list.

    ``public`` is never added implicitly: opening the server port on untrusted
    networks must remain an explicit administrator decision.
    """
    values = []
    for part in str(profiles or DEFAULT_PROFILES).split(","):
        profile = part.strip().lower()
        if not profile:
            continue
        if profile not in ("private", "domain", "public"):
            raise ValueError("firewall profile is invalid")
        if profile not in values:
            values.append(profile)
    if not values:
        values = ["private", "domain"]
    if include_public and "public" not in values:
        values.append("public")
    return ",".join(values)


def rule_name(protocol, port, prefix=DEFAULT_RULE_PREFIX):
    """Return the deterministic rule name for one protocol and port."""
    return f"{prefix} {str(protocol).upper()} {_port(int(port), 'port')}"


def build_show_rule_command(protocol, port, prefix=DEFAULT_RULE_PREFIX):
    """Build the ``netsh`` command that checks one rule by name."""
    return [
        "netsh", "advfirewall", "firewall", "show", "rule",
        f"name={rule_name(protocol, port, prefix)}",
    ]


def build_add_rule_command(protocol, port, profiles=DEFAULT_PROFILES,
                           remote_ip=DEFAULT_REMOTE_IP, program=None,
                           prefix=DEFAULT_RULE_PREFIX, enabled=True,
                           include_public=False):
    """Build one inbound allow command limited to the local subnet."""
    protocol = str(protocol).upper()
    if protocol not in ("TCP", "UDP"):
        raise ValueError("protocol must be TCP or UDP")
    command = [
        "netsh", "advfirewall", "firewall", "add", "rule",
        f"name={rule_name(protocol, port, prefix)}",
        "dir=in",
        "action=allow",
        f"protocol={protocol}",
        f"localport={_port(int(port), 'port')}",
        f"remoteip={remote_ip}",
        f"profile={normalize_profiles(profiles, include_public)}",
        "enable=yes" if enabled else "enable=no",
    ]
    if program:
        command.append(f"program={Path(str(program))}")
    return command


def build_rule_commands(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                        profiles=DEFAULT_PROFILES, program=None,
                        prefix=DEFAULT_RULE_PREFIX, include_public=False):
    """Build both inbound allow commands for Qanun TCP and UDP."""
    return [
        build_add_rule_command("TCP", tcp_port, profiles=profiles,
                               program=program, prefix=prefix,
                               include_public=include_public),
        build_add_rule_command("UDP", udp_port, profiles=profiles,
                               program=program, prefix=prefix,
                               include_public=include_public),
    ]


def _quote_argument(argument):
    """Quote one argument for a copy-pasteable Windows command line."""
    if any(character.isspace() for character in argument) or '"' in argument:
        return '"' + argument.replace('"', '\\"') + '"'
    return argument


def manual_commands(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                    profiles=DEFAULT_PROFILES, program=None,
                    prefix=DEFAULT_RULE_PREFIX, include_public=False):
    """Return copy-pasteable manual commands for IT troubleshooting."""
    return [
        " ".join(_quote_argument(part) for part in command)
        for command in build_rule_commands(
            tcp_port, udp_port, profiles, program, prefix, include_public)
    ]


def run_netsh(command, timeout=15):
    """Run a netsh command without opening a console window."""
    options = {}
    if is_windows():
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **options,
    )


def rule_exists(protocol, port, prefix=DEFAULT_RULE_PREFIX, runner=None):
    """Return whether the named Windows Firewall rule currently exists."""
    if not is_windows():
        return False
    executor = runner or run_netsh
    try:
        completed = executor(build_show_rule_command(protocol, port, prefix))
    except (OSError, subprocess.SubprocessError):
        return False
    if completed.returncode != 0:
        return False
    output = (f"{getattr(completed, 'stdout', '') or ''}\n"
              f"{getattr(completed, 'stderr', '') or ''}").lower()
    # netsh may return 0 with a localized "no rules match" message on some
    # Windows versions; treat the English marker as a negative result too.
    if "no rules match" in output or "no rule matches" in output:
        return False
    return True


def firewall_status(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                    prefix=DEFAULT_RULE_PREFIX, runner=None):
    """Inspect both required inbound rules and return a structured status."""
    tcp_port = _port(int(tcp_port), "tcp_port")
    udp_port = _port(int(udp_port), "udp_port")
    if not is_windows():
        return {
            "ok": False,
            "status": "unavailable",
            "supported": False,
            "rules_present": False,
            "tcp_exists": False,
            "udp_exists": False,
            "tcp_port": tcp_port,
            "udp_port": udp_port,
            "missing": [f"TCP {tcp_port}", f"UDP {udp_port}"],
            "manual_commands": manual_commands(tcp_port, udp_port, prefix=prefix),
        }
    tcp_exists = rule_exists("TCP", tcp_port, prefix=prefix, runner=runner)
    udp_exists = rule_exists("UDP", udp_port, prefix=prefix, runner=runner)
    missing = []
    if not tcp_exists:
        missing.append(f"TCP {tcp_port}")
    if not udp_exists:
        missing.append(f"UDP {udp_port}")
    return {
        "ok": not missing,
        "status": "exists" if not missing else "missing",
        "supported": True,
        "rules_present": not missing,
        "tcp_exists": tcp_exists,
        "udp_exists": udp_exists,
        "tcp_port": tcp_port,
        "udp_port": udp_port,
        "missing": missing,
        "manual_commands": [] if not missing else manual_commands(tcp_port, udp_port, prefix=prefix),
    }


def is_admin():
    """Return whether the current process has Administrator privileges."""
    if not is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def add_firewall_rules(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                       profiles=DEFAULT_PROFILES, program=None,
                       prefix=DEFAULT_RULE_PREFIX, include_public=False,
                       runner=None, admin=None):
    """Add any missing persistent inbound rules and return a structured result."""
    tcp_port = _port(int(tcp_port), "tcp_port")
    udp_port = _port(int(udp_port), "udp_port")
    profiles = normalize_profiles(profiles, include_public)
    if not is_windows():
        return {
            "ok": False,
            "status": "unavailable",
            "added": [],
            "missing": [f"TCP {tcp_port}", f"UDP {udp_port}"],
            "manual_commands": manual_commands(tcp_port, udp_port, profiles, program, prefix),
        }
    status = firewall_status(tcp_port, udp_port, prefix=prefix, runner=runner)
    if status["ok"]:
        return {
            "ok": True,
            "status": "exists",
            "added": [],
            "missing": [],
            "manual_commands": [],
        }
    elevated = is_admin() if admin is None else bool(admin)
    if not elevated:
        return {
            "ok": False,
            "status": "needs_approval",
            "added": [],
            "missing": status["missing"],
            "manual_commands": status["manual_commands"],
        }
    executor = runner or run_netsh
    added = []
    errors = []
    targets = []
    if not status["tcp_exists"]:
        targets.append(("TCP", tcp_port))
    if not status["udp_exists"]:
        targets.append(("UDP", udp_port))
    for protocol, port in targets:
        command = build_add_rule_command(
            protocol, port, profiles=profiles, program=program,
            prefix=prefix, include_public=include_public)
        try:
            completed = executor(command)
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(str(error))
            continue
        if completed.returncode == 0:
            added.append(f"{protocol} {port}")
        else:
            detail = (getattr(completed, "stderr", None)
                      or getattr(completed, "stdout", None) or "").strip()
            errors.append(detail or f"{protocol} {port} failed")
    if errors:
        remaining = [item for item in status["missing"] if item not in added]
        return {
            "ok": False,
            "status": "failed",
            "added": added,
            "missing": remaining,
            "manual_commands": status["manual_commands"],
            "error": "; ".join(errors),
        }
    return {
        "ok": True,
        "status": "added",
        "added": added,
        "missing": [],
        "manual_commands": [],
    }


def helper_arguments(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                     profiles=DEFAULT_PROFILES, program=None, entry_script=None):
    """Build the same-executable ``--firewall-helper`` argument list."""
    arguments = [
        "--firewall-helper",
        "--tcp-port", str(_port(int(tcp_port), "tcp_port")),
        "--udp-port", str(_port(int(udp_port), "udp_port")),
        "--profiles", normalize_profiles(profiles),
    ]
    if program:
        arguments.extend(["--program", str(program)])
    if not getattr(sys, "frozen", False):
        # Source runs need the entry script because the elevated process is
        # python.exe; frozen builds already point at Qanun.exe itself.
        script = entry_script
        if script is None and sys.argv and sys.argv[0]:
            script = Path(sys.argv[0]).resolve()
        if script is not None:
            arguments.insert(0, str(script))
    return arguments


def build_helper_command(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                         profiles=DEFAULT_PROFILES, program=None,
                         executable=None, entry_script=None):
    """Return the full command list for the elevated helper."""
    executable = executable or sys.executable
    return [executable, *helper_arguments(
        tcp_port, udp_port, profiles, program, entry_script)]


def ShellExecuteW(verb, executable, parameters):
    """Invoke the Windows shell elevation API and return its status code."""
    if not is_windows():
        return 0
    try:
        return ctypes.windll.shell32.ShellExecuteW(
            None, verb, executable, parameters, None, 1)
    except Exception:
        return 0


def launch_elevated_helper(tcp_port=DEFAULT_TCP_PORT, udp_port=DEFAULT_UDP_PORT,
                           profiles=DEFAULT_PROFILES, program=None,
                           executable=None, entry_script=None,
                           shell_execute=None, status_provider=None,
                           wait_seconds=8.0, poll_interval=0.25):
    """Launch the helper through UAC and optionally wait for rule confirmation.

    The main GUI process stays non-elevated; only the same executable invoked
    with ``--firewall-helper`` receives the temporary administrator token.
    """
    if not is_windows():
        return {"ok": False, "status": "unavailable", "launched": False,
                "error": "Windows Firewall is only available on Windows."}
    executor = shell_execute or ShellExecuteW
    executable = executable or sys.executable
    parameters = subprocess.list2cmdline(helper_arguments(
        tcp_port, udp_port, profiles, program, entry_script))
    try:
        shell_result = executor("runas", executable, parameters)
    except Exception as error:
        return {"ok": False, "status": "failed", "launched": False,
                "error": str(error)}
    if shell_result is None or int(shell_result) <= 32:
        # ShellExecuteW returns 5 when the user cancels the UAC prompt.
        code = 0 if shell_result is None else int(shell_result)
        return {
            "ok": False,
            "status": "cancelled" if code == 5 else "failed",
            "launched": False,
            "shell_result": code,
            "error": "UAC elevation was cancelled or unavailable.",
        }
    if status_provider is None:
        return {"ok": True, "status": "launched", "launched": True,
                "shell_result": int(shell_result)}
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    last_status = None
    while True:
        # The elevated helper is a separate process, so poll the real rule
        # state instead of trusting only the launch return code.
        try:
            last_status = status_provider()
        except Exception:
            last_status = None
        if isinstance(last_status, dict) and last_status.get("ok"):
            return {
                "ok": True,
                "status": "added",
                "launched": True,
                "shell_result": int(shell_result),
                "firewall": last_status,
            }
        if time.monotonic() >= deadline:
            break
        if poll_interval > 0:
            time.sleep(poll_interval)
    return {
        "ok": False,
        "status": "timeout",
        "launched": True,
        "shell_result": int(shell_result),
        "firewall": last_status,
        "error": "Firewall rules were not confirmed after elevation.",
    }


def resolve_listening_program(port):
    """Best-effort resolution of the executable listening on a TCP port."""
    if not is_windows():
        return None
    try:
        completed = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    pid = None
    for line in (completed.stdout or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if parts[3].upper() != "LISTENING":
            continue
        if parts[1].rsplit(":", 1)[-1] != str(int(port)):
            continue
        pid = parts[4]
        break
    if not pid or not pid.isdigit():
        return None
    try:
        kernel32 = ctypes.windll.kernel32
        # PROCESS_QUERY_LIMITED_INFORMATION is enough to read the image path.
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return None
        try:
            size = ctypes.c_ulong(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            kernel32.QueryFullProcessImageNameW.argtypes = [
                ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p,
                ctypes.POINTER(ctypes.c_ulong),
            ]
            kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int
            if kernel32.QueryFullProcessImageNameW(
                    handle, 0, buffer, ctypes.byref(size)):
                return buffer.value
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None
    return None


__all__ = [
    "DEFAULT_PROFILES", "DEFAULT_REMOTE_IP", "DEFAULT_RULE_PREFIX",
    "DEFAULT_TCP_PORT", "DEFAULT_UDP_PORT", "ShellExecuteW",
    "add_firewall_rules", "build_add_rule_command", "build_helper_command",
    "build_rule_commands", "build_show_rule_command", "firewall_status",
    "helper_arguments", "is_admin", "is_windows", "launch_elevated_helper",
    "manual_commands", "normalize_profiles", "resolve_listening_program",
    "rule_exists", "rule_name", "run_netsh",
]
