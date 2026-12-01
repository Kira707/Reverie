"""Attach a suspended subprocess to a kill-on-close Windows Job Object."""

import ctypes
from ctypes import wintypes as win

CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_TH32CS_SNAPTHREAD = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
        ("flags", win.DWORD), ("min_working_set", ctypes.c_size_t),
        ("max_working_set", ctypes.c_size_t), ("active_processes", win.DWORD),
        ("affinity", ctypes.c_size_t), ("priority", win.DWORD), ("scheduling", win.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class _ThreadEntry(ctypes.Structure):
    _fields_ = [
        ("size", win.DWORD), ("usage", win.DWORD), ("tid", win.DWORD),
        ("owner_pid", win.DWORD), ("base_priority", win.LONG), ("delta_priority", win.LONG),
        ("flags", win.DWORD),
    ]


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
for _name, _result, _args in (
    ("CreateJobObjectW", win.HANDLE, [ctypes.c_void_p, win.LPCWSTR]),
    ("SetInformationJobObject", win.BOOL, [win.HANDLE, ctypes.c_int, ctypes.c_void_p, win.DWORD]),
    ("OpenProcess", win.HANDLE, [win.DWORD, win.BOOL, win.DWORD]),
    ("AssignProcessToJobObject", win.BOOL, [win.HANDLE, win.HANDLE]),
    ("CreateToolhelp32Snapshot", win.HANDLE, [win.DWORD, win.DWORD]),
    ("Thread32First", win.BOOL, [win.HANDLE, ctypes.POINTER(_ThreadEntry)]),
    ("Thread32Next", win.BOOL, [win.HANDLE, ctypes.POINTER(_ThreadEntry)]),
    ("OpenThread", win.HANDLE, [win.DWORD, win.BOOL, win.DWORD]),
    ("ResumeThread", win.DWORD, [win.HANDLE]),
    ("CloseHandle", win.BOOL, [win.HANDLE]),
):
    _api = getattr(_kernel, _name)
    _api.restype = _result
    _api.argtypes = _args


class WindowsJob:
    def __init__(self) -> None:
        self._handle = _kernel.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _kernel.SetInformationJobObject(
            self._handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits), ctypes.sizeof(limits),
        ):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def close(self) -> None:
        if self._handle:
            _kernel.CloseHandle(self._handle)
            self._handle = None

    def attach_and_resume(self, pid: int) -> None:
        process = _kernel.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not _kernel.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _kernel.CloseHandle(process)

        # subprocess.Popen closes the primary thread handle. A new suspended
        # process has one thread, which can be reopened by its snapshot entry.
        snapshot = _kernel.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
        if not snapshot or snapshot == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = _ThreadEntry(size=ctypes.sizeof(_ThreadEntry))
            found = _kernel.Thread32First(snapshot, ctypes.byref(entry))
            while found:
                if entry.owner_pid == pid:
                    thread = _kernel.OpenThread(_THREAD_SUSPEND_RESUME, False, entry.tid)
                    if not thread:
                        raise ctypes.WinError(ctypes.get_last_error())
                    try:
                        if _kernel.ResumeThread(thread) == 0xFFFFFFFF:
                            raise ctypes.WinError(ctypes.get_last_error())
                        return
                    finally:
                        _kernel.CloseHandle(thread)
                found = _kernel.Thread32Next(snapshot, ctypes.byref(entry))
            raise OSError("No primary thread for suspended sandbox process")
        finally:
            _kernel.CloseHandle(snapshot)
