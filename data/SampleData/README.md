# Sample Data

This folder stores pretrained or externally provided sample model files.

## Files

- `face_landmarker.task`
  - Role: pretrained MediaPipe Face Landmarker model bundle.
  - Source: official MediaPipe model storage used by the Face Landmarker guide.
  - URL: https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task
  - SHA256: `64184E229B263107BC2B804C6625DB1341FF2BB731874B0BCC2FE6544E0BC9FF`

## Contract

- Keep pretrained/sample model assets here.
- Do not store app runtime recordings here.
- Runtime-created detector task packages belong in `data/runtimeTasks`.
- `face_landmarker.task` only makes the optional MediaPipe path possible. It does not activate MediaPipe by itself.
- Runtime activation still requires the Python `mediapipe` dependency, `v3_face_landmarker_enabled=true`, the configured model path, and latency verification.
