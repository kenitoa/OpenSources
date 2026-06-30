import argparse
import bisect
import datetime as _datetime
import hashlib
import importlib.util
import json
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
CAMERA_ROOT = WORKSPACE_ROOT / "Camera"
AUDIO_ROOT = WORKSPACE_ROOT / "Audio"
MOTION_ANALYZER_PATH = Path(__file__).resolve().parent / "motion_analysis.py"
AUDIO_ANALYZER_PATH = Path(__file__).resolve().parent / "audio_analysis.py"
DEFAULT_PAIRED_DATA_PATH = WORKSPACE_ROOT / "data" / "camera-audio-pairs.jsonl"
DEFAULT_TRACK_DATA_DIR = DEFAULT_PAIRED_DATA_PATH
DEFAULT_AUDIO_DATA_DIR = DEFAULT_PAIRED_DATA_PATH
DEFAULT_FILTERING_DATA_DIR = WORKSPACE_ROOT / "data" / "filteringData"
DEFAULT_MOTION_PROFILE_PATH = CAMERA_ROOT / "motion detector" / "motion_profile.json"
DEFAULT_AUDIO_PROFILE_PATH = AUDIO_ROOT / "audio detector" / "audio_profile.json"
DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent / "camera_audio_profile.json"
DEFAULT_FEEDBACK_PATH = Path(__file__).resolve().parent / "detector_feedback.json"
DEFAULT_MOTION_FEEDBACK_PATH = CAMERA_ROOT / "motion detector" / "camera_audio_feedback.json"
DEFAULT_AUDIO_FEEDBACK_PATH = AUDIO_ROOT / "audio detector" / "camera_audio_feedback.json"
SYNC_TARGET_WINDOW_MS = 250.0


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load analyzer module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def artifact_run_id(generated_at):
    digest = hashlib.sha1(str(generated_at).encode("utf-8", errors="ignore")).hexdigest()
    return f"analyze-{digest[:8]}"


def runtime_artifact_version(
    generated_at,
    *,
    profile_path,
    feedback_path,
    motion_feedback_path,
    audio_feedback_path,
    motion_profile_path,
    audio_profile_path,
):
    return {
        "artifact_run_id": artifact_run_id(generated_at),
        "generated_at": generated_at,
        "runtime_artifacts": {
            "camera_audio_profile": str(profile_path),
            "detector_feedback": str(feedback_path),
            "motion_feedback": str(motion_feedback_path),
            "audio_feedback": str(audio_feedback_path),
            "motion_profile": str(motion_profile_path),
            "audio_profile": str(audio_profile_path),
        },
        "runtime_reload_contract": "detectors reload by artifact_run_id and generated_at",
    }


def percentile(values, percent):
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * (percent / 100)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def summarize(values):
    values = [float(value) for value in values]
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 6),
        "p50": round(percentile(values, 50), 6),
        "p90": round(percentile(values, 90), 6),
        "max": round(max(values), 6),
    }


def rate(count, total):
    total = int(total or 0)
    if total <= 0:
        return 0.0
    return round(float(count) / total, 6)


def monotonic_timestamps(records):
    timestamps = []
    for record in records:
        value = sync_timestamp(record)
        if value > 0 and record.get("session_id"):
            timestamps.append(value)
    return sorted(timestamps)


def sync_timestamp(record):
    try:
        return int(record.get("timestamp_monotonic_ns", 0) or 0)
    except (TypeError, ValueError):
        return 0


def sync_validation_summary(records):
    records = list(records)
    timestamp_missing = sum(1 for record in records if sync_timestamp(record) <= 0)
    session_missing = sum(1 for record in records if not record.get("session_id"))
    eligible = sum(1 for record in records if sync_timestamp(record) > 0 and record.get("session_id"))
    return {
        "total": len(records),
        "eligible": eligible,
        "invalid": len(records) - eligible,
        "missing_timestamp": timestamp_missing,
        "missing_session_id": session_missing,
        "requires_timestamp_monotonic_ns": True,
        "requires_session_id": True,
    }


