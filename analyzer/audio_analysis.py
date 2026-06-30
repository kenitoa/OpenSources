import argparse
import datetime as _datetime
import importlib.util
import json
import math
import wave
from array import array
from dataclasses import asdict, dataclass
from pathlib import Path


DEFAULT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AUDIO_DATA_DIR = DEFAULT_ROOT / "data" / "camera-audio-pairs.jsonl"
DEFAULT_FILTERING_DATA_DIR = DEFAULT_ROOT / "data" / "filteringData"
DEFAULT_TRANSFORM_PROFILE_PATH = DEFAULT_ROOT / "Transform" / "audio_transform_profile.json"
DEFAULT_PROFILE_PATH = DEFAULT_ROOT / "Audio" / "audio detector" / "audio_profile.json"
PRODUCTION_TEST_WAV_PREFIXES = ("live-camera-audio-test-",)
PAIRED_DATA_IO_PATH = DEFAULT_ROOT / "analyzer" / "paired_data_io.py"
_paired_spec = importlib.util.spec_from_file_location("audio_paired_data_io", PAIRED_DATA_IO_PATH)
paired_data_io = importlib.util.module_from_spec(_paired_spec)
_paired_spec.loader.exec_module(paired_data_io)
DEFAULT_PAIRED_DATA_PATH = paired_data_io.DEFAULT_PAIRED_DATA_PATH
KNOWN_AUDIO_SCHEMAS = {"audio_vector_v1"}


@dataclass(frozen=True)
class AudioProfileRecommendations:
    rms_threshold: float
    peak_threshold: float
    confirmation_chunks: int
    silence_hold_chunks: int
    min_event_chunks: int
    clipping_ratio_threshold: float


def iter_audio_vectors(audio_data_dir: Path = DEFAULT_AUDIO_DATA_DIR):
    path = Path(audio_data_dir)
    if path.is_file():
        for record in paired_data_io.iter_audio_records(path):
            record["_audio_schema"] = normalize_audio_schema(record.get("schema") or record.get("_audio_schema"))
            yield record
        return
    if path.exists():
        for session_path in sorted(path.glob("audio-session-*.jsonl")):
            try:
                lines = session_path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            session_schema = "audio_vector_v1"
            for line in lines:
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if record.get("type") == "session_start":
                    schema = record.get("schema")
                    if isinstance(schema, str) and schema:
                        session_schema = schema
                    continue
                if record.get("type") == "audio_vector":
                    record["_audio_schema"] = normalize_audio_schema(record.get("schema") or session_schema)
                    yield record
        paired_path = path / "camera-audio-pairs.jsonl"
        if paired_path.exists():
            for record in paired_data_io.iter_audio_records(paired_path):
                record["_audio_schema"] = normalize_audio_schema(record.get("schema") or record.get("_audio_schema"))
                yield record
            return


def normalize_audio_schema(schema):
    if not isinstance(schema, str) or not schema:
        return "audio_vector_v1"
    return schema if schema in KNOWN_AUDIO_SCHEMAS else "audio_vector_unknown"


def clamp(value, minimum, maximum):
    return min(maximum, max(minimum, value))


def percentile(values, percent):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * (percent / 100)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return float(ordered[lower] * (1 - weight) + ordered[upper] * weight)


def summarize(values):
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(float(min(values)), 6),
        "p10": round(percentile(values, 10), 6),
        "p50": round(percentile(values, 50), 6),
        "p90": round(percentile(values, 90), 6),
        "max": round(float(max(values)), 6),
    }


