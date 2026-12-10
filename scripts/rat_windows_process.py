# rat-version: 1.0.3
"""Bounded local Windows executable execution in a private kernel Job Object."""

from __future__ import annotations

from contextlib import ExitStack
import ctypes as C
from ctypes import wintypes as W
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time


class _BasicLimit(C.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", C.c_longlong),
        ("PerJobUserTimeLimit", C.c_longlong),
        ("LimitFlags", W.DWORD),
        ("MinimumWorkingSetSize", C.c_size_t),
        ("MaximumWorkingSetSize", C.c_size_t),
        ("ActiveProcessLimit", W.DWORD),
        ("Affinity", C.c_size_t),
        ("PriorityClass", W.DWORD),
        ("SchedulingClass", W.DWORD),
    ]


class _IoCounters(C.Structure):
    _fields_ = [(name, C.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedLimit(C.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", C.c_size_t),
        ("JobMemoryLimit", C.c_size_t),
        ("PeakProcessMemoryUsed", C.c_size_t),
        ("PeakJobMemoryUsed", C.c_size_t),
    ]


class _Accounting(C.Structure):
    _fields_ = [(name, C.c_longlong) for name in (
        "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime",
        "ThisPeriodTotalKernelTime",
    )] + [(name, W.DWORD) for name in (
        "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses",
    )]


class _StartupInfo(C.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR),
        ("lpTitle", W.LPWSTR),
        *[(name, W.DWORD) for name in (
            "dwX", "dwY", "dwXSize", "dwYSize", "dwXCountChars",
            "dwYCountChars", "dwFillAttribute", "dwFlags",
        )],
        ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
        ("lpReserved2", C.c_void_p), ("hStdInput", W.HANDLE),
        ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE),
    ]


class _StartupInfoEx(C.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", C.c_void_p)]


class _ProcessInfo(C.Structure):
    _fields_ = [
        ("hProcess", W.HANDLE), ("hThread", W.HANDLE),
        ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD),
    ]


def _kernel():
    api = C.WinDLL("kernel32", use_last_error=True)
    pointer = C.c_void_p
    dword_ptr = C.POINTER(W.DWORD)
    for name, result, arguments in (
        ("CreateJobObjectW", W.HANDLE, (pointer, W.LPCWSTR)),
        ("SetInformationJobObject", W.BOOL, (W.HANDLE, C.c_int, pointer, W.DWORD)),
        ("QueryInformationJobObject", W.BOOL, (W.HANDLE, C.c_int, pointer, W.DWORD, dword_ptr)),
        ("TerminateJobObject", W.BOOL, (W.HANDLE, W.UINT)),
        ("CloseHandle", W.BOOL, (W.HANDLE,)),
        ("InitializeProcThreadAttributeList", W.BOOL,
         (pointer, W.DWORD, W.DWORD, C.POINTER(C.c_size_t))),
        ("UpdateProcThreadAttribute", W.BOOL,
         (pointer, W.DWORD, C.c_size_t, pointer, C.c_size_t, pointer, pointer)),
        ("DeleteProcThreadAttributeList", None, (pointer,)),
        ("CreateProcessW", W.BOOL,
         (W.LPCWSTR, W.LPWSTR, pointer, pointer, W.BOOL, W.DWORD, pointer,
          W.LPCWSTR, C.POINTER(_StartupInfoEx), C.POINTER(_ProcessInfo))),
        ("GetExitCodeProcess", W.BOOL, (W.HANDLE, dword_ptr)),
        ("WaitForSingleObject", W.DWORD, (W.HANDLE, W.DWORD)),
        ("PeekNamedPipe", W.BOOL, (W.HANDLE, pointer, W.DWORD, dword_ptr, dword_ptr, dword_ptr)),
    ):
        function = getattr(api, name)
        function.restype = result
        function.argtypes = arguments
    return api


def _checked(result):
    if not result:
        raise C.WinError(C.get_last_error())
    return result


def _environment(env):
    # CreateProcessW requires a double-NUL-terminated Unicode environment.
    values = {}
    for key, value in env.items():
        if not key or "=" in key or "\0" in key or "\0" in value or key.upper() in values:
            raise ValueError("invalid or duplicate Windows environment variable")
        values[key.upper()] = (key, value)
    return C.create_unicode_buffer("\0".join(f"{key}={value}" for key, value in
                                             (values[name] for name in sorted(values))) + "\0\0")


