"""Validate Windows workspace file handles before handing them to a reader."""

from __future__ import annotations

import ctypes
import msvcrt
import os
import stat
from ctypes import wintypes
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from .workspace import PathContainmentError

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_create = _kernel.CreateFileW
_create.argtypes = (
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
)
_create.restype = wintypes.HANDLE
_final_path = _kernel.GetFinalPathNameByHandleW
_final_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
_final_path.restype = wintypes.DWORD
_close = _kernel.CloseHandle
_close.argtypes = (wintypes.HANDLE,)
_close.restype = wintypes.BOOL
_invalid_handle = wintypes.HANDLE(-1).value


def open_verified_file(root: Path, relative: PurePosixPath) -> BinaryIO:
    if root.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise PathContainmentError("Workspace root cannot be a reparse point")
    target = root.resolve(strict=True)
    for part in relative.parts:
        target /= part
        info = target.lstat()
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PathContainmentError("Workspace file path contains a reparse point")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Path must be a regular file")

    # GENERIC_READ, all share modes, OPEN_EXISTING, OPEN_REPARSE_POINT.
    handle = _create(str(target), 0x80000000, 7, None, 3, 0x00200000, None)
    if handle == _invalid_handle:
        error = ctypes.get_last_error()
        if error in (2, 3):
            raise FileNotFoundError(target)
        raise ctypes.WinError(error)
    try:
        resolved = ctypes.create_unicode_buffer(32768)
        length = _final_path(handle, resolved, len(resolved), 0)
        if not length or length >= len(resolved):
            raise PathContainmentError("Could not verify the opened workspace file path")
        actual = resolved.value
        if actual.startswith("\\\\?\\UNC\\"):
            actual = "\\\\" + actual[8:]
        elif actual.startswith("\\\\?\\"):
            actual = actual[4:]
        if os.path.normcase(actual) != os.path.normcase(str(target)):
            raise PathContainmentError("Opened file does not match the contained workspace path")
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Path must be a regular file")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
