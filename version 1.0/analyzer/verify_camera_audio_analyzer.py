import importlib.util
import json
import tempfile
from pathlib import Path


ANALYZER_PATH = Path(__file__).resolve().parent / "analyze_camera_audio.py"


def load_analyzer():
    spec = importlib.util.spec_from_file_location("analyze_camera_audio", ANALYZER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_track_session(path):
    records = [
        {
            "type": "session_start",
            "session_id": "motion-sync-test",
            "schema": "track_vector_v3",
            "model": {"name": "motion_v1_v2_v3_layered_presence", "version": 3},
        }
    ]
    for index, timestamp in enumerate((1_000_000_000, 1_100_000_000, 1_200_000_000), start=1):
        records.append(
            {
                "type": "track_vector",
                "schema": "track_vector_v3",
                "session_id": "motion-sync-test",
                "track_id": 1,
                "frame_index": index,
                "timestamp_monotonic_ns": timestamp,
                "object_label": "person",
                "object_confidence": 0.72,
                "person_classification": {
                    "features": {"aspect_ratio": 0.45 + index * 0.01, "height_ratio": 0.35}
                },
                "v2_1_body_parts": {"parts": {"face": {"x": 10, "y": 10, "width": 4, "height": 3}}},
                "v3_face_parts": {"parts": {"left_eye": {"x": 11, "y": 11, "width": 1, "height": 1}}},
                "motion_ratio": 0.01 + index * 0.001,
                "changed_pixels": 20 + index,
                "bounds": {"x": 10, "y": 10, "width": 24, "height": 60, "area": 1440},
            }
        )
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def write_audio_session(path):
    records = [
        {
            "type": "session_start",
            "session_id": "audio-sync-test",
            "schema": "audio_vector_v1",
            "context": {"collection_mode": "motion_overlay", "motion_session_id": "motion-sync-test"},
        },
        {
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "audio-sync-test",
            "event_id": 1,
            "chunk_index": 1,
            "timestamp_monotonic_ns": 1_010_000_000,
            "rms": 0.05,
            "peak": 0.11,
            "dbfs": -26.0,
            "zero_crossing_rate": 0.08,
            "duration_seconds": 0.064,
            "speech_detected": True,
            "clipping_ratio": 0.0,
        },
        {
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "audio-sync-test",
            "event_id": 1,
            "chunk_index": 2,
            "timestamp_monotonic_ns": 1_095_000_000,
            "rms": 0.07,
            "peak": 0.14,
            "dbfs": -24.0,
            "zero_crossing_rate": 0.09,
            "duration_seconds": 0.064,
            "speech_detected": True,
            "clipping_ratio": 0.0,
        },
        {
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "audio-sync-test",
            "event_id": 0,
            "chunk_index": 3,
            "timestamp_monotonic_ns": 1_350_000_000,
            "rms": 0.0,
            "peak": 0.0,
            "dbfs": -120.0,
            "zero_crossing_rate": 0.0,
            "duration_seconds": 0.064,
            "speech_detected": False,
            "confirmed": False,
            "record_kind": "overlay_observation",
            "clipping_ratio": 0.0,
        },
    ]
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def main():
    analyzer = load_analyzer()
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        track_data = root / "track data"
        audio_data = root / "audio data"
        motion_profile = root / "motion detector" / "motion_profile.json"
        audio_profile = root / "audio detector" / "audio_profile.json"
        unified_profile = root / "analyzer" / "camera_audio_profile.json"
        feedback_profile = root / "analyzer" / "detector_feedback.json"
        motion_feedback = root / "motion detector" / "camera_audio_feedback.json"
        audio_feedback = root / "audio detector" / "camera_audio_feedback.json"
        track_data.mkdir()
        audio_data.mkdir()
        write_track_session(track_data / "track-session-20260630-000000-motion-sync-test.jsonl")
        write_audio_session(audio_data / "audio-session-20260630-000000-audio-sync-test.jsonl")

        profile = analyzer.analyze_camera_audio(
            track_data_dir=track_data,
            audio_data_dir=audio_data,
            motion_profile_path=motion_profile,
            audio_profile_path=audio_profile,
            profile_path=unified_profile,
            feedback_path=feedback_profile,
            motion_feedback_path=motion_feedback,
            audio_feedback_path=audio_feedback,
        )
        assert motion_profile.exists()
        assert audio_profile.exists()
        assert unified_profile.exists()
        assert feedback_profile.exists()
        assert motion_feedback.exists()
        assert audio_feedback.exists()
        assert profile["status"] == "ok"
        assert profile["profiles"]["motion"]["status"] == "ok"
        assert profile["profiles"]["audio"]["status"] == "low_sample"
        assert profile["source"]["track_vector_count"] == 3
        assert profile["source"]["audio_vector_count"] == 3
        assert profile["sync"]["paired_sample_count"] == 3
        assert profile["sync"]["within_250ms_rate"] == 1.0
        assert profile["sync_validation"]["motion"]["eligible"] == 3
        assert profile["sync_validation"]["motion"]["invalid"] == 0
        assert profile["sync_validation"]["audio"]["eligible"] == 3
        assert profile["sync_validation"]["audio"]["invalid"] == 0
        assert profile["sync_validation"]["motion"]["requires_session_id"] is True
        assert profile["learning"]["detector_feedback_ready"] is True
        assert profile["recommendations"]["use_monotonic_sync"] is True
        assert profile["artifact_version"]["artifact_run_id"].startswith("analyze-")
        feedback = json.loads(feedback_profile.read_text(encoding="utf-8"))
        assert feedback["schema"] == "detector_feedback_v1"
        assert feedback["status"] == "ready"
        assert feedback["training"]['ready'] is True
        assert feedback["sync"]['within_250ms_rate'] == 1.0
        assert feedback["artifact_version"]["artifact_run_id"] == profile["artifact_version"]["artifact_run_id"]

    print("CAMERA_AUDIO_ANALYZER_VERIFICATION_PASSED sync_pairs=3 sync_rate=1.0 profiles=motion+audio")


if __name__ == "__main__":
    main()


