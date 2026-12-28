import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from motion_core import MotionRegion, analyze_motion, blend_frames, cv2 as motion_cv2
from motion_tracker_feature import (
    MotionSettings,
    MotionTrackerFeature,
    TRACK_VECTOR_SCHEMA,
    apply_eye_anchored_face_detail,
    build_face_parts_from_face_bounds,
    build_face_parts_from_landmark_points,
    classify_expression_label,
    load_model_from_detector_task,
)


previous = np.full((4, 4), 10, dtype=np.uint8)
changed = previous.copy()
changed[1:3, 1:3] = 90

stable = analyze_motion(previous, previous, pixel_threshold=20, min_motion_ratio=0.1)
assert stable.motion_detected is False
assert stable.changed_pixels == 0
assert stable.motion_points == []
assert stable.regions == []

detected = analyze_motion(
    previous,
    changed,
    pixel_threshold=20,
    min_motion_ratio=0.1,
    point_sample_interval=1,
    max_motion_points=10,
    min_region_pixels=1,
    blur_kernel_size=0,
    morphology_open_iterations=0,
    morphology_close_iterations=0,
    dilate_iterations=0,
)
assert detected.motion_detected is True
assert detected.changed_pixels == 4
assert detected.total_pixels == 16
assert detected.centroid == (1.5, 1.5)
assert detected.motion_points == [(1, 1), (2, 1), (1, 2), (2, 2)]
assert len(detected.regions) == 1
assert detected.regions[0].changed_pixels == 4
assert detected.regions[0].bounds == (1, 1, 2, 2)
assert detected.regions[0].centroid == (1.5, 1.5)

ignored = analyze_motion(
    previous,
    changed,
    pixel_threshold=20,
    min_motion_ratio=0.5,
    blur_kernel_size=0,
    morphology_open_iterations=0,
    morphology_close_iterations=0,
    dilate_iterations=0,
)
assert ignored.motion_detected is False
assert ignored.changed_pixels == 4

face_bounds = (80, 30, 90, 105)
synthetic_face = build_face_parts_from_face_bounds(
    face_bounds,
    base_confidence=0.74,
    source="test_face_box",
    precision="actual_face_eye_roi",
    actual_face_detection=True,
)
eye_refined_face = apply_eye_anchored_face_detail(
    synthetic_face,
    face_bounds,
    [(102, 62, 16, 10), (136, 63, 16, 10)],
)
assert eye_refined_face["detail_refinement"]["source"] == "opencv_haar_eye_pair_geometry"
assert eye_refined_face["detail_refinement"]["final_label"] == "geometry_refinement_not_landmark"
assert eye_refined_face["parts"]["left_iris"]["width"] < eye_refined_face["parts"]["left_eye"]["width"]
assert eye_refined_face["parts"]["right_iris"]["width"] < eye_refined_face["parts"]["right_eye"]["width"]
assert eye_refined_face["parts"]["nose_tip"]["x"] >= 0
assert eye_refined_face["parts"]["mouth"]["width"] >= eye_refined_face["parts"]["nose_tip"]["width"]

split_previous = np.full((8, 8), 10, dtype=np.uint8)
two_regions = split_previous.copy()
two_regions[1:3, 1:3] = 90
two_regions[5:7, 5:7] = 90
split = analyze_motion(
    split_previous,
    two_regions,
    pixel_threshold=20,
    min_motion_ratio=0.01,
    point_sample_interval=1,
    min_region_pixels=1,
    blur_kernel_size=0,
    morphology_open_iterations=0,
    morphology_close_iterations=0,
    dilate_iterations=0,
)
assert split.motion_detected is True
if motion_cv2 is None:
    assert len(split.regions) == 1
else:
    assert len(split.regions) == 2
    assert {region.centroid for region in split.regions} == {(1.5, 1.5), (5.5, 5.5)}

blended = blend_frames(previous, changed, 0.5)
assert int(blended[1, 1]) == 50

first_frame = np.full((180, 320, 3), 10, dtype=np.uint8)
person_frame = first_frame.copy()
person_frame[55:165, 145:185] = 220
non_person_frame = first_frame.copy()
non_person_frame[120:145, 35:150] = 220
settings = MotionSettings(
    min_motion_ratio=0.001,
    min_region_pixels=8,
    blur_kernel_size=0,
    morphology_open_iterations=0,
    morphology_close_iterations=0,
    dilate_iterations=0,
    confirmation_frames=1,
)

