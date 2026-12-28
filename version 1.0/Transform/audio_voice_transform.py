import argparse
import datetime as _datetime
import hashlib
import json
import math
import shutil
import wave
from array import array
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_DIR = WORKSPACE_ROOT / "data" / "rowData"
DEFAULT_RAW_DATA_DIR = WORKSPACE_ROOT / "data" / "rowData"
DEFAULT_FILTERING_DATA_DIR = WORKSPACE_ROOT / "data" / "filteringData"
DEFAULT_MANIFEST_PATH = WORKSPACE_ROOT / "data" / "audio-transform-manifest.jsonl"
DEFAULT_PROFILE_PATH = Path(__file__).resolve().parent / "audio_transform_profile.json"
PRODUCTION_TEST_WAV_PREFIXES = ("live-camera-audio-test-",)
PCM16_WIDTH_BYTES = 2
DEFAULT_SETTINGS = {
    "high_pass_hz": 80.0,
    "low_pass_hz": 7600.0,
    "noise_gate_attenuation": 0.28,
    "noise_gate_threshold_scale": 2.8,
    "target_peak": 0.89,
    "max_gain": 4.0,
    "smoothing_window": 1,
    "soft_limiter": True,
}


def utc_now():
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def file_sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def transform_profile_snapshot(profile_path=DEFAULT_PROFILE_PATH, *, settings_source=None, settings=None):
    path = Path(profile_path)
    snapshot = {
        "profile_path": str(path),
        "profile_source": str(settings_source or ""),
        "exists": path.exists(),
        "mtime_ns": None,
        "sha256": "",
        "settings": normalized_settings(settings or {}),
        "reproducibility_role": "compare filtered WAV together with this profile snapshot",
    }
    if path.exists():
        try:
            stat = path.stat()
            snapshot["mtime_ns"] = int(stat.st_mtime_ns)
            snapshot["sha256"] = file_sha256(path)
        except OSError:
            snapshot["exists"] = False
    return snapshot


def clamp(value, minimum, maximum):
    return min(maximum, max(minimum, float(value)))


def normalized_settings(settings):
    source = dict(DEFAULT_SETTINGS)
    if isinstance(settings, dict):
        source.update(settings)
    return {
        "high_pass_hz": clamp(source.get("high_pass_hz", DEFAULT_SETTINGS["high_pass_hz"]), 30.0, 180.0),
        "low_pass_hz": clamp(source.get("low_pass_hz", DEFAULT_SETTINGS["low_pass_hz"]), 3800.0, 7900.0),
        "noise_gate_attenuation": clamp(
            source.get("noise_gate_attenuation", DEFAULT_SETTINGS["noise_gate_attenuation"]),
            0.10,
            0.95,
        ),
        "noise_gate_threshold_scale": clamp(
            source.get("noise_gate_threshold_scale", DEFAULT_SETTINGS["noise_gate_threshold_scale"]),
            1.2,
            3.2,
        ),
        "target_peak": clamp(source.get("target_peak", DEFAULT_SETTINGS["target_peak"]), 0.55, 0.92),
        "max_gain": clamp(source.get("max_gain", DEFAULT_SETTINGS["max_gain"]), 1.2, 4.0),
        "smoothing_window": int(clamp(source.get("smoothing_window", DEFAULT_SETTINGS["smoothing_window"]), 1, 7)),
        "soft_limiter": bool(source.get("soft_limiter", DEFAULT_SETTINGS["soft_limiter"])),
    }


def load_transform_settings(profile_path=DEFAULT_PROFILE_PATH):
    path = Path(profile_path)
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return normalized_settings({}), "defaults"
    if profile.get("type") != "audio_transform_profile":
        return normalized_settings({}), "invalid_profile"
    recommendations = profile.get("recommendations")
    if not isinstance(recommendations, dict):
        return normalized_settings({}), "missing_recommendations"
    return normalized_settings(recommendations), str(path)


def wav_duration_seconds(path):
    with wave.open(str(path), "rb") as wav_file:
        frames = wav_file.getnframes()
        rate = wav_file.getframerate() or 1
        return frames / rate


def read_pcm16_wav(path):
    with wave.open(str(path), "rb") as wav_file:
        params = wav_file.getparams()
        if params.sampwidth != PCM16_WIDTH_BYTES:
            raise ValueError(f"unsupported WAV sample width: {params.sampwidth}")
        raw = wav_file.readframes(params.nframes)
    samples = array("h")
    samples.frombytes(raw)
    return params, samples


def write_pcm16_wav(path, params, samples):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(params.nchannels)
        wav_file.setsampwidth(params.sampwidth)
        wav_file.setframerate(params.framerate)
        wav_file.writeframes(samples.tobytes())
    return path


