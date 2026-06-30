# Camera Audio Analyzer

This folder owns the unified offline analyzer and lightweight training pipeline for camera motion and microphone audio.

It reads the root paired JSONL evidence, aligns vectors with `timestamp_monotonic_ns`, runs audio WAV quality analysis from `data/filteringData`, writes detector profiles, writes normalized two-line camera/audio training data, and can train compact detector weight artifacts for later runtime use.

## Architecture Flow

```text
(camera, audio) input
-> (camera, audio) detector
-> data(camera-audio-pairs.jsonl, rowData)
-> analyzer
   - camera: camera-audio-pairs track data -> motion analyzer -> motion detector feedback
   - audio: rowData -> Transform -> filteringData -> audio analyzer -> audio detector feedback
-> (camera, audio) detector
```

## Files

- `analyze_camera_audio.py`: unified execution entrypoint for camera motion and audio analysis.
- `motion_analysis.py`: integrated camera motion profile analysis moved from `Camera/motion analyzer`.
- `audio_analysis.py`: integrated audio profile analysis moved from `Audio/audio analyzer`; it summarizes filtered WAV quality from `data/filteringData` and writes `Transform/audio_transform_profile.json` for the next transform run.
- `paired_data_io.py`: shared reader/writer for `data/camera-audio-pairs.jsonl`.
- `training_pipeline.py`: synchronized camera/audio training pipeline that writes normalized training pairs and detector weight artifacts.
- `run_realtime_pipeline.py`: 5-minute realtime runner that transforms raw WAV first, then analyzes/trains only when saved paired JSONL or raw WAV content hashes changed, with forced shutdown processing.
- `verify_motion_analysis.py`: root verification for the integrated motion-profile component.
- `verify_audio_analysis.py`: root verification for the integrated audio-profile and filtered WAV component.
- `verify_camera_audio_analyzer.py`: integrated sync and feedback verification.
- `verify_training_pipeline.py`: training pipeline verification with synthetic synchronized data.
- `verify_realtime_pipeline.py`: verifies forced run, unchanged skip, content-hash reprocessing, legacy-source opt-in, transform-first processing, and paired data output.

## Responsibilities

- Run motion vector analysis and update `Camera/motion detector/motion_profile.json`.
- Run audio vector analysis and update `Audio/audio detector/audio_profile.json`.
- Read filtered WAV quality from `data/filteringData` into `Audio/audio detector/audio_profile.json` and `Transform/audio_transform_profile.json`.
- Read `timestamp_monotonic_ns` from both track vectors and audio vectors.
- Measure audio/motion sync quality with nearest timestamp offsets.
- Write `analyzer/camera_audio_profile.json`.
- Write detector feedback snapshots to `analyzer/detector_feedback.json`, `Camera/motion detector/camera_audio_feedback.json`, and `Audio/audio detector/camera_audio_feedback.json`.
- Read append-only runtime evidence from `data/camera-audio-pairs.jsonl` and archived segments under `data/pairArchives`.
- Write normalized training camera/audio records to `data/trainingData/camera-audio-training-pairs.jsonl` as two lines per pair: first `track data`, then `audio data`.
- Train compact JSON weight models for motion, audio, and sync checks.
- Record audio interpretation counts so total audio vectors, confirmed speech vectors, and overlay observation vectors are not confused.
- Record sync validation counts for `timestamp_monotonic_ns` and `session_id` eligibility before training.
- Record audio chunk reuse counts in `training_manifest.json` so one audio chunk matched to multiple motion tracks is visible instead of hidden.
- Record `artifact_version.artifact_run_id` in analyzer profiles, feedback, trained models, manifests, and runtime `.task` packages.
- Record `runtime_artifact_priority` and `model_interpretation_contract` in the training manifest, trained JSON weights, and runtime `.task` package so downstream readers know the priority is latest runtime task, JSON weight fallback, profile recommendations, then built-in baselines.
- Keep paired-data default path declarations single-source inside realtime/training scripts; the verifiers fail if duplicate `DEFAULT_PAIRED_DATA_PATH` assignments return.
- Record face precision and MediaPipe activation contracts in `motion_profile.json`.
- Record live-PCM vs filtered-WAV processing contracts in `audio_profile.json`.

## Run

Analyze and then train detector weights. This command runs WAV transform first, then analyzer, then training:

```cmd
CameraInterface.cmd analyze
```

Train only:

```cmd
CameraInterface.cmd train
```

