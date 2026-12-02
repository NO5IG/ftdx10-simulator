"""Core machine: Unicorn Cortex-A9, RZ/A1 memory map, MMIO dispatch, IRQ injection."""
import ctypes
import sys

from unicorn import (Uc, UcError, UC_ARCH_ARM, UC_MODE_ARM, UC_PROT_ALL, UC_PROT_READ, UC_PROT_EXEC, UC_ERR_ARG,
                     UC_HOOK_MEM_UNMAPPED, UC_HOOK_INTR)
from unicorn.arm_const import (UC_CPU_ARM_CORTEX_A9, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP,
                               UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R4,
                               UC_ARM_REG_CPSR, UC_ARM_REG_SPSR, UC_ARM_REG_CP_REG)

RAM_BASE = 0x20000000
RAM_SIZE = 10 << 20           # RZ/A1H: 10 MB on-chip RAM
VRAM_BASE = 0x60000000        # the firmware uses this as distinct memory (framebuffers)
VRAM_SIZE = 10 << 20
LOAD_ADDR = 0x20100000
FLASH_BASE = 0x18000000       # serial NOR flash through the SPIBSC's memory-mapped window
FLASH_SIZE = 16 << 20         # assumed 16 MiB (3-byte addresses; see spibsc.py)
PMCCNTR = (15, 0, 0, 9, 13, 0, 0)   # cp, is64, sec, crn, crm, opc1, opc2
VBAR = (15, 0, 0, 12, 0, 0, 0)
PMU_HZ = 6_000_000            # cycle counter: CPU clock / 64 (see step_slice)