def sample_peak(samples):
    if not samples:
        return 0
    return max(abs(int(value)) for value in samples)


def sample_rms(samples):
    if not samples:
        return 0.0
    total = sum(int(value) * int(value) for value in samples)
    return math.sqrt(total / len(samples))


def one_pole_high_pass(values, sample_rate, cutoff_hz):
    if not values:
        return []
    dt = 1.0 / max(1, sample_rate)
    rc = 1.0 / (2.0 * math.pi * cutoff_hz)
    alpha = rc / (rc + dt)
    previous_input = float(values[0])
    previous_output = 0.0
    filtered = []
    for value in values:
        current = float(value)
        output = alpha * (previous_output + current - previous_input)
        filtered.append(output)
        previous_input = current
        previous_output = output
    return filtered


def one_pole_low_pass(values, sample_rate, cutoff_hz):
    if not values:
        return []
    dt = 1.0 / max(1, sample_rate)
    rc = 1.0 / (2.0 * math.pi * cutoff_hz)
    alpha = dt / (rc + dt)
    previous = float(values[0])
    filtered = []
    for value in values:
        previous = previous + alpha * (float(value) - previous)
        filtered.append(previous)
    return filtered


def moving_average(values, window):
    window = int(window or 1)
    if window <= 1 or not values:
        return list(values)
    radius = window // 2
    result = []
    for index in range(len(values)):
        start = max(0, index - radius)
        end = min(len(values), index + radius + 1)
        result.append(sum(values[start:end]) / max(1, end - start))
    return result


def percentile(values, percent):
    values = sorted(values)
    if not values:
        return 0.0
    if len(values) == 1:
        return float(values[0])
    position = (len(values) - 1) * (percent / 100.0)
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    weight = position - lower
    return float(values[lower] * (1.0 - weight) + values[upper] * weight)


def split_channels(samples, channel_count):
    channels = [[] for _ in range(channel_count)]
    for index, sample in enumerate(samples):
        channels[index % channel_count].append(int(sample))
    return channels


def interleave_channels(channels):
    if not channels:
        return array("h")
    result = array("h")
    frame_count = min(len(channel) for channel in channels)
    for frame_index in range(frame_count):
        for channel in channels:
            value = int(round(channel[frame_index]))
            result.append(max(-32768, min(32767, value)))
    return result


def estimate_noise_gate_threshold(channel, settings):
    if not channel:
        return 0.0
    abs_values = [abs(int(value)) for value in channel]
    quiet_floor = percentile(abs_values, 20)
    rms_value = sample_rms(array("h", [max(-32768, min(32767, int(value))) for value in channel]))
    scale = float(settings.get("noise_gate_threshold_scale", DEFAULT_SETTINGS["noise_gate_threshold_scale"]))
    return max(70.0, min(1800.0, quiet_floor * scale, rms_value * 0.50))


def enhance_channel(channel, sample_rate, settings):
    if not channel:
        return []
    mean = sum(channel) / len(channel)
    centered = [value - mean for value in channel]
    high_passed = one_pole_high_pass(centered, sample_rate, settings["high_pass_hz"])
    low_passed = one_pole_low_pass(high_passed, sample_rate, settings["low_pass_hz"])
    gate_threshold = estimate_noise_gate_threshold(low_passed, settings)
    attenuation = settings["noise_gate_attenuation"]
    gated = [value if abs(value) >= gate_threshold else value * attenuation for value in low_passed]
    smoothed = moving_average(gated, settings["smoothing_window"])
    peak = max((abs(value) for value in smoothed), default=0.0)
    target = 32767.0 * settings["target_peak"]
    gain = 1.0 if peak <= 0.0 else min(settings["max_gain"], target / peak)
    enhanced = []
    for value in smoothed:
        amplified = value * gain
        if settings["soft_limiter"]:
            amplified = math.tanh(amplified / 32767.0) * 32767.0
        enhanced.append(max(-32768, min(32767, int(round(amplified)))))
    return enhanced


def enhance_samples(samples, *, channels, sample_rate, settings):
    settings = normalized_settings(settings)
    channel_data = split_channels(samples, channels)
    enhanced_channels = [enhance_channel(channel, sample_rate, settings) for channel in channel_data]
    return interleave_channels(enhanced_channels)


def target_paths_for(source_path, raw_data_dir, filtering_data_dir):
    source_path = Path(source_path)
    raw_path = Path(raw_data_dir) / source_path.name
    filtered_path = Path(filtering_data_dir) / f"{source_path.stem}-filtered.wav"
    return raw_path, filtered_path


