import importlib.util
import json
import sys
import tempfile
from pathlib import Path


ANALYZER_PATH = Path(__file__).resolve().parent / "motion_analysis.py"
MOTION_DETECTOR_DIR = Path(__file__).resolve().parents[1] / "Camera" / "motion detector"


def load_local_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name}: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


load_local_module("motion_core", MOTION_DETECTOR_DIR / "motion_core.py")
motion_tracker_module = load_local_module("motion_tracker_feature", MOTION_DETECTOR_DIR / "motion_tracker_feature.py")
motion_settings_from_profile = motion_tracker_module.motion_settings_from_profile


def load_analyzer():
    spec = importlib.util.spec_from_file_location("motion_analysis", ANALYZER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load motion analyzer: {ANALYZER_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_session(path: Path):
    records = [
        {
            "type": "session_start",
            "session_id": "testsession",
            "schema": "track_vector_v3",
            "model": {"name": "motion_v1_v2_v3_layered_presence", "version": 3},
        }
    ]
    for index in range(1, 5):
        records.append(
            {
                "type": "track_vector",
                "schema": "track_vector_v3",
                "session_id": "testsession",
                "track_id": 1,
                "frame_index": index,
                "object_label": "person",
                "object_confidence": 0.45 + index * 0.05,
                "primary_label": {"category": "person", "name": "person", "source": "motion_v1_shape"},
                "person_classification": {
                    "source": "motion_v1_shape",
                    "features": {
                        "aspect_ratio": 0.42 + index * 0.02,
                        "height_ratio": 0.44 + index * 0.01,
                    },
                },
                "v2_1_body_parts": {
                    "model": "v2_1_body_parts",
                    "parts": {"face": {"x": 20, "y": 16, "width": 10, "height": 8}},
                },
                "v3_face_parts": {
                    "model": "v3_face_parts",
                    "source": "opencv_haar_face_eye_refined" if index % 2 == 0 else "proportional_face_map_from_v2_1_face_box",
                    "precision": "actual_face_eye_roi" if index % 2 == 0 else "estimated_proportional_roi",
                    "actual_face_detection": index % 2 == 0,
                    "v3_face_refinement": {"status": "detected" if index % 2 == 0 else "no_detection", "source": "test_fixture"},
                    "parts": {"left_eye": {"x": 22, "y": 18, "width": 2, "height": 1}},
                },
                "v3_face_micro_changes": {
                    "model": "v3_1_face_micro_changes",
                    "face_part_source": "opencv_haar_face_eye_refined" if index % 2 == 0 else "proportional_face_map_from_v2_1_face_box",
                    "face_part_precision": "actual_face_eye_roi" if index % 2 == 0 else "estimated_proportional_roi",
                    "actual_face_detection": index % 2 == 0,
                    "detected": index % 2 == 0,
                    "change_ratio": 0.001 * index,
                    "mean_abs_diff": 2.5 + index,
                    "active_part_count": 1 if index % 2 == 0 else 0,
                },
                "timestamp_monotonic_ns": 1000000 + index,
                "optimization": {"semantic_cache": "reused" if index > 1 else "computed"},
                "motion_ratio": 0.01 + index * 0.002,
                "changed_pixels": 20 + index * 3,
                "bounds": {"x": 15, "y": 16, "width": 30 + index, "height": 70 + index * 2, "area": 120 + index * 4},
            }
        )
        if index == 1:
            records[-1]["v3_face_parts"]["debug_crop"] = {
                "schema": "face_debug_crop_v1",
                "enabled": True,
                "reason": ["estimated_proportional_roi", "eye_pair_detail_missing"],
                "crops": {"face": "data/testData/faceDebugCrops/test/face.jpg"},
                "meta_path": "data/testData/faceDebugCrops/test/meta.json",
                "storage_contract": {"vector_keeps_only_paths": True, "production_default": "disabled"},
            }
    for index in range(5, 8):
        records.append(
            {
                "type": "track_vector",
                "schema": "track_vector_v3",
                "session_id": "testsession",
                "track_id": 2,
                "frame_index": index,
                "object_label": "non_person",
                "object_confidence": 0.3,
                "primary_label": {"category": "non_person", "name": "non_person", "source": "motion_v1_shape"},
                "person_classification": {
                    "source": "motion_v1_shape",
                    "features": {"aspect_ratio": 4.0, "height_ratio": 0.12},
                },
                "v2_2_object": {
                    "model": "v2_2_object",
                    "name": "book_or_keyboard",
                    "family": "flat_object",
                    "confidence": 0.42,
                },
                "timestamp_monotonic_ns": 2000000 + index,
                "optimization": {"semantic_cache": "computed"},
                "motion_ratio": 0.2,
                "changed_pixels": 400,
                "bounds": {"x": 0, "y": 0, "width": 80, "height": 20, "area": 1600},
            }
        )
    records.append(
        {
            "type": "track_vector",
            "schema": "track_vector_v2",
            "session_id": "legacy",
            "track_id": 99,
            "object_label": "person",
        }
    )
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def main():
    analyzer = load_analyzer()
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        track_data = root / "track data"
        profile_path = root / "motion detector" / "motion_profile.json"
        track_data.mkdir()
        write_session(track_data / "track-session-20260630-120000-testsession.jsonl")

        profile = analyzer.analyze_track_data(track_data, profile_path)
        assert profile_path.exists()
        assert profile["schema"] == "motion_profile_v3"
        assert profile["status"] == "ok"
        assert profile["source"]["record_count"] == 4
        assert profile["source"]["person_record_count"] == 4
        assert profile["source"]["non_person_record_count"] == 3
        assert profile["source"]["total_track_vector_count"] == 7
        assert profile["source"]["ignored_non_v3_count"] == 1
        assert profile["learning"]["profile_learning_rate"] > 0
        assert profile["learning"]["v2_1_coverage_rate"] == round(4 / 7, 6)
        assert profile["learning"]["v2_2_coverage_rate"] == round(3 / 7, 6)
        assert profile["learning"]["v3_face_coverage_rate"] == round(4 / 7, 6)
        assert profile["learning"]["sync_timestamp_rate"] == 1.0
        assert profile["learning"]["semantic_cache_reuse_rate"] == round(3 / 7, 6)
        assert profile["learning"]["v3_face_micro_available_rate"] == 1.0
        assert profile["learning"]["v3_face_micro_detected_rate"] == 0.5
        assert profile["learning"]["v3_face_refinement_available_rate"] == 1.0
        assert profile["learning"]["v3_face_refinement_detected_rate"] == 0.5
        assert profile["learning"]["v3_actual_face_detection_rate"] == 0.5
        assert profile["face_precision"]["v3_face_part_count"] == 4
        assert profile["face_precision"]["precision_counts"]["actual_face_eye_roi"] == 2
        assert profile["face_precision"]["precision_counts"]["estimated_proportional_roi"] == 2
        assert profile["face_precision"]["actual_face_detection_count"] == 2
        assert profile["face_precision"]["debug_crop_count"] == 1
        assert profile["face_precision"]["debug_crop_reason_counts"]["estimated_proportional_roi"] == 1
        assert profile["face_precision"]["debug_crop_reason_counts"]["eye_pair_detail_missing"] == 1
        assert profile["face_precision"]["debug_crop_contract"]["vector_keeps_only_paths"] is True
        assert profile["face_precision"]["requires_precision_fields"] is True
        assert profile["face_precision"]["requires_actual_face_detection_field"] is True
        assert profile["mediapipe_face_landmarker"]["sample_model_presence_is_not_runtime_activation"] is True
        assert profile["mediapipe_face_landmarker"]["default_enabled"] is False
        assert profile["mediapipe_face_landmarker"]["requires_setting"] == "v3_face_landmarker_enabled=true"
        assert profile["mediapipe_face_landmarker"]["requires_latency_check"] is True
        assert profile["stats"]["object_confidence"]["count"] == 4
        assert profile["stats"]["person_aspect_ratio"]["count"] == 4
        assert profile["stats"]["v3_face_micro_change_ratio"]["count"] == 4
        assert profile["recommendations"]["person_only"] is False
        assert profile["recommendations"]["micro_motion_enabled"] is False
        assert profile["recommendations"]["face_refinement_enabled"] is True
        assert profile["recommendations"]["face_refinement_interval_frames"] == 3
        assert profile["recommendations"]["face_refinement_max_per_frame"] == 3
        assert profile["recommendations"]["face_refinement_min_size_ratio"] == 0.05
        assert profile["recommendations"]["face_detail_eye_anchor_enabled"] is True
        assert profile["recommendations"]["face_detector_enabled"] is False
        assert profile["recommendations"]["gpu_assist_enabled"] is False
        assert profile["recommendations"]["gpu_person_detector_enabled"] is False
        assert profile["recommendations"]["v2_1_body_parts_enabled"] is True
        assert profile["recommendations"]["v2_2_object_enabled"] is True
        assert profile["recommendations"]["v2_2_onnx_enabled"] is False
        assert profile["recommendations"]["v3_face_parts_enabled"] is True
        assert profile["recommendations"]["v3_face_landmarker_enabled"] is False
        assert profile["recommendations"]["v3_face_landmarker_interval_frames"] == 15
        assert profile["recommendations"]["v3_face_landmarker_model_path"].endswith("data\\SampleData\\face_landmarker.task")
        assert profile["recommendations"]["face_debug_crop_enabled"] is False
        assert profile["recommendations"]["face_debug_crop_max_per_session"] == 200
        assert profile["recommendations"]["face_debug_crop_min_interval_frames"] == 10
        assert profile["recommendations"]["motion_point_sample_interval"] == 14
        assert profile["recommendations"]["max_motion_points"] == 72
        assert profile["recommendations"]["max_motion_regions"] == 4
        assert profile["recommendations"]["semantic_cache_iou_threshold"] == 0.92
        assert profile["recommendations"]["person_shape_fallback_enabled"] is True
        assert profile["recommendations"]["min_motion_ratio"] > 0
        settings = motion_settings_from_profile(profile_path)
        assert settings.min_motion_ratio == profile["recommendations"]["min_motion_ratio"]
        assert settings.person_only is False
        assert settings.micro_motion_enabled is False
        assert settings.face_refinement_enabled is True
        assert settings.face_refinement_interval_frames == 3
        assert settings.face_refinement_max_per_frame == 3
        assert settings.face_refinement_min_size_ratio == 0.05
        assert settings.face_detail_eye_anchor_enabled is True
        assert settings.face_detector_enabled is False
        assert settings.gpu_assist_enabled is False
        assert settings.v2_1_body_parts_enabled is True
        assert settings.v2_2_object_enabled is True
        assert settings.v2_2_onnx_enabled is False
        assert settings.v3_face_parts_enabled is True
        assert settings.v3_face_landmarker_enabled is False
        assert settings.v3_face_landmarker_interval_frames == 15
        assert settings.v3_face_landmarker_model_path.endswith("data\\SampleData\\face_landmarker.task")
        assert settings.face_debug_crop_enabled is False
        assert settings.face_debug_crop_max_per_session == 200
        assert settings.face_debug_crop_min_interval_frames == 10
        assert settings.motion_point_sample_interval == 14
        assert settings.max_motion_points == 72
        assert settings.max_motion_regions == 4
        assert settings.semantic_cache_iou_threshold == 0.92
        empty_track_data = root / "empty track data"
        empty_track_data.mkdir()
        preserved_profile = analyzer.analyze_track_data(empty_track_data, profile_path)
        assert preserved_profile["status"] == "ok"
        assert preserved_profile["source"]["record_count"] == 4
        persisted_after_empty = json.loads(profile_path.read_text(encoding="utf-8"))
        assert persisted_after_empty["status"] == "ok"
        assert persisted_after_empty["source"]["record_count"] == 4

    print("ROOT_MOTION_ANALYSIS_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns")


if __name__ == "__main__":
    main()






