# Motion Detector

This folder owns the lightweight layered motion model used by `camera input`.

The active runtime model is `motion_v1_v2_v3_layered_presence`. It keeps the renewed v1 gate small: detect moving regions, track them, and decide whether each region is `person` or `non_person`. After that gate, it adds only the matching higher layer:

- `v2_1_body_parts`: added only when v1 says `person`.
- `v2_2_object`: added only when v1 says `non_person`.
- `v3_face_parts`: added only when `v2_1_body_parts` contains a `face` region.
- `v3_face_micro_changes`: added only for person tracks with v3 face regions, using lightweight frame differences inside face sub-regions.

## Responsibilities

- `motion_core.py`: frame differencing, motion masks, regions, centroids, and sampled motion points.
- `motion_tracker_feature.py`: v1 person/non-person gate, v2_1 body-part regions, v2_2 non-person object candidates, v3 face-detail regions, optional face refinement, overlay data, and `track_vector_v3` records.
- `motion_profile.json`: analyzer-generated v3 defaults for the next detector run.
- `verify_motion_core.py`: focused verification for motion math, v1 classification, v2/v3 layer branching, face refinement metadata, and JSONL output.

## Flow

1. Resize each frame to `320x180` process coordinates.
2. Compare the current frame with the blended previous frame.
3. Split changed pixels into motion regions.
4. Track regions by centroid distance and box IoU.
5. Run v1 shape classification: `person` or `non_person`.
6. If v1 is `person`, add estimated `v2_1_body_parts` boxes including `face`.
7. If `v2_1_body_parts.parts.face` exists, add `v3_face_parts` for forehead, eyebrows, eyes, irises, nose, cheeks, mouth, lips, ears, chin, and jaw.
8. Refine `v3_face_parts` when allowed by the optimization budget: OpenCV Haar face/eye ROI is enabled by default; MediaPipe Face Landmarker is optional and only runs when explicitly enabled with a model file.
9. If a previous frame is available, add `v3_face_micro_changes` by checking bounded frame differences inside key face sub-regions. Each micro-change record stores the face-part source and precision.
10. If v1 is `non_person`, add `v2_2_object` with a lightweight COCO-style candidate.
11. Save `track_vector_v3` records.

## Accuracy Contract

`v2_1_body_parts` is still an estimated proportional map from the person box. It does not claim true pose landmarks.

`v3_face_parts` now has three precision levels:

- `estimated_proportional_roi`: fallback face map from the v2_1 face box.
- `actual_face_eye_roi`: OpenCV Haar face/eye ROI refinement inside the person face search area. The runtime now tries multiple OpenCV frontal/profile face cascades and multiple eye cascades. When two eyes are detected, their centers also anchor tighter iris, nose, and mouth boxes.
- `actual_landmark_points`: optional MediaPipe Face Landmarker conversion from real face landmarks.

The default runtime uses the bounded OpenCV refinement path because it is local and CPU-light. The MediaPipe Face Landmarker path stays off by default (`v3_face_landmarker_enabled=false`) so camera/audio sync does not regain the lag problem. The default model path is `data/SampleData/face_landmarker.task`. To execute the MediaPipe path, install MediaPipe separately and set `v3_face_landmarker_enabled=true`; `CAMERA_INTERFACE_FACE_LANDMARKER_MODEL` can still override the path.

`v2_2_object` is a CPU-light shape-prior candidate. It does not claim final object recognition unless a real object detector is explicitly enabled and verified. `v2_2_onnx_enabled` stays false by default. Saved `primary_label` records include `final_detector_backed=false` and `requires_detector_for_final_label=true` so `person_detector.onnx` file presence is not confused with active object/person recognition.

The v1 person/non-person gate is environment-dependent shape evidence. It should be treated as a local motion-region gate, not identity recognition, final person detection, or a portable detector result. Each vector stores this in `person_classification.interpretation_contract`.

`v3_face_micro_changes` is bounded ROI frame-difference evidence inside face sub-regions. It is not subtle-expression recognition, emotion analysis, or gaze tracking. Each micro-change block stores an `interpretation_contract` with those limits.

Optional face debug crops are bounded pixel evidence for uncertain face ROI cases. Production defaults keep `face_debug_crop_enabled=false`; bounded live-tests enable it and write small processed-frame crops under `data/testData/liveTests/faceDebugCrops`. The vector JSONL stores only crop paths, reasons, and metadata, not image bytes or full frames.

The motion analyzer writes `face_precision` and `mediapipe_face_landmarker` blocks into `motion_profile.json`. Reports and UI should use those fields with each face result: `precision` explains whether the region is estimated, Haar-refined, or real landmark based, `actual_face_detection` says whether a detector actually saw a face, and `debug_crop_count` shows how many uncertain ROI cases have bounded pixel evidence. The sample `face_landmarker.task` file alone is not runtime activation.

## Runtime Optimization

The default path stays CPU-light:

