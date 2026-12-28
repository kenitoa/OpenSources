# Audio Voice Transform

This folder owns offline WAV voice enhancement.

## Flow

```text
data/rowData/*.wav
-> Transform/audio_voice_transform.py
-> data/filteringData/*-filtered.wav
-> analyzer/audio_analysis.py
-> Transform/audio_transform_profile.json
-> next Transform/audio_voice_transform.py run
-> Audio/audio detector/audio_profile.json
```

`rowData` keeps the original WAV source. `filteringData` keeps the enhanced WAV result. The analyzer reads `filteringData` after transform and writes filtered WAV readiness/quality fields into the audio detector profile.

## Adaptive Profile

`audio_voice_transform.py` reads `Transform/audio_transform_profile.json` when it exists.

The analyzer writes this profile from filtered WAV quality stats so later transform runs can become less aggressive when voice sounds choppy or too quiet. The profile can tune:

- `high_pass_hz`
- `low_pass_hz`
- `noise_gate_attenuation`
- `noise_gate_threshold_scale`
- `target_peak`
- `max_gain`
- `smoothing_window`
- `soft_limiter`

The current adaptive baseline is intentionally gentler than the first fixed filter: it reduces noise-gate strength, lowers excessive gain, and can smooth short sample jumps so voice is less likely to sound cut off.

## What The Filter Does

The transform is stdlib-only and works on PCM16 WAV files written by the current microphone recorders.

Processing steps:

- Read the original WAV from `data/rowData`.
- Load adaptive settings from `Transform/audio_transform_profile.json` if present.
- Remove DC offset.
- Reduce low-frequency rumble with a high-pass filter.
- Reduce harsh high-frequency noise with a low-pass filter.
- Lightly attenuate very quiet samples with a configurable noise gate.
- Smooth short sample jumps when configured.
- Normalize peak level toward a speech-friendly target.
- Apply a soft limiter to avoid harsh clipping.
- Write the enhanced WAV into `data/filteringData`.
- Append transform metadata, applied filter values, and `transform_profile_snapshot` to `data/audio-transform-manifest.jsonl`.

Production runs skip old `live-camera-audio-test-*.wav` files if they are still present in `data/rowData`. Bounded live-test transform uses `data/testData/liveTests/rowData` only when that path is passed explicitly by `CameraInterface.cmd live-test --analyze-after`.

## Manifest Selection

`data/audio-transform-manifest.jsonl` is append-only. To avoid confusing old transform runs with the current result, code selects the latest record by:

- `source_path`
- `filtered_path`
- transform profile `mtime_ns`
- transform profile `sha256`

Each processed record stores `transform_profile_snapshot` so filtered WAV output can be compared with the exact adaptive profile that produced it.

## Run

```cmd
CameraInterface.cmd transform-audio
```

Direct run:

```cmd
python "Transform\audio_voice_transform.py"
```

Force reprocessing with the current adaptive profile:

```cmd
python "Transform\audio_voice_transform.py" --force
```

## Verification

```cmd
python "Transform\verify_audio_voice_transform.py"
```

`CameraInterface.cmd doctor` also runs this verification.

## Notes

This transform does not perform STT and does not understand spoken content. It prepares a clearer WAV signal so later speech recognition, analyzer quality checks, or human review has better input.
