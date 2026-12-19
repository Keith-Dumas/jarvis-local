"""Bounded OpenCL device-copy sample for one NVIDIA GPU. No device settings change."""

import ctypes as ct
import subprocess
from contextlib import ExitStack

SIZE = 32 * 2**20
PATTERN = bytes(range(128))
CL_DEVICE_TYPE_GPU = 1 << 2
CL_DEVICE_VENDOR_ID = 0x1001
CL_MEM_READ_WRITE = 1
NVIDIA = 0x10DE


def sensor(initial=False):
    report = subprocess.run(
        [
            "/usr/bin/nvidia-smi",
            "--query-gpu=temperature.gpu,utilization.gpu,memory.free",
            "--format=csv,noheader,nounits",
        ],
        timeout=1,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    rows = report.stdout.splitlines()
    if len(rows) != 1 or len(rows[0]) > 128:
        raise ValueError
    fields = [s.strip() for s in rows[0].split(b",")]
    if len(fields) != 3 or not all(s.isdigit() for s in fields):
        raise ValueError
    temp, load, free = map(int, fields)
    if (
        not 0 < temp < (65 if initial else 78)
        or not 0 <= load <= 100
        or (initial and load >= 20)
        or free < (512 if initial else 256)
    ):
        raise ValueError
    return temp


def library():
    """Declare every OpenCL 1.2 signature, including pointer-sized returns."""
    lib = ct.CDLL("libOpenCL.so.1")
    ptr, u32, u64, size = ct.c_void_p, ct.c_uint32, ct.c_uint64, ct.c_size_t
    status = ct.c_int32

    def bind(name, restype, *args):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, restype

    bind("clGetPlatformIDs", status, u32, ptr, ptr)
    bind("clGetDeviceIDs", status, ptr, u64, u32, ptr, ptr)
    bind("clGetDeviceInfo", status, ptr, u32, size, ptr, ptr)
    bind("clCreateContext", ptr, ptr, u32, ptr, ptr, ptr, ptr)
    bind("clCreateCommandQueue", ptr, ptr, ptr, u64, ptr)
    bind("clCreateBuffer", ptr, ptr, u64, size, ptr, ptr)
    bind("clEnqueueFillBuffer", status, ptr, ptr, ptr, size, size, size, u32, ptr, ptr)
    bind("clEnqueueCopyBuffer", status, ptr, ptr, ptr, size, size, size, u32, ptr, ptr)
    bind("clEnqueueReadBuffer", status, ptr, ptr, u32, size, size, ptr, u32, ptr, ptr)
    for name in ("clFinish", "clReleaseMemObject", "clReleaseCommandQueue", "clReleaseContext"):
        bind(name, status, ptr)
    return lib


def check(code):
    if code != 0:
        raise ValueError


def device(lib):
    platforms = (ct.c_void_p * 32)()
    count = ct.c_uint32()
    check(lib.clGetPlatformIDs(len(platforms), platforms, ct.byref(count)))
    if count.value > len(platforms):
        raise ValueError
    candidates = []
    for platform in platforms[: count.value]:
        devices = (ct.c_void_p * 32)()
        n = ct.c_uint32()
        code = lib.clGetDeviceIDs(platform, CL_DEVICE_TYPE_GPU, len(devices), devices, ct.byref(n))
        if code == -1:  # CL_DEVICE_NOT_FOUND for a CPU-only platform.
            continue
        check(code)
        if n.value > len(devices):
            raise ValueError
        for item in devices[: n.value]:
            vendor = ct.c_uint32()
            check(
                lib.clGetDeviceInfo(
                    item, CL_DEVICE_VENDOR_ID, ct.sizeof(vendor), ct.byref(vendor), None
                )
            )
            if vendor.value == NVIDIA:
                candidates.append(item)
    if len(candidates) != 1 or not candidates[0]:
        raise ValueError
    return ct.c_void_p(candidates[0])


class Buffers:
    def __init__(self, stack):
        self.lib = lib = library()
        gpu = device(lib)

        def create(allocate, release, *args):
            status = ct.c_int32()
            handle = allocate(*args, ct.byref(status))
            check(status.value)
            if not handle:
                raise ValueError
            stack.callback(release, handle)
            return handle

        context = create(
            lib.clCreateContext, lib.clReleaseContext, None, 1, ct.byref(gpu), None, None
        )
        self.queue = create(lib.clCreateCommandQueue, lib.clReleaseCommandQueue, context, gpu, 0)

        def buffer(pattern):
            obj = create(
                lib.clCreateBuffer, lib.clReleaseMemObject, context, CL_MEM_READ_WRITE, SIZE, None
            )
            data = ct.create_string_buffer(pattern)
            check(
                lib.clEnqueueFillBuffer(self.queue, obj, data, len(pattern), 0, SIZE, 0, None, None)
            )
            return obj

        self.source = buffer(PATTERN)
        self.destination = buffer(bytes(len(PATTERN)))
        check(lib.clFinish(self.queue))

    def copy(self):
        check(
            self.lib.clEnqueueCopyBuffer(
                self.queue, self.source, self.destination, 0, 0, SIZE, 0, None, None
            )
        )
        check(self.lib.clFinish(self.queue))

    def verify(self):
        data = ct.create_string_buffer(len(PATTERN))
        check(
            self.lib.clEnqueueReadBuffer(
                self.queue, self.destination, 1, SIZE - len(data), len(data), data, 0, None, None
            )
        )
        if data.raw != PATTERN:
            raise ValueError


def sample(now, monitor):
    """Include monitoring overhead in elapsed time. Count each payload once."""
    peak = sensor(initial=True)
    with ExitStack() as stack:
        buffers = Buffers(stack)
        peak = max(peak, sensor())
        copies = 0
        started = now()
        next_read = started + 0.6

        def batch(deadline):
            nonlocal copies, peak, next_read
            if now() >= next_read:
                peak = max(peak, sensor())
                next_read = now() + 0.6
            while now() < deadline:
                buffers.copy()
                copies += 1

        monitor(started, batch)
        elapsed = now() - started
        if not copies or elapsed <= 0:
            raise ValueError
        buffers.verify()
        peak = max(peak, sensor())
    return dict(
        threads=1,
        peak_gpu_c=peak,
        mib_per_second=round(copies * SIZE / (2**20 * elapsed), 2),
        elapsed_s=round(elapsed, 2),
    )
