"""The radio's CAT port (MAIN SCI1, the RS-232 jack, 4800 baud) as a TCP socket.

    python3 system/web/server.py --cat-port 4532

listens on 127.0.0.1 only and carries raw bytes both ways, like a serial
cable: what a client sends goes into MAIN's receiver, what MAIN transmits
goes to every connected client.  There is no protocol of our own on top, so
anything that can speak Yaesu CAT over a TCP stream works, e.g.

    printf 'FA;' | nc -q 30 127.0.0.1 4532
    rigctl -m 1042 -r 127.0.0.1:4532 -t 1 ...        (untested: any FTDX10 model; long timeout, see below)
    socat pty,link=/tmp/ftdx10-cat,raw,echo=0 tcp:127.0.0.1:4532     (for programs that want a serial device)

The simulated radio runs several times slower than a real one, and so does
its serial port: a reply that takes 30 ms on the bench takes a good fraction
of a second here (several seconds with the real DSP and audio-scope CPU
running), and nothing is answered during the two minutes of boot.  Clients
must be given generous timeouts (seconds, not the usual 200 ms) and should not
retry quickly.  Input is passed on with back-pressure: bytes the radio has not
taken yet stay in the socket, they are not dropped.

Threads: the socket threads only move bytes between sockets and two queues.
`pump(sim)` runs on the simulation thread once per loop iteration and is the
only code here that touches the Radio.
"""
import queue
import socket
import threading

HOST = "127.0.0.1"              # never anything else: CAT can key the transmitter and change every setting


class CatPort:
    BACKLOG = 128               # bytes waiting in MAIN's receiver before we stop feeding it (a quarter second at 4800 baud)

    def __init__(self, port=None):
        """`port` None or 0: no listener (pump is then a no-op)."""
        self.port = port or None
        self.clients = []
        self._lock = threading.Lock()
        self._rx = queue.Queue(maxsize=32)      # chunks from clients, for the radio
        self._tx = queue.Queue()                # chunks from the radio, for clients
        self._notes = queue.Queue()             # log lines, said on the simulation thread
        self._radio = None
        self._sent = 0                          # how much of the port's tx_log has gone out
        self._held = b""
        self.rx_bytes = self.tx_bytes = 0
        if self.port:
            self._listener = socket.create_server((HOST, self.port))
            threading.Thread(target=self._accept, daemon=True).start()
            threading.Thread(target=self._writer, daemon=True).start()

    # ---- socket threads ---------------------------------------------------
    def _accept(self):
        while True:
            try:
                conn, peer = self._listener.accept()
            except OSError:
                return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with self._lock:
                self.clients.append(conn)
            self._notes.put(f"CAT client connected ({peer[0]}:{peer[1]})")
            threading.Thread(target=self._reader, args=(conn, peer), daemon=True).start()

    def _reader(self, conn, peer):
        try:
            while True:
                data = conn.recv(64)
                if not data:
                    break
                self._rx.put(data)              # blocks while the radio is behind
        except OSError:
            pass
        self._drop(conn)
        self._notes.put(f"CAT client disconnected ({peer[0]}:{peer[1]})")

    def _drop(self, conn):
        with self._lock:
            if conn in self.clients:
                self.clients.remove(conn)
        try:
            conn.close()
        except OSError:
            pass

    def _writer(self):
        while True:
            data = self._tx.get()
            with self._lock:
                clients = list(self.clients)
            for conn in clients:
                try:
                    conn.sendall(data)
                except OSError:
                    self._drop(conn)

    # ---- simulation thread --------------------------------------------------
    def pump(self, sim):
        if not self.port:
            return
        r = sim.radio
        port = r.main.sci[1]
        if r is not self._radio:                # a restarted radio: its port starts empty
            self._radio, self._sent, self._held = r, len(port.tx_log), b""
        while True:
            try:
                sim.say(self._notes.get_nowait())
            except queue.Empty:
                break
        while len(port.rx) < self.BACKLOG:
            if not self._held:
                try:
                    self._held = self._rx.get_nowait()
                except queue.Empty:
                    break
            n = self.BACKLOG - len(port.rx)
            port.feed(self._held[:n])
            self.rx_bytes += len(self._held[:n])
            self._held = self._held[n:]
        if len(port.tx_log) > self._sent:
            data = bytes(port.tx_log[self._sent:])
            self._sent = len(port.tx_log)
            self.tx_bytes += len(data)
            if self.clients:                    # nobody listening: the bytes fall off the end of the cable
                self._tx.put(data)

    def public(self):
        """What /state tells the page."""
        return {"port": self.port or 0, "clients": len(self.clients), "rx": self.rx_bytes, "tx": self.tx_bytes}