def pcm16_wav_stats(path: Path):
    try:
        with wave.open(str(path), "rb") as wav_file:
            params = wav_file.getparams()
            raw = wav_file.readframes(params.nframes)
    except (OSError, wave.Error, EOFError):
        return None
    if params.sampwidth != 2 or params.nframes <= 0:
        return None
    samples = array("h")
    samples.frombytes(raw)
    if not samples:
        return None
    if params.nchannels > 1:
        values = []
        channels = int(params.nchannels)
        for index in range(0, len(samples), channels):
            frame = samples[index:index + channels]
            if frame:
                values.append(sum(frame) / len(frame))
    else:
        values = [float(value) for value in samples]
    peak = max(abs(value) for value in values) / 32768.0
    rms = math.sqrt(sum(value * value for value in values) / len(values)) / 32768.0
    clipping_ratio = sum(1 for value in values if abs(value) >= 32760) / len(values)
    duration = int(params.nframes) / float(params.framerate or 1)
    return {
        "path": str(path),
        "sample_rate": int(params.framerate),
        "channels": int(params.nchannels),
        "frame_count": int(params.nframes),
        "duration_seconds": round(duration, 6),
        "rms": round(rms, 6),
        "peak": round(peak, 6),
        "dbfs": round(20.0 * math.log10(max(rms, 1e-9)), 6),
        "clipping_ratio": round(clipping_ratio, 6),
    }


