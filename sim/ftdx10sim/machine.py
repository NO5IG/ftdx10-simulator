"""Core machine: Unicorn Cortex-A9, RZ/A1 memory map, MMIO dispatch, IRQ injection."""
import ctypes
import sys

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL,
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_INTR)
from unicorn.arm_const import (UC_CPU_ARM_CORTEX_A9, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP,
                               UC_ARM_REG_CPSR, UC_ARM_REG_SPSR, UC_ARM_REG_CP_REG)

RAM_BASE = 0x20000000
RAM_SIZE = 10 << 20           # RZ/A1H: 10 MB on-chip RAM
VRAM_BASE = 0x60000000        # the firmware uses this as distinct memory (framebuffers)
VRAM_SIZE = 10 << 20
LOAD_ADDR = 0x20100000
PMCCNTR = (15, 0, 0, 9, 13, 0, 0)   # cp, is64, sec, crn, crm, opc1, opc2
VBAR = (15, 0, 0, 12, 0, 0, 0)
CYCLES_PER_INSN = 8

# Regions that are routed through Python MMIO callbacks.
MMIO_REGIONS = [
    (0x00000000, 0x00010000),   # boot ROM / CS0 (should not be touched)
    (0x18000000, 0x04000000),   # SPI multi-I/O flash, memory mapped
    (0x3FE00000, 0x00200000),   # SPIBSC, BSC, PL310
    (0xE8000000, 0x00300000),   # peripherals (SCIF, RSPI, USB, SDHI, GIC, ...)
    (0xFCF00000, 0x00100000),   # peripherals (CPG, ports, OSTM, RIIC, VDC5, ...)
]

# Rough names for trace output only.
BLOCKS = [
    (0x18000000, 0x1C000000, "SPIFLASH"),
    (0x3FEFA000, 0x3FEFA100, "SPIBSC0"), (0x3FEFB000, 0x3FEFB100, "SPIBSC1"),
    (0x3FFFC000, 0x3FFFD000, "BSC"), (0x3FFFF000, 0x40000000, "PL310"),
    (0xE8005000, 0xE8005800, "ADC"),
    (0xE8007000, 0xE800B000, "SCIF"), (0xE800B000, 0xE800C000, "SCI"),
    (0xE800C800, 0xE800F000, "RSPI"),
    (0xE8010000, 0xE8011000, "USB0"), (0xE8207000, 0xE8208000, "USB1"),
    (0xE8012000, 0xE8013000, "SPDIF"), (0xE803A000, 0xE803C000, "RSCAN"),
    (0xE804E000, 0xE804E800, "SDHI0"), (0xE804E800, 0xE804F000, "SDHI1"),
    (0xE8200000, 0xE8201000, "DMAC"),
    (0xE8201000, 0xE8202000, "GICD"), (0xE8202000, 0xE8203000, "GICC"),
    (0xE8203000, 0xE8204000, "ETHER"), (0xE8208000, 0xE820B000, "SCUX"),
    (0xE820B000, 0xE820E000, "SSIF"),
    (0xFCFE0000, 0xFCFE0400, "WDT/CPG"), (0xFCFE0400, 0xFCFE0900, "STBCR"),
    (0xFCFE3000, 0xFCFE8000, "PORT"), (0xFCFEC000, 0xFCFEC800, "OSTM"),
    (0xFCFEE000, 0xFCFEF000, "RIIC"), (0xFCFEF800, 0xFCFEF900, "INTC"),
    (0xFCFF0000, 0xFCFF1000, "MTU2"), (0xFCFF1000, 0xFCFF1800, "RTC"),
    (0xFCFF5000, 0xFCFF5800, "PWM"),
    (0xFCFF6000, 0xFCFF7400, "VDC5-0"), (0xFCFF7400, 0xFCFF8000, "VDC5-0"),
    (0xFCFF8000, 0xFCFF9400, "VDC5-1"), (0xFCFFA800, 0xFCFFB000, "LVDS"),
]


def block_name(addr):
    for lo, hi, name in BLOCKS:
        if lo <= addr < hi:
            return name
    return "?"


class Device:
    """A memory-mapped device covering [base, base+size)."""
    base = 0
    size = 0
    name = "dev"

    def attach(self, machine):
        self.m = machine

    def read(self, addr, size):
        return 0

    def write(self, addr, size, value):
        pass

    def tick(self, now):
        """Called once per scheduler slice with virtual time in seconds."""


