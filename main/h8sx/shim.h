/* Minimal stand-ins for the GDB sim framework so upstream compile.c's CPU core
   (decode + step_once) builds as a standalone library with MMIO hooks. */
#ifndef SHIM_H
#define SHIM_H
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <time.h>
#include <sys/stat.h>

struct h8300_sim_cpu;
struct h8300_sim_state;
typedef struct sim_cpu_s { void *arch; } sim_cpu;
typedef sim_cpu SIM_CPU;
typedef struct host_callback_s host_callback;
struct host_callback_s {
  int (*open) (host_callback *, const char *, int);
  int (*read) (host_callback *, int, char *, int);
  int (*write) (host_callback *, int, const char *, int);
  int64_t (*lseek) (host_callback *, int, int64_t, int);
  int (*close) (host_callback *, int);
  int (*to_fstat) (host_callback *, int, struct stat *);
  int (*to_stat) (host_callback *, const char *, struct stat *);
};
typedef struct sim_state_s { sim_cpu cpu; void *arch; host_callback cb; } *SIM_DESC;
typedef unsigned int sim_cia;

#define STATE_CPU(sd, n)      (&(sd)->cpu)
#define CPU_ARCH_DATA(cpu)    ((cpu)->arch)
#define STATE_ARCH_DATA(sd)   ((sd)->arch)
#define STATE_CALLBACK(sd)    (&(sd)->cb)
#define NULL_CIA 0
#define ASSERT(x) ((void) 0)
#define ATTRIBUTE_UNUSED __attribute__ ((unused))
enum { sim_stopped = 1, sim_exited = 2 };
enum { SIM_SIGILL = 4, SIM_SIGTRAP = 5, SIM_SIGBUS = 10, SIM_SIGSEGV = 11 };
#define SIM_WIFEXITED(v) 0
#define SIM_WEXITSTATUS(v) 0
#define SIM_WIFSTOPPED(v) 0
#define SIM_WSTOPSIG(v) 0

extern int h8_halt_reason, h8_halt_sig;
extern unsigned h8_halt_pc;
#define sim_engine_halt(sd, cpu, x, cia, reason, sig) \
  do { h8_halt_reason = (reason); h8_halt_sig = (sig); h8_halt_pc = (cia); } while (0)
#define sim_io_printf(sd, ...) fprintf (stderr, __VA_ARGS__)

/* memory access with I/O hooks */
typedef unsigned (*h8_io_read_fn) (unsigned addr, int size);
typedef void (*h8_io_write_fn) (unsigned addr, int size, unsigned value);
extern unsigned char h8_io_hook[65536];   /* per-address hook flags for 0xFF0000-0xFFFFFF */
extern unsigned char *h8_mem;
extern h8_io_read_fn h8_io_read;
extern h8_io_write_fn h8_io_write;
extern unsigned long h8_io_calls;          /* callbacks made so far */
unsigned h8_dev_read (unsigned addr);        /* built-in fast devices (hook value 2) */
void h8_dev_write (unsigned addr, unsigned v);

static inline unsigned mem_r (unsigned a, int size)
{
  a &= 0xffffff;
  if (a >= 0xff0000 && (h8_io_hook[a & 0xffff] | h8_io_hook[(a + size - 1) & 0xffff]))
    return (h8_io_hook[a & 0xffff] == 2 && size == 1) ? h8_dev_read (a) : (h8_io_calls++, h8_io_read (a, size));
  const unsigned char *p = h8_mem + a;
  if (size == 1) return p[0];
  if (size == 2) return (p[0] << 8) | p[1];
  return ((unsigned) p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3];
}
static inline void mem_w (unsigned a, int size, unsigned v)
{
  a &= 0xffffff;
  if (a >= 0xff0000 && (h8_io_hook[a & 0xffff] | h8_io_hook[(a + size - 1) & 0xffff]))
    {
      if (h8_io_hook[a & 0xffff] == 2 && size == 1) h8_dev_write (a, v);
      else { h8_io_calls++; h8_io_write (a, size, v); }
      return;
    }
  unsigned char *p = h8_mem + a;
  if (size == 1) p[0] = v;
  else if (size == 2) { p[0] = v >> 8; p[1] = v; }
  else { p[0] = v >> 24; p[1] = v >> 16; p[2] = v >> 8; p[3] = v; }
}
#endif
