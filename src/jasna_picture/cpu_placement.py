"""Optional CPU placement for the measured dual-CCD Windows system."""
from __future__ import annotations

import ctypes as ct
import os
import subprocess


class _Cache(ct.Structure):
    _fields_ = [
        ("level", ct.c_ubyte), ("associativity", ct.c_ubyte), ("line_size", ct.c_uint16),
        ("size", ct.c_uint32), ("kind", ct.c_int),
    ]


class _Relationship(ct.Union):
    _fields_ = [("cache", _Cache), ("reserved", ct.c_uint64 * 2)]


class _Processor(ct.Structure):
    _fields_ = [("mask", ct.c_size_t), ("relationship", ct.c_int), ("info", _Relationship)]


def _preferred_mask(processors, allowed: int) -> int:
    # RelationCache = 2. Discover the CCD by cache size, never by core number.
    caches = sorted((p.info.cache.size, p.mask) for p in processors
                    if p.relationship == 2 and p.info.cache.level == 3)
    if len(caches) != 2:
        return 0
    (small, other), (large, preferred) = caches
    if (small, large) != (32 << 20, 96 << 20) or other & preferred:
        return 0
    if other.bit_count() != 16 or preferred.bit_count() != 16 or allowed != (other | preferred):
        return 0
    return preferred


def place_jasna_child(process: subprocess.Popen) -> int:
    """Use only this child's Windows handle, leaving other processes untouched."""
    if os.name != "nt" or os.cpu_count() != 32 or not hasattr(process, "_handle"):
        return 0
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            name = winreg.QueryValueEx(key, "ProcessorNameString")[0]
        if "AMD Ryzen 9 9950X3D " not in name:
            return 0
        kernel = ct.windll.kernel32
        handle = ct.c_void_p(int(process._handle))
        allowed, system = ct.c_size_t(), ct.c_size_t()
        if not kernel.GetProcessAffinityMask(handle, ct.byref(allowed), ct.byref(system)):
            return 0
        size = ct.c_uint32()
        kernel.GetLogicalProcessorInformation(None, ct.byref(size))
        if not size.value or size.value % ct.sizeof(_Processor):
            return 0
        processors = (_Processor * (size.value // ct.sizeof(_Processor)))()
        if not kernel.GetLogicalProcessorInformation(processors, ct.byref(size)):
            return 0
        mask = _preferred_mask(processors, allowed.value)
        if mask and kernel.SetProcessAffinityMask(handle, ct.c_size_t(mask)):
            return mask
    except (OSError, ValueError, AttributeError, TypeError, ct.ArgumentError):
        pass
    return 0