with TemporaryDirectory() as track_data_dir:
    tracker = MotionTrackerFeature(paired_data_path=Path(track_data_dir) / "camera-audio-pairs.jsonl")
    first_overlay = tracker.process_frame(first_frame, settings)
    second_overlay = tracker.process_frame(person_frame, settings)
    assert first_overlay.state_text == "stable"
    assert second_overlay.state_text == "tracking"
    assert len(second_overlay.tracks) == 1
    assert second_overlay.tracks[0].object_label == "person"
    assert second_overlay.tracks[0].object_confidence >= settings.person_min_confidence
    assert second_overlay.tracks[0].vector["schema"] == TRACK_VECTOR_SCHEMA == "track_vector_v3"
    assert second_overlay.tracks[0].vector["session_id"] == tracker.session_id
    assert second_overlay.tracks[0].vector["primary_label"]["name"] == "person"
    assert second_overlay.tracks[0].vector["primary_label"]["final_detector_backed"] is False
    assert second_overlay.tracks[0].vector["primary_label"]["requires_detector_for_final_label"] is True
    assert second_overlay.tracks[0].vector["primary_label"]["environment_dependent_shape_gate"] is True
    assert second_overlay.tracks[0].vector["runtime_artifact_contract"]["priority"][0] == "data/runtimeTasks/camera-audio-detector-latest.task"
    assert second_overlay.tracks[0].vector["runtime_artifact_contract"]["selected_source"] in {"runtime_task_package", "json_weight_model", "shape_baseline_only"}
    assert second_overlay.tracks[0].vector["model_interpretation_contract"]["role"] == "bounded_confidence_adjustment"
    assert second_overlay.tracks[0].vector["model_interpretation_contract"]["not_neural_network"] is True
    assert second_overlay.tracks[0].vector["person_classification"]["source"] == "motion_v1_shape"
    assert second_overlay.tracks[0].vector["person_classification"]["interpretation_contract"]["environment_dependent"] is True
    assert second_overlay.tracks[0].vector["person_classification"]["interpretation_contract"]["not_detector_backed_final_label"] is True
    assert second_overlay.tracks[0].vector["person_classification"]["learned_model"]["contract"]["role"] == "bounded_confidence_adjustment"
    assert second_overlay.tracks[0].vector["timestamp_monotonic_ns"] > 0
    assert second_overlay.tracks[0].vector["sync"]["timestamp_source"] == "camera_frame_processed"
    assert second_overlay.tracks[0].vector["optimization"]["semantic_cache"] == "computed"
    assert second_overlay.tracks[0].vector["optimization"]["max_motion_regions"] == settings.max_motion_regions
    assert second_overlay.tracks[0].vector["recognition"]["raw_label"] == "person"
    assert second_overlay.tracks[0].vector["recognition"]["person_evidence_rate"] > 0.0
    assert "v2_1_body_parts" in second_overlay.tracks[0].vector
    assert "head" in second_overlay.tracks[0].vector["v2_1_body_parts"]["parts"]
    assert "face" in second_overlay.tracks[0].vector["v2_1_body_parts"]["parts"]
    assert "v3_face_parts" in second_overlay.tracks[0].vector
    assert "left_eye" in second_overlay.tracks[0].vector["v3_face_parts"]["parts"]
    assert "right_iris" in second_overlay.tracks[0].vector["v3_face_parts"]["parts"]
    assert "mouth" in second_overlay.tracks[0].vector["v3_face_parts"]["parts"]
    assert "nose_tip" in second_overlay.tracks[0].vector["v3_face_parts"]["parts"]
    assert "v3_face_micro_changes" in second_overlay.tracks[0].vector
    assert second_overlay.tracks[0].vector["v3_face_micro_changes"]["available"] is True
    assert second_overlay.tracks[0].vector["v3_face_micro_changes"]["part_count"] > 0
    assert "face_part_source" in second_overlay.tracks[0].vector["v3_face_micro_changes"]
    assert "face_part_precision" in second_overlay.tracks[0].vector["v3_face_micro_changes"]
    assert "actual_face_detection" in second_overlay.tracks[0].vector["v3_face_micro_changes"]
    assert second_overlay.tracks[0].vector["v3_face_micro_changes"]["interpretation_contract"]["measurement"] == "bounded_roi_frame_diff"
    assert second_overlay.tracks[0].vector["v3_face_micro_changes"]["interpretation_contract"]["not_expression_recognition"] is True
    assert second_overlay.tracks[0].vector["v3_face_micro_changes"]["interpretation_contract"]["not_emotion_analysis"] is True
    assert second_overlay.tracks[0].vector["v3_face_micro_changes"]["interpretation_contract"]["not_gaze_tracking"] is True
    assert "left_hand" in second_overlay.tracks[0].vector["v2_1_body_parts"]["parts"]
    assert "v2_2_object" not in second_overlay.tracks[0].vector
    assert "micro_motion" not in second_overlay.tracks[0].vector
    assert "secondary_labels" not in second_overlay.tracks[0].vector
    assert tracker.track_data_path is not None
    records = [json.loads(line) for line in tracker.track_data_path.read_text(encoding="utf-8").splitlines()]
    assert records[0]["type"] == "camera_audio_pair_line"
    assert records[0]["schema"] == "camera_audio_pair_line_v1"
    assert records[0]["role"] == "track data"
    assert records[0]["line_index"] == 1
    assert records[0]["record"]["type"] == "track_vector"
    assert records[0]["record"]["object_label"] == "person"

