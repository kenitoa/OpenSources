import importlib.util
import json
import tempfile
from pathlib import Path


ANALYZER_PATH = Path(__file__).resolve().parent / "analyze_audio_data.py"


def load_analyzer():
    spec = importlib.util.spec_from_file_location("analyze_audio_data", ANALYZER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def verify_wrapper_contract(analyzer):
    assert analyzer.WRAPPER_MODE == "compatibility_delegate"
    assert analyzer.ROOT_ANALYZER_PATH.name == "audio_analysis.py"
    assert analyzer.analyze_audio_data is analyzer._module.analyze_audio_data
    assert analyzer.build_profile is analyzer._module.build_profile
    assert "analyze_audio_data" in analyzer.DELEGATED_SYMBOLS


def write_sample_session(path):
    records = [
        {"type": "session_start", "session_id": "s1", "schema": "audio_vector_v1"},
        {
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "s1",
            "event_id": 1,
            "chunk_index": 1,
            "rms": 0.05,
            "peak": 0.12,
            "dbfs": -26.0,
            "zero_crossing_rate": 0.08,
            "duration_seconds": 0.064,
            "speech_detected": True,
            "clipping_ratio": 0.0,
        },
        {
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "s1",
            "event_id": 1,
            "chunk_index": 2,
            "rms": 0.08,
            "peak": 0.18,
            "dbfs": -22.0,
            "zero_crossing_rate": 0.1,
            "duration_seconds": 0.064,
            "speech_detected": True,
            "clipping_ratio": 0.0,
        },
    ]
    path.write_text("\n".join(json.dumps(record, ensure_ascii=True) for record in records) + "\n", encoding="utf-8")


def write_overlay_observation_session(path):
    records = [
        {"type": "session_start", "session_id": "s2", "schema": "audio_vector_v1"},
        {
            "type": "audio_vector",
            "schema": "audio_vector_v1",
            "session_id": "s2",
            "event_id": 0,
            "chunk_index": 1,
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
    verify_wrapper_contract(analyzer)
    with tempfile.TemporaryDirectory() as temp_dir:
        audio_data = Path(temp_dir) / "audio data"
        audio_data.mkdir()
        profile_path = Path(temp_dir) / "audio_profile.json"
        write_sample_session(audio_data / "audio-session-20260629-000000-test.jsonl")
        profile = analyzer.analyze_audio_data(audio_data, profile_path)
        assert profile["status"] == "low_sample"
        assert profile["source"]["record_count"] == 2
        assert profile["source"]["total_audio_vector_count"] == 2
        assert profile["source"]["confirmed_speech_record_count"] == 2
        assert profile["source"]["overlay_observation_count"] == 0
        assert profile["interpretation"]["threshold_learning_uses_confirmed_speech_only"] is True
        assert profile["interpretation"]["overlay_observations_are_not_confirmed_speech"] is True
        assert profile["processing_contract"]["live_detection_uses_filtered_wav"] is False
        assert profile["processing_contract"]["filtered_wav_does_not_replace_live_pcm_detection"] is True
        assert profile["recommendations"]["rms_threshold"] >= 0.005
        assert profile_path.exists()

    with tempfile.TemporaryDirectory() as temp_dir:
        audio_data = Path(temp_dir) / "audio data"
        audio_data.mkdir()
        profile_path = Path(temp_dir) / "audio_profile.json"
        write_overlay_observation_session(audio_data / "audio-session-20260629-000001-test.jsonl")
        profile = analyzer.analyze_audio_data(audio_data, profile_path)
        assert profile["status"] == "no_confirmed_speech_vectors"
        assert profile["source"]["record_count"] == 0
        assert profile["source"]["total_audio_vector_count"] == 1
        assert profile["source"]["confirmed_speech_record_count"] == 0
        assert profile["source"]["overlay_observation_count"] == 1
        assert profile["source"]["speech_detected_count"] == 0
        assert profile["interpretation"]["total_audio_vectors"] == 1
        assert profile["interpretation"]["confirmed_speech_vectors"] == 0
        assert profile["interpretation"]["overlay_observation_vectors"] == 1
    print("AUDIO_ANALYZER_VERIFICATION_PASSED records=2")


if __name__ == "__main__":
    main()