def nearest_offsets_ms(source_timestamps, target_timestamps):
    if not source_timestamps or not target_timestamps:
        return []
    targets = sorted(target_timestamps)
    offsets = []
    for timestamp in sorted(source_timestamps):
        position = bisect.bisect_left(targets, timestamp)
        candidates = []
        if position < len(targets):
            candidates.append(abs(targets[position] - timestamp))
        if position > 0:
            candidates.append(abs(targets[position - 1] - timestamp))
        if candidates:
            offsets.append(min(candidates) / 1_000_000.0)
    return offsets


def build_sync_profile(motion_records, audio_records, *, motion_profile, audio_profile):
    motion_timestamps = monotonic_timestamps(motion_records)
    audio_timestamps = monotonic_timestamps(audio_records)
    motion_to_audio_offsets = nearest_offsets_ms(motion_timestamps, audio_timestamps)
    audio_to_motion_offsets = nearest_offsets_ms(audio_timestamps, motion_timestamps)
    paired_count = min(len(motion_to_audio_offsets), len(audio_to_motion_offsets))
    target_hits = sum(1 for value in motion_to_audio_offsets if value <= SYNC_TARGET_WINDOW_MS)

    motion_total = int(motion_profile.get("source", {}).get("total_track_vector_count", len(motion_records)) or 0)
    audio_total = int(audio_profile.get("source", {}).get("total_audio_vector_count", len(audio_records)) or 0)
    if motion_total <= 0 and audio_total <= 0:
        status = "no_camera_audio_vectors"
    elif motion_total <= 0:
        status = "no_motion_vectors"
    elif audio_total <= 0:
        status = "no_audio_vectors"
    elif paired_count <= 0:
        status = "no_sync_pairs"
    elif rate(target_hits, len(motion_to_audio_offsets)) < 0.5:
        status = "low_sync"
    else:
        status = "ok"

    sync_alignment_rate = rate(target_hits, len(motion_to_audio_offsets))
    return {
        "type": "camera_audio_analyzer_profile",
        "schema": "camera_audio_profile_v1",
        "status": status,
        "generated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "source": {
            "track_vector_count": motion_total,
            "audio_vector_count": audio_total,
            "motion_timestamp_count": len(motion_timestamps),
            "audio_timestamp_count": len(audio_timestamps),
        },
        "profiles": {
            "motion": {
                "status": motion_profile.get("status", "unknown"),
                "schema": motion_profile.get("schema", "unknown"),
                "record_count": motion_profile.get("source", {}).get("record_count", 0),
                "total_track_vector_count": motion_total,
            },
            "audio": {
                "status": audio_profile.get("status", "unknown"),
                "schema": audio_profile.get("schema", "unknown"),
                "confirmed_speech_record_count": audio_profile.get("source", {}).get("confirmed_speech_record_count", 0),
                "total_audio_vector_count": audio_total,
                "overlay_observation_count": audio_profile.get("source", {}).get("overlay_observation_count", 0),
                "filtered_readable_wav_count": audio_profile.get("source", {}).get("filtered_readable_wav_count", 0),
            },
        },
        "sync": {
            "clock": "timestamp_monotonic_ns",
            "target_window_ms": SYNC_TARGET_WINDOW_MS,
            "paired_sample_count": paired_count,
            "motion_to_audio_offset_ms": summarize(motion_to_audio_offsets),
            "audio_to_motion_offset_ms": summarize(audio_to_motion_offsets),
            "within_50ms_rate": rate(sum(1 for value in motion_to_audio_offsets if value <= 50.0), len(motion_to_audio_offsets)),
            "within_100ms_rate": rate(sum(1 for value in motion_to_audio_offsets if value <= 100.0), len(motion_to_audio_offsets)),
            "within_250ms_rate": sync_alignment_rate,
        },
        "sync_validation": {
            "motion": sync_validation_summary(motion_records),
            "audio": sync_validation_summary(audio_records),
        },
        "learning": {
            "motion_profile_learning_rate": motion_profile.get("learning", {}).get("profile_learning_rate", 0.0),
            "audio_confirmed_speech_rate": rate(
                audio_profile.get("source", {}).get("confirmed_speech_record_count", 0),
                audio_total,
            ),
            "sync_alignment_rate": sync_alignment_rate,
            "detector_feedback_ready": status == "ok",
            "feedback_targets": {
                "motion_profile": str(DEFAULT_MOTION_PROFILE_PATH),
                "audio_profile": str(DEFAULT_AUDIO_PROFILE_PATH),
            },
        },
        "recommendations": {
            "use_monotonic_sync": True,
            "keep_overlay_record_all_chunks": True,
            "target_audio_motion_sync_ms": SYNC_TARGET_WINDOW_MS,
            "minimum_sync_alignment_rate": 0.5,
        },
    }


