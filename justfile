test:
    python3 -m unittest discover -s scripts
    sh tests/rex-session-start.sh
    sh tests/rex-title-stop.sh
    bun test pi
    cd cloud && bun install --frozen-lockfile && bun run test

check:
    nix flake check
    cd cloud && bun run lint

fmt:
    cd cloud && bun run format

logs:
    cd cloud && bunx wrangler tail

# CI deploys cloud/ on every push to main; this is the fallback.
deploy:
    cd cloud && bun run test && bunx wrangler deploy

# --- project-specific ---

# Apply the service's schema changes with operator access, before pushing code that needs them.
migrate:
    cd cloud && wrangler d1 migrations apply agent-wake --remote

build:
    nix build
