import argparse
import datetime as _datetime
import importlib.util
import json
from dataclasses import asdict, dataclass
from pathlib import Path


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACK_DATA_DIR = DEFAULT_ROOT / "data" / "camera-audio-pairs.jsonl"
DEFAULT_PROFILE_PATH = DEFAULT_ROOT / "Camera" / "motion detector" / "motion_profile.json"
DEFAULT_FACE_LANDMARKER_MODEL_PATH = DEFAULT_ROOT / "data" / "SampleData" / "face_landmarker.task"
PAIRED_DATA_IO_PATH = DEFAULT_ROOT / "analyzer" / "paired_data_io.py"
_paired_spec = importlib.util.spec_from_file_location("motion_paired_data_io", PAIRED_DATA_IO_PATH)
paired_data_io = importlib.util.module_from_spec(_paired_spec)
_paired_spec.loader.exec_module(paired_data_io)
DEFAULT_PAIRED_DATA_PATH = paired_data_io.DEFAULT_PAIRED_DATA_PATH
TRACK_SCHEMA = "track_vector_v3"


@dataclass(frozen=True)
class MotionProfileRecommendations:
    sensitivity: int
    min_motion_ratio: float
    min_region_pixels: int
    min_region_density: float
    confirmation_frames: int
    max_global_motion_ratio: float
    background_blend: float
    person_only: bool
    person_min_confidence: float
    person_shape_min_confidence: float
    person_shape_fallback_enabled: bool
    person_min_aspect_ratio: float
    person_max_aspect_ratio: float
    person_min_height_ratio: float
    micro_motion_enabled: bool
    micro_face_enabled: bool
    micro_face_min_changed_pixels: int
    micro_face_min_region_ratio: float
    micro_face_point_limit: int
    face_refinement_enabled: bool
    face_refinement_interval_frames: int
    face_refinement_max_per_frame: int
    face_refinement_min_size_ratio: float
    face_detail_eye_anchor_enabled: bool
    face_detector_enabled: bool
    gpu_assist_enabled: bool
    gpu_person_detector_enabled: bool
    v2_1_body_parts_enabled: bool
    v2_2_object_enabled: bool
    v2_2_onnx_enabled: bool
    v3_face_parts_enabled: bool
    v3_face_landmarker_enabled: bool
    v3_face_landmarker_interval_frames: int
    v3_face_landmarker_model_path: str
    face_debug_crop_enabled: bool
    face_debug_crop_max_per_session: int
    face_debug_crop_min_interval_frames: int
    motion_point_sample_interval: int
    max_motion_points: int
    max_motion_regions: int
    semantic_cache_iou_threshold: float


def iter_track_vectors(track_data_dir: Path = DEFAULT_TRACK_DATA_DIR):
    path = Path(track_data_dir)
    if path.is_file():
        yield from paired_data_io.iter_track_records(path)
        return
    if path.exists() and path.is_dir():
        for session_path in sorted(path.glob("track-session-*.jsonl")):
            try:
                lines = session_path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            session_schema = TRACK_SCHEMA
            for line in lines:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("type") == "session_start":
                    schema = record.get("schema")
                    if isinstance(schema, str) and schema:
                        session_schema = schema
                    continue
                if record.get("type") != "track_vector":
                    continue
                schema = record.get("schema") or session_schema
                if schema == TRACK_SCHEMA:
                    yield record
        paired_path = path / "camera-audio-pairs.jsonl"
        if paired_path.exists():
            yield from paired_data_io.iter_track_records(paired_path)
            return

def clamp(value, minimum, maximum):
    return min(maximum, max(minimum, value))


def percentile(values, percent):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * (percent / 100)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return float(ordered[lower] * (1 - weight) + ordered[upper] * weight)


def summary(values):
    values = [float(value) for value in values]
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 8),
        "p50": round(percentile(values, 50), 8),
        "p90": round(percentile(values, 90), 8),
        "max": round(max(values), 8),
    }



def rate(count, total):
    total = int(total or 0)
    if total <= 0:
        return 0.0
    return round(float(count) / total, 6)


def media_pipe_face_landmarker_contract(model_path=DEFAULT_FACE_LANDMARKER_MODEL_PATH):
    model_path = Path(model_path)
    mediapipe_available = importlib.util.find_spec("mediapipe") is not None
    return {
        "sample_model_path": str(model_path),
        "sample_model_exists": model_path.exists(),
        "python_dependency": "mediapipe",
        "python_dependency_available": mediapipe_available,
        "default_enabled": False,
        "requires_setting": "v3_face_landmarker_enabled=true",
        "requires_latency_check": True,
        "sample_model_presence_is_not_runtime_activation": True,
        "status": "ready_if_enabled" if mediapipe_available and model_path.exists() else "not_ready",
    }


