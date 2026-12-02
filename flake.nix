{
  description = "FTDX10 simulator: the radio's real firmware on emulated CPUs";

  # The one Nix interface of this repository:
  #   nix build / nix run / nix run .#cosim   the simulator, built in the store
  #   nix develop                             everything needed to work in the tree
  #   nix flake check                         a one-second boot
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      lib = nixpkgs.lib;
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: lib.genAttrs systems (system: f system nixpkgs.legacyPackages.${system});

      # Source for the package: the checkout minus anything built, generated,
      # or not needed to build and run (so a dirty tree gives the same result
      # as a clean one, and the 40 MB of update files and schematics stay out).
      src = lib.cleanSourceWith {
        name = "ftdx10-sim-source";
        src = ./.;
        filter = path: type:
          let
            rel = lib.removePrefix (toString ./. + "/") (toString path);
            base = baseNameOf path;
          in
          !(
            base == "__pycache__"
            || base == "result" || lib.hasPrefix "result-" base
            || base == ".git" || base == ".jj"
            || lib.hasSuffix ".so" base || lib.hasSuffix ".o" base
            || lib.hasSuffix ".zip" base || lib.hasSuffix ".sdcard" base
            || lib.hasSuffix ".pyc" base
            || builtins.elem rel [
              "firmware"
              "schematics"
              "sdcard"
              "work/dis"
              "main/h8sx/core_gen.c"
              "afcpu/rx/gen"
              "ifdsp/c6x/ops_gen.h"
              "ifdsp/c6x/ifdsp.pre"
              "decoded/AFCPU.seg.flat"
              "flake.nix"
              "nix"
              "flake.lock"
            ]
          );
      };

      # Cross binutils, one per CPU whose firmware is disassembled.  Only the
      # C6x objdump is needed to build (ifdsp/c6x/Makefile pre-decodes the DSP
      # firmware from its listing); the other two are for reading the code.
      binutils = pkgs: {
        c6x-binutils = pkgs.callPackage ./nix/cross-binutils.nix { target = "tic6x-elf"; };
        h8-binutils = pkgs.callPackage ./nix/cross-binutils.nix { target = "h8300-elf"; };
        rx-binutils = pkgs.callPackage ./nix/cross-binutils.nix { target = "rx-elf"; };
      };

      runtimePython = pkgs: pkgs.python3.withPackages (p: [ p.unicorn p.numpy p.pillow ]);

      mkSim = pkgs:
        let
          python = runtimePython pkgs;
          c6x = (binutils pkgs).c6x-binutils;
          runtimePath = lib.makeBinPath [ pkgs.dosfstools pkgs.mtools ];
        in
        pkgs.stdenv.mkDerivation {
          pname = "ftdx10-sim";
          version = "0.1";
          inherit src;

          # The same build as in the tree: the root Makefile, with
          # tic6x-elf-objdump found on PATH.
          nativeBuildInputs = [ python c6x pkgs.makeWrapper ];
          enableParallelBuilding = true;

          # The Python finds the libraries next to its modules and the firmware
          # relative to the tree's root, so install the tree as it is.
          installPhase = ''
            runHook preInstall
            share=$out/share/ftdx10-sim
            mkdir -p $share $out/bin
            rm -rf work/dis
            cp -r . $share/
            ${python}/bin/python3 -m compileall -q --invalidation-mode unchecked-hash $share

            wrap() {
              [ -e "$share/$2" ] || return 0
              makeWrapper ${python}/bin/python3 $out/bin/$1 \
                --add-flags "$share/$2" \
                --prefix PATH : ${runtimePath}
            }
            wrap ftdx10-cosim system/cosim.py
            wrap ftdx10-web system/web/server.py
            wrap ftdx10-backup tools/ftdx10_backup.py
            runHook postInstall
          '';

          meta.mainProgram = "ftdx10-web";
        };
    in
    {
      packages = forAllSystems (system: pkgs: binutils pkgs // rec {
        ftdx10-sim = mkSim pkgs;
        default = ftdx10-sim;
      });

      apps = forAllSystems (system: pkgs:
        let
          app = name: description: {
            type = "app";
            program = "${self.packages.${system}.default}/bin/${name}";
            meta = { inherit description; };
          };
        in
        rec {
          web = app "ftdx10-web" "Web front panel for the simulated radio";
          cosim = app "ftdx10-cosim" "Command-line run of the simulated radio";
          default = web;
        });

      # Everything needed to build, run, test and disassemble in the tree:
      # `nix develop -c make` builds the cores, and the three cross objdumps
      # (tic6x-elf-, h8300-elf-, rx-elf-) are on PATH.
      devShells = forAllSystems (system: pkgs: {
        default = pkgs.mkShell {
          packages = [
            pkgs.gcc
            pkgs.gnumake
            pkgs.dosfstools
            pkgs.mtools
            (pkgs.python3.withPackages (p: [ p.unicorn p.numpy p.pillow p.capstone ]))
          ] ++ builtins.attrValues (binutils pkgs);
        };
      });

      # A one-second boot (behavioural DSP, no audio-scope CPU): the display
      # and MAIN firmware start on the built cores and exchange link traffic.
      checks = forAllSystems (system: pkgs: {
        smoke = pkgs.runCommand "ftdx10-sim-smoke" { } ''
          export HOME=$TMPDIR
          cd $TMPDIR
          ${self.packages.${system}.default}/bin/ftdx10-cosim \
            --seconds 1 --dsp-stub --no-afcpu --screenshot lcd.png | tee log
          test -s lcd.png
          mkdir $out
          cp log lcd.png $out/
        '';
      });
    };
}
