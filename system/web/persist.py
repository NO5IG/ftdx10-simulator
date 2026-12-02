"""Keeping the simulated radio's settings between runs of the web server.

A state directory (default ~/.local/state/ftdx10-sim/) holds

    eeprom.bin        MAIN's 64K settings EEPROM, as the firmware last left it
    config.json       what the server itself was told: version settings (region,
                      power class, JP1006), the SD card directory, which
                      processors run
    snapshots/*.bin   EEPROM images saved under a name from the page

The EEPROM image is only ever what the firmware wrote to its memory chip: a
setting is kept once the radio has stored it (it does so by itself a moment
after a change), exactly as on the real set.  main/nvram.bin, the stock image
in the repository, is never written; it is only what a first run starts from.

Everything that touches the Radio (`pump`, `apply`) is called on the
simulation thread.  `shutdown` is called on the main thread and asks the
simulation thread to do the last save.
"""
import json
import os
import re
import threading
import time

EEPROM_SIZE = 65536
SNAPSHOT_LIMIT = 200


def default_directory():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "ftdx10-sim")


def safe_name(name):
    """A snapshot name reduced to something safe as a file name: letters,
    digits, space, '.', '_' and '-' only, no leading dot, at most 60
    characters.  Returns "" when nothing usable is left."""
    name = re.sub(r"[^A-Za-z0-9 ._-]", "_", str(name).strip())
    name = re.sub(r"\s+", " ", name).lstrip(". ").rstrip(" .")
    return name[:60].rstrip(" .")