def build_detector_feedback(profile, *, motion_profile, audio_profile):
    sync = profile.get("sync", {})
    learning = profile.get("learning", {})
    motion_recommendations = motion_profile.get("recommendations", {})
    audio_recommendations = audio_profile.get("recommendations", {})
    feedback_ready = bool(learning.get("detector_feedback_ready"))
    return {
        "type": "camera_audio_detector_feedback",
        "schema": "detector_feedback_v1",
        "generated_at": profile.get("generated_at"),
        "status": "ready" if feedback_ready else "blocked",
        "reason": profile.get("status"),
        "sync": {
            "clock": sync.get("clock", "timestamp_monotonic_ns"),
            "target_window_ms": sync.get("target_window_ms", SYNC_TARGET_WINDOW_MS),
            "paired_sample_count": sync.get("paired_sample_count", 0),
            "within_50ms_rate": sync.get("within_50ms_rate", 0.0),
            "within_100ms_rate": sync.get("within_100ms_rate", 0.0),
            "within_250ms_rate": sync.get("within_250ms_rate", 0.0),
            "motion_to_audio_offset_ms": sync.get("motion_to_audio_offset_ms", {"count": 0}),
        },
        "training": {
            "ready": feedback_ready,
            "minimum_sync_alignment_rate": profile.get("recommendations", {}).get("minimum_sync_alignment_rate", 0.5),
            "motion_profile_learning_rate": learning.get("motion_profile_learning_rate", 0.0),
            "audio_confirmed_speech_rate": learning.get("audio_confirmed_speech_rate", 0.0),
        },
        "motion_detector": {
            "profile_status": profile.get("profiles", {}).get("motion", {}).get("status", "unknown"),
            "profile_path": str(DEFAULT_MOTION_PROFILE_PATH),
            "recommended_runtime": {
                "sensitivity": motion_recommendations.get("sensitivity"),
                "min_motion_ratio": motion_recommendations.get("min_motion_ratio"),
                "min_region_pixels": motion_recommendations.get("min_region_pixels"),
                "person_min_confidence": motion_recommendations.get("person_min_confidence"),
                "semantic_cache_iou_threshold": motion_recommendations.get("semantic_cache_iou_threshold"),
            },
        },
        "audio_detector": {
            "profile_status": profile.get("profiles", {}).get("audio", {}).get("status", "unknown"),
            "profile_path": str(DEFAULT_AUDIO_PROFILE_PATH),
            "recommended_runtime": {
                "rms_threshold": audio_recommendations.get("rms_threshold"),
                "peak_threshold": audio_recommendations.get("peak_threshold"),
                "confirmation_chunks": audio_recommendations.get("confirmation_chunks"),
                "silence_hold_chunks": audio_recommendations.get("silence_hold_chunks"),
                "prefer_filtered_wav_for_audio_review": audio_recommendations.get("prefer_filtered_wav_for_audio_review"),
                "filtered_wav_ready": audio_recommendations.get("filtered_wav_ready"),
            },
        },
    }
