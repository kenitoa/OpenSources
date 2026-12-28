import importlib.util
import json
import tempfile
from pathlib import Path


DETECTOR_DIR = Path(__file__).resolve().parent


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, DETECTOR_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample_bytes(value, count):
    return int(value).to_bytes(2, "little", signed=True) * count


def read_pair_lines(module, path):
    return [module.json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def main():
    audio_core = load_module("audio_core")
    detector_module = load_module("audio_detector_feature")

    silence = sample_bytes(0, 512)
    silence_analysis = audio_core.analyze_pcm16_audio(silence, sample_rate=16000)
    assert silence_analysis.silence_detected is True
    assert silence_analysis.speech_detected is False

    speech = sample_bytes(6000, 512)
    speech_analysis = audio_core.analyze_pcm16_audio(speech, sample_rate=16000)
    assert speech_analysis.speech_detected is True
    assert 0.18 <= speech_analysis.rms <= 0.19

    with tempfile.TemporaryDirectory() as temp_dir:
        paired_path = Path(temp_dir) / "camera-audio-pairs.jsonl"
        detector = detector_module.AudioDetectorFeature(
            audio_data_dir=Path(temp_dir),
            paired_data_path=paired_path,
            session_context={"collection_mode": "motion_overlay", "motion_session_id": "m-test"},
        )
        settings = detector_module.AudioSettings(rms_threshold=0.01, peak_threshold=0.02, confirmation_chunks=2)
        first = detector.process_chunk(speech, sample_rate=16000, channels=1, settings=settings, timestamp=1.0, monotonic_ns=1000)
        second = detector.process_chunk(speech, sample_rate=16000, channels=1, settings=settings, timestamp=1.1, monotonic_ns=2000)
        assert first.vector is None
        assert second.vector is not None
        records = read_pair_lines(detector_module, paired_path)
        assert len(records) == 1
        assert records[0]["type"] == "camera_audio_pair_line"
        assert records[0]["schema"] == "camera_audio_pair_line_v1"
        assert records[0]["role"] == "audio data"
        assert records[0]["line_index"] == 2
        assert records[0]["record"]["type"] == "audio_vector"
        assert records[0]["record"]["context"]["motion_session_id"] == "m-test"
        assert records[0]["record"]["processing_contract"]["path"] == "live_pcm_callback"
        assert records[0]["record"]["processing_contract"]["uses_filtered_wav"] is False
        assert records[0]["record"]["processing_contract"]["filtered_wav_role"] == "offline_analyzer_review_only"
        assert records[0]["record"]["processing_contract"]["not_stt"] is True
        assert records[0]["record"]["processing_contract"]["not_semantic_or_emotion_analysis"] is True
        assert records[0]["record"]["runtime_artifact_contract"]["priority"][0] == "data/runtimeTasks/camera-audio-detector-latest.task"
        assert records[0]["record"]["runtime_artifact_contract"]["selected_source"] in {"runtime_task_package", "json_weight_model", "signal_baseline_only"}
        assert records[0]["record"]["model_interpretation_contract"]["role"] == "bounded_confidence_adjustment"
        assert records[0]["record"]["model_interpretation_contract"]["not_neural_network"] is True
        assert records[0]["record"]["model_interpretation_contract"]["not_stt"] is True
        assert records[0]["record"]["model_interpretation_contract"]["not_semantic_or_emotion_analysis"] is True
        tone_contract = records[0]["record"]["secondary_labels"]["tone"]["interpretation_contract"]
        assert tone_contract["basis"] == "rms_peak_zcr_signal_proxy"
        assert tone_contract["not_stt"] is True
        assert tone_contract["not_semantic_analysis"] is True
        assert tone_contract["not_emotion_analysis"] is True
        assert tone_contract["not_speaker_identity"] is True
        assert records[0]["record"]["frame_evidence"]["speech_frame_rate"] > 0.0

    with tempfile.TemporaryDirectory() as temp_dir:
        paired_path = Path(temp_dir) / "camera-audio-pairs.jsonl"
        detector = detector_module.AudioDetectorFeature(
            audio_data_dir=Path(temp_dir),
            paired_data_path=paired_path,
            session_context={
                "collection_mode": "motion_overlay",
                "motion_session_id": "m-all",
                "record_all_chunks": True,
            },
        )
        observed = detector.process_chunk(silence, sample_rate=16000, channels=1, timestamp=2.0, monotonic_ns=3000)
        assert observed.vector is not None
        assert observed.vector["confirmed"] is False
        records = read_pair_lines(detector_module, paired_path)
        assert len(records) == 1
        assert records[0]["role"] == "audio data"
        assert records[0]["record"]["context"]["record_all_chunks"] is True
        assert records[0]["record"]["record_kind"] == "overlay_observation"
        assert records[0]["record"]["secondary_labels"]["tone"]["interpretation_contract"]["not_language_understanding"] is True

    with tempfile.TemporaryDirectory() as temp_dir:
        paired_path = Path(temp_dir) / "camera-audio-pairs.jsonl"
        detector = detector_module.AudioDetectorFeature(
            audio_data_dir=Path(temp_dir),
            paired_data_path=paired_path,
            session_context={
                "collection_mode": "motion_overlay",
                "motion_session_id": "m-many",
                "record_all_chunks": True,
            },
            session_max_bytes=900,
        )
        for index in range(6):
            detector.process_chunk(silence, sample_rate=16000, channels=1, timestamp=3.0 + index)
        records = read_pair_lines(detector_module, paired_path)
        assert len(records) == 6
        assert all(record["type"] == "camera_audio_pair_line" for record in records)
        assert all(record["role"] == "audio data" for record in records)

    with tempfile.TemporaryDirectory() as temp_dir:
        task_path = Path(temp_dir) / "camera-audio-detector-latest.task"
        model_payload = {
            "schema": "detector_weight_model_v1",
            "status": "ready",
            "features": ["rms"],
            "model": {"weights": [1.0], "bias": 0.0},
        }
        task_path.write_text(json.dumps({"schema": "camera_audio_detector_task_package_v1", "models": {"audio": model_payload}}, ensure_ascii=True), encoding="utf-8")
        loaded_model = detector_module.load_model_from_detector_task(task_path, "audio")
        assert loaded_model["schema"] == "detector_weight_model_v1"
        assert loaded_model["loaded_from_task_package"] == str(task_path)

    loaded_settings = detector_module.audio_settings_from_profile(DETECTOR_DIR / "audio_profile.json")
    assert loaded_settings.confirmation_chunks >= 1
    print("AUDIO_DETECTOR_VERIFICATION_PASSED speech=True pair_lines=audio_data")


if __name__ == "__main__":
    main()


