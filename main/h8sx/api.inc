/* Public API of libh8sx (appended to the generated core so it can use its statics). */
int h8_halt_reason, h8_halt_sig;
unsigned h8_halt_pc;
unsigned char h8_io_hook[65536];
unsigned char *h8_mem;
h8_io_read_fn h8_io_read;
h8_io_write_fn h8_io_write;
unsigned long h8_io_calls;

static struct sim_state_s the_sd;
static struct h8300_sim_cpu the_cpu;
static struct h8300_sim_state the_state;
static int stop_request;

unsigned char *h8_init (h8_io_read_fn rd, h8_io_write_fn wr)
{
  memset (&the_sd, 0, sizeof the_sd);
  memset (&the_cpu, 0, sizeof the_cpu);
  the_sd.cpu.arch = &the_cpu;
  the_sd.arch = &the_state;
  h8300hmode = h8300smode = h8300sxmode = 1;
  h8300_normal_mode = 0;
  init_pointers_needed = 1;
  init_pointers (&the_sd);
  h8_mem = h8_get_memory_buf (&the_sd.cpu);
  h8_io_read = rd;
  h8_io_write = wr;
  return h8_mem;
}

void h8_set_io_hook (unsigned addr, int on) { h8_io_hook[addr & 0xffff] = on; }
unsigned h8_get_reg_ (int n) { return n == PC_REGNUM ? the_cpu.pc : the_cpu.regs[n]; }
void h8_set_reg_ (int n, unsigned v) { if (n == PC_REGNUM) the_cpu.pc = v; else the_cpu.regs[n] = v; }
void h8_stop (void) { stop_request = 1; }
int h8_halt_info (unsigned *pc) { *pc = h8_halt_pc; return (h8_halt_reason << 8) | h8_halt_sig; }

/* Run up to n instructions.  Returns the number executed; stops early on halt
   (illegal insn, sleep, ...) or h8_stop().  */
long h8_run (long n)
{
  long i;
  stop_request = 0;
  h8_halt_reason = 0;
  for (i = 0; i < n && !h8_halt_reason && !stop_request; i++)
    step_once (&the_sd, &the_sd.cpu);
  return i;
}

/* h8_step: h8_run (n), then say whether the caller's device models could have
   anything to do: bit 0 = the core halted, bit 1 = the firmware reached an I/O
   callback during the run or one of the watched register bytes (the ones the
   device models read every tick) no longer holds the value it had at the last
   h8_watch_sync.  n = 0 only compares the watched bytes.  */
#define H8_NWATCH 32
static unsigned h8_watch_addr[H8_NWATCH];
static unsigned char h8_watch_val[H8_NWATCH];
static int h8_nwatch;

int h8_watch (unsigned addr)
{
  if (h8_nwatch == H8_NWATCH) return 0;
  h8_watch_addr[h8_nwatch++] = addr & 0xffffff;
  return 1;
}
void h8_watch_sync (void)
{
  for (int k = 0; k < h8_nwatch; k++) h8_watch_val[k] = h8_mem[h8_watch_addr[k]];
}
int h8_step (long n)
{
  unsigned long before = h8_io_calls;
  int flags = 0;
  if (n > 0)
    {
      h8_run (n);
      if (h8_halt_reason) flags |= 1;
      if (h8_io_calls != before) flags |= 2;
    }
  for (int k = 0; k < h8_nwatch; k++)
    if (h8_mem[h8_watch_addr[k]] != h8_watch_val[k]) { flags |= 2; break; }
  return flags;
}

/* Take an interrupt/exception through vector number `vec` (interrupt mode 2:
   EXR and CCR/PC are stacked, I-level set to `prio`).  Returns 0 if masked.  */
int h8_interrupt (int vec, int prio, int nmi)
{
  unsigned exr = the_cpu.regs[EXR_REGNUM], ccr = the_cpu.regs[CCR_REGNUM];
  unsigned sp = the_cpu.regs[SP_REGNUM];
  int mode2 = prio >= 0;
  if (!nmi)
    {
      if (mode2 ? (prio <= (int) (exr & 7)) : (ccr & 0x80))
        return 0;
    }
  sp -= 4;
  mem_w (sp, 4, ((ccr & 0xff) << 24) | (the_cpu.pc & 0xffffff));
  if (mode2)
    {
      sp -= 2;
      mem_w (sp, 2, (exr & 0xff) << 8);
      the_cpu.regs[EXR_REGNUM] = (exr & ~0x87) | (nmi ? 7 : prio);
    }
  else
    the_cpu.regs[CCR_REGNUM] = ccr | 0x80;
  the_cpu.regs[SP_REGNUM] = sp;
  the_cpu.pc = mem_r (the_cpu.regs[VBR_REGNUM] + vec * 4, 4) & 0xffffff;
  return 1;
}

