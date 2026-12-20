"""Process high-water mark, in MiB, including the Windows packaged runtime."""
import sys


def peak_rss_mb():
    if sys.platform == "win32":
        import ctypes
        counters = (ctypes.c_size_t * 9)()
        if not ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.c_void_p(-1), ctypes.byref(counters), ctypes.sizeof(counters)
        ):
            raise ctypes.WinError()
        return round(counters[1] / 2**20, 2)
    import resource
    native = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(native / (2**20 if sys.platform == "darwin" else 1024), 2)
