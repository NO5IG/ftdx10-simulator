# Build the three CPU cores and the pre-decoded DSP firmware in the tree.
# Run inside the flake's dev shell:  nix develop -c make
all:
	$(MAKE) -C main/h8sx
	$(MAKE) -C afcpu/rx
	$(MAKE) -C ifdsp/c6x
clean:
	$(MAKE) -C main/h8sx clean
	$(MAKE) -C afcpu/rx clean
	$(MAKE) -C ifdsp/c6x clean
.PHONY: all clean
