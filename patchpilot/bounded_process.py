"""Bounded process I/O and process-level memory limits."""

import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import time


class OutputLimitExceeded(RuntimeError):
    pass


def run_bounded(command, script, env, timeout, *, max_stdout, max_stderr, cwd=None):
    """Drain both attached streams with fixed byte budgets and a shared deadline."""
    deadline = time.monotonic() + timeout
    exceeded = Event()
    io_error = Event()
    stdout, stderr = bytearray(), bytearray()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, bufsize=0, cwd=cwd) as process:
        def stop():
            try:
                process.kill()
            except ProcessLookupError:
                pass

        def receive(stream, output, limit):
            try:
                while len(output) <= limit:
                    chunk = stream.read(min(8192, limit + 1 - len(output)))
                    if not chunk:
                        return
                    output.extend(chunk)
                exceeded.set()
                stop()
            except OSError:
                io_error.set()
                stop()

        def send():
            try:
                with process.stdin:
                    remaining = memoryview(script.encode("utf-8"))
                    while remaining:
                        sent = process.stdin.write(remaining)
                        if not sent:
                            raise OSError("Child stopped accepting input")
                        remaining = remaining[sent:]
            except BrokenPipeError:
                pass  # Preserve the exit code if the child exits before reading stdin.
            except OSError:
                io_error.set()
                stop()

        threads = (Thread(target=receive, args=(process.stdout, stdout, max_stdout), daemon=True),
                   Thread(target=receive, args=(process.stderr, stderr, max_stderr), daemon=True),
                   Thread(target=send, daemon=True))
        for thread in threads:
            thread.start()
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
            for thread in threads:
                thread.join(max(0, deadline - time.monotonic()))
            if any(thread.is_alive() for thread in threads):
                raise subprocess.TimeoutExpired(command, timeout)
            if exceeded.is_set():
                raise OutputLimitExceeded("Child output exceeded its byte limit")
            if io_error.is_set():
                raise OSError("Child streams could not be read")
        finally:
            if process.poll() is None:
                stop()
    return subprocess.CompletedProcess(command, process.returncode,
                                       bytes(stdout), bytes(stderr))


def limit_process_memory(size):
    """Set a hard process memory limit before importing the parser or reading its input."""
    if os.name == 'posix':
        import resource
        if sys.platform.startswith('linux'):
            # RLIMIT_AS constrains new mappings. Linux permits setting it below
            # existing mappings, which can still serve allocations from free arenas.
            pages = int(Path('/proc/self/statm').read_text(encoding='ascii').split()[0])
            if pages * os.sysconf('SC_PAGE_SIZE') > size:
                raise MemoryError('Parser already exceeds its address space budget')
        resource.setrlimit(resource.RLIMIT_AS, (size, size))
        return None
    if os.name != 'nt':
        raise RuntimeError('Memory limits are unavailable on this platform')
    import ctypes
    from ctypes import wintypes
    class Basic(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                    ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                    ('SchedulingClass', wintypes.DWORD)]
    class Io(ctypes.Structure):
        _fields_ = [(x, ctypes.c_uint64) for x in ('ReadOperationCount', 'WriteOperationCount',
                    'OtherOperationCount', 'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]
    class Extended(ctypes.Structure):
        _fields_ = [('BasicLimitInformation', Basic), ('IoInfo', Io), ('ProcessMemoryLimit', ctypes.c_size_t),
                    ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t),
                    ('PeakJobMemoryUsed', ctypes.c_size_t)]
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    handle = k.CreateJobObjectW(None, None)
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x100
    info.ProcessMemoryLimit = size
    if not handle or not k.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)) or not k.AssignProcessToJobObject(handle, k.GetCurrentProcess()):
        raise OSError(ctypes.get_last_error(), 'Could not enforce parser memory limit')
    return handle
