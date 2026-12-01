{ pkgs ? import <nixpkgs> { } }:
pkgs.stdenv.mkDerivation {
  pname = "h8300-elf-binutils";
  version = pkgs.binutils-unwrapped.version;
  src = pkgs.binutils-unwrapped.src;
  nativeBuildInputs = [ pkgs.texinfo pkgs.bison pkgs.flex pkgs.perl ];
  buildInputs = [ pkgs.zlib ];
  configureFlags = [ "--target=h8300-elf" "--disable-nls" "--disable-werror" "--disable-gdb" "--disable-sim" "--disable-gprofng" "--with-system-zlib" ];
  enableParallelBuilding = true;
  hardeningDisable = [ "format" ];
}
