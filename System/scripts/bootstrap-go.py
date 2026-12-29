"""Install only the pinned project-local Go toolchain; verify before extraction."""
from pathlib import Path
import hashlib
import json
import shutil
import sys
import urllib.request
import zipfile

root = Path(__file__).resolve().parent.parent
spec = json.loads((root / "tools/go-toolchain.json").read_text(encoding="utf-8"))
tools = root / ".tools"
tools.mkdir(exist_ok=True)
archive = tools / (spec["version"] + ".windows-amd64.zip")
if not archive.exists() or archive.stat().st_size != spec["bytes"]:
    partial = archive.with_suffix(".download")
    with urllib.request.urlopen(spec["url"], timeout=90) as response, partial.open("wb") as output:
        shutil.copyfileobj(response, output, length=1024 * 1024)
    if partial.stat().st_size != spec["bytes"]:
        raise SystemExit("Go archive size mismatch; partial download preserved.")
    if hashlib.sha256(partial.read_bytes()).hexdigest() != spec["sha256"]:
        raise SystemExit("Go archive checksum mismatch; nothing extracted.")
    partial.replace(archive)
if hashlib.sha256(archive.read_bytes()).hexdigest() != spec["sha256"]:
    raise SystemExit("Go archive checksum mismatch; nothing extracted.")
if (tools / "go").exists():
    raise SystemExit("Existing Go directory preserved. Inspect it before retrying.")
with zipfile.ZipFile(archive) as package:
    for entry in package.infolist():
        target = (tools / entry.filename).resolve()
        if not target.is_relative_to(tools.resolve()):
            raise SystemExit("Unsafe archive member.")
    package.extractall(tools)
print("Pinned Go archive verified and extracted to .tools/go")
