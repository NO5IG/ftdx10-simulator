{ pkgs ? import <nixpkgs> { } }:
pkgs.mkShell {
  packages = [
    (pkgs.python3.withPackages (p: [ p.unicorn p.capstone p.pillow p.pygame p.numpy ]))
  ];
}