def same_path(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return Path(left) == Path(right)


def filtered_wav_paths(filtering_data_dir: Path = DEFAULT_FILTERING_DATA_DIR, *, exclude_test_wavs=None):
    filtering_data_dir = Path(filtering_data_dir)
    wav_paths = sorted(filtering_data_dir.glob("*.wav")) if filtering_data_dir.exists() else []
    should_exclude = same_path(filtering_data_dir, DEFAULT_FILTERING_DATA_DIR) if exclude_test_wavs is None else bool(exclude_test_wavs)
    if not should_exclude:
        return wav_paths, []
    included = [path for path in wav_paths if not any(path.name.startswith(prefix) for prefix in PRODUCTION_TEST_WAV_PREFIXES)]
    ignored = [path for path in wav_paths if any(path.name.startswith(prefix) for prefix in PRODUCTION_TEST_WAV_PREFIXES)]
    return included, ignored


def analyze_filtered_wav_data(filtering_data_dir: Path = DEFAULT_FILTERING_DATA_DIR, *, exclude_test_wavs=None):
    filtering_data_dir = Path(filtering_data_dir)
    wav_paths, ignored_test_wav_paths = filtered_wav_paths(filtering_data_dir, exclude_test_wavs=exclude_test_wavs)
    records = []
    unreadable_count = 0
    for wav_path in wav_paths:
        stats = pcm16_wav_stats(wav_path)
        if stats is None:
            unreadable_count += 1
            continue
        records.append(stats)
    readable_count = len(records)
    return {
        "source": str(filtering_data_dir),
        "wav_count": len(wav_paths),
        "ignored_test_wav_count": len(ignored_test_wav_paths),
        "ignored_test_wav_paths": [str(path) for path in ignored_test_wav_paths],
        "readable_wav_count": readable_count,
        "unreadable_wav_count": unreadable_count,
        "duration_seconds": round(sum(record["duration_seconds"] for record in records), 6),
        "stats": {
            "rms": summarize([record["rms"] for record in records]),
            "peak": summarize([record["peak"] for record in records]),
            "dbfs": summarize([record["dbfs"] for record in records]),
            "clipping_ratio": summarize([record["clipping_ratio"] for record in records]),
            "duration_seconds": summarize([record["duration_seconds"] for record in records]),
        },
        "quality": {
            "filtered_audio_ready": readable_count > 0,
            "low_clipping_rate": (
                round(sum(1 for record in records if record["clipping_ratio"] <= 0.01) / readable_count, 6)
                if readable_count else 0.0
            ),
            "usable_voice_level_rate": (
                round(
                    sum(1 for record in records if 0.005 <= record["rms"] <= 0.5 and record["peak"] <= 0.98)
                    / readable_count,
                    6,
                )
                if readable_count else 0.0
            ),
        },
    }
def stat_value(summary, key, default=0.0):
    if not isinstance(summary, dict):
        return default
    try:
        return float(summary.get(key, default) or default)
    except (TypeError, ValueError):
        return default


def build_audio_transform_profile(filtered_wav, *, transform_profile_path: Path = DEFAULT_TRANSFORM_PROFILE_PATH):
    stats = filtered_wav.get("stats", {}) if isinstance(filtered_wav, dict) else {}
    quality = filtered_wav.get("quality", {}) if isinstance(filtered_wav, dict) else {}
    readable_count = int(filtered_wav.get("readable_wav_count", 0) or 0) if isinstance(filtered_wav, dict) else 0
    rms_p50 = stat_value(stats.get("rms", {}), "p50")
    peak_p90 = stat_value(stats.get("peak", {}), "p90")
    clipping_p90 = stat_value(stats.get("clipping_ratio", {}), "p90")
    usable_rate = float(quality.get("usable_voice_level_rate", 0.0) or 0.0) if isinstance(quality, dict) else 0.0
    low_clipping_rate = float(quality.get("low_clipping_rate", 0.0) or 0.0) if isinstance(quality, dict) else 0.0

    recommendations = {
        "high_pass_hz": 70.0,
        "low_pass_hz": 7200.0,
        "noise_gate_attenuation": 0.62,
        "noise_gate_threshold_scale": 1.7,
        "target_peak": 0.82,
        "max_gain": 2.6,
        "smoothing_window": 3,
        "soft_limiter": True,
    }
    reason = "adaptive_base_for_less_choppy_voice"

    if readable_count <= 0:
        status = "no_filtered_wav"
        reason = "no_filtered_wav_keep_gentle_defaults"
    else:
        status = "ready"
        if rms_p50 < 0.015 or usable_rate < 0.8:
            recommendations["noise_gate_attenuation"] = 0.74
            recommendations["noise_gate_threshold_scale"] = 1.45
            recommendations["max_gain"] = 3.0
            recommendations["target_peak"] = 0.84
            reason = "quiet_or_choppy_filtered_audio_reduce_gate_strength"
        if clipping_p90 > 0.01 or peak_p90 > 0.92 or low_clipping_rate < 0.9:
            recommendations["target_peak"] = min(recommendations["target_peak"], 0.74)
            recommendations["max_gain"] = min(recommendations["max_gain"], 2.0)
            reason = "clipping_or_too_hot_reduce_gain"

    return {
        "type": "audio_transform_profile",
        "schema": "audio_transform_profile_v1",
        "status": status,
        "generated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "source": {
            "filtered_audio_source": filtered_wav.get("source") if isinstance(filtered_wav, dict) else None,
            "readable_wav_count": readable_count,
            "usable_voice_level_rate": usable_rate,
            "low_clipping_rate": low_clipping_rate,
            "rms_p50": round(rms_p50, 6),
            "peak_p90": round(peak_p90, 6),
            "clipping_p90": round(clipping_p90, 6),
        },
        "recommendations": recommendations,
        "reason": reason,
        "target": "Transform/audio_voice_transform.py",
        "profile_path": str(transform_profile_path),
        "reproducibility_contract": {
            "profile_changes_transform_output": True,
            "compare_filtered_wav_with_profile_snapshot": True,
            "manifest_snapshot_field": "transform_profile_snapshot",
        },
    }