if motion_cv2 is not None:
    with TemporaryDirectory() as track_data_dir:
        crop_dir = Path(track_data_dir) / "faceDebugCrops"
        crop_settings = MotionSettings(
            min_motion_ratio=0.001,
            min_region_pixels=8,
            blur_kernel_size=0,
            morphology_open_iterations=0,
            morphology_close_iterations=0,
            dilate_iterations=0,
            confirmation_frames=1,
            face_debug_crop_enabled=True,
            face_debug_crop_dir=str(crop_dir),
            face_debug_crop_max_per_session=2,
            face_debug_crop_min_interval_frames=1,
        )
        tracker = MotionTrackerFeature(paired_data_path=Path(track_data_dir) / "camera-audio-pairs.jsonl")
        tracker.process_frame(first_frame, crop_settings)
        overlay = tracker.process_frame(person_frame, crop_settings)
        assert tracker.face_debug_crop_count == 1
        debug_crop = overlay.tracks[0].vector["v3_face_parts"]["debug_crop"]
        assert debug_crop["schema"] == "face_debug_crop_v1"
        assert debug_crop["not_full_frame"] is True
        assert debug_crop["storage_contract"]["vector_keeps_only_paths"] is True
        assert "estimated_proportional_roi" in debug_crop["reason"]
        assert "face" in debug_crop["crops"]
        for relative_path in [*debug_crop["crops"].values(), debug_crop["meta_path"]]:
            assert (Path(track_data_dir).parents[0] / relative_path).exists() or (Path.cwd() / relative_path).exists()

with TemporaryDirectory() as track_data_dir:
    tracker = MotionTrackerFeature(paired_data_path=Path(track_data_dir) / "camera-audio-pairs.jsonl")
    tracker.process_frame(first_frame, settings)
    overlay = tracker.process_frame(non_person_frame, settings)
    assert overlay.state_text == "tracking"
    assert len(overlay.tracks) == 1
    assert overlay.tracks[0].object_label == "non_person"
    assert overlay.tracks[0].vector["primary_label"]["category"] == "non_person"
    assert overlay.tracks[0].vector["primary_label"]["final_detector_backed"] is False
    assert overlay.tracks[0].vector["primary_label"]["requires_detector_for_final_label"] is True
    assert overlay.tracks[0].vector["recognition"]["raw_label"] == "non_person"
    assert "v2_2_object" in overlay.tracks[0].vector
    assert overlay.tracks[0].vector["v2_2_object"]["name"]
    assert overlay.tracks[0].vector["v2_2_object"]["coco_hint"]["requires_detector_for_final_label"] is True
    assert "v2_1_body_parts" not in overlay.tracks[0].vector
    assert "v3_face_parts" not in overlay.tracks[0].vector
    assert tracker.track_data_path is not None

