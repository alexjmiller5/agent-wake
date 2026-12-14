test:
    python3 -m unittest discover -s scripts

check:
    nix flake check

build:
    nix build
