"""Supervise the real Python worker and its helpers, including behind a venv launcher."""
from __future__ import annotations

import os
import subprocess
import time
import uuid


_JOB_ENV = "TRANSLATION_FLOW_REQUEST_JOB"


def _job_api():
    import ctypes as ct
    from ctypes import wintypes as wt

    k = ct.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = (wt.LPVOID, wt.LPCWSTR)
    k.CreateJobObjectW.restype = wt.HANDLE
    k.OpenJobObjectW.argtypes = (wt.DWORD, wt.BOOL, wt.LPCWSTR)
    k.OpenJobObjectW.restype = wt.HANDLE
    k.GetCurrentProcess.restype = wt.HANDLE
    k.AssignProcessToJobObject.argtypes = (wt.HANDLE, wt.HANDLE)
    k.QueryInformationJobObject.argtypes = (wt.HANDLE, ct.c_int, wt.LPVOID, wt.DWORD, wt.LPVOID)
    k.TerminateJobObject.argtypes = (wt.HANDLE, wt.UINT)
    k.CloseHandle.argtypes = (wt.HANDLE,)
    return k


def join_request_job():
    """Run inside the actual interpreter before it starts any media or API tools."""
    name = os.environ.pop(_JOB_ENV, "")
    if os.name == "nt" and name:
        kernel = _job_api()
        handle = kernel.OpenJobObjectW(1, False, name)  # JOB_OBJECT_ASSIGN_PROCESS
        if handle:
            try:
                # If enrollment fails, the empty job cannot authorize a replay.
                kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess())
            finally:
                kernel.CloseHandle(handle)


class _RequestJob:
    """A private job per launch. Losing the queue worker must not kill the request."""

    def __init__(self):
        self.kernel = _job_api()
        self.name = "Local\\TranslationFlow-" + uuid.uuid4().hex
        self.handle = self.kernel.CreateJobObjectW(None, self.name)

    def finish(self, code):
        """The main process is gone. Confirm its helpers are gone before replay."""
        import ctypes as ct
        from ctypes import wintypes as wt

        class Accounting(ct.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
            _fields_ = [("times", ct.c_longlong * 4), ("page_faults", wt.DWORD),
                        ("total", wt.DWORD), ("active", wt.DWORD), ("terminated", wt.DWORD)]

        stats = Accounting()
        try:
            deadline = time.monotonic() + 1
            terminated = False
            while self.kernel.QueryInformationJobObject(
                    self.handle, 1, ct.byref(stats), ct.sizeof(stats), None):
                if not stats.active:
                    return stats.total > 0
                if not code or time.monotonic() >= deadline:
                    return False
                if not terminated:
                    if not self.kernel.TerminateJobObject(self.handle, 1):
                        return False
                    terminated = True
                time.sleep(.02)
            return False
        finally:
            self.kernel.CloseHandle(self.handle)


class _RequestProcess:
    def __init__(self, child, job):
        self.child = child
        self.pid = child.pid
        self.tree_exited = False
        self.job = job

    def poll(self):
        code = self.child.poll()
        if code is not None and self.job is not None:
            self.tree_exited = self.job.finish(code)
            self.job = None
        return code


def launch_request(args, *, env=None, **kwargs):
    job = _RequestJob() if os.name == "nt" else None
    env = dict(env if env is not None else os.environ)
    env.pop(_JOB_ENV, None)
    if job and job.handle:
        env[_JOB_ENV] = job.name
    else:
        job = None
    try:
        child = subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL, **kwargs)
    except BaseException:
        if job:
            job.kernel.CloseHandle(job.handle)
        raise
    return _RequestProcess(child, job)
