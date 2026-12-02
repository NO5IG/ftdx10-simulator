import argparse
import sys

from .machine import Machine
from .gic import GIC
from .ostm import OSTM
from .riic import RIIC, I2CSlave
from .vdc5 import VDC5
from .mtu2 import MTU2
from .scif import SCIF
from .ports import Ports
from .rspi import RSPI
from .mainlink import MainCPU
from .cpg import CPG
from .touch import TSC2003
from .adc import ADC
from .dmac import DMAC
from .encoders import SmallEncoders
from .sdhi import SDHI
from .rtc import S35190A
from .spibsc import SerialFlash, SPIBSC


def build(image, main_cpu=True, verbose=False, **kw):
    trace_sd = kw.pop('trace_sd', False)
    m = Machine(image, **kw)
    gic = m.add(GIC())
    m.gic = gic
    m.add(OSTM(0xFCFEC000, 134, gic))
    m.add(OSTM(0xFCFEC400, 135, gic))
    m.i2c = []
    for ch in range(4):
        m.i2c.append(m.add(RIIC(0xFCFEE000 + 0x400 * ch, 189 + 8 * ch, gic, ch, trace=kw.get('trace_mmio', False))))
    m.touch = TSC2003(m, gic)
    m.tickers.append(m.touch.tick)
    m.i2c[2].attach_slave(0x48, m.touch)
    m.i2c[3].attach_slave(0x18, I2CSlave("i2c3-0x18"))
    m.add(CPG())
    m.dmac = m.add(DMAC(gic))
    m.lcd = [m.add(VDC5(0xFCFF7400, 75, gic, 0)), m.add(VDC5(0xFCFF9400, 99, gic, 1))]
    m.add(MTU2(gic))
    m.ports = m.add(Ports(gic))
    m.adc = m.add(ADC())
    m.encoders = SmallEncoders(m, m.ports)
    m.rtc = S35190A(m, m.ports)             # m.rtc.set(datetime) to change the time
    m.flash = SerialFlash(m.flash_mem)      # boot flash on the SPI multi-I/O bus
    m.add(SPIBSC(m.flash))
    m.sdhi = m.add(SDHI(gic, trace=trace_sd))
    m.tickers.append(m.sdhi.tick)
    m.spi = {ch: m.add(RSPI(ch, gic)) for ch in range(5)}
    m.uart = {ch: m.add(SCIF(ch, gic)) for ch in range(8)}
    m.main = MainCPU(m, m.uart[4], m.uart[5], verbose=verbose) if main_cpu else None
    if m.main:
        m.tickers.append(m.main.tick)
    return m


def main():
    ap = argparse.ArgumentParser(prog="ftdx10sim")
    ap.add_argument("image")
    ap.add_argument("--seconds", type=float, default=None, help="virtual seconds to run")
    ap.add_argument("--ips", type=int, default=50_000_000)
    ap.add_argument("--trace-mmio", action="store_true")
    ap.add_argument("--no-main-cpu", action="store_true", help="leave the MAIN CPU links unanswered (firmware-update screen)")
    ap.add_argument("-v", "--verbose", action="store_true", help="log MAIN CPU link traffic")
    ap.add_argument("--screenshot", metavar="PNG", help="write LCD contents at exit")
    args = ap.parse_args()
    m = build(open(args.image, "rb").read(), ips=args.ips, trace_mmio=args.trace_mmio,
              main_cpu=not args.no_main_cpu, verbose=args.verbose)
    why = m.run(seconds=args.seconds)
    if why:
        print("stopped:", why, file=sys.stderr)
    m.dump_state()
    for lcd in m.lcd:
        for L in lcd.layers():
            if L["enabled"]:
                print(f"lcd{lcd.ch}", L, file=sys.stderr)
    for ch, u in m.uart.items():
        if u.tx_log and args.trace_mmio:
            print(f"scif{ch} tx: {bytes(u.tx_log[:200])!r}", file=sys.stderr)
    for ch, u in m.spi.items():
        if u.tx_count:
            print(f"rspi{ch} cr={u.r[0]:02x} tx[{u.tx_count}]: {bytes(u.tx_log[:120]).hex()}", file=sys.stderr)
    if args.screenshot:
        m.lcd[0].screenshot(args.screenshot)


if __name__ == "__main__":
    main()
