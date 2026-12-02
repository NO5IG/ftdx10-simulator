#!/usr/bin/env python3
"""Run the radio's own firmware update from the SD card and check the result.

    python3 system/fw_update.py --target main
    python3 system/fw_update.py --target display --shots DIR

Boots the radio with the .SFL files of `firmware/` on the card (in FTDX10/,
where the firmware looks for them), walks FUNC -> EXTENSION SETTING -> SD CARD
-> FIRMWARE UPDATE by touch, ticks the wanted targets with the FUNC knob,
confirms, and runs until the display restarts itself.  Then compares what was
written with the decoded images and boots the radio again from it.

Only MAIN and DISPLAY can complete: see docs/firmware-update.md.  A MAIN
update is about 60 virtual seconds (ten minutes or so of host time), a DISPLAY
update a good deal longer.
"""
import argparse
import datetime
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from cosim import Radio          # noqa: E402
import fwupdate                  # noqa: E402

ORDER = ["main", "display", "dsp", "sdr", "af"]     # rows of the FIRMWARE UPDATE page


def tap(r, x, y, after=1.5):
    r.disp.touch.touch(x, y)
    r.run(0.25)
    r.disp.touch.release()
    r.run(after)


def key(r, name, after=1.2):
    r.main.panel.press(name)
    r.run(0.3)
    r.main.panel.release(name)
    r.run(after)


def ticked_by_default(r):
    """The page ticks a target when the card's version differs from the one
    the unit reports.  The DSP stand-in reports none, so its row is ticked;
    the SDR module model (sdrmodule.py) reports the card's version, the older
    stand-ins (--sdr legacy) none."""
    ticked = set()
    if r.dsp is None:
        ticked.add(2)
    if r.sdr_model != "module":
        ticked.add(3)
    return ticked


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", action="append", choices=ORDER, required=True)
    ap.add_argument("--fw-dir", default=os.path.join(ROOT, "firmware"), help="directory holding the .SFL files")
    ap.add_argument("--shots", help="directory for screenshots")
    ap.add_argument("--limit", type=float, default=900.0, help="virtual seconds to allow for the update")
    args = ap.parse_args()
    want = {ORDER.index(t) for t in args.target}

    card = tempfile.mkdtemp(prefix="ftdx10-card-")
    os.makedirs(os.path.join(card, "FTDX10"))
    for f in os.listdir(args.fw_dir):
        if f.upper().endswith(".SFL"):
            shutil.copy(os.path.join(args.fw_dir, f), os.path.join(card, "FTDX10", f))

    def shot(r, name):
        if args.shots:
            os.makedirs(args.shots, exist_ok=True)
            r.disp.lcd[0].screenshot(os.path.join(args.shots, name + ".png"))

    t0 = time.time()
    r = Radio(dsp="stub", afcpu="stub", sd=card)
    r.disp.rtc.set(datetime.datetime(2026, 1, 2, 3, 4, 5))
    r.run(13)
    key(r, "FUNC", 1.5)
    tap(r, 515, 455, 2)             # EXTENSION SETTING
    tap(r, 100, 112, 2)             # SD CARD
    tap(r, 748, 445, 1.5)           # scroll down
    tap(r, 634, 366, 3)             # FIRMWARE UPDATE: DONE
    r.run(8)                        # the files are checked (CRC over each)
    cur = ticked_by_default(r)
    for i in range(5):              # FUNC knob moves the cursor, FUNC key toggles the box
        if (i in want) != (i in cur):
            key(r, "FUNC")
        if i < 4:
            r.main.turn_encoder("func", 1)
            r.run(1.0)
    shot(r, "1-selected")
    tap(r, 315, 430, 2)             # UPDATE
    shot(r, "2-confirm")
    tap(r, 315, 430, 0.5)           # OK
    start = r.disp.now
    n = 0
    while not r.disp.stopped and r.disp.now - start < args.limit:
        r.run(2.0)
        n += 1
        if n % 15 == 0:
            shot(r, "3-progress")
            print(f"  {r.disp.now - start:6.0f} s  MAIN blocks {r.fw.rom.blocks}  display flash operations "
                  f"{len(r.disp.flash.log)}  (host {time.time() - t0:.0f} s)", flush=True)
    shot(r, "4-end")
    print("display:", r.disp.stopped or "still running (an UPDATE ERROR box waits for its OK to be touched)")
    for t, text in r.fw.events:
        print(f"  {t:9.3f}  {text}")
    ok = r.disp.stopped == "watchdog reset"

    if 0 in want:
        ref = open(os.path.join(ROOT, "decoded/MAIN.seg.flat"), "rb").read()
        fl = bytes(r.fw.rom.flash)
        good = r.fw.rom.done and fl[:len(ref)] == ref and all(b == 0xFF for b in fl[len(ref):])
        print(f"MAIN: {r.fw.rom.blocks} blocks programmed; flash equals decoded/MAIN.seg.flat: {good}")
        ok &= good
    if 1 in want:
        ref = open(os.path.join(ROOT, "decoded/FTDX10_DISPLAY_V0106.bin"), "rb").read()
        slots = fwupdate.flash_slots(r.disp.flash_mem)
        good = any(image == ref for _, image in slots)
        print(f"DISPLAY: valid application slots {[i for i, _ in slots]}; one equals the decoded image: {good}")
        ok &= good

    if ok:
        r2 = fwupdate.reboot(r)
        r2.run(14)
        shot(r2, "5-rebooted")
        ident = r2.cat("ID;")
        print("after the restart: CAT ID ->", ident)
        ok &= ident == "ID0761;"
    shutil.rmtree(card, ignore_errors=True)
    print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
