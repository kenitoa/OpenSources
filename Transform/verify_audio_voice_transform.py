import importlib.util
import json
import math
import tempfile
import wave
from array import array
from pathlib import Path


TRANSFORM_PATH = Path(__file__).resolve().parent / "audio_voice_transform.py"


def load_transform():
    spec = importlib.util.spec_from_file_location("audio_voice_transform", TRANSFORM_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load transform module: {TRANSFORM_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_test_wav(path, *, sample_rate=16000, seconds=1.0):
    frame_count = int(sample_rate * seconds)
    samples = array("h")
    for index in range(frame_count):
        t = index / sample_rate
        voice = math.sin(2.0 * math.pi * 440.0 * t) * 5200
        hum = math.sin(2.0 * math.pi * 50.0 * t) * 1800
        hiss = ((index * 37) % 101 - 50) * 8
        samples.append(int(max(-32768, min(32767, voice + hum + hiss))))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(samples.tobytes())
    return path


def write_transform_profile(path):
    profile = {
        "type": "audio_transform_profile",
        "schema": "audio_transform_profile_v1",
        "recommendations": {
            "noise_gate_attenuation": 0.72,
            "noise_gate_threshold_scale": 1.45,
            "target_peak": 0.80,
            "max_gain": 2.2,
            "high_pass_hz": 70.0,
            "low_pass_hz": 7200.0,
            "smoothing_window": 3,
            "soft_limiter": True,
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile, ensure_ascii=True), encoding="utf-8")
    return path


def read_samples(path):
    with wave.open(str(path), "rb") as wav_file:
        params = wav_file.getparams()
        raw = wav_file.readframes(params.nframes)
    samples = array("h")
    samples.frombytes(raw)
    return params, samples


def main():
    transform = load_transform()
    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        source_dir = root / "data" / "rowData"
        raw_dir = root / "data" / "rowData"
        filtered_dir = root / "data" / "filteringData"
        manifest_path = root / "data" / "audio-transform-manifest.jsonl"
        profile_path = write_transform_profile(root / "Transform" / "audio_transform_profile.json")
        source_path = write_test_wav(source_dir / "camera-audio-test.wav")
        test_source_path = write_test_wav(source_dir / "live-camera-audio-test-20260630-000000.wav")
        summary = transform.transform_audio_files(
            source_dir=source_dir,
            raw_data_dir=raw_dir,
            filtering_data_dir=filtered_dir,
            manifest_path=manifest_path,
            profile_path=profile_path,
            force=True,
            exclude_test_wavs=True,
        )
        raw_path = raw_dir / source_path.name
        filtered_path = filtered_dir / "camera-audio-test-filtered.wav"
        assert summary["status"] == "ok"
        assert summary["source_wav_count"] == 1
        assert summary["ignored_test_wav_count"] == 1
        assert str(test_source_path) in summary["ignored_test_wav_paths"]
        assert summary["processed_count"] == 1
        assert summary["profile_source"] == str(profile_path)
        assert summary["transform_profile_snapshot"]["exists"] is True
        assert summary["transform_profile_snapshot"]["sha256"]
        assert summary["transform_profile_snapshot"]["settings"]["noise_gate_attenuation"] == 0.72
        assert summary["latest_manifest_selector"] == "source_path+filtered_path+profile_mtime_ns+profile_sha256"
        assert summary["settings"]["noise_gate_attenuation"] == 0.72
        assert raw_path.exists()
        assert filtered_path.exists()
        assert not (filtered_dir / "live-camera-audio-test-20260630-000000-filtered.wav").exists()
        assert manifest_path.exists()
        source_params, source_samples = read_samples(source_path)
        raw_params, raw_samples = read_samples(raw_path)
        filtered_params, filtered_samples = read_samples(filtered_path)
        assert source_params.nchannels == raw_params.nchannels == filtered_params.nchannels == 1
        assert source_params.framerate == raw_params.framerate == filtered_params.framerate == 16000
        assert source_params.nframes == raw_params.nframes == filtered_params.nframes
        assert source_samples == raw_samples
        assert source_samples != filtered_samples
        assert max(abs(value) for value in filtered_samples) <= 32767
        lines = manifest_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1
        manifest = json.loads(lines[0])
        assert manifest["profile_source"] == str(profile_path)
        assert manifest["transform_profile_snapshot"]["exists"] is True
        assert manifest["transform_profile_snapshot"]["sha256"] == summary["transform_profile_snapshot"]["sha256"]
        assert manifest["transform_profile_snapshot"]["settings"]["noise_gate_attenuation"] == 0.72
        assert manifest["filters"]["noise_gate_attenuation"] == 0.72
        assert manifest["filters"]["smoothing_window"] == 3
        latest = transform.latest_manifest_records(manifest_path)
        assert len(latest) == 1
        assert next(iter(latest.values()))["generated_at"] == manifest["generated_at"]
        second_summary = transform.transform_audio_files(
            source_dir=source_dir,
            raw_data_dir=raw_dir,
            filtering_data_dir=filtered_dir,
            manifest_path=manifest_path,
            profile_path=profile_path,
            force=True,
            exclude_test_wavs=True,
        )
        assert second_summary["processed_count"] == 1
        assert second_summary["latest_manifest_record_count"] == 1
        profile_payload = json.loads(profile_path.read_text(encoding="utf-8"))
        profile_payload["recommendations"]["noise_gate_attenuation"] = 0.62
        profile_path.write_text(json.dumps(profile_payload, ensure_ascii=True), encoding="utf-8")
        changed_summary = transform.transform_audio_files(
            source_dir=source_dir,
            raw_data_dir=raw_dir,
            filtering_data_dir=filtered_dir,
            manifest_path=manifest_path,
            profile_path=profile_path,
            force=True,
            exclude_test_wavs=True,
        )
        assert changed_summary["settings"]["noise_gate_attenuation"] == 0.62
        assert changed_summary["latest_manifest_record_count"] == 2

    print("AUDIO_VOICE_TRANSFORM_VERIFICATION_PASSED raw=rowData filtered=filteringData profile=adaptive wav=pcm16")


if __name__ == "__main__":
    main()
