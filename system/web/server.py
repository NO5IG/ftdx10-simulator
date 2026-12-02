"""Web front end for the FTDX10 co-simulation.

    nix develop -c python3 system/web/server.py
    then open http://127.0.0.1:8010/

One thread runs the radio (the same `Radio` object the command-line tool uses);
HTTP threads only read snapshots it publishes and queue inputs for it.  No
dependencies beyond what the simulator already needs (numpy, Pillow).

    GET  /            the page
    GET  /state       JSON: time, speed, LEDs, frequency, meters, log
    GET  /lcd.png     the LCD as the DISPLAY firmware last drew it
    GET  /audio.wav   the last seconds of the DSP's audio output
    GET  /audio/...   continuous receive audio; POST /mic: microphone clips (see audio.py)
    POST /input       one JSON action, see Sim.apply()

Besides the actions in Sim.apply(), POST /input takes
{"type": "snapshot", "action": "save" | "restore" | "delete", "name": "..."}:
named copies of the settings EEPROM in the state directory (restore reboots the
radio with that image).  /state lists them under "store".

--sd DIR puts a card holding that directory's files in the SD slot (a .zip is
unpacked next to itself first).  --dsp-stub and --no-afcpu leave out the two
slowest processors; the page can also switch them and restart the radio.

Settings survive a restart of the server: MAIN's settings EEPROM is kept in a
state directory (~/.local/state/ftdx10-sim/, or --state DIR), loaded at start,
saved a few seconds after the firmware changes it and again on Ctrl-C/SIGTERM,
together with the version settings, the SD directory and the processor choice
(see persist.py).  --no-state keeps nothing; --factory-reset starts blank.

--cat-port N (4532 is a good choice) offers the radio's CAT port as a raw TCP
stream on 127.0.0.1:N for software on this machine (see catport.py).  The
radio runs in slow motion and so do its replies: give clients timeouts of
several seconds.
"""
import argparse
import io
import json
import os
import queue
import signal
import sys
import threading
import time
import wave
import zipfile
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from cosim import Radio, IfSource, KEYS            # noqa: E402
sys.path.insert(0, HERE)
import persist                                     # noqa: E402
from catport import CatPort                        # noqa: E402
import audio                                       # noqa: E402  (audio.py beside this file)

MODES = {0: "USB", 1: "LSB", 2: "CW-U", 5: "AM", 6: "FM", 7: "CW-L"}
SMALL_ENCODERS = ("shift", "width", "notch", "cont")


