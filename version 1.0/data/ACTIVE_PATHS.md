# Active Paths

Use these paths as the current runtime contract. Older dated logs may mention historical locations; those are not active storage targets unless current production code constants point to them.

## Runtime Evidence

- Pair JSONL: `data/camera-audio-pairs.jsonl`
- Pair archives: `data/pairArchives/camera-audio-pairs-*.jsonl`
- Raw production WAV: `data/rowData/*.wav`
- Filtered production WAV: `data/filteringData/*-filtered.wav`
- Transform manifest: `data/audio-transform-manifest.jsonl`
- Runtime task packages: `data/runtimeTasks/*.task`
- Training pair output: `data/trainingData/camera-audio-training-pairs.jsonl`
- Bounded live-test output: `data/testData/liveTests/**`
- Bounded face debug crop output: `data/testData/liveTests/faceDebugCrops/**`

Production transform/realtime source scans exclude old `live-camera-audio-test-*.wav` files from `data/rowData`. New bounded live-tests write under `data/testData/liveTests` and are processed only when that test path is passed explicitly. Face debug crops are test/debug evidence only; production defaults keep pixel crop storage disabled.

## Historical Names

These names may appear in older logs, but they are not the current active targets:

- `Camera/track data`
- `Audio/audio data`
- `Camera/Audio`

When code and dated logs disagree, prefer production code constants plus this file and `data/README.md`. `analyzer/verify_workspace_contracts.py` checks that the active path docs, storage policy, and exclusion rules stay connected.
