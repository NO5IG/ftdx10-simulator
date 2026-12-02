# libc6x.so: the C674x core.  ifdsp.pre: the DSP firmware, pre-decoded.
DIS = ../../work/dis
# The TI C6x objdump: by default the result of
#   nix-build ifdsp/c6x-binutils.nix -o ifdsp/c6x-binutils
# The flake's dev shell sets C6X_OBJDUMP instead.
C6X_OBJDUMP ?= ../c6x-binutils/bin/tic6x-elf-objdump
OBJDUMP = $(C6X_OBJDUMP)
FW = ../../decoded/FTDX10_IFDSP_V0120.bin

all: libc6x.so ifdsp.pre
libc6x.so: c6x.c ops_gen.h
	$(CC) -O2 -g -fPIC -shared -Wall -Wno-unused-function -o $@ c6x.c -lm
ops_gen.h ifdsp.pre: predecode.py c6x.c $(DIS)/ifdsp.s
	python3 predecode.py $(DIS)/ifdsp.s ifdsp.pre ops_gen.h c6x.c
$(DIS)/ifdsp.s: $(FW) ../ais.py
	mkdir -p $(DIS)
	python3 ../ais.py --flat $(DIS)/ifdsp.flat $(FW)
	$(OBJDUMP) -D -z -b binary -m tic6x -EL --adjust-vma=0x11800000 $(DIS)/ifdsp.flat > $@
clean:
	rm -f libc6x.so ops_gen.h ifdsp.pre
