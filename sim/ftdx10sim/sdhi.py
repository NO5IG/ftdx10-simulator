"""RZ/A1 SD host interface (SDHI0 at 0xE804E000) with an SD card behind it.

The card is an SDHC card whose contents are a FAT image (see sdcard.py, which
builds the image from a host directory and copies changes back).  The host
controller is modelled at register level: commands, responses, and data moved
through SD_BUF0 a block at a time, by the CPU or by DMA.
"""
import sys

from .machine import Device

# register offsets (16-bit registers; SD_BUF0 is read and written 16 or 32 bits wide)
CMD, ARG0, ARG1, STOP, SECCNT, RSP0 = 0x00, 0x04, 0x06, 0x08, 0x0A, 0x0C
INFO1, INFO2, MASK1, MASK2, CLK, SIZE, OPTION = 0x1C, 0x1E, 0x20, 0x22, 0x24, 0x26, 0x28
ERR1, ERR2, BUF0, SDIO_MODE, SDIO_INFO, SDIO_MASK = 0x2C, 0x2E, 0x30, 0x34, 0x36, 0x38
CC_EXT_MODE, SOFT_RST, VERSION, EXT_SWAP = 0xD8, 0xE0, 0xE2, 0xF0

I1_RESP, I1_ACCESS, I1_REMOVE, I1_INSERT, I1_CD, I1_WP = 0x0001, 0x0004, 0x0008, 0x0010, 0x0020, 0x0080
I1_DAT3_REMOVE, I1_DAT3_INSERT, I1_DAT3 = 0x0100, 0x0200, 0x0400
I2_TIMEOUT, I2_DAT0, I2_BRE, I2_BWE, I2_CLKEN, I2_CBSY = 0x0040, 0x0080, 0x0100, 0x0200, 0x2000, 0x4000


class SDCard:
    """An SDHC card: 512-byte blocks addressed by block number."""

    def __init__(self, image, writable=True):
        self.image = image                  # bytearray or mmap
        self.blocks = len(image) // 512
        self.writable = writable
        self.rca = 0
        self.app = False
        self.state = 0                      # 0 idle .. 4 transfer
        self.on_write = None                # callback() after a block is written
        self.reads = self.writes = 0

    def _csd(self):
        c_size = self.blocks // 1024 - 1
        csd = bytearray([0x40, 0x0E, 0x00, 0x32, 0x5B, 0x59, 0x00, (c_size >> 16) & 0x3F, (c_size >> 8) & 0xFF,
                         c_size & 0xFF, 0x7F, 0x80, 0x0A, 0x40, 0x00, 0x01])
        return bytes(csd)

    CID = bytes([0x1B, 0x53, 0x4D, 0x53, 0x49, 0x4D, 0x53, 0x44, 0x10, 0x12, 0x34, 0x56, 0x78, 0x01, 0x4A, 0x01])

    def status(self):
        return (self.state << 9) | 0x100 | (0x20 if self.app else 0)

    def command(self, index, arg, app):
        """-> (response kind, response value, data to read or None, write length or None).
        kind: None (no response), "r1", "r2" (bytes), "r3"."""
        self.app, was_app = False, self.app and app
        if app and not was_app:
            app = False
        if app:
            if index == 41:                 # SD_SEND_OP_COND: ready, high capacity
                self.state = 1
                return "r3", 0xC0FF8000, None, None
            if index == 51:                 # SCR
                return "r1", self.status(), bytes([0x02, 0x35, 0x80, 0x00, 0, 0, 0, 0]), None
            if index == 13:                 # SD status
                return "r1", self.status(), bytes(64), None
            if index == 22:                 # number of written blocks
                return "r1", self.status(), bytes(4), None
            if index in (6, 23, 42):        # bus width, pre-erase count, card detect pull-up
                return "r1", self.status(), None, None
            return None, 0, None, None
        if index == 0:
            self.state, self.rca = 0, 0
            return None, 0, None, None
        if index == 8:                      # SEND_IF_COND: echo voltage and check pattern
            return "r1", arg & 0xFFF, None, None
        if index == 55:
            self.app = True
            return "r1", self.status() | 0x20, None, None
        if index == 2:
            self.state = 2
            return "r2", self.CID, None, None
        if index == 3:
            self.rca, self.state = 0x1234, 3
            return "r1", (self.rca << 16) | 0x0500, None, None
        if index == 9:
            return "r2", self._csd(), None, None
        if index == 10:
            return "r2", self.CID, None, None
        if index == 7:
            self.state = 4 if (arg >> 16) == self.rca and self.rca else 3
            return "r1", self.status(), None, None
        if index == 13:
            return "r1", self.status(), None, None
        if index == 16 or index == 12:
            return "r1", self.status(), None, None
        if index == 6:                      # SWITCH_FUNC: report default and high speed, select what was asked
            st = bytearray(64)
            st[0:2] = b"\x00\x64"
            for g in range(6):
                st[2 + 2 * g:4 + 2 * g] = b"\x80\x03" if g == 5 else b"\x80\x01"
            st[16] = arg & 0x0F if (arg & 0x0F) in (0, 1) else 0x0F
            return "r1", self.status(), bytes(st), None
        if index in (17, 18):
            return "r1", self.status(), ("read", arg), None
        if index in (24, 25):
            return "r1", self.status(), None, ("write", arg)
        if index in (32, 33, 38):
            return "r1", self.status(), None, None
        return None, 0, None, None

    def read_block(self, lba):
        self.reads += 1
        if lba >= self.blocks:
            return bytes(512)
        return bytes(self.image[lba * 512:lba * 512 + 512])

    def write_block(self, lba, data):
        self.writes += 1
        if lba < self.blocks and self.writable:
            self.image[lba * 512:lba * 512 + 512] = data
            if self.on_write:
                self.on_write()


