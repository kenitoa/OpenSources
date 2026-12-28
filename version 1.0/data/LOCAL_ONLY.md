# Local-Only Runtime Evidence

The `data` folder contains local camera/audio evidence and generated detector artifacts.

Do not treat these files as portable source files:

- `data/camera-audio-pairs.jsonl`
- `data/audio-transform-manifest.jsonl`
- `data/pairArchives/*.jsonl`
- `data/rowData/*.wav`
- `data/filteringData/*.wav`
- `data/runtimeTasks/*.task`
- `data/trainingData/*.jsonl`
- `data/testData/**`

These files can contain local device behavior, microphone audio, camera motion, derived profiles, and test recordings. Review or remove them before sharing, compressing, syncing, or publishing this workspace.

Bounded live tests write to `data/testData/liveTests` by default so test recordings do not mix with production `rowData` and `filteringData`.