# Regions that are routed through Python MMIO callbacks.
MMIO_REGIONS = [
    (0x00000000, 0x00010000),   # boot ROM / CS0 (should not be touched)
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


def _fast_regs(uc):
    """(read(reg), write(reg, value), set_cycles(value)) for 32-bit core
    registers and the PMU cycle counter.  The run loop reads and writes a
    handful of registers every 33 us slice, and Unicorn's Python methods spend
    several microseconds each choosing a register class; these call the
    library directly with preallocated buffers.  Falls back to the methods if
    the binding does not look as expected."""
    def slow_cycles(v):
        uc.reg_write(UC_ARM_REG_CP_REG, PMCCNTR + (v,))
    try:
        from unicorn.unicorn_py3.unicorn import uclib
        from unicorn.unicorn_py3.arch.arm import UcRegCP
        uch = uc._uch
        buf = ctypes.c_uint64()
        ref = ctypes.byref(buf)
        cp = UcRegCP(*PMCCNTR, 0)
        cpref = ctypes.byref(cp)
        rd_, wr_ = uclib.uc_reg_read, uclib.uc_reg_write

        def read(reg):
            if rd_(uch, reg, ref):
                raise UcError(UC_ERR_ARG)
            return buf.value & 0xFFFFFFFF

        def write(reg, v):
            buf.value = v & 0xFFFFFFFF
            if wr_(uch, reg, ref):
                raise UcError(UC_ERR_ARG)

        def set_cycles(v):
            cp.val = v
            if wr_(uch, UC_ARM_REG_CP_REG, cpref):
                raise UcError(UC_ERR_ARG)

        # check all three against the documented interface before trusting them
        old = uc.reg_read(UC_ARM_REG_R0)
        write(UC_ARM_REG_R0, 0x89ABCDEF)
        set_cycles(0x1234)
        ok = (uc.reg_read(UC_ARM_REG_R0) == 0x89ABCDEF and read(UC_ARM_REG_R0) == 0x89ABCDEF
              and uc.reg_read(UC_ARM_REG_CP_REG, PMCCNTR) == 0x1234)
        slow_cycles(0)
        uc.reg_write(UC_ARM_REG_R0, old)
        if ok:
            return read, write, set_cycles
    except Exception:
        pass
    return uc.reg_read, uc.reg_write, slow_cycles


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

    # tick() is called at the end of every scheduler slice whose time has
    # reached tick_at.  A device that knows its tick can do nothing before some
    # time (or until one of its own methods is called) raises tick_at to say
    # so; one that leaves it alone is ticked every slice.
    tick_at = 0.0

    def tick(self, now):
        """Called at the end of a scheduler slice with virtual time in seconds."""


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
        self.inline_svc = False        # see _intr
        self._svc_storm = 0
        self._cycles = 0
        self._ticking = ()             # devices that have a tick() of their own
        self._nticking = 0             # len(self.devices) when _ticking was built

        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A9)
        self.ram = (ctypes.c_ubyte * RAM_SIZE)()
        uc.mem_map_ptr(RAM_BASE, RAM_SIZE, UC_PROT_ALL, self.ram)
        self.vram = (ctypes.c_ubyte * VRAM_SIZE)()
        uc.mem_map_ptr(VRAM_BASE, VRAM_SIZE, UC_PROT_ALL, self.vram)
        # The boot flash, blank unless the caller fills it (spibsc.py rewrites it).
        self.flash_mem = (ctypes.c_ubyte * FLASH_SIZE)()
        ctypes.memset(self.flash_mem, 0xFF, FLASH_SIZE)
        uc.mem_map_ptr(FLASH_BASE, FLASH_SIZE, UC_PROT_READ | UC_PROT_EXEC, self.flash_mem)
        uc.mem_write(LOAD_ADDR, image)
        for base, size in MMIO_REGIONS:
            uc.mmio_map(base, size, self._mmio_read, base, self._mmio_write, base)
        uc.hook_add(UC_HOOK_MEM_UNMAPPED, self._unmapped)
        uc.hook_add(UC_HOOK_INTR, self._intr)
        uc.reg_write(UC_ARM_REG_PC, LOAD_ADDR)
        self._rd, self._wr, self._set_cycles = _fast_regs(uc)
        # only skip laps of the idle loop if this image has it where expected
        idle = all(image[a - LOAD_ADDR:a - LOAD_ADDR + len(code)] == code for a, code in self.IDLE_CODE)
        self._idle_pcs = frozenset((self.IDLE_A, self.IDLE_B, self.IDLE_C, self.IDLE_F, self.IDLE_G, self.IDLE_H)) if idle else frozenset()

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
        if intno == 2 and self.inline_svc:
            # Do the SVC entry here and let the slice run on, so that a slice
            # is exactly its instruction count.  The default path (below)
            # leaves the slice and starts it again with a full count, up to
            # 32 times: code that makes kernel calls in a tight loop then runs
            # up to 32 slices' worth of instructions per slice of virtual
            # time, and each restart costs host time.  The display does that
            # for the whole of a firmware update (its UI task polls with a
            # zero-length wait).  Off until step_slice sees that happen,
            # because it shifts timing slightly.
            self._take_svc()
            return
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

    # The kernel's idle loop (DISPLAY V0106): six instructions that count r0
    # down while the pending-tick byte at [r4] is zero.  The count is how the
    # firmware measures idle time, so it has to come out exact.
    #   A 2015321c ldrb r1, [r4]     F 2015324c cmp   r0, #0
    #   B 20153220 cmp  r1, #0       G 20153250 subne r0, r0, #1
    #   C 20153224 beq  F            H 20153254 b     A
    IDLE_A, IDLE_B, IDLE_C, IDLE_F, IDLE_G, IDLE_H = 0x2015321C, 0x20153220, 0x20153224, 0x2015324C, 0x20153250, 0x20153254
    IDLE_CODE = ((IDLE_A, bytes.fromhex("0010d4e5000051e30800000a")), (IDLE_F, bytes.fromhex("000050e301004012f0ffffea")))

    def _idle_laps(self, pc, cpsr, count):
        """With the CPU in the idle loop and nothing able to end it during this
        slice (interrupts are only injected between slices), return how many
        instructions to really execute after doing the rest arithmetically:
        each skipped lap only takes one off r0.  At least one whole lap is
        always executed, which recomputes r1 and the flags from the adjusted
        r0, so the state afterwards is what executing `count` gives."""
        rd = self._rd
        if pc not in self._idle_pcs:
            return count
        off = rd(UC_ARM_REG_R4) - RAM_BASE
        if not 0 <= off < RAM_SIZE or self.ram[off]:
            return count                        # a tick is pending: the loop is about to exit
        # mid-lap: the lap in progress must be one that stays in the loop
        if pc == self.IDLE_B and rd(UC_ARM_REG_R1):
            return count
        if pc == self.IDLE_C and (rd(UC_ARM_REG_R1) or not cpsr & 0x40000000):
            return count
        if pc == self.IDLE_G and cpsr & 0x40000000:
            return count
        laps = count // 6 - 1
        r0 = rd(UC_ARM_REG_R0)
        if laps < 1 or r0 < laps + 2:
            return count                        # r0 would reach zero, where it stops counting
        self._wr(UC_ARM_REG_R0, r0 - laps)
        return count - 6 * laps

    def step_slice(self):
        uc, rd = self.uc, self._rd
        for _ in range(32):
            pc = rd(UC_ARM_REG_PC)
            cpsr = rd(UC_ARM_REG_CPSR)
            if cpsr & 0x20:
                pc |= 1
            self._kick = False
            if cpsr & 0x40 and cpsr & 0x1F != 0x11:     # see _nmfi
                self._wr(UC_ARM_REG_CPSR, cpsr & ~0x40)
            # Unicorn's PMU cycle counter never advances.  The firmware uses it
            # as a clock for busy-wait delays and for timeouts (the UART read
            # at 0x20161b80 allows 6000 counts per millisecond), so it has to
            # run at the real rate: the firmware sets PMCR.D (0x20115d04), which
            # makes it the 384 MHz CPU clock divided by 64.  It is brought up
            # to date here, so it stands still within a slice (33 us).
            self._cycles = int(self.insns * PMU_HZ / self.ips) & 0xFFFFFFFF
            self._set_cycles(self._cycles)
            count = self.slice
            if self.IDLE_A <= pc <= self.IDLE_H:
                count = self._idle_laps(pc, cpsr, count)
            try:
                uc.emu_start(pc, 0xFFFFFFFF, count=count)
            except UcError as e:
                if not self.stopped:
                    self.stopped = f"{e} pc={self.pc:08x} lr={uc.reg_read(UC_ARM_REG_LR):08x}"
            if self.stopped:
                break
            if self._exc is not None:
                exc, self._exc = self._exc, None
                if exc == 2:
                    self._take_svc()
                    if _ == 31:
                        # 32 kernel calls in one slice, for 16 slices running:
                        # a task is spinning on them.  Handle them in place
                        # from now on (_intr).
                        self._svc_storm += 1
                        if self._svc_storm >= 16:
                            self.inline_svc = True
                    continue
                self.stopped = f"cpu exception {exc} pc={self.pc:08x} lr={uc.reg_read(UC_ARM_REG_LR):08x}"
                break
            if self._kick:
                if self.irq_lines.pending():
                    self.inject_irq()
                continue
            self._svc_storm = 0
            break
        self.insns += self.slice
        now = self.now
        if self._nticking != len(self.devices):
            self._nticking = len(self.devices)
            self._ticking = [d for d in self.devices if type(d).tick is not Device.tick]
        for d in self._ticking:
            if now >= d.tick_at:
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
