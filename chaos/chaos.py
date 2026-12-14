"""Deliberate faults, run inside the chaos container. Stdlib only, synthetic.

    python chaos.py cpu      burn one core
    python chaos.py memory   climb to MEM_TARGET (default 0.88) of the container's memory limit and hold
    python chaos.py crash    wait CRASH_AFTER seconds, then exit 1 (run with a restart policy)

Every drill ends on its own after MAX_SECONDS (default 900), so a forgotten container
does not burn CPU or memory forever. SIGTERM exits at once.
"""
import os
import signal
import sys
import time

MAX_SECONDS = float(os.environ.get("MAX_SECONDS", "900"))
CGROUP = "/sys/fs/cgroup"


def log(msg):
    print(f"chaos {msg}", flush=True)


def read_int(name):
    with open(os.path.join(CGROUP, name)) as f:
        text = f.read().strip()
    return None if text == "max" else int(text)


def cpu(deadline):
    log("cpu burn start")
    while time.monotonic() < deadline:
        for _ in range(200_000):
            pass


def memory(deadline):
    limit = read_int("memory.max")
    if not limit:
        sys.exit("memory drill needs a memory limit (docker run --memory ...)")
    target = int(limit * float(os.environ.get("MEM_TARGET", "0.88")))
    log(f"memory climb start limit={limit} target={target}")
    chunks = []
    while time.monotonic() < deadline:
        current = read_int("memory.current")
        if current < target:
            chunks.append(bytearray(b"x" * (1 << 20)))  # touch every page so it is really resident
        else:
            log(f"holding at {current} bytes ({current / limit:.0%} of limit)")
            time.sleep(5)
            continue
        time.sleep(0.05)


def crash(deadline):
    wait = float(os.environ.get("CRASH_AFTER", "4"))
    log(f"crash in {wait}s")
    time.sleep(wait)
    log("exiting 1")
    sys.exit(1)


DRILLS = {"cpu": cpu, "memory": memory, "crash": crash}


def main(argv):
    if len(argv) != 2 or argv[1] not in DRILLS:
        sys.exit(f"usage: chaos.py {'|'.join(DRILLS)}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    DRILLS[argv[1]](time.monotonic() + MAX_SECONDS)
    log("max duration reached, exiting")


if __name__ == "__main__":
    main(sys.argv)