def face_precision_summary(records):
    summary_by_precision = {}
    source_counts = {}
    actual_count = 0
    debug_crop_count = 0
    debug_crop_reason_counts = {}
    total = 0
    for record in records:
        face_parts = record.get("v3_face_parts")
        if not isinstance(face_parts, dict):
            continue
        total += 1
        precision = str(face_parts.get("precision", "unknown"))
        source = str(face_parts.get("source", "unknown"))
        summary_by_precision[precision] = summary_by_precision.get(precision, 0) + 1
        source_counts[source] = source_counts.get(source, 0) + 1
        if face_parts.get("actual_face_detection") is True:
            actual_count += 1
        debug_crop = face_parts.get("debug_crop")
        if isinstance(debug_crop, dict):
            debug_crop_count += 1
            reasons = debug_crop.get("reason")
            if not isinstance(reasons, list):
                reasons = ["unknown"]
            for reason in reasons:
                key = str(reason)
                debug_crop_reason_counts[key] = debug_crop_reason_counts.get(key, 0) + 1
    return {
        "v3_face_part_count": total,
        "precision_counts": dict(sorted(summary_by_precision.items())),
        "source_counts": dict(sorted(source_counts.items())),
        "actual_face_detection_count": actual_count,
        "actual_face_detection_rate": rate(actual_count, total),
        "debug_crop_count": debug_crop_count,
        "debug_crop_rate": rate(debug_crop_count, total),
        "debug_crop_reason_counts": dict(sorted(debug_crop_reason_counts.items())),
        "debug_crop_contract": {
            "vector_keeps_only_paths": True,
            "production_default": "disabled",
            "intended_use": "failure_or_uncertain_face_roi_evidence",
        },
        "requires_precision_fields": True,
        "requires_actual_face_detection_field": True,
    }


