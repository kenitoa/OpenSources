import json
import importlib.util
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import analyze_track_data as wrapper
from analyze_track_data import analyze_track_data

ROOT = Path(__file__).resolve().parents[1]
MOTION_DETECTOR_DIR = ROOT / "motion detector"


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


def verify_wrapper_contract():
    assert wrapper.WRAPPER_MODE == "compatibility_delegate"
    assert wrapper.ROOT_ANALYZER_PATH.name == "motion_analysis.py"
    assert wrapper.analyze_track_data is wrapper._module.analyze_track_data
    assert wrapper.build_profile is wrapper._module.build_profile
    assert "analyze_track_data" in wrapper.DELEGATED_SYMBOLS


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
                    "parts": {"left_eye": {"x": 22, "y": 18, "width": 2, "height": 1}},
                },
                "timestamp_monotonic_ns": 1000000 + index,
                "optimization": {"semantic_cache": "reused" if index > 1 else "computed"},
                "motion_ratio": 0.01 + index * 0.002,
                "changed_pixels": 20 + index * 3,
                "bounds": {"x": 15, "y": 16, "width": 30 + index, "height": 70 + index * 2, "area": 120 + index * 4},
            }
        )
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
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")


verify_wrapper_contract()

with TemporaryDirectory() as temp_dir:
    root = Path(temp_dir)
    track_data = root / "track data"
    profile_path = root / "motion detector" / "motion_profile.json"
    track_data.mkdir()
    write_session(track_data / "track-session-20260630-120000-testsession.jsonl")

    profile = analyze_track_data(track_data, profile_path)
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
    assert profile["face_precision"]["v3_face_part_count"] == 4
    assert profile["face_precision"]["precision_counts"]["actual_face_eye_roi"] == 2
    assert profile["face_precision"]["precision_counts"]["estimated_proportional_roi"] == 2
    assert profile["face_precision"]["actual_face_detection_count"] == 2
    assert profile["face_precision"]["requires_precision_fields"] is True
    assert profile["face_precision"]["requires_actual_face_detection_field"] is True
    assert profile["mediapipe_face_landmarker"]["sample_model_presence_is_not_runtime_activation"] is True
    assert profile["mediapipe_face_landmarker"]["default_enabled"] is False
    assert profile["mediapipe_face_landmarker"]["requires_setting"] == "v3_face_landmarker_enabled=true"
    assert profile["mediapipe_face_landmarker"]["requires_latency_check"] is True
    assert profile["stats"]["object_confidence"]["count"] == 4
    assert profile["stats"]["person_aspect_ratio"]["count"] == 4
    assert profile["recommendations"]["person_only"] is False
    assert profile["recommendations"]["micro_motion_enabled"] is False
    assert profile["recommendations"]["face_detector_enabled"] is False
    assert profile["recommendations"]["gpu_assist_enabled"] is False
    assert profile["recommendations"]["gpu_person_detector_enabled"] is False
    assert profile["recommendations"]["v2_1_body_parts_enabled"] is True
    assert profile["recommendations"]["v2_2_object_enabled"] is True
    assert profile["recommendations"]["v2_2_onnx_enabled"] is False
    assert profile["recommendations"]["v3_face_parts_enabled"] is True
    assert profile["recommendations"]["v3_face_landmarker_enabled"] is False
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
    assert settings.face_detector_enabled is False
    assert settings.gpu_assist_enabled is False
    assert settings.v2_1_body_parts_enabled is True
    assert settings.v2_2_object_enabled is True
    assert settings.v2_2_onnx_enabled is False
    assert settings.v3_face_parts_enabled is True
    assert settings.v3_face_landmarker_enabled is False
    assert settings.motion_point_sample_interval == 14
    assert settings.max_motion_points == 72
    assert settings.max_motion_regions == 4
    assert settings.semantic_cache_iou_threshold == 0.92

print("MOTION_ANALYZER_VERIFICATION_PASSED schema=track_vector_v3 person_records=4 non_person_records=3 learning=coverage sync=monotonic_ns")
