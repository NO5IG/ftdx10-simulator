"""The four small front-panel encoders, which are wired to the DISPLAY CPU.

Board logic turns each quadrature pair into a clock (a TINT pin interrupt on
either edge) and a direction level that the interrupt handler samples.  The
display reports the running counts to MAIN in its 0xE1 frames.  Names were
confirmed by which front-panel LED and filter-display change each one causes."""

# name -> ((clock port, bit), (direction port, bit), index of its count in the 0xE1 payload)
ENCODERS = {
    "shift": ((6, 6), (7, 4), 0),
    "width": ((6, 8), (6, 12), 1),
    "notch": ((5, 12), (6, 10), 4),
    "cont": ((5, 4), (6, 3), 5),
}


class SmallEncoders:
    def __init__(self, machine, ports):
        self.m, self.ports = machine, ports

    def turn(self, name, steps, run=None):
        """Turn by `steps` clock edges; positive leaves the direction pin high.
        `run(seconds)` advances the simulation between edges."""
        (cp, cb), (dp, db), _ = ENCODERS[name]
        run = run or (lambda s: self.m.run(seconds=s))
        self.ports.set_pin(dp, db, 1 if steps > 0 else 0)
        level = self.ports.inputs[cp] >> cb & 1
        for _ in range(abs(steps)):
            level ^= 1
            self.ports.set_pin(cp, cb, level)
            run(0.004)
        self.ports.set_pin(dp, db, 1)