def build_profile(records, *, track_data_dir: Path):
    records = list(records)
    total_record_count = len(records)
    person_records = [record for record in records if record.get("object_label") == "person"]
    non_person_records = [record for record in records if record.get("object_label") != "person"]
    learning_records = person_records or records
    v2_1_count = sum(1 for record in records if isinstance(record.get("v2_1_body_parts"), dict))
    v2_2_count = sum(1 for record in records if isinstance(record.get("v2_2_object"), dict))
    v3_count = sum(1 for record in records if isinstance(record.get("v3_face_parts"), dict))
    sync_count = sum(1 for record in records if int(record.get("timestamp_monotonic_ns", 0) or 0) > 0)
    cache_reuse_count = sum(1 for record in records if isinstance(record.get("optimization"), dict) and record["optimization"].get("semantic_cache") == "reused")
    micro_face_records = [record.get("v3_face_micro_changes") for record in person_records if isinstance(record.get("v3_face_micro_changes"), dict)]
    micro_face_active_count = sum(1 for item in micro_face_records if item.get("detected") is True)
    micro_face_change_ratios = [float(item.get("change_ratio", 0.0) or 0.0) for item in micro_face_records]
    micro_face_mean_abs_diffs = [float(item.get("mean_abs_diff", 0.0) or 0.0) for item in micro_face_records]
    face_refinement_records = []
    actual_face_detection_count = 0
    for record in person_records:
        face_parts = record.get("v3_face_parts")
        if not isinstance(face_parts, dict):
            continue
        if face_parts.get("actual_face_detection") is True:
            actual_face_detection_count += 1
        refinement = face_parts.get("v3_face_refinement")
        if isinstance(refinement, dict):
            face_refinement_records.append(refinement)
    face_refinement_detected_count = sum(1 for item in face_refinement_records if item.get("status") == "detected")

    motion_ratios = [float(record.get("motion_ratio", 0.0) or 0.0) for record in learning_records]
    changed_pixels = [int(record.get("changed_pixels", 0) or 0) for record in learning_records]
    confidences = [float(record.get("object_confidence", 0.0) or 0.0) for record in person_records]
    aspect_ratios = []
    height_ratios = []
    for record in person_records:
        classification = record.get("person_classification")
        features = classification.get("features") if isinstance(classification, dict) else None
        if isinstance(features, dict):
            aspect_ratios.append(float(features.get("aspect_ratio", 0.0) or 0.0))
            height_ratios.append(float(features.get("height_ratio", 0.0) or 0.0))
            continue
        bounds = record.get("bounds")
        if isinstance(bounds, dict):
            width = int(bounds.get("width", 0) or 0)
            height = int(bounds.get("height", 0) or 0)
            if width > 0 and height > 0:
                aspect_ratios.append(width / height)
                height_ratios.append(height / 180)

    if total_record_count == 0:
        status = "no_track_vectors"
    elif not person_records:
        status = "no_person_vectors"
    else:
        status = "ok"

    recommendations = default_recommendations()
    if learning_records:
        recommendations = MotionProfileRecommendations(
            sensitivity=26,
            min_motion_ratio=round(clamp(percentile(motion_ratios, 50) * 0.55, 0.001, 0.08), 6),
            min_region_pixels=max(4, int(percentile(changed_pixels, 25) * 0.45)),
            min_region_density=0.08,
            confirmation_frames=1,
            max_global_motion_ratio=0.55,
            background_blend=0.08,
            person_only=False,
            person_min_confidence=round(clamp(percentile(confidences, 25) * 0.9 if confidences else 0.45, 0.35, 0.75), 6),
            person_shape_min_confidence=round(clamp(percentile(confidences, 25) * 0.9 if confidences else 0.45, 0.35, 0.75), 6),
            person_shape_fallback_enabled=True,
            person_min_aspect_ratio=round(clamp(percentile(aspect_ratios, 10) * 0.8 if aspect_ratios else 0.18, 0.12, 0.7), 6),
            person_max_aspect_ratio=round(clamp(percentile(aspect_ratios, 90) * 1.2 if aspect_ratios else 1.15, 0.45, 1.8), 6),
            person_min_height_ratio=round(clamp(percentile(height_ratios, 10) * 0.8 if height_ratios else 0.14, 0.05, 0.65), 6),
            micro_motion_enabled=False,
            micro_face_enabled=True,
            micro_face_min_changed_pixels=2,
            micro_face_min_region_ratio=round(clamp((percentile(micro_face_change_ratios, 50) * 0.5) if micro_face_change_ratios else 0.0005, 0.0002, 0.02), 8),
            micro_face_point_limit=48,
            face_refinement_enabled=True,
            face_refinement_interval_frames=3,
            face_refinement_max_per_frame=3,
            face_refinement_min_size_ratio=0.05,
            face_detail_eye_anchor_enabled=True,
            face_detector_enabled=False,
            gpu_assist_enabled=False,
            gpu_person_detector_enabled=False,
            v2_1_body_parts_enabled=True,
            v2_2_object_enabled=True,
            v2_2_onnx_enabled=False,
            v3_face_parts_enabled=True,
            v3_face_landmarker_enabled=False,
            v3_face_landmarker_interval_frames=15,
            v3_face_landmarker_model_path=str(DEFAULT_FACE_LANDMARKER_MODEL_PATH),
            face_debug_crop_enabled=False,
            face_debug_crop_max_per_session=200,
            face_debug_crop_min_interval_frames=10,
            motion_point_sample_interval=14,
            max_motion_points=72,
            max_motion_regions=4,
            semantic_cache_iou_threshold=0.92,
        )

    track_ids = {record.get("track_id") for record in records if record.get("track_id") is not None}
    profile = {
        "type": "motion_analyzer_profile",
        "schema": "motion_profile_v3",
        "status": status,
        "generated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "source": {
            "track_data_source": str(track_data_dir),
            "record_count": len(person_records),
            "total_track_vector_count": total_record_count,
            "person_record_count": len(person_records),
            "non_person_record_count": len(non_person_records),
            "ignored_non_v3_count": count_non_v3_records(track_data_dir),
            "session_count": len(list(track_data_dir.glob("track-session-*.jsonl"))) if track_data_dir.exists() and track_data_dir.is_dir() else 0,
            "track_count": len(track_ids),
        },
        "learning": {
            "profile_learning_rate": round(min(1.0, total_record_count / 240), 6),
            "v2_1_coverage_rate": rate(v2_1_count, total_record_count),
            "v2_2_coverage_rate": rate(v2_2_count, total_record_count),
            "v3_face_coverage_rate": rate(v3_count, total_record_count),
            "sync_timestamp_rate": rate(sync_count, total_record_count),
            "semantic_cache_reuse_rate": rate(cache_reuse_count, total_record_count),
            "v3_face_micro_available_rate": rate(len(micro_face_records), len(person_records)),
            "v3_face_micro_detected_rate": rate(micro_face_active_count, len(micro_face_records)),
            "v3_face_refinement_available_rate": rate(len(face_refinement_records), len(person_records)),
            "v3_face_refinement_detected_rate": rate(face_refinement_detected_count, len(face_refinement_records)),
            "v3_actual_face_detection_rate": rate(actual_face_detection_count, len(person_records)),
        },
        "face_precision": face_precision_summary(person_records),
        "mediapipe_face_landmarker": media_pipe_face_landmarker_contract(recommendations.v3_face_landmarker_model_path),
        "stats": {
            "motion_ratio": summary(motion_ratios),
            "changed_pixels": summary(changed_pixels),
            "object_confidence": summary(confidences),
            "person_aspect_ratio": summary(aspect_ratios),
            "person_height_ratio": summary(height_ratios),
            "v3_face_micro_change_ratio": summary(micro_face_change_ratios),
            "v3_face_micro_mean_abs_diff": summary(micro_face_mean_abs_diffs),
        },
        "recommendations": asdict(recommendations),
    }
    return profile


