# GNU binutils for one bare-metal target (objdump, as, objcopy ... prefixed
# with the target name).  Called from flake.nix once per CPU whose firmware
# is disassembled: tic6x-elf (IF DSP), h8300-elf (MAIN), rx-elf (AFCPU).
{ stdenv, binutils-unwrapped, texinfo, bison, flex, perl, zlib, target }:
stdenv.mkDerivation {
  pname = "${target}-binutils";
  version = binutils-unwrapped.version;
  src = binutils-unwrapped.src;
  nativeBuildInputs = [ texinfo bison flex perl ];
  buildInputs = [ zlib ];
  configureFlags = [ "--target=${target}" "--disable-nls" "--disable-werror" "--disable-gdb" "--disable-sim" "--disable-gprofng" "--with-system-zlib" ];
  enableParallelBuilding = true;
  hardeningDisable = [ "format" ];
}
