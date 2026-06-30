# Audio Detector

This folder owns audio detection logic for microphone PCM chunks. `Mike inputer` can open the microphone directly, and the camera interface passes raw PCM16 chunks here whenever the motion tracker overlay is enabled. This folder decides whether a chunk is speech-like audio and appends detector vectors to the root paired data file.

## Responsibilities

- Detect speech-like audio events from PCM16 chunks.
- Compute RMS, peak, dBFS, zero-crossing rate, and clipping ratio.
- Hold candidate chunks until speech is confirmed.
- Append confirmed `audio_vector` records as `audio data` lines in `data/camera-audio-pairs.jsonl`.
- When camera overlay context sets `record_all_chunks=true`, also write non-speech and pre-confirmation chunks as `overlay_observation` vectors.
- Preserve camera/motion session context when audio is collected during motion overlay tracking.
- Add second-level person-context labels for `speech` and tone proxy when audio is captured while the motion tracker overlay is enabled.
- Load analyzer recommendations from `audio_profile.json`, including filtered WAV readiness/quality fields from `data/filteringData`.
- Keep detection logic separate from live microphone device control.
- Provide detector outputs that can later be consumed by the root `analyzer`.

## Files

- `audio_core.py`: pure PCM16 analysis helpers.
- `audio_detector_feature.py`: stateful detector and paired JSONL writer.
- `audio_profile.json`: analyzer-written detector defaults.
- `verify_audio_detector.py`: non-GUI detector verification.

## Output

Confirmed vectors are appended to:

```text
data/camera-audio-pairs.jsonl
```

Each audio detector write uses:

```jsonl
{"type":"camera_audio_pair_line","schema":"camera_audio_pair_line_v1","role":"audio data","line_index":2,"record":{"type":"audio_vector"}}
```

Raw WAV recordings are stored separately under `data/rowData` by the live input layer.

## Record Meaning

`record_all_chunks=true` is only used by the camera motion-overlay capture mode. It means the detector records extra `overlay_observation` vectors for timing and environment evidence. Those records are not confirmed speech.

Analyzer and training outputs keep these counts separate:

- total audio vectors
- confirmed speech vectors
- overlay observation vectors

Do not treat a high total vector count as a high confirmed speech count.

## Notes

- This folder does not open microphone devices.
- This folder does not store raw WAV recordings.
- `Mike inputer` remains responsible for live microphone input and WAV recording.
- Live detection uses raw PCM16 microphone callback chunks. It does not read `data/filteringData`.
- Filtered WAV readiness is offline analyzer/review evidence only and does not replace live PCM detection.
- Tone labels are signal proxies based on RMS, peak, zero-crossing rate, and clipping. They are not language understanding or emotional tone classification.
- Each tone label stores `interpretation_contract.basis="rms_peak_zcr_signal_proxy"` and explicitly marks that it is not STT, semantic analysis, emotion analysis, speaker identity, or language understanding.
- `confirmed=false` overlay observations are retained as evidence but excluded from threshold learning by the analyzer.

## Sync Fields

Audio vectors store both wall-clock `timestamp` and monotonic `timestamp_monotonic_ns`. The camera app passes the audio callback timestamp into the detector, so audio lines and motion lines can be aligned without depending on wall-clock drift.

## Unified Analyzer Feedback

The root `analyzer/analyze_camera_audio.py` writes `camera_audio_feedback.json` here after checking camera/audio sync. This file is detector-facing learning feedback and keeps audio thresholds aligned with synchronized motion evidence.

## Learned Weight Model

`analyzer/training_pipeline.py` writes `audio_model_weights.json` here and the preferred runtime package under `data/runtimeTasks/camera-audio-detector-latest.task`. Runtime speech detection first tries the runtime task package, then falls back to `audio_model_weights.json`, profile recommendations, and finally the RMS/peak/ZCR baseline. The learned artifact is a bounded stdlib JSON logistic confidence adjustment, not a neural network, STT, language understanding, speaker identity, or emotion model. Filtered WAV readiness is written for analyzer/review feedback; it does not replace live PCM microphone detection.

