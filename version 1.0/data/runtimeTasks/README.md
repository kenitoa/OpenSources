# Runtime Tasks

This folder stores app-created detector task packages.

## Files

- `camera-audio-detector-*.task`: timestamped runtime detector package created by `analyzer/training_pipeline.py`.
- `camera-audio-detector-latest.task`: latest runtime detector package used first by the motion and audio detectors.

These `.task` files are not pretrained MediaPipe models. Pretrained/sample model files belong in `data/SampleData`.

Runtime detectors use `camera-audio-detector-latest.task` first. If it is missing or invalid, they fall back to detector-specific JSON weight files, then profile recommendations, then the built-in shape/signal baselines.

The packaged models are bounded stdlib JSON logistic weight adjustments. They are not neural networks, MediaPipe model bundles, STT, semantic analysis, emotion analysis, speaker identity, or final person/object recognizers.

Raw WAV recordings do not belong here. They stay in `data/rowData`.
