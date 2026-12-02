libh8sx.so: core_gen.c shim.h api.inc
	$(CC) -O3 -g -fPIC -shared -w -fcommon -o $@ core_gen.c
core_gen.c: gen_core.py upstream/compile.c
	python3 gen_core.py
clean:
	rm -f core_gen.c libh8sx.so
