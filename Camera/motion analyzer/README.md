# Motion Analyzer

This folder is now a compatibility wrapper. The motion-profile component has moved to `../../analyzer/motion_analysis.py` and is used by the root `analyzer` flow. It reads `track data` role lines from `data/camera-audio-pairs.jsonl`, learns basic person-shape thresholds, and writes detector defaults back to `Camera/motion detector/motion_profile.json`.

## V3 Learning

The analyzer reads only `track_vector_v3` records. Older v1-v2 and v4-v5 records are ignored so the current layered model is trained from its own output format.

The profile records:

- `record_count`: person records used for learning.
- `person_record_count`: same as `record_count`.
- `non_person_record_count`: v3 records labelled `non_person`.
- `total_track_vector_count`: all v3 track vector records read.
- `ignored_non_v3_count`: non-v3 track vectors skipped.
- `object_confidence` stats for person records.
- `person_aspect_ratio` and `person_height_ratio` stats for person records.
- `learning.profile_learning_rate`: how much usable v3 data exists for profile feedback.
- Layer coverage rates for v2_1, v2_2, and v3 face records.
- `sync_timestamp_rate`: how many vectors can be aligned with audio by monotonic clock.
- `semantic_cache_reuse_rate`: how often semantic layers were reused instead of recomputed.

## Output

Default output:

```cmd
Camera\motion detector\motion_profile.json
```

The analyzer keeps heavy runtime recommendations disabled: micro-motion, face detector, GPU assist, GPU person detector, v2_2 ONNX object detection, and v3 Face Landmarker are all false by default.

## Run

```cmd
CameraInterface.cmd analyze
```

During normal app use, `Camera/camera input/desktop_camera_app.py` runs the root `analyzer/analyze_camera_audio.py`, which calls this component and then records camera/audio sync quality.

## Verification

```cmd
python "Camera\motion analyzer\verify_motion_analyzer.py"
python "Camera\camera input\verify_profile_automation.py"
```

## Compatibility Note

This folder is kept for old paths only. New analyzer code and new analyzer verification live in the root `analyzer` folder.

`analyze_track_data.py` is a compatibility delegate. It exposes `WRAPPER_MODE="compatibility_delegate"` and forwards the delegated symbols to `../../analyzer/motion_analysis.py`. Do not add new analyzer behavior here; add it to the root analyzer and extend this wrapper only if an old import path needs to keep working.