def write_transform_profile(profile, profile_path: Path = DEFAULT_TRANSFORM_PROFILE_PATH):
    profile_path = Path(profile_path)
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(profile, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def build_profile(records, *, audio_data_dir: Path, filtering_data_dir: Path = DEFAULT_FILTERING_DATA_DIR):
    all_records = list(records)
    filtered_wav = analyze_filtered_wav_data(filtering_data_dir)
    total_audio_vector_count = len(all_records)
    overlay_observation_count = sum(
        1
        for record in all_records
        if record.get("confirmed") is False or record.get("record_kind") == "overlay_observation"
    )
    speech_detected_count = sum(1 for record in all_records if record.get("speech_detected") is True)
    total_schema_counts = {
        schema: sum(1 for record in all_records if record.get("_audio_schema") == schema)
        for schema in [*sorted(KNOWN_AUDIO_SCHEMAS), "audio_vector_unknown"]
    }
    records = [
        record
        for record in all_records
        if record.get("speech_detected") is True and record.get("confirmed") is not False
    ]
    record_count = len(records)
    sessions = {record.get("session_id") for record in records if record.get("session_id")}
    events = {
        (record.get("session_id"), record.get("event_id"))
        for record in records
        if record.get("session_id") is not None and record.get("event_id") is not None
    }
    schema_counts = {
        schema: sum(1 for record in records if record.get("_audio_schema") == schema)
        for schema in [*sorted(KNOWN_AUDIO_SCHEMAS), "audio_vector_unknown"]
    }
    rms_values = [float(record.get("rms", 0.0)) for record in records]
    peak_values = [float(record.get("peak", 0.0)) for record in records]
    dbfs_values = [float(record.get("dbfs", -120.0)) for record in records]
    zcr_values = [float(record.get("zero_crossing_rate", 0.0)) for record in records]
    durations = [float(record.get("duration_seconds", 0.0)) for record in records]
    clipping_ratios = [float(record.get("clipping_ratio", 0.0)) for record in records]

    if record_count == 0:
        recommendations = AudioProfileRecommendations(
            rms_threshold=0.015,
            peak_threshold=0.04,
            confirmation_chunks=2,
            silence_hold_chunks=8,
            min_event_chunks=2,
            clipping_ratio_threshold=0.01,
        )
        status = "no_audio_vectors" if total_audio_vector_count == 0 else "no_confirmed_speech_vectors"
    else:
        rms_p10 = percentile(rms_values, 10)
        peak_p10 = percentile(peak_values, 10)
        recommendations = AudioProfileRecommendations(
            rms_threshold=round(clamp(rms_p10 * 0.65, 0.005, 0.12), 6),
            peak_threshold=round(clamp(peak_p10 * 0.65, 0.015, 0.35), 6),
            confirmation_chunks=2,
            silence_hold_chunks=8,
            min_event_chunks=2,
            clipping_ratio_threshold=0.01,
        )
        status = "ok" if record_count >= 5 else "low_sample"

    return {
        "type": "audio_analyzer_profile",
        "schema": "audio_profile_v1",
        "status": status,
        "generated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "source": {
            "audio_data_source": str(audio_data_dir),
            "filtered_audio_source": str(filtering_data_dir),
            "record_count": record_count,
            "total_audio_vector_count": total_audio_vector_count,
            "confirmed_speech_record_count": record_count,
            "filtered_wav_count": filtered_wav["wav_count"],
            "filtered_ignored_test_wav_count": filtered_wav["ignored_test_wav_count"],
            "filtered_readable_wav_count": filtered_wav["readable_wav_count"],
            "overlay_observation_count": overlay_observation_count,
            "speech_detected_count": speech_detected_count,
            "session_count": len(sessions),
            "event_count": len(events),
            "schema_counts": schema_counts,
            "total_schema_counts": total_schema_counts,
        },
        "interpretation": {
            "total_audio_vectors": total_audio_vector_count,
            "confirmed_speech_vectors": record_count,
            "overlay_observation_vectors": overlay_observation_count,
            "threshold_learning_uses_confirmed_speech_only": True,
            "overlay_observations_are_not_confirmed_speech": True,
        },
        "processing_contract": {
            "live_detection_path": "raw_pcm16_microphone_chunks",
            "live_detection_uses_filtered_wav": False,
            "filtered_wav_role": "offline_analyzer_review_quality_evidence",
            "filtered_wav_does_not_replace_live_pcm_detection": True,
            "not_stt": True,
            "not_semantic_or_emotion_analysis": True,
        },
        "stats": {
            "rms": summarize(rms_values),
            "peak": summarize(peak_values),
            "dbfs": summarize(dbfs_values),
            "zero_crossing_rate": summarize(zcr_values),
            "duration_seconds": summarize(durations),
            "clipping_ratio": summarize(clipping_ratios),
            "filtered_wav": filtered_wav["stats"],
        },
        "filtered_audio": {
            "source": filtered_wav["source"],
            "wav_count": filtered_wav["wav_count"],
            "ignored_test_wav_count": filtered_wav["ignored_test_wav_count"],
            "ignored_test_wav_paths": filtered_wav["ignored_test_wav_paths"],
            "readable_wav_count": filtered_wav["readable_wav_count"],
            "unreadable_wav_count": filtered_wav["unreadable_wav_count"],
            "duration_seconds": filtered_wav["duration_seconds"],
            "quality": filtered_wav["quality"],
        },
        "recommendations": {
            **asdict(recommendations),
            "prefer_filtered_wav_for_audio_review": bool(filtered_wav["quality"]["filtered_audio_ready"]),
            "filtered_wav_ready": bool(filtered_wav["quality"]["filtered_audio_ready"]),
            "filtered_wav_usable_voice_level_rate": filtered_wav["quality"]["usable_voice_level_rate"],
            "filtered_wav_low_clipping_rate": filtered_wav["quality"]["low_clipping_rate"],
        },
    }