def same_path(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return Path(left) == Path(right)


def is_production_test_wav(path):
    return any(Path(path).name.startswith(prefix) for prefix in PRODUCTION_TEST_WAV_PREFIXES)


def production_source_wav_paths(source_dir, *, exclude_test_wavs=None):
    source_dir = Path(source_dir)
    if not source_dir.exists():
        return [], []
    wav_paths = sorted(path for path in source_dir.glob("*.wav") if path.is_file())
    should_exclude = same_path(source_dir, DEFAULT_SOURCE_DIR) if exclude_test_wavs is None else bool(exclude_test_wavs)
    if not should_exclude:
        return wav_paths, []
    included = [path for path in wav_paths if not is_production_test_wav(path)]
    ignored = [path for path in wav_paths if is_production_test_wav(path)]
    return included, ignored


def is_up_to_date(source_path, raw_path, filtered_path, profile_path=DEFAULT_PROFILE_PATH):
    if not raw_path.exists() or not filtered_path.exists():
        return False
    source_mtime = Path(source_path).stat().st_mtime
    newest_input_mtime = source_mtime
    profile_path = Path(profile_path)
    if profile_path.exists():
        newest_input_mtime = max(newest_input_mtime, profile_path.stat().st_mtime)
    return raw_path.stat().st_mtime >= source_mtime and filtered_path.stat().st_mtime >= newest_input_mtime


def write_manifest_record(manifest_path, record):
    manifest_path = Path(manifest_path)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with manifest_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=True) + "\n")


def manifest_identity(record):
    if not isinstance(record, dict):
        return None
    source_path = record.get("source_path")
    filtered_path = record.get("filtered_path")
    profile = record.get("transform_profile_snapshot") if isinstance(record.get("transform_profile_snapshot"), dict) else {}
    profile_mtime = profile.get("mtime_ns")
    profile_sha256 = profile.get("sha256") or ""
    if not source_path or not filtered_path:
        return None
    return str(source_path), str(filtered_path), int(profile_mtime or 0), str(profile_sha256)


def iter_manifest_records(manifest_path=DEFAULT_MANIFEST_PATH):
    path = Path(manifest_path)
    if not path.exists():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            yield record


def latest_manifest_records(manifest_path=DEFAULT_MANIFEST_PATH):
    latest = {}
    for record in iter_manifest_records(manifest_path) or []:
        identity = manifest_identity(record)
        if identity is None:
            continue
        previous = latest.get(identity)
        if previous is None or str(record.get("generated_at", "")) >= str(previous.get("generated_at", "")):
            latest[identity] = record
    return latest


def latest_manifest_record_for(source_path, filtered_path, profile_path=DEFAULT_PROFILE_PATH, manifest_path=DEFAULT_MANIFEST_PATH):
    try:
        profile_mtime = int(Path(profile_path).stat().st_mtime_ns)
    except OSError:
        profile_mtime = 0
    try:
        profile_hash = file_sha256(profile_path)
    except OSError:
        profile_hash = ""
    return latest_manifest_records(manifest_path).get((str(Path(source_path)), str(Path(filtered_path)), profile_mtime, profile_hash))


def transform_one_wav(
    source_path,
    *,
    raw_data_dir,
    filtering_data_dir,
    manifest_path,
    profile_path=DEFAULT_PROFILE_PATH,
    force=False,
):
    source_path = Path(source_path)
    raw_path, filtered_path = target_paths_for(source_path, raw_data_dir, filtering_data_dir)
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    filtered_path.parent.mkdir(parents=True, exist_ok=True)
    settings, settings_source = load_transform_settings(profile_path)
    profile_snapshot = transform_profile_snapshot(profile_path, settings_source=settings_source, settings=settings)

    if not force and is_up_to_date(source_path, raw_path, filtered_path, profile_path):
        latest_record = latest_manifest_record_for(source_path, filtered_path, profile_path, manifest_path)
        return {
            "source_path": str(source_path),
            "raw_path": str(raw_path),
            "filtered_path": str(filtered_path),
            "profile_path": str(profile_path),
            "profile_source": settings_source,
            "transform_profile_snapshot": profile_snapshot,
            "latest_manifest_record_found": latest_record is not None,
            "status": "skipped_up_to_date",
        }

    source_abs = source_path.absolute()
    raw_abs = raw_path.absolute()
    if str(source_abs).lower() != str(raw_abs).lower():
        shutil.copy2(source_path, raw_path)
    params, samples = read_pcm16_wav(raw_path)
    input_peak = sample_peak(samples)
    input_rms = sample_rms(samples)
    enhanced = enhance_samples(samples, channels=params.nchannels, sample_rate=params.framerate, settings=settings)
    output_peak = sample_peak(enhanced)
    output_rms = sample_rms(enhanced)
    write_pcm16_wav(filtered_path, params, enhanced)
    record = {
        "type": "audio_voice_transform",
        "schema": "audio_voice_transform_v1",
        "status": "ok",
        "generated_at": utc_now(),
        "source_path": str(source_path),
        "raw_path": str(raw_path),
        "filtered_path": str(filtered_path),
        "profile_path": str(profile_path),
        "profile_source": settings_source,
        "transform_profile_snapshot": profile_snapshot,
        "audio": {
            "channels": params.nchannels,
            "sample_width_bytes": params.sampwidth,
            "sample_rate": params.framerate,
            "frames": params.nframes,
            "duration_seconds": round(params.nframes / max(1, params.framerate), 6),
        },
        "quality": {
            "input_peak": input_peak,
            "output_peak": output_peak,
            "input_rms": round(input_rms, 6),
            "output_rms": round(output_rms, 6),
        },
        "filters": {
            "dc_offset_removal": True,
            **settings,
        },
    }
    write_manifest_record(manifest_path, record)
    return record


