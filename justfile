test:
    python3 -m unittest discover -s scripts
    sh tests/rex-session-start.sh
    sh tests/rex-title-stop.sh
    bun test pi

check:
    nix flake check

build:
    nix build
