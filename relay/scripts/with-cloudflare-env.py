#!/usr/bin/env python3
"""Run a deployment command with credentials kept outside the repository."""
import os
from pathlib import Path
import stat
import sys

path = Path(os.environ.get(
    "FTMS56_CLOUDFLARE_ENV", str(Path.home() / ".config/ftms56/cloudflare.env")
)).expanduser()
if len(sys.argv) < 2:
    raise SystemExit("Usage: python3 scripts/with-cloudflare-env.py COMMAND [ARG ...]")
if not path.is_file():
    raise SystemExit(f"Create {path} with mode 600 first.")
if stat.S_IMODE(path.stat().st_mode) & 0o077:
    raise SystemExit(f"Restrict permissions first: chmod 600 {path}")
allowed = {"CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "INFRA_TEST_TOKEN", "COACH_REGISTRATION_TOKEN"}
env = os.environ.copy()
for line in path.read_text().splitlines():
    line = line.strip().removeprefix("export ")
    if not line or line.startswith("#"):
        continue
    key, separator, value = line.partition("=")
    key = key.strip()
    if not separator or key not in allowed:
        raise SystemExit("Invalid credential file entry; use documented KEY=value lines.")
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    if value:
        env[key] = value
env["WRANGLER_SEND_METRICS"] = "false"
os.execvpe(sys.argv[1], sys.argv[1:], env)
