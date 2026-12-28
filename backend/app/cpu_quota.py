"""Native thread pools sized to the pod's CPU quota, before numpy loads (8.03.1).

OpenBLAS, OpenMP (tesseract) and OpenCV size their pools from the host's cores: inside a pod
capped at 2 CPUs they start 6 threads each. Those threads use up the quota, CFS throttles the
whole cgroup, and the event loop is throttled with them. Measured on hmfoto 2026-12-08: the web
timeline took 16 ms idle and 2.5 s while HMC's classify and ingest ran (16,529 throttled
periods in 13 h); in a 2-CPU scope a 6-thread OpenBLAS matmul raised loop latency from 3 to 93
ms, a 1-thread one left it at 3. Hence one thread fewer than the quota, so the loop always has
a core.

Only defaults: a variable the deployment sets wins. Must run before anything imports numpy,
which is why it is the first import in main.py.
"""
import os

VARS = ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
        "OPENCV_FOR_THREADS_NUM")


def quota(path: str = "/sys/fs/cgroup/cpu.max") -> int | None:
    """Whole CPUs the cgroup may use, or None when it is unlimited or unreadable."""
    try:
        limit, period = open(path).read().split()
        return None if limit == "max" else max(1, int(limit) // int(period))
    except (OSError, ValueError):
        return None


def cap(path: str = "/sys/fs/cgroup/cpu.max") -> int:
    cpus = quota(path) or len(os.sched_getaffinity(0))
    threads = max(1, cpus - 1)
    for name in VARS:
        os.environ.setdefault(name, str(threads))
    return threads