def transform_audio_files(
    source_dir=DEFAULT_SOURCE_DIR,
    raw_data_dir=DEFAULT_RAW_DATA_DIR,
    filtering_data_dir=DEFAULT_FILTERING_DATA_DIR,
    manifest_path=DEFAULT_MANIFEST_PATH,
    profile_path=DEFAULT_PROFILE_PATH,
    *,
    force=False,
    exclude_test_wavs=None,
):
    source_dir = Path(source_dir)
    raw_data_dir = Path(raw_data_dir)
    filtering_data_dir = Path(filtering_data_dir)
    manifest_path = Path(manifest_path)
    profile_path = Path(profile_path)
    raw_data_dir.mkdir(parents=True, exist_ok=True)
    filtering_data_dir.mkdir(parents=True, exist_ok=True)
    wav_paths, ignored_test_wav_paths = production_source_wav_paths(source_dir, exclude_test_wavs=exclude_test_wavs)
    results = []
    errors = []
    for source_path in wav_paths:
        try:
            results.append(
                transform_one_wav(
                    source_path,
                    raw_data_dir=raw_data_dir,
                    filtering_data_dir=filtering_data_dir,
                    manifest_path=manifest_path,
                    profile_path=profile_path,
                    force=force,
                )
            )
        except Exception as exc:
            errors.append({"source_path": str(source_path), "error": str(exc)})
    processed = sum(1 for result in results if result.get("status") == "ok")
    skipped = sum(1 for result in results if result.get("status") == "skipped_up_to_date")
    settings, settings_source = load_transform_settings(profile_path)
    latest_records = latest_manifest_records(manifest_path)
    return {
        "type": "audio_voice_transform_summary",
        "schema": "audio_voice_transform_summary_v1",
        "status": "ok" if not errors else "partial",
        "source_dir": str(source_dir),
        "raw_data_dir": str(raw_data_dir),
        "filtering_data_dir": str(filtering_data_dir),
        "manifest_path": str(manifest_path),
        "profile_path": str(profile_path),
        "profile_source": settings_source,
        "transform_profile_snapshot": transform_profile_snapshot(profile_path, settings_source=settings_source, settings=settings),
        "settings": settings,
        "latest_manifest_record_count": len(latest_records),
        "latest_manifest_selector": "source_path+filtered_path+profile_mtime_ns+profile_sha256",
        "source_wav_count": len(wav_paths),
        "ignored_test_wav_count": len(ignored_test_wav_paths),
        "ignored_test_wav_paths": [str(path) for path in ignored_test_wav_paths],
        "processed_count": processed,
        "skipped_count": skipped,
        "error_count": len(errors),
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description="Copy raw WAV files and write voice-enhanced filtered WAV files.")
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parser.add_argument("--raw-data-dir", type=Path, default=DEFAULT_RAW_DATA_DIR)
    parser.add_argument("--filtering-data-dir", type=Path, default=DEFAULT_FILTERING_DATA_DIR)
    parser.add_argument("--manifest-path", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--profile-path", type=Path, default=DEFAULT_PROFILE_PATH)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    summary = transform_audio_files(
        source_dir=args.source_dir,
        raw_data_dir=args.raw_data_dir,
        filtering_data_dir=args.filtering_data_dir,
        manifest_path=args.manifest_path,
        profile_path=args.profile_path,
        force=args.force,
    )
    print(
        "AUDIO_VOICE_TRANSFORM_DONE "
        f"status={summary['status']} "
        f"source_wavs={summary['source_wav_count']} "
        f"processed={summary['processed_count']} "
        f"skipped={summary['skipped_count']} "
        f"errors={summary['error_count']} "
        f"profile={summary['profile_source']} "
        f"raw={summary['raw_data_dir']} "
        f"filtered={summary['filtering_data_dir']}"
    )
    if summary["error_count"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
