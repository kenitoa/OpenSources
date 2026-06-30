import importlib.util
import json
import os
import tempfile
import wave
from pathlib import Path


APP_PATH = Path(__file__).resolve().parent / "desktop_mike_app.py"


def load_app_module():
    spec = importlib.util.spec_from_file_location("desktop_mike_app", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSoundDevice:
    @staticmethod
    def query_devices():
        return [
            {"name": "PC Speaker loopback", "max_input_channels": 2, "hostapi": 1},
            {"name": "Microphone Array", "max_input_channels": 2, "hostapi": 0},
            {"name": "USB Microphone", "max_input_channels": 1, "hostapi": 0},
            {"name": "Stereo Mix", "max_input_channels": 2, "hostapi": 0},
            {"name": "USB Microphone", "max_input_channels": 1, "hostapi": 1},
        ]

    @staticmethod
    def query_hostapis():
        return [{"name": "MME"}, {"name": "Windows DirectSound"}]


def verify_device_helpers(module):
    devices = module.list_input_devices(FakeSoundDevice)
    assert devices == [
        (1, "1 | Microphone Array | inputs 2 | MME"),
        (2, "2 | USB Microphone | inputs 1 | MME"),
    ]
    assert module.parse_device_label("2 | USB Microphone | inputs 1 | MME") == 2
    assert module.parse_device_label("") is None
    assert module.parse_device_label("-1 | invalid") is None


def verify_env_helpers(module):
    old_value = os.environ.get("AUDIO_INTERFACE_SAMPLE_RATE")
    try:
        os.environ["AUDIO_INTERFACE_SAMPLE_RATE"] = "4000"
        assert module.get_sample_rate() == 8000
        os.environ["AUDIO_INTERFACE_SAMPLE_RATE"] = "48000"
        assert module.get_sample_rate() == 48000
        os.environ["AUDIO_INTERFACE_SAMPLE_RATE"] = "bad"
        assert module.get_sample_rate() == module.DEFAULT_SAMPLE_RATE
    finally:
        if old_value is None:
            os.environ.pop("AUDIO_INTERFACE_SAMPLE_RATE", None)
        else:
            os.environ["AUDIO_INTERFACE_SAMPLE_RATE"] = old_value


def verify_level_math(module):
    silence = (0).to_bytes(2, "little", signed=True) * 8
    level, peak = module.calculate_pcm16_level(silence)
    assert level == 0.0
    assert peak == 0.0

    loud_sample = (16384).to_bytes(2, "little", signed=True)
    raw = loud_sample * 8
    level, peak = module.calculate_pcm16_level(raw)
    assert 49.0 <= level <= 51.0
    assert 49.0 <= peak <= 51.0


def verify_wav_write(module):
    raw = (1000).to_bytes(2, "little", signed=True) * 160
    with tempfile.TemporaryDirectory() as temp_dir:
        target = Path(temp_dir) / "sample.wav"
        module.write_wav_recording(target, [raw], sample_rate=16000, channels=1)
        assert target.exists()
        with wave.open(str(target), "rb") as wav_file:
            assert wav_file.getnchannels() == 1
            assert wav_file.getsampwidth() == 2
            assert wav_file.getframerate() == 16000
            assert wav_file.getnframes() == 160


def verify_detector_connection(module):
    assert module.audio_detector_ready() is True
    speech = (6000).to_bytes(2, "little", signed=True) * 512
    with tempfile.TemporaryDirectory() as temp_dir:
        paired_path = Path(temp_dir) / "camera-audio-pairs.jsonl"
        detector = module.AudioDetectorFeature(
            audio_data_dir=Path(temp_dir),
            paired_data_path=paired_path,
            session_context={"collection_mode": "verification"},
        )
        settings = module.audio_settings_from_profile()
        first = detector.process_chunk(speech, sample_rate=16000, channels=1, settings=settings)
        second = detector.process_chunk(speech, sample_rate=16000, channels=1, settings=settings)
        assert first.vector is None
        assert second.vector is not None
        lines = paired_path.read_text(encoding="utf-8").splitlines()
        assert lines
        record = json.loads(lines[0])
        assert record["type"] == "camera_audio_pair_line"
        assert record["role"] == "audio data"


def verify_standalone_detector_default(module):
    old_value = os.environ.get("AUDIO_INTERFACE_DETECTOR_ENABLED")
    try:
        os.environ.pop("AUDIO_INTERFACE_DETECTOR_ENABLED", None)
        assert module.get_detector_enabled() is False
        os.environ["AUDIO_INTERFACE_DETECTOR_ENABLED"] = "1"
        assert module.get_detector_enabled() is True
    finally:
        if old_value is None:
            os.environ.pop("AUDIO_INTERFACE_DETECTOR_ENABLED", None)
        else:
            os.environ["AUDIO_INTERFACE_DETECTOR_ENABLED"] = old_value


def verify_capture_contract(module):
    contract = module.mike_inputer_capture_contract()
    assert contract["owner"] == "Audio/Mike inputer"
    assert contract["mode"] == "standalone_microphone"
    assert contract["recording_switch"] == "manual_record_button"
    assert contract["wav_output"] == "data/rowData"
    assert contract["detector_output"] == "data/camera-audio-pairs.jsonl"
    assert contract["detector_context"]["collection_mode"] == "standalone_microphone"
    assert contract["detector_context"]["record_all_chunks"] is False
    assert contract["detector_context"]["enabled_by_env"] == "AUDIO_INTERFACE_DETECTOR_ENABLED"
    assert contract["standalone_detector_default"] is False
    assert module.AUDIO_DATA_DIR.name == "rowData"
    assert module.AUDIO_DATA_DIR.parent.name == "data"


def main():
    module = load_app_module()
    verify_capture_contract(module)
    verify_device_helpers(module)
    verify_env_helpers(module)
    verify_level_math(module)
    verify_wav_write(module)
    verify_detector_connection(module)
    verify_standalone_detector_default(module)
    print("MIKE_INPUTER_VERIFICATION_PASSED devices=2 wav_frames=160 detector=ok")


if __name__ == "__main__":
    main()