def _write(path, data):
    """Replace `path` in one step, so a crash never leaves half a file."""
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Store:
    CHECK = 3.0                 # real seconds between looks at the EEPROM

    def __init__(self, directory=None):
        """`directory` None: keep nothing (every method is then a no-op)."""
        self.dir = os.path.abspath(os.path.expanduser(directory)) if directory else None
        self._saved = None                  # EEPROM contents last written to disk
        self._config = None                 # config last written to disk
        self._next = 0.0
        self._names = None                  # cached snapshot list
        self._stop = threading.Event()
        self._stopped = threading.Event()
        self.saves = 0
        if self.dir:
            os.makedirs(os.path.join(self.dir, "snapshots"), exist_ok=True)

    # ---- files ----------------------------------------------------------
    def _path(self, *parts):
        return os.path.join(self.dir, *parts)

    def load_eeprom(self):
        """The saved EEPROM image, or None when there is none (or no directory)."""
        if not self.dir:
            return None
        try:
            data = open(self._path("eeprom.bin"), "rb").read()
        except OSError:
            return None
        if len(data) != EEPROM_SIZE:
            return None
        self._saved = data
        return data

    def load_config(self):
        if not self.dir:
            return {}
        try:
            cfg = json.load(open(self._path("config.json")))
        except (OSError, ValueError):
            return {}
        return cfg if isinstance(cfg, dict) else {}

    # ---- start-up -------------------------------------------------------
    def restore(self, sim, args):
        """Fill in a new Sim from the state directory.  What the command line
        says wins: --factory-reset starts blank, --region/--power-class/
        --jp1006/--sd/--dsp-stub/--no-afcpu override the saved choice."""
        cfg = self.load_config()
        sim.region = (args.region if args.region is not None else int(cfg.get("region", 0))) & 7
        sim.power = (args.power_class if args.power_class is not None else int(cfg.get("power", 3))) & 3
        sim.jp1006 = bool(args.jp1006 or cfg.get("jp1006", False))
        if not args.dsp_stub and cfg.get("dsp") == "stub":
            sim.dsp_mode = "stub"
        if not args.no_afcpu and cfg.get("afcpu") == "stub":
            sim.afcpu_mode = "stub"
        if not sim.sd_path and cfg.get("sd") and os.path.isdir(str(cfg["sd"])):
            sim.sd_path = str(cfg["sd"])
        if args.factory_reset:
            sim.nvram = b""
            return "blank settings memory (--factory-reset)"
        image = self.load_eeprom()
        if image is not None:
            sim.nvram = image
            return f"settings memory from {self._path('eeprom.bin')}"
        if self.dir:
            return f"stock settings memory; changes will be kept in {self.dir}"
        return "stock settings memory; nothing is kept (--no-state)"

    # ---- saving (simulation thread) ---------------------------------------
    def _config_of(self, sim):
        r = sim.radio
        return {"region": sim.region, "power": sim.power, "jp1006": sim.jp1006,
                "sd": sim.sd_path if r.sd else "",        # an ejected card stays out
                "dsp": sim.dsp_mode, "afcpu": sim.afcpu_mode}

    def flush(self, sim):
        """Write the EEPROM image and the config if either differs from the disk."""
        if not self.dir or not sim.radio:
            return False
        wrote = False
        image = bytes(sim.radio.main.nvram)
        if image != self._saved:
            _write(self._path("eeprom.bin"), image)
            self._saved = image
            self.saves += 1
            wrote = True
        cfg = self._config_of(sim)
        if cfg != self._config:
            _write(self._path("config.json"), (json.dumps(cfg, indent=1) + "\n").encode())
            self._config = cfg
            wrote = True
        return wrote

    def pump(self, sim):
        """Once per loop iteration of the simulation thread."""
        if not self.dir:
            return
        real = time.time()
        if self._stop.is_set():
            if not self._stopped.is_set():
                self._try(sim)
                self._stopped.set()
        elif real >= self._next:
            self._next = real + self.CHECK
            self._try(sim)

    def _try(self, sim):
        try:
            self.flush(sim)
        except OSError as e:
            sim.say(f"could not save settings: {e}")

    def shutdown(self, sim, timeout=15.0):
        """Main thread, on the way out: have the simulation thread save, or, if
        it is not running any more (the radio stopped), save from here."""
        if not self.dir:
            return
        self._stop.set()
        deadline = time.time() + timeout
        while sim.is_alive() and not self._stopped.is_set() and time.time() < deadline:
            self._stopped.wait(0.1)
        if not self._stopped.is_set() and not sim.is_alive():
            try:
                self.flush(sim)
            except OSError as e:
                print(f"could not save settings: {e}")

    # ---- snapshots --------------------------------------------------------
    def snapshots(self):
        """[{"name", "time"}], newest first."""
        if not self.dir:
            return []
        if self._names is None:
            out = []
            try:
                for f in os.listdir(self._path("snapshots")):
                    if f.endswith(".bin") and safe_name(f[:-4]) == f[:-4]:
                        out.append({"name": f[:-4], "time": int(os.path.getmtime(self._path("snapshots", f)))})
            except OSError:
                pass
            self._names = sorted(out, key=lambda s: (-s["time"], s["name"]))
        return self._names

    def public(self):
        """What /state tells the page."""
        return {"dir": self.dir or "", "saves": self.saves, "snapshots": self.snapshots()}

    def apply(self, sim, a):
        """Handle a `snapshot` action from POST /input; True if it was one.

            {"type": "snapshot", "action": "save" | "restore" | "delete", "name": "..."}
        """
        if a.get("type") != "snapshot":
            return False
        if not self.dir:
            sim.say("snapshots need a state directory (the server runs with --no-state)")
            return True
        what, name = a.get("action"), safe_name(a.get("name", ""))
        if not name:
            sim.say("snapshot: give a name (letters, digits, space, . _ -)")
            return True
        path = self._path("snapshots", name + ".bin")
        self._names = None
        if what == "save":
            if not os.path.exists(path) and len(self.snapshots()) >= SNAPSHOT_LIMIT:
                sim.say(f"snapshot: there are already {SNAPSHOT_LIMIT}; delete some first")
                return True
            _write(path, bytes(sim.radio.main.nvram))
            self._names = None
            sim.say(f"snapshot '{name}' saved")
        elif what == "restore":
            try:
                image = open(path, "rb").read()
            except OSError:
                sim.say(f"snapshot '{name}' not found")
                return True
            if len(image) != EEPROM_SIZE:
                sim.say(f"snapshot '{name}' is not a 64K EEPROM image")
                return True
            sim.say(f"snapshot '{name}': restarting the radio with it")
            sim.nvram = image
            sim.restart = True
        elif what == "delete":
            try:
                os.remove(path)
                sim.say(f"snapshot '{name}' deleted")
            except OSError:
                sim.say(f"snapshot '{name}' not found")
        else:
            sim.say(f"snapshot: unknown action {what!r}")
        return True
