"""Read-only Python 3 probe piped to the node via SSH. Only target PIDs are inspected."""
import json
import os
import re
import subprocess
import sys


def npu_map(output):
    hardware, sep, processes = output.partition("Process id")
    if not sep:
        raise ValueError("missing process table")
    # Read the host's Chip / Phy-ID mapping. The first column alone is NOT a card id.
    physical = {}
    npu = None
    for line in hardware.splitlines():
        m = re.match(r"\|\s*(\d+)\s+Ascend910\S*\s*\|", line)
        if m:
            npu = int(m[1])
        m = re.match(r"\|\s*(\d+)\s+(\d+)\s*\|\s*[0-9A-Fa-f]+:", line)
        if m and npu is not None:
            physical[npu, int(m[1])] = int(m[2])
    if len(physical) != 16 or set(physical.values()) != set(range(16)):
        raise ValueError("unknown NPU mapping")
    result = {card: [] for card in range(16)}
    for line in processes.splitlines():
        m = re.match(r"\|\s*(\d+)\s+(\d+)\s*\|\s*(\d+)\s*\|", line)
        if m:
            result[physical[int(m[1]), int(m[2])]].append(int(m[3]))
        elif re.match(r"\|\s*\d", line):
            raise ValueError("unknown process row")
    return result


def read(path):
    with open(path) as f:
        return f.read().strip()


def account(uid):
    import pwd
    if uid in (0, 4294967295):
        return ""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return "?"


def probe(pids):
    boot = read("/proc/sys/kernel/random/boot_id")[:12]
    def identity(pid):
        path = "/proc/%d/" % pid
        ticks = read(path + "stat").rsplit(")", 1)[1].split()[19]
        return dict(key="%s:%d:%s" % (boot, pid, ticks),
                    login=account(int(read(path + "loginuid"))),
                    user=account(os.stat(path).st_uid), cwd=os.readlink(path + "cwd"))
    before = {pid: identity(pid) for pid in pids}
    smi = subprocess.check_output(["npu-smi", "info"], timeout=8).decode("utf-8")
    after = {pid: identity(pid) for pid in pids}
    if before != after:
        raise ValueError("process changed")
    return dict(cards=npu_map(smi), processes=after)


if __name__ == "__main__":
    print(json.dumps(probe([int(x) for x in sys.argv[1:]])))