def write_profile(profile, profile_path):
    profile_path = Path(profile_path)
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(profile, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def analyze_camera_audio(
    *,
    track_data_dir=DEFAULT_TRACK_DATA_DIR,
    audio_data_dir=DEFAULT_AUDIO_DATA_DIR,
    motion_profile_path=DEFAULT_MOTION_PROFILE_PATH,
    audio_profile_path=DEFAULT_AUDIO_PROFILE_PATH,
    filtering_data_dir=DEFAULT_FILTERING_DATA_DIR,
    profile_path=DEFAULT_PROFILE_PATH,
    feedback_path=DEFAULT_FEEDBACK_PATH,
    motion_feedback_path=DEFAULT_MOTION_FEEDBACK_PATH,
    audio_feedback_path=DEFAULT_AUDIO_FEEDBACK_PATH,
):
    motion_module = load_module("integrated_motion_analyzer", MOTION_ANALYZER_PATH)
    audio_module = load_module("integrated_audio_analyzer", AUDIO_ANALYZER_PATH)
    track_data_dir = Path(track_data_dir)
    audio_data_dir = Path(audio_data_dir)
    motion_profile = motion_module.analyze_track_data(track_data_dir, Path(motion_profile_path))
    audio_profile = audio_module.analyze_audio_data(audio_data_dir, Path(audio_profile_path), Path(filtering_data_dir))
    motion_records = list(motion_module.iter_track_vectors(track_data_dir) or [])
    audio_records = list(audio_module.iter_audio_vectors(audio_data_dir) or [])
    profile = build_sync_profile(
        motion_records,
        audio_records,
        motion_profile=motion_profile,
        audio_profile=audio_profile,
    )
    profile["artifact_version"] = runtime_artifact_version(
        profile.get("generated_at"),
        profile_path=profile_path,
        feedback_path=feedback_path,
        motion_feedback_path=motion_feedback_path,
        audio_feedback_path=audio_feedback_path,
        motion_profile_path=motion_profile_path,
        audio_profile_path=audio_profile_path,
    )
    write_profile(profile, profile_path)
    feedback = build_detector_feedback(profile, motion_profile=motion_profile, audio_profile=audio_profile)
    feedback["artifact_version"] = profile["artifact_version"]
    write_profile(feedback, feedback_path)
    write_profile(feedback, motion_feedback_path)
    write_profile(feedback, audio_feedback_path)
    return profile


def main():
    parser = argparse.ArgumentParser(description="Analyze camera motion and audio together, then update detector profiles.")
    parser.add_argument("--track-data-dir", type=Path, default=DEFAULT_TRACK_DATA_DIR)
    parser.add_argument("--audio-data-dir", type=Path, default=DEFAULT_AUDIO_DATA_DIR)
    parser.add_argument("--motion-profile-path", type=Path, default=DEFAULT_MOTION_PROFILE_PATH)
    parser.add_argument("--audio-profile-path", type=Path, default=DEFAULT_AUDIO_PROFILE_PATH)
    parser.add_argument("--filtering-data-dir", type=Path, default=DEFAULT_FILTERING_DATA_DIR)
    parser.add_argument("--profile-path", type=Path, default=DEFAULT_PROFILE_PATH)
    parser.add_argument("--feedback-path", type=Path, default=DEFAULT_FEEDBACK_PATH)
    parser.add_argument("--motion-feedback-path", type=Path, default=DEFAULT_MOTION_FEEDBACK_PATH)
    parser.add_argument("--audio-feedback-path", type=Path, default=DEFAULT_AUDIO_FEEDBACK_PATH)
    args = parser.parse_args()
    profile = analyze_camera_audio(
        track_data_dir=args.track_data_dir,
        audio_data_dir=args.audio_data_dir,
        motion_profile_path=args.motion_profile_path,
        audio_profile_path=args.audio_profile_path,
        filtering_data_dir=args.filtering_data_dir,
        profile_path=args.profile_path,
        feedback_path=args.feedback_path,
        motion_feedback_path=args.motion_feedback_path,
        audio_feedback_path=args.audio_feedback_path,
    )
    print(
        "CAMERA_AUDIO_ANALYZER_PROFILE_WRITTEN "
        f"status={profile['status']} "
        f"motion={profile['profiles']['motion']['status']} "
        f"audio={profile['profiles']['audio']['status']} "
        f"sync_pairs={profile['sync']['paired_sample_count']} "
        f"sync_rate={profile['sync']['within_250ms_rate']} "
        f"profile={args.profile_path}"
    )


if __name__ == "__main__":
    main()









