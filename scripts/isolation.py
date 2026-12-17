"""Linux x86-64 confinement for the single-threaded stock validation worker."""

import ctypes as c
import errno
import os
import platform
import socket
import sys

# Linux UAPI landlock.h, filesystem rights through ABI 5 inclusive.
READ = (1 << 2) | (1 << 3)
SCRATCH = READ | sum(1 << bit for bit in (1, 4, 5, 7, 8, 13, 14))
ALL_FS = (1 << 16) - 1
SYSCALLS = """
read write readv writev pread64 pwrite64 close fstat stat lstat newfstatat statx
lseek getdents64 getcwd readlink readlinkat openat access faccessat faccessat2
mkdir mkdirat rename renameat renameat2 unlink unlinkat rmdir ftruncate truncate
fsync fdatasync sync_file_range fcntl flock dup dup2 dup3 umask statfs fstatfs
sendfile copy_file_range fallocate mmap mremap mprotect munmap msync madvise brk
rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack futex getrandom
clock_gettime clock_nanosleep nanosleep gettimeofday time getrusage times
getpid gettid getuid getgid geteuid getegid uname sysinfo sched_yield
sched_getaffinity restart_syscall exit exit_group
""".split()


class PathRule(c.Structure):
    _pack_ = 1
    _fields_ = [("allowed", c.c_uint64), ("parent", c.c_int)]


class Arg(c.Structure):
    _fields_ = [("index", c.c_uint), ("op", c.c_int), ("value", c.c_uint64), ("other", c.c_uint64)]


def checked(rc):
    if rc < 0:
        code = c.get_errno() if rc == -1 else -rc
        raise OSError(code, os.strerror(code))
    return rc


def confine(readonly, scratch):
    if sys.platform != "linux" or platform.machine() != "x86_64":
        raise RuntimeError("stock validation needs x86-64 Linux")
    if len(os.listdir("/proc/self/task")) != 1:
        raise RuntimeError("worker must be single-threaded")
    libc = c.CDLL(None, use_errno=True)
    sec = c.CDLL("libseccomp.so.2", use_errno=True)
    sec.seccomp_init.restype = c.c_void_p
    abi = checked(libc.syscall(444, 0, 0, 1))
    if abi < 5:
        raise RuntimeError("Landlock ABI 5 or later required")
    checked(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
    mask = c.c_uint64(ALL_FS)
    rules = checked(libc.syscall(444, c.byref(mask), c.sizeof(mask), 0))
    try:
        for path, rights in [*((p, READ) for p in readonly), (scratch, SCRATCH)]:
            fd = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                rule = PathRule(rights, fd)
                checked(libc.syscall(445, rules, 1, c.byref(rule), 0))
            finally:
                os.close(fd)
        checked(libc.syscall(446, rules, 0))
    finally:
        os.close(rules)
    # Default EPERM includes socket, ioctl, exec, clone, ptrace and io_uring.
    ctx = c.c_void_p(sec.seccomp_init(0x00050000 | errno.EPERM))
    if not ctx:
        raise RuntimeError("seccomp initialization failed")
    try:
        for name in SYSCALLS:
            nr = sec.seccomp_syscall_resolve_name(name.encode())
            if nr < 0:
                raise RuntimeError(f"unknown syscall {name}")
            checked(sec.seccomp_rule_add(ctx, 0x7FFF0000, nr, 0))
        # Only futimens(fd, ...), via utimensat with a NULL pathname.
        condition = Arg(1, 4, 0, 0)
        checked(
            sec.seccomp_rule_add_array(
                ctx,
                0x7FFF0000,
                sec.seccomp_syscall_resolve_name(b"utimensat"),
                1,
                c.byref(condition),
            )
        )
        checked(sec.seccomp_load(ctx))
    finally:
        sec.seccomp_release(ctx)
    for path in ("/dev", "/sys", "/proc", "/etc", "/run", scratch.parent):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        except PermissionError:
            continue
        os.close(fd)
        raise RuntimeError("filesystem isolation probe failed")
    # Try to create a new sentinel alongside the disposable copy. Never
    # open the actual source for writing, even on an incorrectly set up host.
    try:
        with (scratch.parent / "input" / "disallowed").open("xb"):
            raise RuntimeError("input directory is writable")
    except PermissionError:
        pass
    try:
        socket.socketpair()
    except PermissionError:
        pass
    else:
        raise RuntimeError("socket isolation probe failed")
    with (scratch / "probe").open("xb") as f:
        f.write(b"ok")
        os.utime(f.fileno())
    (scratch / "probe").unlink()
    return abi
