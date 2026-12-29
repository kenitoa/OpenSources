#!/usr/bin/env python3
"""Repository entry point for the installed runtime maintenance implementation."""
from pathlib import Path
import runpy
_impl = runpy.run_path(str(Path(__file__).resolve().parents[2] / "os/overlay/usr/local/libexec/dotger-maintenance"))
globals().update({k: v for k, v in _impl.items() if not k.startswith("__")})
if __name__ == "__main__": main()
