"""Short description of this machine (CPU, RAM, GPUs, operating system) for run records and the leaderboard.

usage:
  python runner/hardware.py        # prints what a run on this machine would record

Best effort: what cannot be read is left out. It never includes the name of the machine or of the user.
It lists the hardware that is present, not what the inference server actually uses.
"""
from __future__ import annotations

import ctypes
import platform
import re
import shutil
import socket
import subprocess
import sys
import urllib.parse
from pathlib import Path

_GPU_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"  # display adapters


def is_local(endpoint: str) -> bool:
    """True if the server of this URL is this machine: only an address of this machine can be bound to a socket."""
    try:
        host = urllib.parse.urlsplit(endpoint).hostname
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_DGRAM) if host else []
    except (OSError, ValueError):
        return False
    for family, kind, proto, _, address in infos:
        try:
            with socket.socket(family, kind, proto) as s:
                s.bind((address[0], 0, *address[2:]))
            return True
        except OSError:
            continue
    return False


def _output(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=True).stdout.strip()


def clean_cpu(name: str) -> str:
    name = re.sub(r"\((?:R|TM)\)", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+(?:\d+-Core Processor|CPU @.*|@ [\d.]+ ?GHz)", "", name)
    return " ".join(name.split())


def cpu() -> str:
    if sys.platform == "win32":
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            return clean_cpu(winreg.QueryValueEx(key, "ProcessorNameString")[0])
    if sys.platform == "darwin":
        return clean_cpu(_output("sysctl", "-n", "machdep.cpu.brand_string"))
    found = re.search(r"(?m)^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(encoding="utf-8"))
    return clean_cpu(found.group(1) if found else platform.processor())


def ram_gb() -> int:
    if sys.platform == "win32":
        kb = ctypes.c_ulonglong()
        if not ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kb)):
            return 0
        return round(kb.value / 1024 ** 2)
    if sys.platform == "darwin":
        return round(int(_output("sysctl", "-n", "hw.memsize")) / 1024 ** 3)
    found = re.search(r"(?m)^MemTotal:\s*(\d+) kB", Path("/proc/meminfo").read_text(encoding="utf-8"))
    return round(int(found.group(1)) / 1024 ** 2) if found else 0


def parse_nvidia_smi(text: str) -> list[str]:
    """Lines `name, memory in MiB`."""
    gpus = []
    for line in text.splitlines():
        name, _, mib = line.rpartition(",")
        if name.strip() and mib.strip().isdigit():
            gpus.append(f"{name.strip()} {round(int(mib) / 1024)} GB")
    return gpus


def _windows_gpus() -> list[str]:
    import winreg
    gpus = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _GPU_CLASS) as cls:
        for i in range(64):
            try:
                with winreg.OpenKey(cls, f"{i:04d}") as key:
                    name = winreg.QueryValueEx(key, "DriverDesc")[0]
                    size = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0]
            except OSError:  # no such adapter, or one without its own memory (virtual and basic adapters)
                continue
            if isinstance(size, int) and size >= 1024 ** 3:
                gpus.append(f"{name.strip()} {round(size / 1024 ** 3)} GB")
    return gpus


def gpus() -> list[str]:
    smi = shutil.which("nvidia-smi")
    if smi:
        try:
            found = parse_nvidia_smi(_output(smi, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"))
            if found:
                return found
        except (OSError, subprocess.SubprocessError):
            pass
    if sys.platform == "win32":
        return _windows_gpus()
    return [f"AMD GPU {round(int(f.read_text()) / 1024 ** 3)} GB"  # Apple chips: the GPU is part of the CPU name
            for f in sorted(Path("/sys/class/drm").glob("card*/device/mem_info_vram_total"))]


def os_name() -> str:
    if sys.platform == "win32":
        return "Windows 11" if sys.getwindowsversion().build >= 22000 else f"Windows {platform.release()}"
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    try:
        info = platform.freedesktop_os_release()
        return f"{info.get('NAME', 'Linux')} {info.get('VERSION_ID', '')}".strip()
    except (OSError, AttributeError):
        return "Linux"


def _try(fn, empty):
    try:
        return fn()
    except Exception:  # noqa: BLE001  (a run must never fail because the machine cannot be described)
        return empty


def describe() -> str:
    """e.g. `AMD Ryzen 5 9600X, 32 GB RAM, NVIDIA GeForce RTX 4060 8 GB, Windows 11`; "" if CPU and RAM are unknown."""
    processor, ram = _try(cpu, ""), _try(ram_gb, 0)
    if not processor and not ram:
        return ""
    parts = [processor, f"{ram} GB RAM" if ram else "", " + ".join(_try(gpus, [])), _try(os_name, "")]
    return ", ".join(p for p in parts if p)


if __name__ == "__main__":
    print(describe() or "(could not describe this machine)")
