SRC = gen/rx.c gen/reg.c upstream/fpu.c upstream/misc.c upstream/err.c upstream/rx-decode.c rxmem.c rxapi.c
librx.so: $(SRC) shim/*.h
	$(CC) -O3 -ffp-contract=off -flto -fno-semantic-interposition -g -fPIC -shared -w -fcommon -Ishim -Iupstream -o $@ $(SRC)
gen/rx.c gen/reg.c: gen_core.py upstream/reg.c upstream/rx.c
	python3 gen_core.py
clean:
	rm -rf librx.so gen