def default_recommendations():
    return MotionProfileRecommendations(
        sensitivity=26,
        min_motion_ratio=0.02,
        min_region_pixels=12,
        min_region_density=0.08,
        confirmation_frames=1,
        max_global_motion_ratio=0.55,
        background_blend=0.08,
        person_only=False,
        person_min_confidence=0.45,
        person_shape_min_confidence=0.45,
        person_shape_fallback_enabled=True,
        person_min_aspect_ratio=0.18,
        person_max_aspect_ratio=1.15,
        person_min_height_ratio=0.14,
        micro_motion_enabled=False,
        micro_face_enabled=True,
        micro_face_min_changed_pixels=2,
        micro_face_min_region_ratio=0.0005,
        micro_face_point_limit=48,
        face_refinement_enabled=True,
        face_refinement_interval_frames=3,
        face_refinement_max_per_frame=3,
        face_refinement_min_size_ratio=0.05,
        face_detail_eye_anchor_enabled=True,
        face_detector_enabled=False,
        gpu_assist_enabled=False,
        gpu_person_detector_enabled=False,
        v2_1_body_parts_enabled=True,
        v2_2_object_enabled=True,
        v2_2_onnx_enabled=False,
        v3_face_parts_enabled=True,
        v3_face_landmarker_enabled=False,
        v3_face_landmarker_interval_frames=15,
        v3_face_landmarker_model_path=str(DEFAULT_FACE_LANDMARKER_MODEL_PATH),
        face_debug_crop_enabled=False,
        face_debug_crop_max_per_session=200,
        face_debug_crop_min_interval_frames=10,
        motion_point_sample_interval=14,
        max_motion_points=72,
        max_motion_regions=4,
        semantic_cache_iou_threshold=0.92,
    )


def count_non_v3_records(track_data_dir: Path):
    count = 0
    track_data_dir = Path(track_data_dir)
    if track_data_dir.is_file():
        return 0
    if not track_data_dir.exists():
        return count
    for path in sorted(track_data_dir.glob("track-session-*.jsonl")):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        session_schema = TRACK_SCHEMA
        for line in lines:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("type") == "session_start":
                session_schema = record.get("schema") or TRACK_SCHEMA
            elif record.get("type") == "track_vector" and (record.get("schema") or session_schema) != TRACK_SCHEMA:
                count += 1
    return count


def analyze_track_data(track_data_dir: Path = DEFAULT_TRACK_DATA_DIR, profile_path: Path = DEFAULT_PROFILE_PATH):
    track_data_dir = Path(track_data_dir)
    profile_path = Path(profile_path)
    records = list(iter_track_vectors(track_data_dir) or [])
    profile = build_profile(records, track_data_dir=track_data_dir)
    if profile.get("status") == "no_track_vectors" and profile_path.exists():
        try:
            existing_profile = json.loads(profile_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing_profile = {}
        if (
            existing_profile.get("type") == "motion_analyzer_profile"
            and existing_profile.get("schema") == "motion_profile_v3"
            and existing_profile.get("status") == "ok"
        ):
            return existing_profile
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return profile


def main():
    parser = argparse.ArgumentParser(description="Analyze v1/v2/v3 layered motion track data.")
    parser.add_argument("--track-data-dir", type=Path, default=DEFAULT_TRACK_DATA_DIR)
    parser.add_argument("--profile-path", type=Path, default=DEFAULT_PROFILE_PATH)
    args = parser.parse_args()
    profile = analyze_track_data(args.track_data_dir, args.profile_path)
    source = profile["source"]
    print(
        "MOTION_ANALYZER_PROFILE_WRITTEN "
        f"status={profile['status']} records={source['record_count']} "
        f"total={source['total_track_vector_count']} non_person={source['non_person_record_count']} "
        f"path={args.profile_path}"
    )


if __name__ == "__main__":
    main()