class Sim(threading.Thread):
    SLICE = 0.02                # virtual seconds per loop iteration
    TAP, HOLD = 0.15, 1.2       # virtual seconds a key stays down
    KEY_MIN = 0.07              # shortest CW contact closure, virtual seconds (a dot at 20 wpm is 0.06)
    _key_down = {}
    PUBLISH = 0.3               # real seconds between snapshots for the page
    store = persist.Store(None)     # the state directory (main() replaces this); None keeps nothing
    cat_tcp = CatPort(None)         # CAT over TCP (main() replaces this); None: no listener

    def __init__(self, dsp="real", afcpu="real", sd=None, stations=()):
        super().__init__(daemon=True)
        self.dsp_mode = dsp
        self.afcpu_mode = afcpu
        self.sd_path = sd
        self.restart = False
        self.nvram = None                   # MAIN's settings memory, kept across restarts (None: the stock file)
        self.jp1006 = False
        self.region, self.power = 0, 3      # version set at the factory: USA, 100 W
        self.inbox = queue.Queue()
        self.lock = threading.Lock()
        self.state = {"t": 0.0, "status": "starting"}
        self.lcd_png = b""
        self.lcd_frame = 0
        self._lcd_sum = None
        self.audio_tail = b""
        self.log = []
        self.pending_turns = {}             # knob -> steps still to apply
        self.releases = []                  # (virtual time, callback)
        self.stations = [list(s) for s in stations]
        self.pots = {"af": 50.0, "rf": 100.0}
        self.iq = None                      # arguments of Radio.play_iq: (file, centre Hz, rate, level dBu)
        self.speed = 0.0
        self.radio = None
        self.audio = audio.AudioBridge()    # receive-audio ring and microphone queue

    # ---- inputs (called on the simulation thread) ----------------------
    def say(self, text):
        self.log.append(f"[{self.radio.disp.now:7.2f}] {text}")
        del self.log[:-40]

    def later(self, seconds, fn):
        self.releases.append((self.radio.disp.now + seconds, fn))

    def apply(self, a):
        r = self.radio
        kind = a.get("type")
        if self.store.apply(self, a):           # snapshot save / restore / delete
            return
        if kind == "key":
            name = a["name"]
            if name not in KEYS:
                return self.say(f"unknown key {name}")
            r.main.panel.press(name)
            self.later(self.HOLD if a.get("long") else self.TAP, lambda: r.main.panel.release(name))
            self.say(f"key {name}" + (" (held)" if a.get("long") else ""))
        elif kind == "knob":
            name, steps = a["name"], int(a["steps"])
            if name in self.pots:
                self.pots[name] = max(0.0, min(100.0, self.pots[name] + 4 * steps))
                r.main.set_pot(name, self.pots[name])
            else:
                self.pending_turns[name] = self.pending_turns.get(name, 0) + steps
        elif kind == "touch":
            x, y = int(a["x"]), int(a["y"])
            r.disp.touch.touch(x, y)
            self.later(0.2, r.disp.touch.release)
            self.say(f"touch {x},{y}")
        elif kind == "power":
            r.main.power_key(True)
            self.later(2.2 if a.get("long") else 1.0, lambda: r.main.power_key(False))
            self.say("POWER" + (" (held)" if a.get("long") else ""))
        elif kind == "ptt":
            r.ptt(bool(a["down"]))
            self.say("PTT " + ("down" if a["down"] else "up"))
        elif kind == "cwkey":                          # straight key (KEY jack tip)
            r.key(bool(a["down"]))
        elif kind == "paddle":                         # {"dot": bool, "dash": bool}, either optional
            # The radio runs slower than the person's finger: a contact stays
            # closed for at least KEY_MIN virtual seconds, or a short click
            # would open again before the firmware has sampled it.
            now = r.disp.now
            for name in ("dot", "dash"):
                if a.get(name) is None:
                    continue
                if a[name]:
                    self._key_down[name] = now
                    r.paddle(**{name: True})
                    self.say(f"CW {name} contact closed")
                else:
                    wait = self._key_down.get(name, now) + self.KEY_MIN - now
                    self.later(max(0.0, wait), lambda name=name: r.paddle(**{name: False}))
        elif kind == "cw_setup":                       # CW mode, break-in on, keyer on or off
            keyer = bool(a.get("keyer", True))
            for cmd in ("MD03;", "BI1;", "KR1;" if keyer else "KR0;"):
                r.cat(cmd, 0.2)
            self.say("CW mode, break-in on, keyer " + ("on (paddle)" if keyer else "off (straight key)"))
        elif kind == "mic":
            if r.dsp:
                level = 2.0 ** 31 * float(a.get("percent", 3)) / 100
                r.mic.tones = [[float(f), level] for f in a.get("tones", [])]
        elif kind == "stations":
            self.stations = [[float(s["hz"]), float(s["dbu"])] + ([s["mod"]] if s.get("mod") else [])
                             for s in a["stations"]]
            r.stations = [list(s) for s in self.stations]
            if not r.stations and r.dsp:
                r.if_source.signals = []
                r.rf.signals = []
        elif kind == "antenna":
            r.swr = max(1.0, float(a.get("swr", 1.0)))
            r.tx_drive = max(0.0, min(1.0, float(a.get("drive", 50)) / 100))
        elif kind == "sd":
            if a.get("action") == "eject":
                r.eject_sd()
                self.say("SD card ejected")
            else:
                path = sd_directory(str(a.get("path") or self.sd_path or "").strip())
                if not path:
                    return self.say("SD card: no directory given")
                self.sd_path = path
                r.insert_sd(path)
                self.say(f"SD card inserted: {path} ({len(r.sd.files())} files)")
        elif kind == "jumper":
            self.jp1006 = bool(a.get("bridged"))
            r.main.panel.set_jumper(1006, self.jp1006)
            self.say("JP1006 " + ("bridged" if self.jp1006 else "open") + " (the radio reads it on a factory reset)")
        elif kind == "config":
            self.region = int(a.get("region", self.region)) & 7
            self.power = int(a.get("power", self.power)) & 3
            self.jp1006 = bool(a.get("jp1006", self.jp1006))
            r.main.panel.set_jumper(1006, self.jp1006)
            self.say(f"version set to region {self.region}, power class {self.power}, JP1006 "
                     + ("bridged" if self.jp1006 else "open") + " (takes effect on a factory reset)")
        elif kind == "factory_reset":
            self.nvram = b""
            self.restart = True
        elif kind == "restart":
            self.dsp_mode = "real" if a.get("dsp", True) else "stub"
            self.afcpu_mode = "real" if a.get("afcpu", True) else "stub"
            self.nvram = bytes(r.main.nvram)
            self.restart = True
        elif kind == "cat":
            cmd = str(a["command"]).strip()
            self.say(f"CAT {cmd} -> {r.cat(cmd, 0.3) or '(no reply)'}")

    def _turn(self):
        """Apply a few queued encoder steps; each needs a little simulated time."""
        r = self.radio
        for name in list(self.pending_turns):
            steps = self.pending_turns[name]
            n = max(-8, min(8, steps))
            if not n:
                del self.pending_turns[name]
                continue
            self.pending_turns[name] = steps - n
            if name in SMALL_ENCODERS:
                r.disp.encoders.turn(name, n, run=r.run)
            elif name == "func":
                r.main.turn_encoder("func", n, run=r.run)
            elif name in ("dial", "mpvd"):
                for _ in range(abs(n)):
                    r.main.turn_encoder(name, 1 if n > 0 else -1)
                    r.run(0.005)

    # ---- snapshots -----------------------------------------------------
    def _publish(self, status):
        r = self.radio
        mem = r.main.cpu.mem
        frame = r.disp.lcd[0].render(None)
        s = zlib.adler32(frame.tobytes())
        if s != self._lcd_sum:
            self._lcd_sum = s
            buf = io.BytesIO()
            Image.fromarray(frame, "RGB").save(buf, "PNG", compress_level=1)
            png = buf.getvalue()
        else:
            png = None
        audio = b""
        if r.dsp:
            keep = 8 * IfSource.RATE * 3
            if len(r.audio) > 2 * keep:
                del r.audio[:-keep]
            audio = bytes(r.audio[-keep:])
        mode = r.main_slow.regs.get(0x31)
        state = {
            "t": round(r.disp.now, 2), "speed": round(self.speed, 3), "status": status,
            "leds": sorted(r.main.panel.leds()),
            "hz": r.vfo_hz, "mode": MODES.get(mode, "" if mode is None else f"mode {mode}"),
            "tx": r.transmitting, "keyed": bool(r.keyed), "ptt": not r.main.pins.get(0xFFFBA1, 0xFF) >> r.PTT_BIT & 1,
            "level": mem[0xFF2574], "meter": mem[0xFFFF68],
            "rf": r.main.panel.rf_state(),
            "dsp": ("stub" if not r.dsp else r.dsp_stopped or "running"),
            "afcpu": "running" if r.af else "off",
            "jp1006": self.jp1006, "tx_wide": bool(mem[0xFF2007] >> 5 & 1),
            "region": self.region, "power": self.power, "config_byte": mem[0xFF2007],
            "sd": {"path": self.sd_path or "", "present": bool(r.sd),
                   "files": [list(f) for f in r.sd.files()[:60]] if r.sd else []},
            "pots": self.pots, "stations": self.stations,
            "mic": [t[0] for t in r.mic.tones] if r.dsp else [],
            "swr": r.swr, "drive": round(r.tx_drive * 100),
            "frame": self.lcd_frame + (1 if png else 0),
            "store": self.store.public(),
            "cat_tcp": self.cat_tcp.public(),
            "log": list(self.log),
        }
        with self.lock:
            if png:
                self.lcd_png = png
                self.lcd_frame += 1
            self.audio_tail = audio
            self.state = state

    def run(self):
        while True:
            self.restart = False
            try:
                self._session()
            except Exception as e:
                with self.lock:
                    self.state = dict(self.state, status=f"simulator error: {e}")
                raise
            if not self.restart:
                return

    def _session(self):
        """Build a radio and run it until it stops or a restart is asked for."""
        with self.lock:
            self.state = {"t": 0.0, "status": "loading firmware"}
        if self.radio and self.radio.sd:
            self.radio.eject_sd()
        self.pending_turns, self.releases = {}, []
        self._lcd_sum = None
        self.radio = r = Radio(dsp=self.dsp_mode, afcpu=self.afcpu_mode, nvram=self.nvram, jp1006=self.jp1006,
                                   region=self.region if self.nvram == b"" else None,
                                   power=self.power if self.nvram == b"" else None)
        self.audio.attach(r)
        if self.nvram == b"":
            self.say(f"factory reset: region {self.region}, power class {self.power}, JP1006 "
                     + ("bridged" if self.jp1006 else "open"))
        self.nvram = None
        if self.sd_path:
            try:
                r.insert_sd(self.sd_path)
            except Exception as e:
                self.say(f"SD card: {e}")
        r.stations = [list(s) for s in self.stations]
        if self.iq:
            r.play_iq(*self.iq)
        r.main.set_pot("af", self.pots["af"])
        r.main.set_pot("rf", self.pots["rf"])
        last_real, last_virtual = time.time(), 0.0
        last_publish = 0.0
        status = "running"
        while not self.restart:
            while True:
                try:
                    self.apply(self.inbox.get_nowait())
                except queue.Empty:
                    break
                except Exception as e:                   # a bad request must not stop the radio
                    self.say(f"input error: {e}")
            now = r.disp.now
            due = [fn for t, fn in self.releases if t <= now]
            self.releases = [(t, fn) for t, fn in self.releases if t > now]
            for fn in due:
                fn()
            self._turn()
            self.store.pump(self)
            self.cat_tcp.pump(self)
            why = r.run(self.SLICE)
            if why:
                status = f"stopped: {why}"
            real = time.time()
            if real - last_real >= 2.0:
                self.speed = (r.disp.now - last_virtual) / (real - last_real)
                last_real, last_virtual = real, r.disp.now
            if why or real - last_publish >= self.PUBLISH:      # rendering the LCD costs simulation time
                last_publish = real
                self._publish(status)
            if why:
                return


