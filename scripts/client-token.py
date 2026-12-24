#!/usr/bin/env python3
"""Mint one machine's Agent Wake token.

    scripts/client-token.py NAME            mint, print the token once
    scripts/client-token.py NAME --revoke   revoke every token with that name

The service stores only the token's hash. Needs operator access to the
project's D1 database through wrangler. To enroll a Mac without showing the
token, pipe the output straight into that machine's credential store.
"""

import hashlib
import re
import secrets
import subprocess
import sys
import time


def run(sql):
    subprocess.run(["wrangler", "d1", "execute", "agent-wake", "--remote", "--command", sql],
                   check=True, stdout=subprocess.DEVNULL)


def main():
    if len(sys.argv) not in (2, 3) or not re.fullmatch(r"[a-z0-9-]{1,40}", sys.argv[1]) \
            or sys.argv[2:] not in ([], ["--revoke"]):
        sys.exit(__doc__)
    name, now = sys.argv[1], int(time.time() * 1000)
    if sys.argv[2:]:
        return run(f"UPDATE clients SET revoked_at = {now} WHERE name = '{name}' AND revoked_at IS NULL")
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    run(f"INSERT INTO clients(token_hash, name, created_at) VALUES('{digest}', '{name}', {now})")
    print(token)


if __name__ == "__main__":
    main()
