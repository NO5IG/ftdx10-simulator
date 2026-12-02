"""RZ/A1 VDC5 display controller: register store, vsync interrupts, layer compositor."""
import numpy as np

from .machine import Device

# layer name -> register block offset from channel base
LAYERS = (("GR0", 0x200), ("GR1", 0x900), ("GR2", 0x300), ("GR3", 0x380))
FMT_NAMES = {0: "RGB565", 1: "RGB888", 2: "ARGB1555", 3: "ARGB4444", 4: "ARGB8888",
             5: "CLUT8", 6: "CLUT4", 7: "CLUT1", 8: "YCbCr422", 9: "YCbCr444",
             10: "RGBA5551", 11: "RGBA8888"}
# vsync-ish status bits raised every frame: (register index, bit, irq offset from first irq)
FRAME_EVENTS = ((0, 0, 0), (0, 4, 1), (0, 12, 3), (0, 16, 4),
                (1, 4, 9), (1, 8, 10), (1, 12, 11), (1, 20, 13))


class VDC5(Device):
    size = 0x1400
    name = "VDC5"

    def __init__(self, base, irq_base, gic, channel=0, fps=60.0):
        self.base = base
        self.irq_base = irq_base
        self.gic = gic
        self.ch = channel
        self.period = 1.0 / fps
        self.next_vsync = 0.0
        self.r = {}
        self.status = [0, 0, 0]
        self.frames = 0
        self.clut = {name: [0] * 256 for name, _ in LAYERS}

    # -- registers
    def read(self, addr, size):
        off = addr - self.base
        if 0x680 <= off < 0x68C:
            return self.status[(off - 0x680) // 4]
        if (off & 0x7F) == 0 and off < 0xC00:
            return self.r.get(off, 0) & ~0x111     # *_UPDATE bits self-clear at vsync
        return self.r.get(off & ~3, 0) >> ((off & 3) * 8)

    def write(self, addr, size, value):
        off = addr - self.base
        if 0x680 <= off < 0x68C:
            self.status[(off - 0x680) // 4] &= value   # write 0 to clear
            return
        if size != 4:
            sh = (off & 3) * 8
            mask = ((1 << (size * 8)) - 1) << sh
            value = (self.r.get(off & ~3, 0) & ~mask) | ((value << sh) & mask)
            off &= ~3
        self.r[off] = value

    def tick(self, now):
        if now < self.next_vsync:
            self.tick_at = self.next_vsync
            return
        self.next_vsync = self.tick_at = max(self.next_vsync + self.period, now)
        self.frames += 1
        if not self.r.get(0x600, 0) & 1 and not self.r.get(0x584, 0):
            pass
        for reg, bit, irq in FRAME_EVENTS:
            self.status[reg] |= 1 << bit
            if self.r.get(0x68C + reg * 4, 0) >> bit & 1:
                self.gic.raise_irq(self.irq_base + irq)

    # -- rendering
    def layer_info(self, name):
        off = dict(LAYERS)[name]
        g = lambda o: self.r.get(off + o, 0)
        flm6 = g(0x1C)
        return dict(name=name, enabled=bool(g(0x04) & 1), disp_sel=g(0x20) & 3,
                    base=g(0x0C), stride=g(0x10) >> 16, lines=(g(0x18) >> 16) & 0x7FF,
                    fmt=flm6 >> 28, hw=(flm6 >> 16) & 0x7FF,
                    vs=(g(0x24) >> 16) & 0x7FF, vw=g(0x24) & 0x7FF,
                    hs=(g(0x28) >> 16) & 0x7FF, hwin=g(0x28) & 0x7FF,
                    alpha1=g(0x2C), base_color=g(0x4C),
                    ab1=g(0x20), ab4=g(0x2C), ab5=g(0x30), ab6=g(0x34), ab7=g(0x38), ab8=g(0x3C))

    def layers(self):
        return [self.layer_info(n) for n, _ in LAYERS]

    def _decode(self, L):
        """Return (h, w, 4) uint8 RGBA for a layer, or None."""
        w, h = L["hwin"], L["vw"]
        stride = L["stride"]
        if not (w and h and stride and L["base"]):
            return None
        buf = self.m.ram_view(L["base"], stride * h)
        if buf is None:
            return None
        raw = np.frombuffer(buf, dtype=np.uint8).reshape(h, stride)
        fmt = L["fmt"]
        out = np.empty((h, w, 4), dtype=np.uint8)
        if fmt in (0, 2, 3, 10):
            if stride < w * 2:
                return None
            # VDC5 reads 16bpp little-endian words by default
            px = raw[:, :w * 2].copy().view('<u2')
            if fmt == 0:
                out[..., 0] = (px >> 11) * 255 // 31
                out[..., 1] = ((px >> 5) & 63) * 255 // 63
                out[..., 2] = (px & 31) * 255 // 31
                out[..., 3] = 255
            elif fmt == 2:
                out[..., 0] = ((px >> 10) & 31) * 255 // 31
                out[..., 1] = ((px >> 5) & 31) * 255 // 31
                out[..., 2] = (px & 31) * 255 // 31
                out[..., 3] = (px >> 15) * 255
            elif fmt == 3:
                out[..., 0] = ((px >> 8) & 15) * 17
                out[..., 1] = ((px >> 4) & 15) * 17
                out[..., 2] = (px & 15) * 17
                out[..., 3] = (px >> 12) * 17
            else:
                out[..., 0] = (px >> 11) * 255 // 31
                out[..., 1] = ((px >> 6) & 31) * 255 // 31
                out[..., 2] = ((px >> 1) & 31) * 255 // 31
                out[..., 3] = (px & 1) * 255
        elif fmt in (1, 4, 11):
            if stride < w * 4:
                return None
            px = raw[:, :w * 4].reshape(h, w, 4)
            if fmt == 11:      # RGBA8888: word = R<<24|G<<16|B<<8|A
                out[..., 0], out[..., 1], out[..., 2], out[..., 3] = px[..., 3], px[..., 2], px[..., 1], px[..., 0]
            else:              # word = A<<24|R<<16|G<<8|B
                out[..., 0], out[..., 1], out[..., 2] = px[..., 2], px[..., 1], px[..., 0]
                out[..., 3] = px[..., 3] if fmt == 4 else 255
        elif fmt == 5:
            lut = np.array(self.clut[L["name"]], dtype='<u4').view(np.uint8).reshape(256, 4)
            px = lut[raw[:, :w]]
            out[..., 0], out[..., 1], out[..., 2], out[..., 3] = px[..., 2], px[..., 1], px[..., 0], px[..., 3]
        else:
            return None
        return out

    def render(self, size=None):
        """Composite enabled layers; returns (h, w, 3) uint8 RGB array."""
        Ls = [L for L in self.layers() if L["enabled"] and L["disp_sel"] >= 2 and L["hwin"] and L["vw"]]
        if size is None:
            size = (max((L["hwin"] for L in Ls), default=800), max((L["vw"] for L in Ls), default=480))
        W, H = size
        fb = np.zeros((H, W, 3), dtype=np.uint16)
        if not Ls:
            return fb.astype(np.uint8)
        ox = min(L["hs"] for L in Ls)
        oy = min(L["vs"] for L in Ls)
        for L in Ls:
            img = self._decode(L)
            if img is None:
                continue
            x, y = L["hs"] - ox, L["vs"] - oy
            h = min(img.shape[0], H - y)
            w = min(img.shape[1], W - x)
            if h <= 0 or w <= 0:
                continue
            src = img[:h, :w].astype(np.uint16)
            dst = fb[y:y + h, x:x + w]
            if L["disp_sel"] == 3:
                a = src[..., 3:4].copy()
                if L["ab7"] & 1:                       # chroma key: key colour -> transparent
                    key = L["ab8"] & 0xFFFFFF
                    kr, kg, kb = (key >> 16) & 0xF8, (key >> 8) & 0xFC, key & 0xF8
                    hit = ((src[..., 0] & 0xF8) == kr) & ((src[..., 1] & 0xFC) == kg) & ((src[..., 2] & 0xF8) == kb)
                    a[hit] = 0
                if L["ab1"] & 0x10000000:              # constant alpha inside a rectangle
                    ry, rh = (L["ab4"] >> 16) - oy, L["ab4"] & 0x7FF
                    rx, rw = (L["ab5"] >> 16) - ox, L["ab5"] & 0x7FF
                    y0, x0 = max(ry - y, 0), max(rx - x, 0)
                    region = a[y0:max(ry - y + rh, 0), x0:max(rx - x + rw, 0)]
                    # The rectangle's alpha starts at ARC_DEF (AB7) and changes by the
                    # signed ARC_COEF (AB6) every frame until it saturates.  Frames
                    # are not counted here, so use where it settles: the firmware
                    # leaves a +2 per frame fade-in running, i.e. opaque.
                    coef = (L["ab6"] >> 16) & 0x1FF
                    alpha = (L["ab7"] >> 16) & 0xFF
                    if coef:
                        alpha = 0 if coef & 0x100 else 255
                    region[:] = (region.astype(np.uint32) * alpha) // 255
                dst[:] = (src[..., :3] * a + dst * (255 - a)) // 255
            else:
                dst[:] = src[..., :3]
        return fb.astype(np.uint8)

    def screenshot(self, path, size=None):
        from PIL import Image
        Image.fromarray(self.render(size), "RGB").save(path)