- `motion_point_sample_interval=14` reduces overlay point sampling cost.
- `max_motion_points=72` caps per-frame point storage.
- `max_motion_regions=4` keeps region splitting bounded.
- `semantic_cache_iou_threshold=0.92` reuses v2_1/v2_2/v3 semantic layers when the same track box barely moves.
- `face_refinement_interval_frames=3` refreshes face refinement at a bounded per-track interval.
- `face_refinement_max_per_frame=3` caps OpenCV face/eye refinement per frame.
- `face_detail_eye_anchor_enabled=true` uses a detected Haar eye pair to tighten iris, nose, and mouth ROI geometry without claiming MediaPipe landmark accuracy.
- `face_debug_crop_enabled=false` keeps pixel crop storage off in production. Bounded live-tests override this to capture uncertain face ROI evidence with `face_debug_crop_max_per_session=200`.
- If the local person-face ROI fails, Haar detection searches the full `320x180` process frame once with frontal/profile cascades and chooses the face nearest the tracked upper-body target.
- `v3_face_landmarker_interval_frames=15` caps optional MediaPipe landmark refreshes when that path is enabled.
- Each vector stores `timestamp_monotonic_ns` and a `sync` block so audio vectors can be aligned by the same monotonic clock.

Timestamps are captured before optional face refinement. This keeps camera/audio pairing stable even when a refinement step is skipped, delayed, or falls back to estimated regions.

## Track Vector Fields

Each saved v3 track includes:

- `schema`: always `track_vector_v3`.
- `model_version`: `motion_v1_v2_v3_layered_presence`.
- `model_layers`: `v1_person_presence`, `v2_1_body_parts`, `v2_2_object`, `v3_face_parts`.
- `object_label`: `person` or `non_person`.
- `object_confidence`: v1 shape confidence.
- `primary_label`: first-level label mirroring `object_label`; it records that the default label is not detector-backed and still requires a real detector for a final object/person label.
- `person_classification`: v1 shape features and thresholds.
- `runtime_artifact_contract`: records runtime priority and selected source: `data/runtimeTasks/camera-audio-detector-latest.task`, JSON weights, profile recommendations, then built-in shape baseline.
- `model_interpretation_contract`: records that the learned weight artifact is a bounded stdlib JSON logistic confidence adjustment, not a neural network or final recognizer.
- `v2_1_body_parts`: present only on person vectors.
- `v3_face_parts`: present only when a person vector has a v2_1 `face` part. It contains `source`, `precision`, `actual_face_detection`, and optional `v3_face_refinement` metadata.
- `v3_face_parts.debug_crop`: optional, present only when bounded debug crop storage is enabled and the face ROI is uncertain. It stores crop paths and reasons, not pixel bytes.
- `v3_face_micro_changes`: present only when face micro-change evidence is available for a person track. It includes `face_part_source`, `face_part_precision`, and `actual_face_detection`.
- `v2_2_object`: present only on non-person vectors.
- `centroid`, `normalized_centroid`, `delta`, `velocity`, and `displacement_from_start`.
- `bounds`, `changed_pixels`, `motion_ratio`, `motion_point_count`, and `hits`.
- `optimization`: semantic cache state and bounded sampling settings.
- `timestamp_monotonic_ns` and `sync`: monotonic-clock fields for audio/motion alignment.
- `compute_source.model`: `motion_v1_shape`.

## Profile Feedback

`motion analyzer` reads only `track_vector_v3` records and writes `motion_profile.json`. The profile tunes basic motion and person-shape thresholds, keeps v2_1/v2_2/v3 estimate layers enabled, records face-refinement success rates, and keeps heavy runtime options disabled unless explicitly configured:

- `micro_motion_enabled=false`
- `micro_face_enabled=true`
- `face_refinement_enabled=true`
- `face_refinement_interval_frames=3`
- `face_refinement_max_per_frame=3`
- `face_detail_eye_anchor_enabled=true`
- `face_debug_crop_enabled=false`
- `face_debug_crop_max_per_session=200`
- `face_detector_enabled=false`
- `gpu_assist_enabled=false`
- `gpu_person_detector_enabled=false`
- `v2_1_body_parts_enabled=true`
- `v2_2_object_enabled=true`
- `v2_2_onnx_enabled=false`
- `v3_face_parts_enabled=true`
- `v3_face_landmarker_enabled=false`
- `v3_face_landmarker_interval_frames=15`
- `motion_point_sample_interval=14`
- `max_motion_points=72`
- `max_motion_regions=4`
- `semantic_cache_iou_threshold=0.92`

## Verification

```cmd
python "Camera\motion detector\verify_motion_core.py"
```

## Unified Analyzer Feedback

The root `analyzer/analyze_camera_audio.py` writes `camera_audio_feedback.json` here after checking camera/audio sync. This file is detector-facing learning feedback and keeps the current motion profile recommendations aligned with synchronized audio evidence.

## Learned Weight Model

`analyzer/training_pipeline.py` writes compatibility JSON weights here and also writes the active runtime detector package to `data/runtimeTasks/camera-audio-detector-*.task`. Runtime motion classification first tries `data/runtimeTasks/camera-audio-detector-latest.task`, then falls back to `motion_model_weights.json`, profile recommendations, and finally the built-in shape baseline. The existing shape rule remains the stable baseline and the learned model is only a bounded stdlib JSON logistic confidence adjustment, not a neural network or final person/object recognizer.

## Research Basis

- MediaPipe Face Landmarker Python guide: https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker/python
- OpenCV CascadeClassifier `detectMultiScale`: https://docs.opencv.org/4.x/d1/de5/classcv_1_1CascadeClassifier.html


## Task File Separation

- `data/SampleData/face_landmarker.task`: pretrained MediaPipe Face Landmarker model. This file is read-only sample/model input.
- `data/runtimeTasks/camera-audio-detector-*.task`: app-created runtime detector packages from the analyzer/training feedback loop.

Do not mix these folders. Sample pretrained model files stay in `SampleData`; files created while the app runs stay in `runtimeTasks`; raw WAV recordings stay in `rowData`.