def resolve_executable(command, cwd, env):
    """Resolve the same literal executable for evidence binding and process creation."""
    path = Path(command)
    if not command or "\0" in command or '"' in command or (path.anchor and not path.is_absolute()):
        raise ValueError("invalid Windows executable path")
    if path.suffix and path.suffix.lower() != ".exe":
        raise ValueError("native Windows run requires an .exe, not a shell or batch script")
    name = command if path.suffix else command + ".exe"
    if os.path.dirname(command):
        candidates = [cwd / name]
    else:
        # Resolve the actual child PATH explicitly, without implicit cwd lookup.
        search = next((value for key, value in env.items() if key.upper() == "PATH"), "")
        candidates = [cwd / entry.strip('"') / name for entry in search.split(os.pathsep) if entry]
    for candidate in candidates:
        resolved = candidate.resolve()
        if resolved.is_file() and resolved.suffix.lower() == ".exe":
            return resolved
    raise ValueError(f"Windows executable not found: {command}")


def _spawn(api, job, argv, cwd, env, input_handle, output_handle):
    # Set both attributes before CreateProcessW. There is no uncontained
    # execution window and no inherited job handle that could defeat cleanup.
    size = C.c_size_t()
    api.InitializeProcThreadAttributeList(None, 2, 0, C.byref(size))
    if not size.value:
        raise C.WinError(C.get_last_error())
    attributes = C.create_string_buffer(size.value)
    _checked(api.InitializeProcThreadAttributeList(attributes, 2, 0, C.byref(size)))
    try:
        handles = (W.HANDLE * 2)(input_handle, output_handle)
        jobs = (W.HANDLE * 1)(job)
        # PROC_THREAD_ATTRIBUTE_HANDLE_LIST and PROC_THREAD_ATTRIBUTE_JOB_LIST.
        for key, value in ((0x20002, handles), (0x2000D, jobs)):
            _checked(api.UpdateProcThreadAttribute(attributes, 0, key, value,
                                                    C.sizeof(value), None, None))
        info = _StartupInfoEx()
        info.StartupInfo.cb = C.sizeof(info)
        info.StartupInfo.dwFlags = 0x100  # STARTF_USESTDHANDLES
        info.StartupInfo.hStdInput = input_handle
        info.StartupInfo.hStdOutput = info.StartupInfo.hStdError = output_handle
        info.lpAttributeList = C.cast(attributes, C.c_void_p)
        executable = resolve_executable(argv[0], cwd, env)
        if any("\0" in arg for arg in argv):
            raise ValueError("NUL in Windows executable arguments")
        command = C.create_unicode_buffer(subprocess.list2cmdline([str(executable), *argv[1:]]))
        environment = _environment(env)
        process = _ProcessInfo()
        # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
        _checked(api.CreateProcessW(str(executable), command, None, None, True,
                                    0x00080000 | 0x00000400 | 0x08000000,
                                    environment, str(cwd), C.byref(info), C.byref(process)))
        api.CloseHandle(process.hThread)
        return process.hProcess
    finally:
        api.DeleteProcThreadAttributeList(attributes)


def _active(api, job):
    info = _Accounting()
    _checked(api.QueryInformationJobObject(job, 1, C.byref(info), C.sizeof(info), None))
    return info.ActiveProcesses


def _read_available(api, handle, fd):
    available = W.DWORD()
    if not api.PeekNamedPipe(handle, None, 0, None, C.byref(available), None):
        error = C.get_last_error()
        if error in (109, 233):  # broken pipe / pipe not connected
            return b""
        raise C.WinError(error)
    # This is the only reader; never wait for bytes the child has not produced.
    return os.read(fd, min(available.value, 65536)) if available.value else b""


def _terminate(api, job, status):
    if _active(api, job):
        _checked(api.TerminateJobObject(job, status))
    deadline = time.monotonic() + 5
    while _active(api, job):
        if time.monotonic() >= deadline:
            raise OSError("Windows Job Object did not confirm process-tree termination")
        time.sleep(0.025)


