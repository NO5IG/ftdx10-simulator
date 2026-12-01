{ pkgs ? import <nixpkgs> { } }:
pkgs.stdenv.mkDerivation {
  pname = "tic6x-elf-binutils";
  version = pkgs.binutils-unwrapped.version;
  src = pkgs.binutils-unwrapped.src;
  nativeBuildInputs = [ pkgs.texinfo pkgs.bison pkgs.flex pkgs.perl ];
  buildInputs = [ pkgs.zlib ];
  configureFlags = [ "--target=tic6x-elf" "--disable-nls" "--disable-werror" "--disable-gdb" "--disable-sim" "--disable-gprofng" "--with-system-zlib" ];
  enableParallelBuilding = true;
  hardeningDisable = [ "format" ];
}
