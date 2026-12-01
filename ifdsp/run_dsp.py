"""Boot the IFDSP firmware on the C674x core and report where it gets to."""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from ftdx10dsp.machine import DspMachine, STOP_TRAP, STOP_BUDGET


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=2_000_000)
    ap.add_argument("--io", type=int, default=40, help="unhandled I/O addresses to list")
    ap.add_argument("--trace", action="store_true", help="print each unhandled I/O address as it is first used")
    args = ap.parse_args()
    m = DspMachine(trace=args.trace)
    why = m.run(args.cycles)
    print("stop:", {STOP_TRAP: "trap", STOP_BUDGET: "budget"}.get(why, why), m.cpu.trap())
    print(m.cpu.dump())
    print("recent pcs:", " ".join(f"{a:08x}" for a in m.cpu.history(24)))
    m.report(args.io)


if __name__ == "__main__":
    main()
