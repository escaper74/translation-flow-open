"""Locate the installed official CLI without requiring a terminal-specific PATH."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import urllib.request


def resolve_codex_executable() -> str | None:
    executable = shutil.which("codex")
    if executable:
        return executable
    # The Windows desktop app bundles its CLI in a versioned directory which
    # is not normally added to Explorer's PATH. Do not pin a release hash.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "OpenAI" / "Codex" / "bin"
        try:
            candidates = [path for path in root.glob("*/codex.exe") if path.is_file()]
            if candidates:
                return str(max(candidates, key=lambda path: path.stat().st_mtime_ns))
        except OSError:
            pass
    system_root = os.environ.get("SystemRoot")
    if os.name != "nt" or not system_root:
        return None
    # Explorer cannot normally enumerate WindowsApps. Ask Windows for the
    # current user's registered package, including installs on another drive.
    shell = Path(system_root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    query = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
        "(Get-AppxPackage -Name OpenAI.Codex -ErrorAction Stop | "
        "Where-Object PublisherId -eq '2p2nqsd0c76g0').InstallLocation"
    )
    try:
        result = subprocess.run(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command", query],
            capture_output=True, encoding="utf-8", errors="replace", timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode == 0:
            for location in result.stdout.splitlines():
                package = Path(location.strip())
                cli = package / "app/resources/codex.exe"
                if package.is_absolute() and cli.is_file():
                    return str(cli)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return None


def inherit_windows_proxy(env: dict[str, str]) -> dict[str, str]:
    """Follow the current user's existing proxy, without changing OS settings."""
    result = dict(env)
    if any(key.lower() in ('http_proxy', 'https_proxy', 'all_proxy') for key in result):
        return result
    registry_proxies = getattr(urllib.request, 'getproxies_registry', None)
    if registry_proxies is None:
        return result
    try:
        proxies = registry_proxies()
    except OSError:
        return result
    for protocol in ('http', 'https'):
        if proxies.get(protocol):
            result[protocol.upper() + '_PROXY'] = proxies[protocol]
    if proxies.get('no') and not any(key.lower() == 'no_proxy' for key in result):
        result['NO_PROXY'] = proxies['no']
    return result
