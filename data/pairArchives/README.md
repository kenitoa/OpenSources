# Pair Archives

This folder stores rotated runtime camera/audio JSONL evidence segments.

## Files

- `camera-audio-pairs-YYYYMMDD-HHMMSS.jsonl`: archived append-only pair evidence moved from `data/camera-audio-pairs.jsonl` when the active file grows past the configured size limit.

The active runtime writer continues appending to `data/camera-audio-pairs.jsonl`. Analyzer readers include both this archive folder and the active file, so old evidence remains visible after rotation.

The default rotation limit is 12 MiB. Set `CAMERA_INTERFACE_PAIR_JSONL_MAX_BYTES=0` to disable rotation, or set a larger byte value before launching the app.