class SDHI(Device):
    base = 0xE804E000
    size = 0x800
    name = "SDHI0"
    IRQ_CD, IRQ_ACCESS = 302, 303               # SDHI0_3, SDHI0_0

    def __init__(self, gic, card=None, trace=False):
        self.gic = gic
        self.card = card
        self.trace = trace
        self.r = {MASK1: 0x031D, MASK2: 0x8B7F, CLK: 0x0020, SIZE: 0x0200, OPTION: 0x40EE, SOFT_RST: 0x0007,
                  VERSION: 0x820B}
        self.info1 = 0
        self.info2 = I2_CLKEN | I2_DAT0
        self.rsp = [0] * 8
        self.buf = bytearray()              # data waiting to be read through SD_BUF0
        self.rpos = 0
        self.xfer = None                    # dict(kind, lba, left, block)
        self.wbuf = bytearray()
        self.commands = []                  # (index, arg) history, for debugging
        self._seen = set()

    # ---- card presence -----------------------------------------------------
    def insert(self, card):
        self.card = card
        self.info1 |= I1_INSERT | I1_DAT3_INSERT
        self._irq()

    def eject(self):
        self.card = None
        self.info1 |= I1_REMOVE | I1_DAT3_REMOVE
        self.xfer = None
        self._irq()

    def _info1(self):
        present = I1_CD | I1_DAT3 | I1_WP if self.card else 0
        return (self.info1 & ~(I1_CD | I1_DAT3 | I1_WP)) | present

    def _info2(self):
        """BRE and BWE are levels: they follow whether a block is waiting to be
        read or wanted, so the driver clearing SD_INFO2 does not lose them."""
        v = self.info2 & ~(I2_BRE | I2_BWE)
        if self.buf:
            v |= I2_BRE
        if self.xfer and self.xfer["kind"] == "write":
            v |= I2_BWE
        return v

    def _irq(self):
        i1 = self._info1() & ~self.r.get(MASK1, 0) & 0x031D
        i2 = self._info2() & ~self.r.get(MASK2, 0) & 0x837F
        if i1 & 0x0318:
            self.gic.raise_irq(self.IRQ_CD)
        else:
            self.gic.clear_irq(self.IRQ_CD)
        if (i1 & 0x0005) or i2:
            self.gic.raise_irq(self.IRQ_ACCESS)
        else:
            self.gic.clear_irq(self.IRQ_ACCESS)

    # ---- commands -----------------------------------------------------------
    def _command(self, cmd):
        index, app = cmd & 0x3F, (cmd >> 6) & 3 == 1
        arg = self.r.get(ARG0, 0) | (self.r.get(ARG1, 0) << 16)
        self.commands.append((index + (100 if app else 0), arg))
        del self.commands[:-200]
        self.info1 &= ~(I1_RESP | I1_ACCESS)
        self.info2 &= ~(I2_BRE | I2_BWE | 0x7F)
        self.buf, self.rpos, self.xfer = bytearray(), 0, None
        self.wbuf = bytearray()
        if not self.card:
            self.info2 |= I2_TIMEOUT
            return self._irq()
        kind, value, rdata, wdata = self.card.command(index, arg, app)
        if self.trace:
            print(f"[sdhi] {'A' if app else ''}CMD{index} arg={arg:08x} -> {kind} "
                  f"{value if not isinstance(value, int) else hex(value)}", file=sys.stderr)
        if kind is None and index != 0:
            self.info2 |= I2_TIMEOUT
            return self._irq()
        if kind == "r2":
            v = int.from_bytes(value[:15], "big")
            self.rsp = [(v >> (16 * k)) & 0xFFFF for k in range(8)]
        elif kind:
            self.rsp = [value & 0xFFFF, value >> 16] + [0] * 6
        self.info1 |= I1_RESP
        block = self.r.get(SIZE, 512) or 512
        count = self.r.get(SECCNT, 1) if self.r.get(STOP, 0) & 0x100 else None
        if isinstance(rdata, tuple):                        # block read
            multi = index == 18
            self.xfer = dict(kind="read", lba=rdata[1], left=(count or 1) if multi else 1, open=multi and count is None)
            self._next_read_block()
        elif rdata is not None:                             # small data response (SCR, switch status)
            self.xfer = dict(kind="data", left=0, open=False)
            self._present(rdata)
        elif wdata is not None:
            multi = index == 25
            self.xfer = dict(kind="write", lba=wdata[1], left=(count or 1) if multi else 1, open=multi and count is None)
            self.info2 |= I2_BWE
            self._dma_write()
        self._irq()

    def _present(self, data):
        """Make one block of read data available, to the CPU or to DMA."""
        self.buf, self.rpos = bytearray(data), 0
        self.info2 |= I2_BRE
        self._dma_read()

    def _dma_read(self):
        """In DMA mode a waiting block goes straight to memory.  The firmware
        gives the DMA channel the controller's base address as its source and
        may switch DMA mode on either before or after issuing the command."""
        while self.buf and self.r.get(CC_EXT_MODE, 0) & 2:
            data = bytes(self.buf)
            if self.m.dmac.feed(self.base, data) != len(data) and self.m.dmac.feed(self.base + BUF0, data) != len(data):
                return
            self.buf = bytearray()
            self._block_read_done()

    def _next_read_block(self):
        x = self.xfer
        data = self.card.read_block(x["lba"])
        x["lba"] += 1
        x["left"] -= 1
        self._present(data)

    def _block_read_done(self):
        x = self.xfer
        self.info2 &= ~I2_BRE
        if x and x["kind"] == "read" and (x["left"] > 0 or x["open"]):
            self._next_read_block()
        else:
            self.xfer = None
            self.info1 |= I1_ACCESS

    def _block_written(self, data):
        x = self.xfer
        self.card.write_block(x["lba"], bytes(data))
        x["lba"] += 1
        x["left"] -= 1
        if x["left"] > 0 or x["open"]:
            self.info2 |= I2_BWE
        else:
            self.xfer = None
            self.info2 &= ~I2_BWE
            self.info1 |= I1_ACCESS

    def _dma_write(self):
        """In DMA mode, take whole blocks straight from the channel aimed at SD_BUF0."""
        if not self.r.get(CC_EXT_MODE, 0) & 2:
            return
        while self.xfer and self.xfer["kind"] == "write":
            data = self.m.dmac.take(self.base, 512)
            if data is None:
                data = self.m.dmac.take(self.base + BUF0, 512)
            if data is None:
                return
            self._block_written(data)

    def tick(self, now):
        """The DMA channel may be enabled after the data is already waiting."""
        if self.buf or (self.xfer and self.xfer["kind"] == "write"):
            self._dma_read()
            self._dma_write()
            self._irq()

    # ---- registers -----------------------------------------------------------
    def read(self, addr, size):
        off = addr - self.base
        if self.trace and ("R", off) not in self._seen:
            self._seen.add(("R", off))
            print(f"[sdhi] first read of {off:03x} (size {size})", file=sys.stderr)
        if off == INFO1:
            return self._info1()
        if off == INFO2:
            return self._info2()
        if RSP0 <= off < RSP0 + 16:
            v = self.rsp[(off - RSP0) // 2]
            if size == 4:
                v |= self.rsp[(off - RSP0) // 2 + 1] << 16
            return v
        if off == BUF0:
            n = size if size in (2, 4) else 2
            v = int.from_bytes(self.buf[self.rpos:self.rpos + n].ljust(n, b"\0"), "little")
            self.rpos += n
            if self.buf and self.rpos >= len(self.buf):
                self.buf = bytearray()
                self._block_read_done()
                self._irq()
            return v
        return self.r.get(off, 0)

    def write(self, addr, size, value):
        off = addr - self.base
        if self.trace and ("W", off) not in self._seen:
            self._seen.add(("W", off))
            print(f"[sdhi] first write of {off:03x} <- {value:x} (size {size})", file=sys.stderr)
        if off == INFO1:
            self.info1 &= value | I1_CD | I1_DAT3 | I1_WP       # write 0 to clear
        elif off == INFO2:
            self.info2 = (self.info2 & (value | I2_CLKEN | I2_DAT0 | I2_CBSY)) | I2_CLKEN | I2_DAT0
        elif off == CMD:
            self.r[off] = value
            self._command(value)
            return
        elif off == STOP:
            self.r[off] = value
            if value & 1 and self.xfer:                         # stop an open-ended transfer
                self.xfer = None
                self.buf = bytearray()
                self.info2 &= ~(I2_BRE | I2_BWE)
                self.info1 |= I1_ACCESS
        elif off == BUF0:
            n = size if size in (2, 4) else 2
            if self.xfer and self.xfer["kind"] == "write":
                self.wbuf += (value & ((1 << (8 * n)) - 1)).to_bytes(n, "little")
                if len(self.wbuf) >= 512:
                    data, self.wbuf = self.wbuf[:512], self.wbuf[512:]
                    self.info2 &= ~I2_BWE
                    self._block_written(data)
        elif off == SOFT_RST:
            self.r[off] = value
            if not value & 1:
                self.info1 &= I1_INSERT | I1_REMOVE
                self.info2 = I2_CLKEN | I2_DAT0
                self.xfer = None
        elif off == CC_EXT_MODE:
            self.r[off] = value
            self._dma_read()
            self._dma_write()
        else:
            self.r[off] = value
        self._irq()
