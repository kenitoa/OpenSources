# EFI source and licensing

Dotger builds modified systemd 257.13 EFI code. Upstream: <https://github.com/systemd/systemd/tree/v257.13>.
The source archive is pinned in `source.lock.json`; its SPDX notices, license texts and complete source are preserved in the prepared source directory. Dotger's transformation is in `scripts/secureboot/secureboot.py` and the generated unified diff is included in each build directory.

Upstream EFI files carry LGPL-2.1-or-later and other per-file SPDX identifiers. Ship the exact modified source, notices, applicable licenses and reproducible build instructions beside any distributed binary; do not assume the application repository's license replaces upstream terms. The archive's source notices are authoritative.

The initial profile directly uses firmware LoadImage authentication and preserves OEM PK/KEK/db/dbx. It does not use shim/MOK, auto-enroll firmware keys, modify authenticated variables or promise exclusive Dotger execution while other OEM db signers remain trusted.