class Machine:
    def __init__(self, image, ips=50_000_000, trace_mmio=False, slice_insns=5_000):
        self.ips = ips                 # virtual instructions per second
        self.slice = slice_insns
        self.insns = 0
        self.trace_mmio = trace_mmio
        self.devices = []
        self.tickers = []              # extra callables invoked once per slice
        self._devmap = {}              # page -> device
        self.regs = {}                 # fallback register store for unmodelled MMIO
        self._seen = set()
        self.read_counts = {}
        self.irq_lines = None          # set by GIC
        self.stopped = None
        self._exc = None
        self._kick = False
        self._cycles = 0

        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A9)
        self.ram = (ctypes.c_ubyte * RAM_SIZE)()
        uc.mem_map_ptr(RAM_BASE, RAM_SIZE, UC_PROT_ALL, self.ram)
        self.vram = (ctypes.c_ubyte * VRAM_SIZE)()
        uc.mem_map_ptr(VRAM_BASE, VRAM_SIZE, UC_PROT_ALL, self.vram)
        uc.mem_write(LOAD_ADDR, image)
        for base, size in MMIO_REGIONS:
            uc.mmio_map(base, size, self._mmio_read, base, self._mmio_write, base)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        uc.hook_add(UC_HOOK_INTR, self._intr)
        uc.reg_write(UC_ARM_REG_PC, LOAD_ADDR)

    # ---- devices -------------------------------------------------------
    def add(self, dev):
        dev.attach(self)
        self.devices.append(dev)
        for page in range(dev.base >> 8, (dev.base + dev.size + 0xFF) >> 8):
            self._devmap[page] = dev
        return dev

    @property
    def now(self):
        return self.insns / self.ips

    @property
    def pc(self):
        return self.uc.reg_read(UC_ARM_REG_PC)

    def ram_view(self, addr, length):
        """Zero-copy bytes-like view of guest RAM (either alias)."""
        for base, size, buf in ((RAM_BASE, RAM_SIZE, self.ram), (VRAM_BASE, VRAM_SIZE, self.vram)):
            off = addr - base
            if 0 <= off and off + length <= size:
                return memoryview(buf)[off:off + length]
        return None

    def _mmio_read(self, uc, off, size, base):
        addr = base + off
        dev = self._devmap.get(addr >> 8)
        if dev is not None:
            return dev.read(addr, size) & ((1 << (size * 8)) - 1)
        val = self.regs.get(addr, 0)
        self.read_counts[addr] = self.read_counts.get(addr, 0) + 1
        if self.trace_mmio and ('R', addr) not in self._seen:
            self._seen.add(('R', addr))
            print(f"[mmio] R{size} {block_name(addr):8} {addr:08x} -> {val:x}  pc={self.pc:08x}", file=sys.stderr)
        return val

    def _mmio_write(self, uc, off, size, value, base):
        addr = base + off
        dev = self._devmap.get(addr >> 8)
        if dev is not None:
            dev.write(addr, size, value)
            return
        if self.trace_mmio and ('W', addr) not in self._seen:
            self._seen.add(('W', addr))
            print(f"[mmio] W{size} {block_name(addr):8} {addr:08x} <- {value:x}  pc={self.pc:08x}", file=sys.stderr)
        self.regs[addr] = value

    def _unmapped(self, uc, access, addr, size, value, _):
        self.stopped = (f"unmapped access type={access} addr={addr:08x} size={size} "
                        f"value={value:x} pc={self.pc:08x} lr={uc.reg_read(UC_ARM_REG_LR):08x}")
        return False

    def _intr(self, uc, intno, _):
        # SVC etc. taken by the guest's own vectors are handled inside QEMU;
        # we only get here for things Unicorn cannot deliver.
        self._exc = intno
        uc.emu_stop()

    # ---- interrupts ----------------------------------------------------
    def vbar(self):
        return self.uc.reg_read(UC_ARM_REG_CP_REG, VBAR)

    def _nmfi(self):
        """The RZ/A1's Cortex-A9 has non-maskable FIQs (SCTLR.NMFI = 1): software
        cannot set CPSR.F, it reads 0 outside FIQ handlers.  Unicorn lets the
        firmware set it, and the firmware's kernel then refuses to switch tasks
        when an interrupt returns (it only does so if the interrupted context
        had neither I nor F set), so a task woken by an interrupt would not run
        until the next 10 ms tick.  Clear the bit at every opportunity."""
        uc = self.uc
        cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        if cpsr & 0x40 and cpsr & 0x1F != 0x11:
            cpsr &= ~0x40
            uc.reg_write(UC_ARM_REG_CPSR, cpsr)
        return cpsr

    def inject_irq(self):
        uc = self.uc
        cpsr = self._nmfi()
        if cpsr & 0x80:
            return False
        pc = uc.reg_read(UC_ARM_REG_PC)
        new = (cpsr & ~0x0700FC3F) | 0x12 | 0x80 | 0x100
        uc.reg_write(UC_ARM_REG_CPSR, new)
        uc.reg_write(UC_ARM_REG_SPSR, cpsr)
        uc.reg_write(UC_ARM_REG_LR, pc + 4)
        uc.reg_write(UC_ARM_REG_PC, self.vbar() + 0x18)
        return True

    def _take_svc(self):
        """Unicorn does not vector SVC into the guest; do the exception entry here."""
        uc = self.uc
        cpsr = uc.reg_read(UC_ARM_REG_CPSR)
        pc = uc.reg_read(UC_ARM_REG_PC)
        uc.reg_write(UC_ARM_REG_CPSR, (cpsr & ~0x0700FC3F) | 0x13 | 0x80)
        uc.reg_write(UC_ARM_REG_SPSR, cpsr)
        uc.reg_write(UC_ARM_REG_LR, pc)
        uc.reg_write(UC_ARM_REG_PC, self.vbar() + 0x08)

    # ---- run loop ------------------------------------------------------
    def kick(self):
        """Ask the CPU loop to re-evaluate interrupts as soon as possible."""
        self._kick = True
        self.uc.emu_stop()

    def step_slice(self):
        uc = self.uc
        for _ in range(32):
            pc = uc.reg_read(UC_ARM_REG_PC)
            if uc.reg_read(UC_ARM_REG_CPSR) & 0x20:
                pc |= 1
            self._kick = False
            self._nmfi()
            # Unicorn's PMU cycle counter never advances; the firmware uses it
            # for short busy-wait delays, so step it once per entry.
            self._cycles = (self._cycles + self.slice * CYCLES_PER_INSN) & 0xFFFFFFFF
            uc.reg_write(UC_ARM_REG_CP_REG, PMCCNTR + (self._cycles,))
            try:
                uc.emu_start(pc, 0xFFFFFFFF, count=self.slice)
            except UcError as e:
                if not self.stopped:
                    self.stopped = f"{e} pc={self.pc:08x} lr={uc.reg_read(UC_ARM_REG_LR):08x}"
            if self.stopped:
                break
            if self._exc is not None:
                exc, self._exc = self._exc, None
                if exc == 2:
                    self._take_svc()
                    continue
                self.stopped = f"cpu exception {exc} pc={self.pc:08x} lr={uc.reg_read(UC_ARM_REG_LR):08x}"
                break
            if self._kick:
                if self.irq_lines.pending():
                    self.inject_irq()
                continue
            break
        self.insns += self.slice
        now = self.now
        for d in self.devices:
            d.tick(now)
        for t in self.tickers:
            t(now)
        if self.irq_lines is not None and self.irq_lines.pending():
            self.inject_irq()

    def run(self, seconds=None, until=None):
        end = None if seconds is None else self.now + seconds
        while not self.stopped:
            self.step_slice()
            if end is not None and self.now >= end:
                break
            if until is not None and until():
                break
        return self.stopped

    def dump_state(self, file=sys.stderr):
        uc = self.uc
        from unicorn.arm_const import UC_ARM_REG_R0
        r = [uc.reg_read(UC_ARM_REG_R0 + i) for i in range(13)]
        print(" ".join(f"r{i}={v:08x}" for i, v in enumerate(r)), file=file)
        print(f"sp={uc.reg_read(UC_ARM_REG_SP):08x} lr={uc.reg_read(UC_ARM_REG_LR):08x} "
              f"pc={uc.reg_read(UC_ARM_REG_PC):08x} cpsr={uc.reg_read(UC_ARM_REG_CPSR):08x} "
              f"t={self.now:.3f}s", file=file)
        top = sorted(self.read_counts.items(), key=lambda kv: -kv[1])[:12]
        if top:
            print("hot unmodelled reads: " + ", ".join(f"{block_name(a)}:{a:08x}x{n}" for a, n in top), file=file)