Direct runs:

```cmd
python "Transform\audio_voice_transform.py"
python "analyzer\motion_analysis.py"
python "analyzer\audio_analysis.py"
python "analyzer\analyze_camera_audio.py"
python "analyzer\training_pipeline.py"
python "analyzer\run_realtime_pipeline.py" --force
```

## Verification

```cmd
python "analyzer\verify_motion_analysis.py"
python "analyzer\verify_audio_analysis.py"
python "analyzer\verify_camera_audio_analyzer.py"
python "analyzer\verify_training_pipeline.py"
python "analyzer\verify_realtime_pipeline.py"
```

## Training Output

The training pipeline writes:

- `data/trainingData/camera-audio-training-pairs.jsonl`
- `Camera/motion detector/motion_model_weights.json`
- `Audio/audio detector/audio_model_weights.json`
- `analyzer/training_artifacts/sync_model_weights.json`
- `analyzer/training_artifacts/training_manifest.json`
- `Transform/audio_transform_profile.json`
- `data/runtimeTasks/camera-audio-detector-*.task`

`data/camera-audio-pairs.jsonl` is the append-only runtime evidence log. It can rotate into `data/pairArchives/camera-audio-pairs-*.jsonl`; analyzer readers include both active and archived segments.

`data/trainingData/camera-audio-training-pairs.jsonl` is the rewritten normalized training dataset. The file does not use a header record. Each pair is stored as exactly two JSONL records: line 1 has `role="track data"` and line 2 has `role="audio data"`.

The weight files use a stdlib JSON logistic model with standardized features and an int8-quantized weight copy. This keeps runtime loading cheap and avoids adding a heavy training dependency. These artifacts are bounded confidence adjustments for the detector baselines; they are not neural networks, final person/object recognizers, STT, semantic analysis, speaker identity, or emotion models.

Runtime artifact priority is:

1. `data/runtimeTasks/camera-audio-detector-latest.task`
2. detector-specific JSON weight files
3. detector profile recommendations
4. built-in shape/signal baselines

## Audio And Sync Meaning

Audio profile output includes an `interpretation` block:

- `total_audio_vectors`
- `confirmed_speech_vectors`
- `overlay_observation_vectors`
- `threshold_learning_uses_confirmed_speech_only`
- `overlay_observations_are_not_confirmed_speech`

Training manifests include `sync_validation` for motion and audio records. A record is sync-eligible only when it has both `timestamp_monotonic_ns > 0` and a non-empty `session_id`.

Training manifests also include `pair_quality.audio_reuse`. Nearest-audio pairing can intentionally reuse the same audio chunk for more than one nearby motion track, but the manifest records the unique audio count, reuse count, max reuse, and reuse rate so downstream checks can reject or inspect over-reused chunks.

## Realtime Schedule

The desktop camera app runs `run_realtime_pipeline.py` every 300 seconds. The runner watches `data/camera-audio-pairs.jsonl`, `data/pairArchives/*.jsonl`, and production raw WAV files in `data/rowData`, skips work when the source content hash has not changed, transforms raw WAV into `data/filteringData` first, then writes analyzer/training results back to detector artifacts when data changed. Production scans ignore old `live-camera-audio-test-*.wav` files in `data/rowData`; bounded live-test data is processed only when `data/testData/liveTests` paths are passed explicitly. Analyzer feedback updates `Transform/audio_transform_profile.json`, so the next transform run can use gentler or safer filter settings.

When the app closes before the next 5-minute interval, it stops audio/camera writing first and then runs `run_realtime_pipeline.py --force --reason shutdown` so files created during the shorter session are still transformed, analyzed, and trained into detector artifacts.

## Notes

This folder does not open the camera, open the microphone, write raw WAV files, or draw UI. It learns only from saved JSONL evidence and filtered WAV quality evidence.

`storage_policy.py` reports tracked local evidence size and retention policy. It does not delete files. Use `CameraInterface.cmd storage-report` before long-running sessions or manual cleanup decisions.

## Legacy Compatibility

`Camera/motion analyzer/analyze_track_data.py` and `Audio/audio analyzer/analyze_audio_data.py` remain as compatibility wrappers. New analyzer functionality and verification should be added in this root `analyzer` folder.

`run_realtime_pipeline.py` does not include legacy `track-session-*.jsonl` and `audio-session-*.jsonl` directory scans by default. Use `--include-legacy-session-files` only when explicitly reprocessing legacy split files.


