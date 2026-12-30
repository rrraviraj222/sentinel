"""
Compile check — run as CI step.
Exits 1 if any .py file in src/ has a syntax error.

Usage:
    python scripts/compile_check.py
"""
import compileall
import sys

ok = compileall.compile_dir(
    "src",
    force=True,
    quiet=1,       # only print errors
    optimize=0,
)

if not ok:
    print("[compile_check] FAILED — syntax errors found in src/", file=sys.stderr)
    sys.exit(1)

print("[compile_check] OK — all files in src/ compiled successfully")
