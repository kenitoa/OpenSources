# Camera Input

This folder owns the local desktop camera interface. It opens the camera, displays frames, draws overlays, and connects camera frames to `motion detector`.
It also starts the camera-owned audio input path under `Audio` when the audio dependency is available.

## Run

Use the single root launcher:

```cmd
CameraInterface.cmd
```

Start with motion overlay enabled:

```cmd
CameraInterface.cmd motion
```

Install dependencies:

```cmd
CameraInterface.cmd install
```

Install or repair only the microphone dependency (`sounddevice`):

```cmd
CameraInterface.cmd install-audio
```

Run camera, motion, and audio verification:

```cmd
CameraInterface.cmd doctor
```

Show the Python executable and version that the launcher selected:

```cmd
CameraInterface.cmd python-info
```

Run the app in the current console when exit code visibility matters:

```cmd
CameraInterface.cmd run-foreground
```

Verify the live microphone device:

```cmd
CameraInterface.cmd audio-doctor
```

Run the unified camera/audio analyzer manually:

```cmd
CameraInterface.cmd analyze
```

The renewed layered motion model does not need GPU setup. It uses lightweight CPU/NumPy shape classification for the v1 person/non-person gate, then adds v2_1 body-part regions for person tracks, v3 face-detail regions when a v2_1 face region exists, and v2_2 object candidates for non-person tracks.

Dependency fallbacks are treated as reduced functionality, not full readiness. The app exposes `dependency_readiness_report()` so verifier output can distinguish missing OpenCV, missing NumPy motion tracking, missing `sounddevice`, and missing audio detector support.

## Responsibilities

- Open and close the selected camera.
- Display live camera frames.
- Save snapshots.
- Draw detector results over the camera frame.
- Append layered `track_vector_v3` records as `track data` lines in `data/camera-audio-pairs.jsonl` through `motion detector`.
- Monitor microphone input through `Audio/Mike inputer` helpers, excluding speaker loopback, stereo mix, sound mapper, and generic output/capture aliases. Device refresh is fast and starts from one selected built-in/default microphone; external microphones are added to the list only after a short live signal probe detects input.
- Show a live microphone visualizer in the camera panel so the user can see whether the selected input is active, how loud it is, the current peak, and whether WAV recording is running.
- When the motion tracker overlay is on, open the selected built-in/default microphone stream, automatically start WAV recording, keep a lightweight external-microphone probe in the background, and pass microphone chunks to `Audio/audio detector` so confirmed audio vectors are appended as `audio data` lines in `data/camera-audio-pairs.jsonl`.
- Run the unified `analyzer` flow so camera motion and audio detector profiles improve from the same saved-data pass and their monotonic timestamp sync quality is tracked.

## Motion Overlay

The overlay uses `motion detector/motion_tracker_feature.py`. The active runtime is the lightweight `motion_v1_v2_v3_layered_presence` model: it detects moving regions, keeps short track IDs, labels each region as `person` or `non_person` from v1 shape features, then adds `v2_1_body_parts` only for person tracks, `v3_face_parts` only when v2_1 includes a face region, or `v2_2_object` only for non-person tracks. GPU assist, ONNX/HOG object detection, Face Landmarker, expression labels, gesture labels, and internal micro-motion are not used in the default path. The camera UI exposes only the primary motion sensitivity controls; analyzer-derived v3 thresholds are loaded from `motion detector/motion_profile.json` when the app starts, the tracker is reset, or a stable analyzer profile update is detected.

When this overlay is checked, the app treats the checkbox itself as the audio recording switch: it keeps the selected built-in/default microphone connected first, starts WAV recording automatically, probes hidden external microphone candidates without blocking the UI, streams microphone chunks into the active `camera-audio-*.wav` file through a background writer, and sends microphone chunks to `Audio/audio detector` when the detector is available. This WAV recording path does not depend on the motion tracker being ready. The camera context sets `record_all_chunks=true`, so silence and confirming speech are saved as overlay observation vectors, while confirmed speech is still marked separately. While the overlay remains enabled, a watchdog reconnects the microphone if the stream disappears or callbacks stop. When the overlay is off, auto-started WAV recording is stopped and saved, and detector JSONL does not accumulate.

