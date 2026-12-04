"""Linux-only no-follow workspace reader, rooted by a directory file descriptor."""
import ctypes
import errno
import os
import platform
from pathlib import PurePosixPath
import stat


class WorkspaceAccessUnavailable(OSError):
    pass


class OpenHow(ctypes.Structure):
    _fields_ = [('flags', ctypes.c_uint64), ('mode', ctypes.c_uint64), ('resolve', ctypes.c_uint64)]


def open_root(path):
    if (platform.system() != 'Linux' or platform.machine().lower() not in {'x86_64', 'amd64', 'aarch64', 'arm64'}
            or not hasattr(os, 'O_NOFOLLOW')):
        raise WorkspaceAccessUnavailable('Secure workspace access is not available on this platform')
    path = os.fspath(path)
    if not os.path.isabs(path) or '..' in PurePosixPath(path).parts:
        raise ValueError('Workspace path must be absolute without parent traversal')
    if os.path.normpath(path) == '/':
        raise ValueError('Filesystem root cannot be used as a workspace')
    base = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        return open_beneath(base, path.lstrip('/') or '.', os.O_RDONLY | os.O_DIRECTORY, no_xdev=False)
    finally:
        os.close(base)


def open_beneath(root_fd, path, flags, *, no_xdev=True):
    """Use openat2 to reject mount points, links, and resolution outside root."""
    path = os.fspath(path)
    parts = PurePosixPath(path).parts
    if path.startswith('/') or '..' in parts or '\\' in path or '\0' in path:
        raise ValueError('Unsafe workspace-relative path')
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    how = OpenHow(flags | os.O_CLOEXEC | os.O_NOFOLLOW, 0, (0x01 if no_xdev else 0) | 0x04 | 0x08)
    result = libc.syscall(ctypes.c_long(437), ctypes.c_int(root_fd), ctypes.c_char_p(os.fsencode(path)),
                          ctypes.byref(how), ctypes.c_size_t(ctypes.sizeof(how)))
    if result < 0:
        err = ctypes.get_errno()
        if err in (errno.ENOSYS, errno.EINVAL, errno.EPERM):
            raise WorkspaceAccessUnavailable('Linux openat2 confinement is unavailable')
        raise OSError(err, os.strerror(err), path)
    return int(result)


def read_regular(root_fd, path, max_bytes):
    pinned = open_beneath(root_fd, path, os.O_PATH)
    try:
        info = os.fstat(pinned)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Workspace file is not a single-link regular file')
        if info.st_size > max_bytes:
            raise ValueError('Workspace file exceeds the read limit')
        # Open the validated inode via the kernel's descriptor link, not its mutable name.
        with open(f'/proc/self/fd/{pinned}', 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                raise ValueError('Workspace file descriptor changed')
            content = stream.read(max_bytes + 1)
            after = os.fstat(stream.fileno())
        if (len(content) != info.st_size or after.st_nlink != 1 or
                (after.st_size, after.st_mtime_ns, after.st_ctime_ns) !=
                (info.st_size, info.st_mtime_ns, info.st_ctime_ns)):
            raise ValueError('Workspace file changed while reading')
        return content
    finally:
        os.close(pinned)
