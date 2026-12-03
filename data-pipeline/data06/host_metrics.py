"""Lightweight host-memory observations for reproducible local benchmarks."""
import ctypes
import os
import sys
import time


def host_memory():
    result = {'at_ms': int(time.time()*1000), 'platform': sys.platform, 'logical_cpus': os.cpu_count()}
    if sys.platform != 'win32':
        result['memory_status'] = 'not_measured'
        return result

    class MemoryStatus(ctypes.Structure):
        _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong),
                    *[(name, ctypes.c_ulonglong) for name in (
                        'total_physical', 'available_physical', 'total_pagefile', 'available_pagefile',
                        'total_virtual', 'available_virtual', 'available_extended_virtual')]]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        result['memory_status'] = 'query_failed'
        return result
    result.update(memory_status='measured', memory_load_percent=status.load,
                  memory_total_bytes=status.total_physical,
                  memory_available_bytes=status.available_physical)
    return result