def sd_directory(path):
    """The directory to use as the card: `path` itself, or, for a .zip, a
    directory of the same name beside it holding its contents."""
    if not path:
        return None
    path = os.path.abspath(os.path.expanduser(path))
    if os.path.isfile(path) and zipfile.is_zipfile(path):
        out = os.path.splitext(path)[0] + ".sdcard"
        if not os.path.isdir(out):
            with zipfile.ZipFile(path) as z:
                z.extractall(out)
        return out
    return path


class Handler(BaseHTTPRequestHandler):
    sim = None

    def log_message(self, *args):
        pass

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        sim = self.sim
        if path == "/":
            self._send(200, "text/html; charset=utf-8", open(os.path.join(HERE, "index.html"), "rb").read())
        elif path == "/state":
            with sim.lock:
                body = json.dumps(sim.state).encode()
            self._send(200, "application/json", body)
        elif path == "/lcd.png":
            with sim.lock:
                body = sim.lcd_png
            self._send(200 if body else 503, "image/png", body)
        elif path == "/audio.wav":
            with sim.lock:
                raw = sim.audio_tail
            left = np.frombuffer(raw[:len(raw) // 8 * 8], dtype="<i4")[0::2]
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(IfSource.RATE)
                w.writeframes((left >> 16).astype("<i2").tobytes())
            self._send(200, "audio/wav", buf.getvalue())
        elif path.startswith("/audio/") and audio.handle_get(self, sim):
            pass
        else:
            self._send(404, "text/plain", b"not found")

    def do_POST(self):
        if audio.handle_post(self, self.sim):
            return
        if self.path != "/input":
            return self._send(404, "text/plain", b"not found")
        try:
            action = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if not isinstance(action, dict):
                raise ValueError("expected an object")
        except ValueError as e:
            return self._send(400, "text/plain", str(e).encode())
        self.sim.inbox.put(action)
        self._send(200, "application/json", b"{}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--dsp-stub", action="store_true", help="use the behavioural DSP stub (faster, no audio)")
    ap.add_argument("--no-afcpu", action="store_true",
                    help="do not run the audio-scope CPU (faster; AF-FFT and oscilloscope panes stay empty)")
    ap.add_argument("--sd", metavar="DIR", help="directory (or .zip) to present as the SD card")
    ap.add_argument("--jp1006", action="store_true", help="start with JP1006 bridged (the MARS mod)")
    ap.add_argument("--factory-reset", action="store_true", help="start with blank settings memory")
    ap.add_argument("--region", type=int, metavar="0-7", help="0 USA, 1 Japan, 2 UK (used by a factory reset)")
    ap.add_argument("--power-class", type=int, metavar="0-3", help="3: 100 W, 0: 50 W, 1: 10/20 W, 2: 10 W")
    ap.add_argument("--state", metavar="DIR", default=persist.default_directory(),
                    help="where settings are kept between runs (default %(default)s)")
    ap.add_argument("--no-state", action="store_true", help="keep nothing between runs")
    ap.add_argument("--cat-port", type=int, metavar="N",
                    help="offer the radio's CAT port as a raw TCP stream on 127.0.0.1:N (e.g. 4532); off by default")
    ap.add_argument("--station", action="append", default=[], metavar="HZ:DBU[:am|fm]",
                    help="a carrier on the air at start-up (more can be added from the page)")
    ap.add_argument("--iq", metavar="FILE", help="IQ recording to play off the air, looped: 2-channel WAV, or raw "
                    ".cf32/.cs16/.cs8/.cu8 with --iq-rate")
    ap.add_argument("--iq-center", type=float, metavar="HZ", help="frequency the recording's centre was tuned to")
    ap.add_argument("--iq-rate", type=float, metavar="HZ", help="sample rate of a raw recording")
    ap.add_argument("--iq-level", type=float, metavar="DBU", help="antenna level of a full-scale carrier (default 76)")
    args = ap.parse_args()
    if args.iq and args.iq_center is None:
        ap.error("--iq needs --iq-center")
    stations = []
    for s in args.station:
        f, dbu, *mod = s.split(":")
        stations.append([float(f), float(dbu)] + [x.lower() for x in mod])
    sim = Sim(dsp="stub" if args.dsp_stub else "real", afcpu="stub" if args.no_afcpu else "real",
              sd=sd_directory(args.sd), stations=stations)
    sim.store = persist.Store(None if args.no_state else args.state)
    print(sim.store.restore(sim, args))     # version, SD, processors, settings memory (b"" for --factory-reset)
    sim.cat_tcp = CatPort(args.cat_port)
    sim.iq = (args.iq, args.iq_center, args.iq_rate, args.iq_level) if args.iq else None
    Handler.sim = sim
    sim.start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"FTDX10 simulator at http://{args.host}:{args.port}/  (the radio takes about two minutes to boot)")
    if args.cat_port:
        print(f"CAT on tcp://127.0.0.1:{args.cat_port} (4800 baud inside the radio, slower than real time: use long timeouts)")
    def terminate(*_):                      # SIGTERM ends the server the way Ctrl-C does
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    sim.store.shutdown(sim)


if __name__ == "__main__":
    main()
