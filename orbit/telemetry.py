"""Optional POSIX CPU accounting; absence must not prevent portable execution."""

import sys

try:
    import resource
except ImportError:  # Windows Python has no resource module.
    resource = None


def cpu_usage(children=False):
    if resource is None:
        return None
    usage = resource.getrusage(resource.RUSAGE_CHILDREN if children else resource.RUSAGE_SELF)
    return {"user_ns": round(usage.ru_utime * 1_000_000_000),
            "system_ns": round(usage.ru_stime * 1_000_000_000)}


def cpu_delta(before, after):
    if before is None or after is None:
        return None
    return {key: after[key] - before[key] for key in before}


def peak_rss_bytes():
    if resource is None or sys.platform not in ("linux", "darwin"):
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value * (1024 if sys.platform == "linux" else 1)
