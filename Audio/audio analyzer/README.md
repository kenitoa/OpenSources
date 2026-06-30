# Audio Analyzer

This folder contains compatibility wrappers for the root `analyzer` flow. The active audio-profile analyzer reads `audio data` role lines from `data/camera-audio-pairs.jsonl`, summarizes confirmed speech vectors, and writes recommended detector settings back to `Audio/audio detector/audio_profile.json`.

## Responsibilities

- Forward old analyzer entrypoints to the root `analyzer` implementation.
- Summarize RMS, peak, dBFS, zero-crossing rate, duration, and clipping ratio.
- Count all audio vectors separately from confirmed speech vectors.
- Write `Audio/audio detector/audio_profile.json`.
- Keep audio profile logic separate from live microphone device control and from camera/motion sync orchestration.

## Run

Use the root unified analyzer launcher:

```cmd
CameraInterface.cmd analyze
```

Run verification:

```cmd
CameraInterface.cmd doctor
```

## Files

- `analyze_audio_data.py`: compatibility wrapper for `../../analyzer/audio_analysis.py`.
- `verify_audio_analyzer.py`: compatibility verification wrapper. The root verification is `../../analyzer/verify_audio_analysis.py`.

## Notes

- This folder does not open microphone devices.
- This folder does not record WAV files directly.
- `Mike inputer` remains responsible for live microphone input and WAV recording into `data/rowData`.
- `status=no_audio_vectors` means there are no saved audio vectors.
- `status=no_confirmed_speech_vectors` means overlay observations exist, but there is no confirmed speech data to learn thresholds from yet.

## Compatibility Note

This folder is kept for old paths only. New analyzer code and new analyzer verification live in the root `analyzer` folder.

`analyze_audio_data.py` is a compatibility delegate. It exposes `WRAPPER_MODE="compatibility_delegate"` and forwards the delegated symbols to `../../analyzer/audio_analysis.py`. Do not add new analyzer behavior here; add it to the root analyzer and extend this wrapper only if an old import path needs to keep working.
