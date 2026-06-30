import importlib.util
import json
import tempfile
from pathlib import Path


PIPELINE_PATH = Path(__file__).resolve().parent / "training_pipeline.py"


def load_pipeline():
    spec = importlib.util.spec_from_file_location("training_pipeline", PIPELINE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_track_session(path):
    records = [{"type": "session_start", "session_id": "motion-train", "schema": "track_vector_v3"}]
    for index in range(8):
        is_person = index % 2 == 0
        height = 80 if is_person else 20
        width = 36 if is_person else 110
        timestamp = 1_000_000_000 + index * 80_000_000
        records.append({
            "type": "track_vector",
            "schema": "track_vector_v3",
            "session_id": "motion-train",
            "track_id": index + 1,
            "frame_index": index + 1,
            "timestamp_monotonic_ns": timestamp,
            "object_label": "person" if is_person else "non_person",
            "object_confidence": 0.72 if is_person else 0.34,
            "person_classification": {"features": {"aspect_ratio": width / height, "height_ratio": height / 180, "width_ratio": width / 320}},
            "motion_ratio": 0.02 if is_person else 0.006,
            "changed_pixels": width * height // 8,
            "velocity": {"speed": 10.0 + index},
            "bounds": {"x": 10, "y": 10, "width": width, "height": height, "area": width * height},
        })
    records.append({
        "type": "track_vector",
        "schema": "track_vector_v3",
        "track_id": 99,
        "frame_index": 99,
        "timestamp_monotonic_ns": 0,
        "object_label": "person",
    })
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def write_audio_session(path):
    records = [{"type": "session_start", "session_id": "audio-train", "schema": "audio_vector_v1"}]
    for index in range(8):
        speech = index % 2 == 0
        timestamp = 1_000_000_000 + index * 80_000_000 + 5_000_000
        records.append({
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "audio-train",
            "event_id": index + 1 if speech else 0,
            "chunk_index": index + 1,
            "timestamp_monotonic_ns": timestamp,
            "confirmed": speech,
            "record_kind": "confirmed_speech" if speech else "overlay_observation",
            "speech_detected": speech,
            "rms": 0.08 if speech else 0.002,
            "peak": 0.18 if speech else 0.006,
            "dbfs": -22.0 if speech else -80.0,
            "zero_crossing_rate": 0.09 if speech else 0.01,
            "duration_seconds": 0.064,
            "clipping_ratio": 0.0,
        })
    records.append({
        "type": "audio_vector",
        "schema": "audio_vector_v1",
        "chunk_index": 99,
        "timestamp_monotonic_ns": 0,
        "speech_detected": True,
        "confirmed": True,
    })
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def main():
    pipeline = load_pipeline()
    source_text = PIPELINE_PATH.read_text(encoding="utf-8")
    assert source_text.count("DEFAULT_PAIRED_DATA_PATH =") == 1
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        track_data = root / "track data"
        audio_data = root / "audio data"
        track_data.mkdir()
        audio_data.mkdir()
        write_track_session(track_data / "track-session-20260630-000000-training.jsonl")
        write_audio_session(audio_data / "audio-session-20260630-000000-training.jsonl")
        manifest = pipeline.train_detector_models(
            track_data_dir=track_data,
            audio_data_dir=audio_data,
            artifact_dir=root / "training_artifacts",
            motion_model_path=root / "motion detector" / "motion_model_weights.json",
            audio_model_path=root / "audio detector" / "audio_model_weights.json",
            sync_model_path=root / "training_artifacts" / "sync_model_weights.json",
            manifest_path=root / "training_artifacts" / "training_manifest.json",
            paired_data_path=root / "data" / "camera-audio-pairs.jsonl",
            runtime_task_dir=root / "data" / "runtimeTasks",
            max_sync_ms=100.0,
        )
        assert manifest["status"] == "ready"
        assert manifest["source"]["paired_sample_count"] == 8
        assert manifest["sync_validation"]["motion"]["eligible"] == 8
        assert manifest["sync_validation"]["motion"]["invalid"] == 1
        assert manifest["sync_validation"]["audio"]["eligible"] == 8
        assert manifest["sync_validation"]["audio"]["invalid"] == 1
        assert manifest["sync_validation"]["motion"]["requires_timestamp_monotonic_ns"] is True
        assert manifest["sync_validation"]["audio"]["requires_session_id"] is True
        assert manifest["audio_interpretation"]["total_audio_vectors"] == 9
        assert manifest["audio_interpretation"]["confirmed_speech_vectors"] == 5
        assert manifest["audio_interpretation"]["overlay_observation_vectors"] == 4
        assert manifest["artifact_version"]["artifact_run_id"].startswith("train-")
        assert manifest["pair_quality"]["audio_reuse"]["status"] == "ok"
        assert manifest["runtime_artifacts"]["paired_training_data"] == str(root / "data" / "camera-audio-pairs.jsonl")
        assert manifest["runtime_artifact_priority"]["priority"][0] == "data/runtimeTasks/camera-audio-detector-latest.task"
        assert manifest["runtime_artifact_priority"]["json_weight_role"] == "compatibility_fallback"
        assert manifest["model_interpretation_contract"]["role"] == "bounded_confidence_adjustment"
        assert manifest["model_interpretation_contract"]["not_neural_network"] is True
        assert manifest["model_interpretation_contract"]["not_stt"] is True
        assert manifest["model_interpretation_contract"]["not_semantic_or_emotion_analysis"] is True
        reuse_motion = [
            {
                "type": "track_vector",
                "schema": "track_vector_v3",
                "session_id": "motion-reuse",
                "track_id": index + 1,
                "frame_index": index + 1,
                "timestamp_monotonic_ns": 2_000_000_000 + index * 5_000_000,
                "object_label": "person",
            }
            for index in range(3)
        ]
        reuse_audio = [{
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "audio-reuse",
            "chunk_index": 7,
            "timestamp_monotonic_ns": 2_005_000_000,
            "speech_detected": True,
            "confirmed": True,
        }]
        reuse_pairs = pipeline.build_paired_records(reuse_motion, reuse_audio, max_sync_ms=20.0)
        reuse_summary = pipeline.paired_audio_reuse_summary(reuse_pairs)
        assert reuse_summary["paired_sample_count"] == 3
        assert reuse_summary["unique_audio_record_count"] == 1
        assert reuse_summary["max_audio_record_reuse"] == 3
        assert reuse_summary["status"] == "reused_audio_records_observed"
        for key in ("motion", "audio", "sync"):
            path = Path(manifest["models"][key])
            assert path.exists()
            model = json.loads(path.read_text(encoding="utf-8"))
            assert model["schema"] == "detector_weight_model_v1"
            assert model["artifact_version"]["artifact_run_id"] == manifest["artifact_version"]["artifact_run_id"]
            assert model["interpretation_contract"]["role"] == "bounded_confidence_adjustment"
            assert model["interpretation_contract"]["model_family"] == "stdlib_json_logistic_weights"
            assert model["interpretation_contract"]["not_neural_network"] is True
            assert model["model"]["quantized_int8_weights"]
            if key == "motion":
                assert "person_evidence_rate" in model["features"]
            if key == "audio":
                assert "speech_frame_rate" in model["features"]
            assert model["optimization"]["stores_int8_quantized_weights"] is True
        assert (root / "training_artifacts" / "training_manifest.json").exists()
        runtime_task = Path(manifest["task_packages"]["runtime_task"])
        latest_task = Path(manifest["task_packages"]["latest_runtime_task"])
        assert runtime_task.exists()
        assert latest_task.exists()
        assert runtime_task.suffix == ".task"
        task_payload = json.loads(runtime_task.read_text(encoding="utf-8"))
        assert task_payload["schema"] == "camera_audio_detector_task_package_v1"
        assert task_payload["artifact_version"]["artifact_run_id"] == manifest["artifact_version"]["artifact_run_id"]
        assert task_payload["runtime_artifact_priority"]["priority"][0] == "data/runtimeTasks/camera-audio-detector-latest.task"
        assert task_payload["model_interpretation_contract"]["role"] == "bounded_confidence_adjustment"
        assert task_payload["model_interpretation_contract"]["not_neural_network"] is True
        assert task_payload["folder_contract"]["pretrained_sample_data"] == "data/SampleData"
        assert task_payload["folder_contract"]["runtime_recorded_data"] == "data/rowData"
        assert task_payload["folder_contract"]["runtime_detector_tasks"] == "data/runtimeTasks"
        assert "motion" in task_payload["models"]
    print("CAMERA_AUDIO_TRAINING_PIPELINE_VERIFICATION_PASSED pairs=8 models=motion+audio+sync task=runtimeTasks")


if __name__ == "__main__":
    main()