class _ConsoleRelay:
    """Best-effort stdout mirror, never the authoritative execution log.

    The CLI owns this relay. A slow reader cannot block the job monitor. The
    writer owns only a noninheritable stdout duplicate, never job/log/pipe
    handles, and uses raw writes so interpreter shutdown need not acquire a
    buffered stdout lock held by a blocked daemon thread.
    """

    def __init__(self):
        self.pending = queue.Queue(maxsize=32)
        self.done = threading.Event()
        self.abandon = threading.Event()
        self.failed = threading.Event()
        self.complete = True
        self.worker = None

    def __enter__(self):
        import msvcrt

        fd = None
        try:
            fd = os.dup(sys.stdout.fileno())
            msvcrt.setmode(fd, os.O_BINARY)
            self.worker = threading.Thread(target=self._write, args=(fd,), daemon=True)
            self.worker.start()
        except (OSError, ValueError, AttributeError, RuntimeError):
            if fd is not None:
                os.close(fd)
            self.worker = None
            self.complete = False
        return self

    def _write(self, fd):
        try:
            while not self.abandon.is_set():
                if self.done.is_set() and self.pending.empty():
                    return
                try:
                    data = self.pending.get(timeout=0.05)
                except queue.Empty:
                    continue
                view = memoryview(data)
                while view and not self.abandon.is_set():
                    count = os.write(fd, view)
                    if count <= 0:
                        raise OSError("stdout mirror made no progress")
                    view = view[count:]
        except OSError:
            self.failed.set()
        finally:
            os.close(fd)

    def send(self, data):
        if not self.complete or self.failed.is_set():
            self.complete = False
            return
        try:
            self.pending.put_nowait(data)
        except queue.Full:
            # Drop the remaining console mirror, not any bytes in the log.
            self.complete = False

    def __exit__(self, *_):
        self.done.set()
        if self.worker is not None:
            self.worker.join(timeout=1)
            if self.worker.is_alive():
                self.complete = False
                # A blocked raw write may remain until the sink drains or the
                # short-lived CLI exits. Do not close/reuse its fd from here.
                self.abandon.set()
        if self.failed.is_set():
            self.complete = False


def execute_windows(argv, log, timeout, stall, cwd=None, env=None):
    """Run a noninteractive local executable; return status, reason, mirror completeness."""
    if os.name != "nt":
        raise ValueError("Windows Job Object execution requires native Windows")
    import msvcrt

    if not argv or not math.isfinite(timeout) or timeout <= 0 or not math.isfinite(stall) or stall < 0:
        raise ValueError("timeout must be finite and positive; stall timeout must be finite and nonnegative")
    cwd = Path(cwd or Path.cwd()).resolve()
    env = dict(os.environ if env is None else env)
    api = _kernel()
    started = last_output = time.monotonic()
    relay = _ConsoleRelay()

    def emit(stream, data):
        stream.write(data)
        stream.flush()
        relay.send(data)

    with relay, ExitStack() as cleanup:
        stream = cleanup.enter_context(log.open("wb"))
        job = _checked(api.CreateJobObjectW(None, None))
        cleanup.callback(api.CloseHandle, job)
        limits = _ExtendedLimit()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        _checked(api.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits)))
        read_fd, write_fd = os.pipe()
        reader = cleanup.enter_context(os.fdopen(read_fd, "rb", buffering=0))
        with os.fdopen(write_fd, "wb", buffering=0) as writer, open(os.devnull, "rb") as stdin:
            os.set_inheritable(writer.fileno(), True)
            os.set_inheritable(stdin.fileno(), True)
            process = _spawn(api, job, argv, cwd, env, msvcrt.get_osfhandle(stdin.fileno()),
                             msvcrt.get_osfhandle(writer.fileno()))
            cleanup.callback(api.CloseHandle, process)
        handle = msvcrt.get_osfhandle(reader.fileno())
        termination, status = "exit", 0
        try:
            while True:
                active = _active(api, job)
                now = time.monotonic()
                if active and now - started >= timeout:
                    termination, status = "TIMEOUT", 124
                    break
                data = _read_available(api, handle, reader.fileno())
                if data:
                    emit(stream, data)
                    last_output = time.monotonic()
                    continue
                if not active:
                    break
                if stall and now - last_output >= stall:
                    termination, status = "STALL", 125
                    break
                time.sleep(0.025)
        except KeyboardInterrupt:
            termination, status = "INTERRUPTED", 130
        if termination != "exit":
            _terminate(api, job, status)
            # All job members are gone; preserve remaining buffered output.
            while True:
                data = _read_available(api, handle, reader.fileno())
                if not data:
                    break
                emit(stream, data)
            emit(stream, f"\nRAT_{termination}: execution stopped\n".encode())
        else:
            if api.WaitForSingleObject(process, 0) != 0:
                raise OSError("Windows Job Object empty without a confirmed root exit")
            code = W.DWORD()
            _checked(api.GetExitCodeProcess(process, C.byref(code)))
            status = code.value
    return status, termination, relay.complete
