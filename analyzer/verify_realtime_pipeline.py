import importlib.util
import json
import math
import tempfile
import wave
from array import array
from pathlib import Path


PIPELINE_PATH = Path(__file__).resolve().parent / "run_realtime_pipeline.py"


def load_pipeline():
    spec = importlib.util.spec_from_file_location("run_realtime_pipeline", PIPELINE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_track(path, start_ns=1_000_000_000):
    records = [{"type": "session_start", "session_id": "motion-realtime", "schema": "track_vector_v3"}]
    for index in range(4):
        records.append({
            "type": "track_vector",
            "schema": "track_vector_v3",
            "session_id": "motion-realtime",
            "track_id": index + 1,
            "frame_index": index + 1,
            "timestamp_monotonic_ns": start_ns + index * 80_000_000,
            "object_label": "person" if index % 2 == 0 else "non_person",
            "object_confidence": 0.7 if index % 2 == 0 else 0.3,
            "person_classification": {"features": {"aspect_ratio": 0.45, "height_ratio": 0.4, "width_ratio": 0.14}},
            "motion_ratio": 0.02,
            "changed_pixels": 80,
            "bounds": {"x": 10, "y": 10, "width": 30, "height": 70, "area": 2100},
        })
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def write_audio(path, start_ns=1_000_000_000, extra=False):
    records = [{"type": "session_start", "session_id": "audio-realtime", "schema": "audio_vector_v1"}]
    count = 5 if extra else 4
    for index in range(count):
        speech = index % 2 == 0
        records.append({
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "audio-realtime",
            "event_id": index + 1 if speech else 0,
            "chunk_index": index + 1,
            "timestamp_monotonic_ns": start_ns + index * 80_000_000 + 4_000_000,
            "confirmed": speech,
            "record_kind": "confirmed_speech" if speech else "overlay_observation",
            "speech_detected": speech,
            "rms": 0.07 if speech else 0.002,
            "peak": 0.16 if speech else 0.006,
            "dbfs": -24.0 if speech else -80.0,
            "zero_crossing_rate": 0.09 if speech else 0.01,
            "duration_seconds": 0.064,
            "clipping_ratio": 0.0,
        })
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def write_wav(path, *, sample_rate=16000):
    samples = array("h")
    for index in range(sample_rate // 2):
        t = index / sample_rate
        voice = math.sin(2.0 * math.pi * 440.0 * t) * 4200
        hum = math.sin(2.0 * math.pi * 50.0 * t) * 1400
        samples.append(int(voice + hum))
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(samples.tobytes())


def main():
    pipeline = load_pipeline()
    source_text = PIPELINE_PATH.read_text(encoding="utf-8")
    assert source_text.count("DEFAULT_PAIRED_DATA_PATH =") == 1
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        track_data = root / "track data"
        audio_data = root / "audio data"
        state_path = root / "state" / "realtime_pipeline_state.json"
        paired_data_path = root / "data" / "camera-audio-pairs.jsonl"
        training_paired_data_path = root / "data" / "trainingData" / "camera-audio-training-pairs.jsonl"
        raw_data_dir = root / "data" / "rowData"
        filtering_data_dir = root / "data" / "filteringData"
        transform_manifest_path = root / "data" / "audio-transform-manifest.jsonl"
        motion_profile_path = root / "Camera" / "motion detector" / "motion_profile.json"
        audio_profile_path = root / "Audio" / "audio detector" / "audio_profile.json"
        profile_path = root / "analyzer" / "camera_audio_profile.json"
        feedback_path = root / "analyzer" / "detector_feedback.json"
        motion_feedback_path = root / "Camera" / "motion detector" / "camera_audio_feedback.json"
        audio_feedback_path = root / "Audio" / "audio detector" / "camera_audio_feedback.json"
        artifact_dir = root / "analyzer" / "training_artifacts"
        motion_model_path = root / "Camera" / "motion detector" / "motion_model_weights.json"
        audio_model_path = root / "Audio" / "audio detector" / "audio_model_weights.json"
        sync_model_path = artifact_dir / "sync_model_weights.json"
        manifest_path = artifact_dir / "training_manifest.json"
        runtime_task_dir = root / "data" / "runtimeTasks"
        track_data.mkdir()
        audio_data.mkdir()
        write_track(track_data / "track-session-20260630-000000-realtime.jsonl")
        audio_path = audio_data / "audio-session-20260630-000000-realtime.jsonl"
        raw_data_dir.mkdir(parents=True)
        wav_path = raw_data_dir / "camera-audio-test.wav"
        live_test_wav_path = raw_data_dir / "live-camera-audio-test-20260630-000000.wav"
        write_audio(audio_path)
        write_wav(wav_path)
        write_wav(live_test_wav_path)
        old_default_raw = pipeline.DEFAULT_RAW_DATA_DIR
        pipeline.DEFAULT_RAW_DATA_DIR = raw_data_dir
        default_snapshot = pipeline.source_snapshot(track_data, audio_data, raw_data_dir=raw_data_dir)
        assert default_snapshot["legacy_session_files_included"] is False
        assert not any("track-session-" in item["path"] for item in default_snapshot["file_fingerprints"])
        assert default_snapshot["ignored_test_wav_count"] == 1
        assert str(live_test_wav_path) in default_snapshot["ignored_test_wav_paths"]
        assert not any("live-camera-audio-test-" in item["path"] for item in default_snapshot["file_fingerprints"])
        legacy_snapshot = pipeline.source_snapshot(track_data, audio_data, raw_data_dir=raw_data_dir, include_legacy_session_files=True)
        assert legacy_snapshot["legacy_session_files_included"] is True
        assert any("track-session-" in item["path"] for item in legacy_snapshot["file_fingerprints"])
        assert legacy_snapshot["content_hash"]

        common_args = {
            "track_data_dir": track_data,
            "audio_data_dir": audio_data,
            "paired_data_path": training_paired_data_path,
            "raw_data_dir": raw_data_dir,
            "filtering_data_dir": filtering_data_dir,
            "transform_manifest_path": transform_manifest_path,
            "state_path": state_path,
            "motion_profile_path": motion_profile_path,
            "audio_profile_path": audio_profile_path,
            "profile_path": profile_path,
            "feedback_path": feedback_path,
            "motion_feedback_path": motion_feedback_path,
            "audio_feedback_path": audio_feedback_path,
            "artifact_dir": artifact_dir,
            "motion_model_path": motion_model_path,
            "audio_model_path": audio_model_path,
            "sync_model_path": sync_model_path,
            "manifest_path": manifest_path,
            "runtime_task_dir": runtime_task_dir,
            "include_legacy_session_files": True,
        }
        first = pipeline.run_realtime_pipeline(**common_args, force=True, reason="test-force")
        assert first["status"] == "ok"
        assert first["sync_pairs"] == 4
        assert first["training_pairs"] == 4
        assert first["detector_outputs"]["paired_data"] == str(training_paired_data_path)
        assert first["detector_outputs"]["raw_audio_data"] == str(raw_data_dir)
        assert first["detector_outputs"]["filtered_audio_data"] == str(filtering_data_dir)
        assert first["audio_transform"]["source_wav_count"] == 1
        assert first["audio_transform"]["ignored_test_wav_count"] == 1
        assert first["audio_transform"]["processed_count"] == 1
        assert (raw_data_dir / wav_path.name).exists()
        assert (filtering_data_dir / "camera-audio-test-filtered.wav").exists()
        assert transform_manifest_path.exists()
        assert training_paired_data_path.exists()
        paired_lines = training_paired_data_path.read_text(encoding="utf-8").splitlines()
        assert json.loads(paired_lines[0])["role"] == "track data"
        assert json.loads(paired_lines[1])["role"] == "audio data"
        assert state_path.exists()

        skipped = pipeline.run_realtime_pipeline(**common_args, reason="test-interval")
        assert skipped["status"] == "skipped"
        assert skipped["reason"] == "no_source_change"
        before_hash_change = pipeline.source_snapshot(track_data, audio_data, raw_data_dir=raw_data_dir, include_legacy_session_files=True)
        original_text = audio_path.read_text(encoding="utf-8")
        rewritten_text = original_text.replace('"rms": 0.07', '"rms": 0.08', 1)
        assert len(rewritten_text.encode("utf-8")) == len(original_text.encode("utf-8"))
        audio_path.write_text(rewritten_text, encoding="utf-8")
        after_hash_change = pipeline.source_snapshot(track_data, audio_data, raw_data_dir=raw_data_dir, include_legacy_session_files=True)
        assert after_hash_change["total_bytes"] == before_hash_change["total_bytes"]
        assert after_hash_change["content_hash"] != before_hash_change["content_hash"]
        hash_changed = pipeline.run_realtime_pipeline(**common_args, reason="test-interval-hash-changed")
        assert hash_changed["status"] == "ok"
        assert hash_changed["reason"] == "source_hash_changed"

        write_audio(audio_path, extra=True)
        changed = pipeline.run_realtime_pipeline(**common_args, reason="test-interval-changed")
        assert changed["status"] == "ok"
        assert changed["reason"] in {"source_hash_changed", "source_mtime_changed", "source_size_changed"}
        assert changed["training_pairs"] >= 4
        assert changed["audio_transform"]["skipped_count"] + changed["audio_transform"]["processed_count"] >= 1
        changed_lines = [json.loads(line) for line in training_paired_data_path.read_text(encoding="utf-8").splitlines()]
        assert len(changed_lines) >= 8
        assert changed_lines[0]["role"] == "track data"
        assert changed_lines[1]["role"] == "audio data"
        pipeline.DEFAULT_RAW_DATA_DIR = old_default_raw

    print("CAMERA_AUDIO_REALTIME_PIPELINE_VERIFICATION_PASSED force=ok skip=ok changed=ok transform=ok")


if __name__ == "__main__":
    main()





