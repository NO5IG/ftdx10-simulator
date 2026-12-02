# libc6x.so: the C674x core.  ifdsp.pre: the DSP firmware, pre-decoded.
DIS = ../../work/dis
# The TI C6x objdump, from PATH (the flake's dev shell and package build
# provide it); set C6X_OBJDUMP to use another.
C6X_OBJDUMP ?= tic6x-elf-objdump
OBJDUMP = $(C6X_OBJDUMP)
FW = ../../decoded/FTDX10_IFDSP_V0120.bin

all: libc6x.so ifdsp.pre
# The core is built twice: first instrumented, to profile the firmware's first
# 60 M cycles on it, then optimised for that profile (about 15% faster than a
# plain -O3 build, same results).  If the profiling run fails, a plain build
# is used.  -ffp-contract=off keeps float results independent of the optimiser.
CFLAGS = -O3 -ffp-contract=off -g -fPIC -shared -Wall -Wno-unused-function
TRAIN = python3 -c "import sys; sys.path.insert(0, '..'); from ftdx10dsp.machine import DspMachine; DspMachine().run(60000000)"
libc6x.so: c6x.c ops_gen.h ifdsp.pre
	rm -rf pgo
	$(CC) $(CFLAGS) -fprofile-generate -fprofile-dir=pgo -o $@ c6x.c -lm && $(TRAIN) \
	  && $(CC) $(CFLAGS) -fprofile-use -fprofile-dir=pgo -Wno-missing-profile -o $@ c6x.c -lm \
	  || $(CC) $(CFLAGS) -o $@ c6x.c -lm
	rm -rf pgo
ops_gen.h ifdsp.pre: predecode.py c6x.c $(DIS)/ifdsp.s
	python3 predecode.py $(DIS)/ifdsp.s ifdsp.pre ops_gen.h c6x.c
$(DIS)/ifdsp.s: $(FW) ../ais.py
	mkdir -p $(DIS)
	python3 ../ais.py --flat $(DIS)/ifdsp.flat $(FW)
	$(OBJDUMP) -D -z -b binary -m tic6x -EL --adjust-vma=0x11800000 $(DIS)/ifdsp.flat > $@
clean:
	rm -f libc6x.so ops_gen.h ifdsp.pre