Camera and audio detector JSONL records now share `data/camera-audio-pairs.jsonl`. Runtime writes are append-only role lines, and the analyzer can normalize them into two-line camera/audio pairs after sync matching.

Motion/audio sync uses monotonic timestamps: motion vectors store the processed-frame `timestamp_monotonic_ns`, and audio vectors store the microphone callback `timestamp_monotonic_ns`.

## Audio Capture Contract

The camera app owns the `camera_motion_overlay_audio` capture mode. Its recording switch is the motion overlay checkbox, not the standalone Mike Inputer record button. The code contract is exposed by `camera_audio_capture_contract()`.

- WAV output: `data/rowData`.
- Detector output: `data/camera-audio-pairs.jsonl`.
- Detector context: `collection_mode="motion_overlay"`.
- Overlay context sets `record_all_chunks=true`, so confirmed speech and non-confirmed overlay observations are both recorded with different meanings.
- Standalone Mike Inputer detector defaults do not control this camera overlay path.

## Microphone Visual Check

The audio panel includes a compact live waveform, level bar, peak marker, and status dot.

- `MIC` with a green dot means the microphone stream is open and monitoring. Use `Auto-find active microphone` to run a non-blocking external microphone signal probe; the current microphone stays connected, and an external microphone is added to the list only when live input is detected.
- `REC` with a red dot means WAV recording is currently collecting microphone chunks. The waveform line is auto-amplified for visibility, so quiet voice movement should still be visible even when the numeric level is low.
- `OFF` means no microphone stream is open.
- The green bar follows RMS level and the amber marker follows peak level, so speaking near the microphone should visibly move both.
- If `REC` stays visible but the level never moves, the app has a recording stream but Windows or hardware may still be muting the input. The app can reconnect and reselect devices, but it cannot bypass Windows privacy permission or a physical mute.

## Device And Queue Verification

Device indexes are treated as current-PC handles, not stable identities. The code exposes `device_selection_contract()` and records the selected microphone label through `audio_device_selection_snapshot()`. A configured audio index is used only when it still appears in the filtered microphone candidate list, and `live-test` reports the selected basis, requested index, candidate count, and whether the requested index was honored.

The camera audio path also exposes `audio_async_contract()` and `audio_recording_queue_contract()`. The callback uses bounded queues and increments drop counters instead of blocking. Recording shutdown produces an `audio_recording_stop_summary_v1` snapshot with queued chunks, queued bytes, dropped chunks, remaining queue size, writer-thread liveness, expected WAV frames, actual WAV frames, and `flush_complete`.

## Auto Profile Feedback

While the app is running, it periodically runs `analyzer/analyze_camera_audio.py` in a background thread. That unified analyzer updates `motion detector/motion_profile.json`, `Audio/audio detector/audio_profile.json`, and `analyzer/camera_audio_profile.json`, then the app watches `motion detector/motion_profile.json` for stable motion-setting reloads.

The app reloads `MotionSettings` after the profile is stable and the minimum reload gap has passed. After that, any one of the acceptance gates can allow the reload:

- The profile file changed and stayed unchanged for the stable window.
- The previous accepted profile reload is not too recent.
- The analyzer recommendations actually changed.
- Enough new person records were added since the last accepted profile.
- The recommendation change is large enough to matter even when new data is sparse.
- A low-data profile has been held longer than the maximum hold window.

Default controls:

- `CAMERA_INTERFACE_AUTO_ANALYZE`, default `true`.
- `CAMERA_INTERFACE_ANALYZE_INTERVAL_SECONDS`, default `300` and minimum `300`.
- `CAMERA_INTERFACE_ANALYZE_TIMEOUT_SECONDS`, default `120`.
- `CAMERA_INTERFACE_PROFILE_STABLE_SECONDS`, default `3`.
- `CAMERA_INTERFACE_PROFILE_RELOAD_MIN_SECONDS`, default `30`.
- `CAMERA_INTERFACE_PROFILE_MIN_RECORD_DELTA`, default `24`.
- `CAMERA_INTERFACE_PROFILE_MEANINGFUL_CHANGE_RATIO`, default `0.10`.
- `CAMERA_INTERFACE_PROFILE_LOW_DATA_MAX_HOLD_SECONDS`, default `120`.
- Paired detector JSONL output is stored in `data/camera-audio-pairs.jsonl`.
- Raw WAV recordings are stored in `data/rowData` and filtered WAV files are stored in `data/filteringData`.