def write_profile(profile, profile_path: Path):
    profile_path.parent.mkdir(parents=True, exist_ok=True)
    profile_path.write_text(json.dumps(profile, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def analyze_audio_data(
    audio_data_dir: Path = DEFAULT_AUDIO_DATA_DIR,
    profile_path: Path = DEFAULT_PROFILE_PATH,
    filtering_data_dir: Path = DEFAULT_FILTERING_DATA_DIR,
    transform_profile_path: Path = DEFAULT_TRANSFORM_PROFILE_PATH,
):
    records = list(iter_audio_vectors(audio_data_dir))
    profile = build_profile(records, audio_data_dir=audio_data_dir, filtering_data_dir=filtering_data_dir)
    transform_profile = build_audio_transform_profile(
        profile.get("filtered_audio", {}),
        transform_profile_path=transform_profile_path,
    )
    write_transform_profile(transform_profile, transform_profile_path)
    profile["transform_profile"] = {
        "path": str(transform_profile_path),
        "status": transform_profile.get("status"),
        "reason": transform_profile.get("reason"),
    }
    write_profile(profile, profile_path)
    return profile


def main():
    parser = argparse.ArgumentParser(description="Analyze audio vectors and write an audio detector profile.")
    parser.add_argument("--audio-data", default=str(DEFAULT_AUDIO_DATA_DIR))
    parser.add_argument("--filtering-data-dir", default=str(DEFAULT_FILTERING_DATA_DIR))
    parser.add_argument("--profile", default=str(DEFAULT_PROFILE_PATH))
    parser.add_argument("--transform-profile", default=str(DEFAULT_TRANSFORM_PROFILE_PATH))
    args = parser.parse_args()
    profile = analyze_audio_data(Path(args.audio_data), Path(args.profile), Path(args.filtering_data_dir), Path(args.transform_profile))
    print(
        "AUDIO_ANALYZER_PROFILE_WRITTEN "
        f"status={profile['status']} "
        f"confirmed_records={profile['source']['confirmed_speech_record_count']} "
        f"total_vectors={profile['source']['total_audio_vector_count']} "
        f"overlay_observations={profile['source']['overlay_observation_count']} "
        f"filtered_wavs={profile['source']['filtered_readable_wav_count']} "
        f"profile={Path(args.profile)}"
    )


if __name__ == "__main__":
    main()



