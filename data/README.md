# Camera Audio Data

This folder owns root-level camera/audio evidence, pretrained sample models, raw runtime data, runtime detector task packages, normalized training data, and audio WAV transform data.

## System Flow

```text
(camera, audio) input
-> (camera, audio) detector
-> data(camera-audio data, audio rowData)
-> (camera, audio) analyzer
   - audio: rowData -> Transform -> filteringData -> analyzer
   - detector feedback: analyzer -> runtimeTasks/*.task + detector JSON compatibility files
-> (camera, audio) detector feedback
```

## Responsibility

- Primary JSONL evidence: `data/camera-audio-pairs.jsonl`.
- Archived primary JSONL segments: `data/pairArchives/camera-audio-pairs-*.jsonl`.
- Pretrained/sample model assets: `data/SampleData/*.task`.
- Raw WAV recordings: `data/rowData/*.wav`.
- Runtime detector task packages: `data/runtimeTasks/*.task`.
- Normalized training pair output: `data/trainingData/camera-audio-training-pairs.jsonl`.
- Voice-enhanced WAV recordings: `data/filteringData/*-filtered.wav`.
- Transform manifest: `data/audio-transform-manifest.jsonl`.
- Bounded live-test output: `data/testData/liveTests/**`.

`Camera/track data` and `Audio/audio data` are no longer runtime storage folders. Camera and audio detector records are appended to the root pair file instead.

See `data/LOCAL_ONLY.md` before sharing, syncing, compressing, or publishing this workspace. Runtime JSONL, WAV, `.task`, training, archive, and `testData` artifacts are local-only evidence by default.
See `data/ACTIVE_PATHS.md` for the current path contract when older logs mention previous names such as `Camera/track data`, `Audio/audio data`, or `Camera/Audio`.

## Pair File Format

`camera-audio-pairs.jsonl` is append-friendly JSONL with two logical lines per camera/audio pair:

```jsonl
{"type":"camera_audio_pair_line","schema":"camera_audio_pair_line_v1","role":"track data","line_index":1,"record":{}}
{"type":"camera_audio_pair_line","schema":"camera_audio_pair_line_v1","role":"audio data","line_index":2,"record":{}}
```

Line 1 stores the camera `track_vector` record. Line 2 stores the matching or nearest audio `audio_vector` record. Both lines keep their own source metadata, session context, and monotonic timestamps so the analyzer can rebuild sync quality without separate source folders.

## `.task` Folder Contract

There are two different `.task` meanings in this project:

- `data/SampleData/face_landmarker.task`: external pretrained MediaPipe Face Landmarker model. The app only reads it.
- `data/runtimeTasks/camera-audio-detector-*.task`: runtime detector task packages created by the training pipeline. The app writes these during feedback learning.

The JSONL pair file stays JSONL because the analyzer needs append-friendly two-line camera/audio evidence. The `.task` package is the learned detector artifact, not the raw evidence log.

## Analyzer Use

The analyzer reads the same pair file, aligns camera/audio records by `timestamp_monotonic_ns`, reads `data/filteringData` WAV quality summaries after transform, writes detector feedback, and can rewrite normalized two-line pairs after training.

## WAV Transform Data

- `data/rowData`: original WAV recordings from camera overlay recording or standalone microphone recording.
- `data/filteringData`: voice-enhanced WAV files produced by `Transform/audio_voice_transform.py`.
- `data/audio-transform-manifest.jsonl`: JSONL metadata for successful WAV transforms.

The transform keeps raw WAV files unchanged and writes filtered copies separately.
Production transform/realtime scans exclude old `live-camera-audio-test-*.wav` files that may still exist in `data/rowData` from earlier runs. Bounded live-test WAV files belong under `data/testData/liveTests/rowData`.

## Live-Test Data

`CameraInterface.cmd live-test` writes bounded test artifacts under `data/testData/liveTests` by default. This keeps test WAV/JSONL/profile/task outputs separate from production `data/rowData`, `data/filteringData`, `data/camera-audio-pairs.jsonl`, and `data/runtimeTasks`.

Use the live-test output as disposable verification evidence. Production analyzer defaults do not read `data/testData`.

`data/testData/liveTests/last-live-test-result.json` stores the latest bounded live-test current-run evidence. It expires conceptually when camera/microphone device state, privacy permission, driver state, or selected device changes.

## Storage Policy

Run `CameraInterface.cmd storage-report` to inspect tracked local evidence size without deleting files. The default policy is preserve-local-evidence: automatic deletion is disabled, pair JSONL can rotate to `data/pairArchives`, and manual cleanup must be done only after reviewing `data/LOCAL_ONLY.md` and this active path contract.