## Notes

- This folder does not implement motion detection logic.
- This folder does not analyze saved paired data.
- The app uses exactly one configured camera index. Set `CAMERA_INTERFACE_CAMERA_INDEX` before launch when the active camera is not index `0`.
- Camera capture is tuned for external-camera sync by default: `640x480`, `30fps`, capture buffer size `1`, and a frame loop matched to the target FPS.
- Set `CAMERA_INTERFACE_TARGET_FPS`, `CAMERA_INTERFACE_FRAME_WIDTH`, `CAMERA_INTERFACE_FRAME_HEIGHT`, `CAMERA_INTERFACE_BUFFER_SIZE`, or `CAMERA_INTERFACE_DRAIN_FRAMES` before launch when a specific external camera needs different sync settings.
- Set `CAMERA_INTERFACE_AUTO_ANALYZE=0` before launch to disable automatic analyzer runs.
- Audio settings can use either the camera-scoped names (`CAMERA_INTERFACE_AUDIO_DEVICE_INDEX`, `CAMERA_INTERFACE_AUDIO_SAMPLE_RATE`, `CAMERA_INTERFACE_AUDIO_CHANNELS`, `CAMERA_INTERFACE_AUDIO_BLOCK_SIZE`) or the legacy standalone names (`AUDIO_INTERFACE_DEVICE_INDEX`, `AUDIO_INTERFACE_SAMPLE_RATE`, `AUDIO_INTERFACE_CHANNELS`, `AUDIO_INTERFACE_BLOCK_SIZE`). A configured audio device index is used only when it is still in the filtered microphone candidate list; opening the stream validates whether it can record with the current settings.
- OpenCV native backend warnings are suppressed during camera probing and initial reads so the launcher stays readable.
- `install` installs the normal CPU OpenCV package.
- `install` also installs the audio input dependency from `Audio/Mike inputer/requirements.txt` and verifies that `sounddevice` can be imported.
- `install-audio` installs only the audio input dependency and verifies that `sounddevice` can be imported.
- `install-gpu` installs `onnxruntime-directml` first.
- `prepare-gpu-wheel` is only for the advanced CUDA OpenCV path.
- If GPU preparation or installation fails, `install-gpu` restores the CPU OpenCV fallback so the app still runs.
- The advanced CUDA OpenCV uninstall/install step is blocked unless `CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL=1` is set. Record `CameraInterface.cmd python-info` and current package state before opting in.
- GPU/ONNX paths are not the default runtime. A GPU claim requires explicit settings plus `CameraInterface.cmd gpu-doctor`; normal camera launch remains CPU-light even when `person_detector.onnx` exists.

## 5-minute realtime analyzer

The desktop app keeps the existing input -> detector -> data -> analyzer -> detector flow. During runtime it schedules the root analyzer realtime runner every 300 seconds. If the app is closed before the next interval, shutdown forces one final analyzer/training run after audio and camera writers stop, so short sessions under 5 minutes are still processed.



## Live Camera/Audio Test

Use this command to run an actual bounded camera and microphone capture through the same detector/data/analyzer path:

```cmd
CameraInterface.cmd live-test --duration 60 --analyze-after
```

By default the command writes bounded test artifacts under `data/testData/liveTests`, not production `data/rowData` or `data/camera-audio-pairs.jsonl`.
Pass `--production-data` only when the test recording should intentionally enter production paths: raw WAV files in `data/rowData`, filtered WAV files in `data/filteringData`, and paired camera/audio JSONL records in `data/camera-audio-pairs.jsonl`.
The result line also reports `audio_callback_chunks`, `audio_expected_chunks`, `audio_queue_limit`, `audio_queue_remaining`, `audio_drain_complete`, and `audio_overflows`; those fields are the required live evidence for queue drop and final-drain checks after audio changes.
Each bounded test also writes `data/testData/liveTests/last-live-test-result.json`. Treat this as current-run evidence only: it proves the camera, microphone, queue drain, and analyzer path for that run, but it does not prove future device permission state or long-running GUI feel. GUI timing or user-experience changes still need `CameraInterface.cmd run-foreground`, a fresh live-test, or direct observation.