with TemporaryDirectory() as track_data_dir:
    tracker = MotionTrackerFeature(paired_data_path=Path(track_data_dir) / "camera-audio-pairs.jsonl")
    tracks = tracker._assign_tracks(
        [
            MotionRegion(
                changed_pixels=3000,
                motion_ratio=0.05,
                centroid=(160.0, 100.0),
                bounds=(140, 45, 42, 100),
                motion_points=[(160, 100)],
            )
        ],
        settings=settings,
        compute_source={"model": "motion_v1_shape"},
    )
    assert tracks[0].object_label == "person"
    assert tracks[0].vector["person_classification"]["features"]["height_ratio"] > 0
    assert "v2_1_body_parts" in tracks[0].vector
    assert "v2_2_object" not in tracks[0].vector
    assert "v3_face_parts" in tracks[0].vector
    assert "left_eyebrow" in tracks[0].vector["v3_face_parts"]["parts"]
    reused_tracks = tracker._assign_tracks(
        [
            MotionRegion(
                changed_pixels=3000,
                motion_ratio=0.05,
                centroid=(160.0, 100.0),
                bounds=(140, 45, 42, 100),
                motion_points=[(160, 100)],
            )
        ],
        settings=settings,
        compute_source={"model": "motion_v1_shape"},
    )
    assert reused_tracks[0].vector["optimization"]["semantic_cache"] == "reused"

with TemporaryDirectory() as track_data_dir:
    paired_path = Path(track_data_dir) / "camera-audio-pairs.jsonl"
    tracker = MotionTrackerFeature(paired_data_path=paired_path, session_max_bytes=700)
    tracks = tracker._assign_tracks(
        [
            MotionRegion(
                changed_pixels=3000,
                motion_ratio=0.05,
                centroid=(160.0, 100.0),
                bounds=(140, 45, 42, 100),
                motion_points=[(160, 100)],
            )
        ],
        settings=settings,
    )
    for _index in range(5):
        tracker._record_track_vectors(tracks, fps=30.0)
    records = [json.loads(line) for line in paired_path.read_text(encoding="utf-8").splitlines()]
    assert len(records) >= 5
    assert all(record["type"] == "camera_audio_pair_line" for record in records)
    assert all(record["role"] == "track data" for record in records)

landmark_points = [(50.0, 50.0)] * 478
for index, point in {
    33: (20.0, 30.0),
    133: (34.0, 31.0),
    159: (27.0, 26.0),
    145: (27.0, 35.0),
    362: (66.0, 31.0),
    263: (80.0, 30.0),
    386: (73.0, 26.0),
    374: (73.0, 35.0),
    468: (27.0, 31.0),
    469: (28.0, 31.0),
    470: (27.0, 32.0),
    471: (26.0, 31.0),
    472: (27.0, 30.0),
    473: (73.0, 31.0),
    474: (74.0, 31.0),
    475: (73.0, 32.0),
    476: (72.0, 31.0),
    477: (73.0, 30.0),
    1: (50.0, 48.0),
    61: (42.0, 70.0),
    291: (58.0, 70.0),
    13: (50.0, 66.0),
    14: (50.0, 75.0),
}.items():
    landmark_points[index] = point
landmark_face = build_face_parts_from_landmark_points(landmark_points, confidence=0.9)
assert landmark_face is not None
assert landmark_face["source"] == "mediapipe_face_landmarker"
assert landmark_face["precision"] == "actual_landmark_points"
assert landmark_face["actual_face_detection"] is True
assert landmark_face["v3_face_refinement"]["status"] == "detected"
assert "left_iris" in landmark_face["parts"]
assert "right_iris" in landmark_face["parts"]
with TemporaryDirectory() as temp_dir:
    task_path = Path(temp_dir) / "camera-audio-detector-latest.task"
    model_payload = {
        "schema": "detector_weight_model_v1",
        "status": "ready",
        "features": ["aspect_ratio"],
        "model": {"weights": [1.0], "bias": 0.0},
    }
    task_path.write_text(json.dumps({"schema": "camera_audio_detector_task_package_v1", "models": {"motion": model_payload}}, ensure_ascii=True), encoding="utf-8")
    loaded_model = load_model_from_detector_task(task_path, "motion")
    assert loaded_model["schema"] == "detector_weight_model_v1"
    assert loaded_model["loaded_from_task_package"] == str(task_path)
expression = classify_expression_label(None, {})
assert expression["available"] is False
assert expression["label"] == "not_supported_in_v3_layered"
defaults = MotionSettings()
assert defaults.gpu_assist_enabled is False
assert defaults.gpu_person_detector_enabled is False
assert defaults.v2_2_onnx_enabled is False

print("PY_MOTION_CORE_VERIFICATION_PASSED schema=track_vector_v3 layers=v2_1_body_parts,v2_2_object,v3_face_parts optimized=semantic_cache sync=monotonic_ns")









