#!/usr/bin/env python3
"""How fast does the co-simulation run, and where does the time go?

    python3 system/bench.py [--config stub|af|dsp|all ...] [--skip S] [--seconds S] [--profile N]

For each configuration: boot a Radio, run `--skip` virtual seconds untimed, then
time `--seconds` more and print host CPU seconds per virtual second (process
time, so other load on the machine matters little), split by processor.  The
split comes from timers wrapped around each machine's entry points, which costs
a few percent itself.  `--profile N` also prints the top N functions by
cProfile's own-time (the profiler slows Python down several times over, so read
its numbers as shares, not seconds)."""
import argparse
import cProfile
import os
import pstats
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cosim import Radio          # noqa: E402

CONFIGS = {"stub": dict(dsp="stub", afcpu="stub"), "af": dict(dsp="stub", afcpu="real"),
           "dsp": dict(dsp="real", afcpu="stub"), "all": dict(dsp="real", afcpu="real")}


class Timer:
    """Accumulates process time spent inside a wrapped callable (and how often)."""

    def __init__(self, obj, name):
        self.t, self.n, self.fn = 0.0, 0, getattr(obj, name)
        setattr(obj, name, self)

    def __call__(self, *a, **kw):
        t0 = time.perf_counter()
        try:
            return self.fn(*a, **kw)
        finally:
            self.t += time.perf_counter() - t0
            self.n += 1


def bench(name, skip, seconds, profile):
    r = Radio(nvram=open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "main", "nvram.bin"), "rb").read(),
              **CONFIGS[name])
    r.stations = [[r.vfo_hz or 7_000_000.0, 46.0]]
    if skip:
        r.run(skip)
    timers = {}
    if not profile:
        # outermost entry points of each machine, as Radio.run calls them
        for label, obj, attr in (("display", r.disp, "run_until"), ("display", r.disp, "step_slice"),
                                 ("main", r.main, "run_until"), ("main", r.main, "step"),
                                 ("afcpu", r.af, "run_until"), ("afcpu", r.af, "step"),
                                 ("dsp", r.dsp, "run")):
            if obj is not None and hasattr(obj, attr) and label not in timers:
                timers[label] = Timer(obj, attr)
    pr = cProfile.Profile() if profile else None
    w0, c0 = time.perf_counter(), time.process_time()
    if pr:
        pr.enable()
    r.run(seconds)
    if pr:
        pr.disable()
    cpu, wall = time.process_time() - c0, time.perf_counter() - w0
    scale = cpu / wall / seconds          # wall-clock shares -> CPU seconds per virtual second
    parts = "  ".join(f"{k} {t.t * scale:.2f}" for k, t in timers.items())
    rest = cpu / seconds - sum(t.t for t in timers.values()) * scale
    print(f"{name:5} t={skip:g}..{skip + seconds:g}s: {cpu / seconds:6.2f} s CPU per virtual second "
          f"({seconds / cpu:.2f}x real time)   {parts}  other {rest:.2f}", flush=True)
    if pr:
        pstats.Stats(pr).sort_stats("tottime").print_stats(profile)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", action="append", choices=list(CONFIGS))
    ap.add_argument("--skip", type=float, default=0.0, help="virtual seconds to run before timing (12 = booted)")
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument("--profile", type=int, default=0, metavar="N")
    args = ap.parse_args()
    for name in args.config or ["stub"]:
        # the CPU cores keep global state, so each configuration needs its own process
        pid = os.fork()
        if pid == 0:
            bench(name, args.skip, args.seconds, args.profile)
            sys.stdout.flush()
            os._exit(0)
        os.waitpid(pid, 0)


if __name__ == "__main__":
    main()