/* ---- bit-banged SPI memory on port E (25-series EEPROM/FRAM, 16-bit address) ----
   PE1 = /CS, PE2 = MOSI, PE4 = SCK, PE7 = MISO.  Handled in C because the
   firmware toggles these pins millions of times.  */
/* ---- A/D converter: ADCSR (0xffffa0) read with ADST set finishes the conversion
   at once.  Inputs come from h8_analog[mux * 4 + channel], mux being the
   external 4052's select lines PJ4 (high bit) and PJ5; 10-bit left aligned.  */
#define ADCSR 0xffffa0
#define ADDRA 0xffff90
#define PJDR_ 0xfffba6
unsigned short h8_analog[16];
unsigned short *h8_analog_buf (void) { return h8_analog; }

#define PEDR  0xffff5e
#define PORTE 0xffff4e
#define PEDDR 0xfffb8e
unsigned char h8_spimem[65536];
unsigned long h8_spimem_writes;
static struct { int bits, nbytes, cmd, wel, miso, dirty; unsigned sr, addr, addr0, shift, out; } spi;
int h8_spi_trace;

unsigned char *h8_spimem_buf (void) { return h8_spimem; }
int h8_spimem_take_dirty (void) { int d = spi.dirty; spi.dirty = 0; return d; }

static void spi_byte_in (unsigned b)
{
  int n = spi.nbytes++;
  if (n == 0)
    {
      spi.cmd = b;
      if (b == 0x06) spi.wel = 1;
      else if (b == 0x04) spi.wel = 0;
      else if (b == 0x05) spi.out = spi.sr | (spi.wel << 1);
      return;
    }
  switch (spi.cmd)
    {
    case 0x01: spi.sr = b & 0x8c; break;
    case 0x02: case 0x03:
      if (n == 1) spi.addr = b << 8;
      else if (n == 2) { spi.addr |= b; spi.addr0 = spi.addr; if (spi.cmd == 3) spi.out = h8_spimem[spi.addr]; }
      else if (spi.cmd == 2)
        { h8_spimem[spi.addr] = b; spi.addr = (spi.addr + 1) & 0xffff; spi.dirty = 1; h8_spimem_writes++; }
      else
        { spi.addr = (spi.addr + 1) & 0xffff; spi.out = h8_spimem[spi.addr]; }
      break;
    }
}

void h8_dev_write (unsigned addr, unsigned v)
{
  unsigned old = h8_mem[addr];
  h8_mem[addr] = v;
  if (addr != PEDR) return;
  if (v & 0x02)                                                            /* /CS high */
    {
      if (h8_spi_trace && spi.nbytes)
        fprintf (stderr, "[spi] cmd=%02x addr=%04x n=%d pc=%06x\n", spi.cmd, spi.addr0, spi.nbytes, the_cpu.pc);
      spi.bits = spi.nbytes = 0; spi.cmd = 0; return;
    }
  if ((old ^ v) & 0x10)
    {
      if (v & 0x10)                         /* SCK rising: sample MOSI */
        {
          spi.shift = ((spi.shift << 1) | ((v >> 2) & 1)) & 0xff;
          if (++spi.bits == 8) { spi.bits = 0; spi_byte_in (spi.shift); }
        }
      else                                  /* SCK falling: present next MISO bit */
        spi.miso = (spi.out >> (7 - spi.bits)) & 1;
    }
}

unsigned h8_dev_read (unsigned addr)
{
  if (addr == ADCSR)
    {
      unsigned v = h8_mem[ADCSR];
      if (v & 0x20)
        {
          unsigned ch = v & 3, pj = h8_mem[PJDR_];
          unsigned val = h8_analog[((pj >> 4 & 1) << 1 | (pj >> 5 & 1)) * 4 + ch];
          h8_mem[ADDRA + 2 * ch] = val >> 8;
          h8_mem[ADDRA + 2 * ch + 1] = val;
          v |= 0x80;
          h8_mem[ADCSR] = v;
        }
      return v;
    }
  if (addr == PORTE)
    {
      unsigned ddr = h8_mem[PEDDR];
      unsigned ext = 0x7f | (spi.miso << 7);
      return (h8_mem[PEDR] & ddr) | (ext & ~ddr & 0xff);
    }
  return h8_mem[addr];
}

/* Forget cached decodes (call after changing code bytes below DCACHE_SIZE). */
void h8_flush_cache (void) { if (dcache_valid) memset (dcache_valid, 0, DCACHE_SIZE / 2); }
