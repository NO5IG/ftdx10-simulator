{ pkgs ? import <nixpkgs> { } }:
pkgs.mkShell { packages = [ pkgs.gcc pkgs.gnumake (pkgs.python3.withPackages (p: [ p.unicorn p.numpy p.pillow ])) ]; }
