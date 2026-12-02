# ftdx10sim

Simulator for the Yaesu FTDX10 **DISPLAY** firmware (`decoded/FTDX10_DISPLAY_V0106.bin`),
the only ARM image in the set: a Renesas RZ/A1H (Cortex-A9) image linked at `0x20100000`.

    nix develop                # from sim/; then:
    python3 -m ftdx10sim ../decoded/FTDX10_DISPLAY_V0106.bin --seconds 10 --screenshot lcd.png
    python3 -m ftdx10sim ... --no-main-cpu     # nothing answers -> "FIRMWARE UPDATE" screen
    python3 -m ftdx10sim ... -v                # log MAIN-CPU link traffic
    python3 -m ftdx10sim ... --trace-mmio      # log first touch of every unmodelled register

## What is modelled

| module        | hardware                                                             |
|---------------|----------------------------------------------------------------------|
| `machine.py`  | Unicorn CPU, 10 MB RAM @20000000, 10 MB @60000000 (framebuffers), IRQ/SVC entry, PMU cycle counter |
| `gic.py`      | GIC distributor / CPU interface                                      |
| `ostm.py`, `mtu2.py` | OS timers, MTU2 channel 1 tick                                |
| `vdc5.py`     | both VDC5 channels: vsync interrupts, 4-layer compositor -> PNG      |
| `scif.py`     | SCIF UARTs (3 = "alive" heartbeat, 4 = slow MAIN link, 5 = fast MAIN link) |
| `riic.py`     | I2C master; generic slave at 0x18 (audio codec, bus 3)               |
| `touch.py`    | TSC2003 touch controller at 0x48 on bus 2, /PENIRQ on IRQ3 (GIC 35)  |
| `adc.py`      | on-chip ADC, fixed channel values                                    |
| `rtc.py`      | Seiko S-35190A real-time clock (Q6035), bit-banged on P1.2 CS / P1.1 SCK / P1.0 SIO |
| `encoders.py` | SHIFT / WIDTH / NOTCH / CONT encoders (clock on a TINT pin, sampled direction pin) |
| `dmac.py`     | DMA: SPI receive into a buffer with end interrupt; framebuffer block copies |
| `rspi.py`, `ports.py`, `cpg.py` | SPI, GPIO (inputs idle high), clock/standby status |
| `mainlink.py` | **stand-in** for the MAIN CPU (see below)                            |
| `spibsc.py`   | SPI multi-I/O controller (manual mode) and the serial boot flash, also the memory at 0x18000000 |

Everything else (USB, SSIF audio) is a plain register store.

## MAIN CPU link (reverse engineered)

* Slow link, SCIF4 38400: display polls `F0` until it gets five 2-byte replies, then sends 3-byte commands.
* Fast link, SCIF5 115200: `[type][payload][sum & 0xFF]`, answered by ACK `06` / NAK `15`.
  Payload length per type is in `mainlink.LEN` (firmware table at `0x20450048`).
  `F0` = display hello (version/date); `60` = power-on status the display needs before it leaves the dark state.
* `mainlink.py` does not run MAIN firmware. It answers the handshake and sends a `60` frame whose
  fields are only chosen to pass the firmware's range checks.

## Status / known gaps

* Boots the RTOS; draws the firmware-update screen when nothing answers as MAIN.
* `mainlink.py` is only a stand-in. To run against the real MAIN firmware use
  `../system/cosim.py`, which puts the normal VFO/scope screen on the LCD.
* The compositor handles RGB565/ARGB layers, chroma key and rectangle alpha; no scaler, gamma or CLUT upload.
* The clock starts at host wall-clock time and advances with emulated time; `m.rtc.set(datetime)` changes it,
  and the firmware can set it from EXTENSION SETTING -> DATE&TIME. Its INT1/INT2 outputs (the firmware
  programs INT1 for 1 Hz at one point) and alarms are not modelled.
* Touch works (`m.touch.touch(x, y)` / `.release()`); there is no interactive window, only PNG screenshots.
* Virtual time is instruction-count based (`--ips`, default 50 M/s, well below the real CPU).

`tools/xref.py` finds literal-pool references; `tools/mainlink_probe.py` shows which firmware
validator check rejects a candidate status frame. Disassembly lives in `../work/dis/display.s`.
