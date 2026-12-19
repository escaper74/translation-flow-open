"""Offline regression tests for the source checkout."""
import sys

# These stdlib-only worker fixtures assert process ownership and simulate a
# worker crash. Windows' venv redirector would give Popen a different PID.
QUEUE_FIXTURE_PYTHON = sys._base_executable if sys.platform == "win32" else sys.executable

# Exercise the real window without stealing focus or drawing over the user's desktop.
HIDDEN_WPF_FIXTURE = r"""
[System.Windows.Media.RenderOptions]::ProcessRenderMode=[System.Windows.Interop.RenderMode]::SoftwareOnly
$Window.ShowInTaskbar=$false
$Window.ShowActivated=$false
$Window.WindowStartupLocation='Manual'
$Window.Left=-10000
$Window.Top=-10000
"""
