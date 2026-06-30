import importlib.util
import json
import math
import tempfile
import wave
from array import array
from pathlib import Path


ANALYZER_PATH = Path(__file__).resolve().parent / "audio_analysis.py"


def load_analyzer():
    spec = importlib.util.spec_from_file_location("audio_analysis", ANALYZER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load audio analyzer: {ANALYZER_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def write_filtered_wav(path, *, sample_rate=16000):
    samples = array("h")
    for index in range(sample_rate // 4):
        t = index / sample_rate
        samples.append(int(math.sin(2.0 * math.pi * 440.0 * t) * 5000))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(samples.tobytes())


def main():
    analyzer = load_analyzer()
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        audio_data = root / "audio data"
        filtering_data = root / "data" / "filteringData"
        audio_data.mkdir()
        profile_path = root / "audio_profile.json"
        transform_profile_path = root / "Transform" / "audio_transform_profile.json"
        write_sample_session(audio_data / "audio-session-20260629-000000-test.jsonl")
        write_filtered_wav(filtering_data / "camera-audio-test-filtered.wav")
        test_filtered_path = filtering_data / "live-camera-audio-test-20260630-000000-filtered.wav"
        write_filtered_wav(test_filtered_path)
        old_default_filtering = analyzer.DEFAULT_FILTERING_DATA_DIR
        analyzer.DEFAULT_FILTERING_DATA_DIR = filtering_data
        profile = analyzer.analyze_audio_data(audio_data, profile_path, filtering_data, transform_profile_path)
        analyzer.DEFAULT_FILTERING_DATA_DIR = old_default_filtering
        assert profile["status"] == "low_sample"
        assert profile["source"]["record_count"] == 2
        assert profile["source"]["total_audio_vector_count"] == 2
        assert profile["source"]["confirmed_speech_record_count"] == 2
        assert profile["source"]["filtered_wav_count"] == 1
        assert profile["source"]["filtered_readable_wav_count"] == 1
        assert profile["filtered_audio"]["ignored_test_wav_count"] == 1
        assert str(test_filtered_path) in profile["filtered_audio"]["ignored_test_wav_paths"]
        assert profile["filtered_audio"]["quality"]["filtered_audio_ready"] is True
        assert profile["recommendations"]["filtered_wav_ready"] is True
        assert transform_profile_path.exists()
        transform_profile = json.loads(transform_profile_path.read_text(encoding="utf-8"))
        assert transform_profile["type"] == "audio_transform_profile"
        assert transform_profile["schema"] == "audio_transform_profile_v1"
        assert transform_profile["status"] == "ready"
        assert transform_profile["recommendations"]["noise_gate_attenuation"] >= 0.10
        assert transform_profile["reproducibility_contract"]["profile_changes_transform_output"] is True
        assert transform_profile["reproducibility_contract"]["manifest_snapshot_field"] == "transform_profile_snapshot"
        assert profile["transform_profile"]["path"] == str(transform_profile_path)
        assert profile["source"]["overlay_observation_count"] == 0
        assert profile["interpretation"]["total_audio_vectors"] == 2
        assert profile["interpretation"]["confirmed_speech_vectors"] == 2
        assert profile["interpretation"]["overlay_observation_vectors"] == 0
        assert profile["interpretation"]["threshold_learning_uses_confirmed_speech_only"] is True
        assert profile["processing_contract"]["live_detection_path"] == "raw_pcm16_microphone_chunks"
        assert profile["processing_contract"]["live_detection_uses_filtered_wav"] is False
        assert profile["processing_contract"]["filtered_wav_does_not_replace_live_pcm_detection"] is True
        assert profile["processing_contract"]["not_stt"] is True
        assert profile["processing_contract"]["not_semantic_or_emotion_analysis"] is True
        assert profile["recommendations"]["rms_threshold"] >= 0.005
        assert profile_path.exists()

    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        audio_data = root / "audio data"
        filtering_data = root / "data" / "filteringData"
        audio_data.mkdir()
        profile_path = root / "audio_profile.json"
        transform_profile_path = root / "Transform" / "audio_transform_profile.json"
        write_overlay_observation_session(audio_data / "audio-session-20260629-000001-test.jsonl")
        profile = analyzer.analyze_audio_data(audio_data, profile_path, filtering_data, transform_profile_path)
        assert profile["status"] == "no_confirmed_speech_vectors"
        assert profile["source"]["record_count"] == 0
        assert profile["source"]["total_audio_vector_count"] == 1
        assert profile["source"]["confirmed_speech_record_count"] == 0
        assert profile["source"]["filtered_readable_wav_count"] == 0
        assert profile["recommendations"]["filtered_wav_ready"] is False
        assert transform_profile_path.exists()
        assert profile["transform_profile"]["status"] == "no_filtered_wav"
        assert profile["source"]["overlay_observation_count"] == 1
        assert profile["source"]["speech_detected_count"] == 0
        assert profile["interpretation"]["total_audio_vectors"] == 1
        assert profile["interpretation"]["confirmed_speech_vectors"] == 0
        assert profile["interpretation"]["overlay_observation_vectors"] == 1
        assert profile["interpretation"]["overlay_observations_are_not_confirmed_speech"] is True

    print("ROOT_AUDIO_ANALYSIS_VERIFICATION_PASSED records=2 overlay_observations=1 filtered_wavs=1 transform_profile=ok")


if __name__ == "__main__":
    main()
