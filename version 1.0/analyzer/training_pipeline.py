import argparse
import datetime as _datetime
import hashlib
import importlib.util
import json
import math
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
ANALYZER_ROOT = Path(__file__).resolve().parent
CAMERA_ROOT = WORKSPACE_ROOT / "Camera"
AUDIO_ROOT = WORKSPACE_ROOT / "Audio"
DEFAULT_PAIRED_DATA_DIR = WORKSPACE_ROOT / "data"
DEFAULT_PAIRED_DATA_PATH = DEFAULT_PAIRED_DATA_DIR / "camera-audio-pairs.jsonl"
DEFAULT_TRACK_DATA_DIR = DEFAULT_PAIRED_DATA_PATH
DEFAULT_AUDIO_DATA_DIR = DEFAULT_PAIRED_DATA_PATH
DEFAULT_ARTIFACT_DIR = ANALYZER_ROOT / "training_artifacts"
DEFAULT_TRAINING_PAIRED_DATA_PATH = WORKSPACE_ROOT / "data" / "trainingData" / "camera-audio-training-pairs.jsonl"
DEFAULT_MOTION_MODEL_PATH = CAMERA_ROOT / "motion detector" / "motion_model_weights.json"
DEFAULT_AUDIO_MODEL_PATH = AUDIO_ROOT / "audio detector" / "audio_model_weights.json"
DEFAULT_SYNC_MODEL_PATH = DEFAULT_ARTIFACT_DIR / "sync_model_weights.json"
DEFAULT_MANIFEST_PATH = DEFAULT_ARTIFACT_DIR / "training_manifest.json"
DEFAULT_RUNTIME_TASK_DIR = WORKSPACE_ROOT / "data" / "runtimeTasks"
MOTION_ANALYSIS_PATH = ANALYZER_ROOT / "motion_analysis.py"
AUDIO_ANALYSIS_PATH = ANALYZER_ROOT / "audio_analysis.py"
MODEL_SCHEMA = "detector_weight_model_v1"
SYNC_TARGET_WINDOW_MS = 250.0

MOTION_FEATURES = [
    "motion_ratio",
    "changed_pixels_norm",
    "aspect_ratio",
    "height_ratio",
    "width_ratio",
    "area_ratio",
    "object_confidence",
    "speed_norm",
    "person_evidence_rate",
]
AUDIO_FEATURES = [
    "rms",
    "peak",
    "dbfs_norm",
    "zero_crossing_rate",
    "duration_seconds",
    "clipping_ratio",
    "speech_frame_rate",
]
SYNC_FEATURES = [
    "offset_ms_norm",
    "motion_ratio",
    "audio_rms",
    "audio_peak",
    "motion_confidence",
    "audio_speech_flag",
]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def safe_float(value, default=0.0):
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def sigmoid(value):
    if value < -60:
        return 0.0
    if value > 60:
        return 1.0
    return 1.0 / (1.0 + math.exp(-value))


def logit(probability):
    probability = min(0.999, max(0.001, float(probability)))
    return math.log(probability / (1.0 - probability))


def stable_split_key(value):
    digest = hashlib.sha1(str(value).encode("utf-8", errors="ignore")).hexdigest()
    return int(digest[:8], 16)


def sync_timestamp(record):
    try:
        return int(record.get("timestamp_monotonic_ns", 0) or 0)
    except (TypeError, ValueError):
        return 0


def has_sync_identity(record):
    return sync_timestamp(record) > 0 and bool(record.get("session_id"))


def sync_validation_summary(records):
    records = list(records)
    timestamp_missing = sum(1 for record in records if sync_timestamp(record) <= 0)
    session_missing = sum(1 for record in records if not record.get("session_id"))
    eligible = sum(1 for record in records if has_sync_identity(record))
    return {
        "total": len(records),
        "eligible": eligible,
        "invalid": len(records) - eligible,
        "missing_timestamp": timestamp_missing,
        "missing_session_id": session_missing,
        "requires_timestamp_monotonic_ns": True,
        "requires_session_id": True,
    }


def sorted_by_monotonic(records):
    return sorted(
        [record for record in records if has_sync_identity(record)],
        key=sync_timestamp,
    )


def nearest_audio_record(motion_record, audio_records, start_index=0):
    if not audio_records:
        return None, None, start_index
    timestamp = sync_timestamp(motion_record)
    best_index = min(max(0, start_index), len(audio_records) - 1)
    while best_index + 1 < len(audio_records):
        current = abs(int(audio_records[best_index].get("timestamp_monotonic_ns", 0) or 0) - timestamp)
        next_value = abs(int(audio_records[best_index + 1].get("timestamp_monotonic_ns", 0) or 0) - timestamp)
        if next_value > current:
            break
        best_index += 1
    best = audio_records[best_index]
    offset_ms = abs(int(best.get("timestamp_monotonic_ns", 0) or 0) - timestamp) / 1_000_000.0
    return best, offset_ms, best_index


def motion_feature_map(record):
    bounds = record.get("bounds") if isinstance(record.get("bounds"), dict) else {}
    classification = record.get("person_classification") if isinstance(record.get("person_classification"), dict) else {}
    features = classification.get("features") if isinstance(classification.get("features"), dict) else {}
    width = safe_float(bounds.get("width"), 0.0)
    height = safe_float(bounds.get("height"), 0.0)
    area = safe_float(bounds.get("area"), width * height)
    velocity = record.get("velocity") if isinstance(record.get("velocity"), dict) else {}
    recognition = record.get("recognition") if isinstance(record.get("recognition"), dict) else {}
    return {
        "motion_ratio": safe_float(record.get("motion_ratio")),
        "changed_pixels_norm": safe_float(record.get("changed_pixels")) / max(1.0, 320.0 * 180.0),
        "aspect_ratio": safe_float(features.get("aspect_ratio"), width / max(1.0, height)),
        "height_ratio": safe_float(features.get("height_ratio"), height / 180.0),
        "width_ratio": safe_float(features.get("width_ratio"), width / 320.0),
        "area_ratio": area / max(1.0, 320.0 * 180.0),
        "object_confidence": safe_float(record.get("object_confidence")),
        "speed_norm": min(1.0, safe_float(velocity.get("speed")) / 500.0),
        "person_evidence_rate": safe_float(recognition.get("person_evidence_rate"), 1.0 if record.get("object_label") == "person" else 0.0),
    }

def audio_feature_map(record):
    dbfs = safe_float(record.get("dbfs"), -120.0)
    frame_evidence = record.get("frame_evidence") if isinstance(record.get("frame_evidence"), dict) else {}
    return {
        "rms": safe_float(record.get("rms")),
        "peak": safe_float(record.get("peak")),
        "dbfs_norm": max(0.0, min(1.0, (dbfs + 120.0) / 120.0)),
        "zero_crossing_rate": safe_float(record.get("zero_crossing_rate")),
        "duration_seconds": safe_float(record.get("duration_seconds")),
        "clipping_ratio": safe_float(record.get("clipping_ratio")),
        "speech_frame_rate": safe_float(frame_evidence.get("speech_frame_rate"), 1.0 if record.get("speech_detected") is True else 0.0),
    }

def vector_from_map(feature_map, names):
    return [safe_float(feature_map.get(name)) for name in names]

def build_paired_records(motion_records, audio_records, *, max_sync_ms):
    audio_records = sorted_by_monotonic(audio_records)
    motion_records = sorted_by_monotonic(motion_records)
    paired_records = []
    audio_index = 0
    for pair_index, motion_record in enumerate(motion_records, start=1):
        audio_record, offset_ms, audio_index = nearest_audio_record(motion_record, audio_records, audio_index)
        if audio_record is None or offset_ms is None:
            continue
        if offset_ms > max_sync_ms:
            continue
        motion_features = motion_feature_map(motion_record)
        audio_features = audio_feature_map(audio_record)
        paired_records.append(
            {
                "type": "camera_audio_pair",
                "schema": "camera_audio_pair_v1",
                "pair_id": pair_index,
                "timestamp_monotonic_ns": int(motion_record.get("timestamp_monotonic_ns", 0) or 0),
                "sync": {
                    "clock": "timestamp_monotonic_ns",
                    "offset_ms": round(float(offset_ms), 6),
                    "within_50ms": offset_ms <= 50.0,
                    "within_100ms": offset_ms <= 100.0,
                    "within_250ms": offset_ms <= SYNC_TARGET_WINDOW_MS,
                    "max_pairing_ms": max_sync_ms,
                },
                "source": {
                    "camera_session_id": motion_record.get("session_id"),
                    "audio_session_id": audio_record.get("session_id"),
                    "track_id": motion_record.get("track_id"),
                    "frame_index": motion_record.get("frame_index"),
                    "audio_event_id": audio_record.get("event_id"),
                    "audio_chunk_index": audio_record.get("chunk_index"),
                },
                "labels": {
                    "motion_label": "person" if motion_record.get("object_label") == "person" else "non_person",
                    "audio_label": "confirmed_speech" if audio_record.get("speech_detected") is True and audio_record.get("confirmed") is not False else "not_confirmed_speech",
                    "sync_label": "within_target" if offset_ms <= SYNC_TARGET_WINDOW_MS else "outside_target",
                },
                "features": {
                    "motion": motion_features,
                    "audio": audio_features,
                },
                "camera": motion_record,
                "audio": audio_record,
            }
        )
    return paired_records


def audio_record_key(record):
    if not isinstance(record, dict):
        return "missing-audio"
    session_id = record.get("session_id") or "missing-session"
    chunk_index = record.get("chunk_index")
    event_id = record.get("event_id")
    timestamp = sync_timestamp(record)
    if chunk_index is not None:
        identity = f"chunk:{chunk_index}"
    elif event_id is not None:
        identity = f"event:{event_id}"
    else:
        identity = f"timestamp:{timestamp}"
    return f"{session_id}|{identity}|ts:{timestamp}"


def paired_audio_reuse_summary(paired_records):
    pair_count = len(paired_records)
    counts = {}
    for pair in paired_records:
        key = audio_record_key(pair.get("audio") if isinstance(pair, dict) else {})
        counts[key] = counts.get(key, 0) + 1
    reused_counts = [count for count in counts.values() if count > 1]
    reuse_pair_count = sum(count - 1 for count in reused_counts)
    return {
        "paired_sample_count": pair_count,
        "unique_audio_record_count": len(counts),
        "reused_audio_record_count": len(reused_counts),
        "audio_reuse_pair_count": reuse_pair_count,
        "max_audio_record_reuse": max(counts.values()) if counts else 0,
        "audio_reuse_rate": round(reuse_pair_count / pair_count, 6) if pair_count else 0.0,
        "track_to_unique_audio_ratio": round(pair_count / len(counts), 6) if counts else 0.0,
        "status": "reused_audio_records_observed" if reused_counts else "ok",
    }


def samples_from_pairs(paired_records):
    samples = []
    for pair in paired_records:
        motion_record = pair.get("camera") if isinstance(pair.get("camera"), dict) else {}
        audio_record = pair.get("audio") if isinstance(pair.get("audio"), dict) else {}
        motion_features = pair.get("features", {}).get("motion", {}) if isinstance(pair.get("features"), dict) else {}
        audio_features = pair.get("features", {}).get("audio", {}) if isinstance(pair.get("features"), dict) else {}
        offset_ms = safe_float(pair.get("sync", {}).get("offset_ms") if isinstance(pair.get("sync"), dict) else 0.0)
        session_key = f"{motion_record.get('session_id', 'motion')}|{audio_record.get('session_id', 'audio')}"
        samples.append(
            {
                "session_key": session_key,
                "offset_ms": offset_ms,
                "motion_features": motion_features,
                "audio_features": audio_features,
                "sync_features": {
                    "offset_ms_norm": min(1.0, offset_ms / max(1.0, SYNC_TARGET_WINDOW_MS)),
                    "motion_ratio": safe_float(motion_features.get("motion_ratio")),
                    "audio_rms": safe_float(audio_features.get("rms")),
                    "audio_peak": safe_float(audio_features.get("peak")),
                    "motion_confidence": safe_float(motion_features.get("object_confidence")),
                    "audio_speech_flag": 1.0 if audio_record.get("speech_detected") is True else 0.0,
                },
                "motion_label": 1 if motion_record.get("object_label") == "person" else 0,
                "audio_label": 1 if audio_record.get("speech_detected") is True and audio_record.get("confirmed") is not False else 0,
                "sync_label": 1 if offset_ms <= SYNC_TARGET_WINDOW_MS else 0,
            }
        )
    return samples


def write_paired_data(path, paired_records, *, track_data_dir, audio_data_dir, max_sync_ms):
    paired_module = load_module("training_paired_data_io", ANALYZER_ROOT / "paired_data_io.py")
    return paired_module.write_two_line_pairs(path, paired_records, purpose="paired_camera_audio_two_line_training_data")

def build_samples(motion_records, audio_records, *, max_sync_ms):
    audio_records = sorted_by_monotonic(audio_records)
    motion_records = sorted_by_monotonic(motion_records)
    samples = []
    audio_index = 0
    for motion_record in motion_records:
        audio_record, offset_ms, audio_index = nearest_audio_record(motion_record, audio_records, audio_index)
        if audio_record is None or offset_ms is None:
            continue
        if offset_ms > max_sync_ms:
            continue
        motion_features = motion_feature_map(motion_record)
        audio_features = audio_feature_map(audio_record)
        session_key = f"{motion_record.get('session_id', 'motion')}|{audio_record.get('session_id', 'audio')}"
        samples.append(
            {
                "session_key": session_key,
                "offset_ms": offset_ms,
                "motion_features": motion_features,
                "audio_features": audio_features,
                "sync_features": {
                    "offset_ms_norm": min(1.0, offset_ms / max(1.0, SYNC_TARGET_WINDOW_MS)),
                    "motion_ratio": motion_features["motion_ratio"],
                    "audio_rms": audio_features["rms"],
                    "audio_peak": audio_features["peak"],
                    "motion_confidence": motion_features["object_confidence"],
                    "audio_speech_flag": 1.0 if audio_record.get("speech_detected") is True else 0.0,
                },
                "motion_label": 1 if motion_record.get("object_label") == "person" else 0,
                "audio_label": 1 if audio_record.get("speech_detected") is True and audio_record.get("confirmed") is not False else 0,
                "sync_label": 1 if offset_ms <= SYNC_TARGET_WINDOW_MS else 0,
            }
        )
    return samples


def split_samples(samples):
    train = []
    validation = []
    for sample in samples:
        if stable_split_key(sample["session_key"]) % 5 == 0:
            validation.append(sample)
        else:
            train.append(sample)
    if not train and validation:
        train = validation[:-1] or validation
        validation = validation[-1:] if len(validation) > 1 else []
    if not validation and len(train) >= 5:
        validation = train[::5]
        validation_ids = {id(sample) for sample in validation}
        train = [sample for sample in train if id(sample) not in validation_ids]
    return train, validation


def standardize_fit(rows):
    if not rows:
        return [], []
    width = len(rows[0])
    means = []
    scales = []
    for index in range(width):
        values = [row[index] for row in rows]
        mean = sum(values) / len(values)
        variance = sum((value - mean) ** 2 for value in values) / len(values)
        scale = math.sqrt(variance) or 1.0
        means.append(mean)
        scales.append(scale)
    return means, scales


def standardize(row, means, scales):
    return [(value - mean) / scale for value, mean, scale in zip(row, means, scales)]


def train_logistic(samples, feature_getter, label_key, feature_names, *, epochs=140, learning_rate=0.08, l2=0.001):
    train_samples, validation_samples = split_samples(samples)
    x_train = [feature_getter(sample) for sample in train_samples]
    y_train = [int(sample[label_key]) for sample in train_samples]
    positives = sum(y_train)
    negatives = len(y_train) - positives
    means, scales = standardize_fit(x_train)
    weights = [0.0 for _ in feature_names]
    bias = logit((positives + 1.0) / (len(y_train) + 2.0)) if y_train else 0.0
    status = "ready"
    if not y_train:
        status = "no_samples"
    elif positives == 0 or negatives == 0:
        status = "single_class"
    else:
        for _epoch in range(epochs):
            for row, label in zip(x_train, y_train):
                x = standardize(row, means, scales)
                prediction = sigmoid(sum(weight * value for weight, value in zip(weights, x)) + bias)
                error = prediction - label
                for index, value in enumerate(x):
                    weights[index] -= learning_rate * (error * value + l2 * weights[index])
                bias -= learning_rate * error

    train_metrics = evaluate_model(x_train, y_train, weights, bias, means, scales)
    x_validation = [feature_getter(sample) for sample in validation_samples]
    y_validation = [int(sample[label_key]) for sample in validation_samples]
    validation_metrics = evaluate_model(x_validation, y_validation, weights, bias, means, scales)
    quantized_weights, quantized_scale = quantize_weights(weights)
    threshold = 0.5
    return {
        "type": "detector_weight_model",
        "schema": MODEL_SCHEMA,
        "status": status,
        "generated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "features": feature_names,
        "normalization": {
            "mean": [round(value, 10) for value in means],
            "scale": [round(value, 10) for value in scales],
        },
        "model": {
            "kind": "logistic_regression_sgd",
            "weights": [round(value, 10) for value in weights],
            "bias": round(bias, 10),
            "threshold": threshold,
            "quantized_int8_weights": quantized_weights,
            "quantized_weight_scale": quantized_scale,
        },
        "training": {
            "sample_count": len(samples),
            "train_count": len(train_samples),
            "validation_count": len(validation_samples),
            "positive_count": positives,
            "negative_count": negatives,
            "epochs": epochs,
            "learning_rate": learning_rate,
            "l2": l2,
            "split": "session_hash_mod_5_validation",
        },
        "metrics": {
            "train": train_metrics,
            "validation": validation_metrics,
        },
        "optimization": {
            "feature_count": len(feature_names),
            "uses_standardization": True,
            "stores_int8_quantized_weights": True,
            "runtime": "pure_python_json_weight_model",
        },
    }


def evaluate_model(rows, labels, weights, bias, means, scales):
    if not rows:
        return {"count": 0}
    tp = fp = tn = fn = 0
    losses = []
    for row, label in zip(rows, labels):
        x = standardize(row, means, scales)
        probability = sigmoid(sum(weight * value for weight, value in zip(weights, x)) + bias)
        prediction = 1 if probability >= 0.5 else 0
        if prediction == 1 and label == 1:
            tp += 1
        elif prediction == 1:
            fp += 1
        elif label == 1:
            fn += 1
        else:
            tn += 1
        clipped = min(0.999999, max(0.000001, probability))
        losses.append(-(label * math.log(clipped) + (1 - label) * math.log(1 - clipped)))
    total = len(rows)
    return {
        "count": total,
        "accuracy": round((tp + tn) / total, 6),
        "precision": round(tp / max(1, tp + fp), 6),
        "recall": round(tp / max(1, tp + fn), 6),
        "loss": round(sum(losses) / total, 6),
    }


def quantize_weights(weights):
    max_abs = max([abs(weight) for weight in weights] or [0.0])
    if max_abs <= 0:
        return [0 for _ in weights], 1.0
    scale = max_abs / 127.0
    return [max(-127, min(127, int(round(weight / scale)))) for weight in weights], round(scale, 12)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def runtime_artifact_priority_contract() -> dict[str, object]:
    return {
        "priority": [
            "data/runtimeTasks/camera-audio-detector-latest.task",
            "detector-specific JSON weight files",
            "detector profile recommendations",
            "built-in signal/shape baselines",
        ],
        "runtime_task_role": "preferred_detector_weight_package",
        "json_weight_role": "compatibility_fallback",
        "profile_role": "threshold_and_budget_recommendations",
        "baseline_role": "safe_default_when_no_artifact_exists",
    }


def model_interpretation_contract() -> dict[str, object]:
    return {
        "role": "bounded_confidence_adjustment",
        "model_family": "stdlib_json_logistic_weights",
        "not_neural_network": True,
        "not_final_person_or_object_recognition": True,
        "not_stt": True,
        "not_semantic_or_emotion_analysis": True,
        "uses_int8_quantized_weight_copy": True,
        "motion_baseline": "motion_v1_shape",
        "audio_baseline": "rms_peak_zcr_frame_evidence",
        "sync_baseline": "nearest_monotonic_timestamp_pairing",
    }


def task_filename_from_timestamp(timestamp: str) -> str:
    safe = "".join(char if char.isdigit() else "" for char in timestamp)
    return f"camera-audio-detector-{safe[:14] or 'latest'}.task"


def write_detector_task_package(task_dir, manifest, motion_model, audio_model, sync_model):
    task_dir = Path(task_dir)
    task_dir.mkdir(parents=True, exist_ok=True)
    task_path = task_dir / task_filename_from_timestamp(str(manifest.get("generated_at", "")))
    latest_path = task_dir / "camera-audio-detector-latest.task"
    package = {
        "type": "camera_audio_detector_task_package",
        "schema": "camera_audio_detector_task_package_v1",
        "format": "json_payload_with_task_extension",
        "status": manifest.get("status", "unknown"),
        "generated_at": manifest.get("generated_at"),
        "artifact_version": manifest.get("artifact_version", {}),
        "storage_role": "runtime_detector_task",
        "runtime_artifact_priority": runtime_artifact_priority_contract(),
        "model_interpretation_contract": model_interpretation_contract(),
        "folder_contract": {
            "pretrained_sample_data": "data/SampleData",
            "runtime_recorded_data": "data/rowData",
            "runtime_detector_tasks": "data/runtimeTasks",
        },
        "note": "This is the app runtime detector task package, not a MediaPipe pretrained Face Landmarker .task model.",
        "manifest": manifest,
        "models": {
            "motion": motion_model,
            "audio": audio_model,
            "sync": sync_model,
        },
    }
    payload = json.dumps(package, ensure_ascii=True, separators=(",", ":")) + "\n"
    task_path.write_text(payload, encoding="utf-8")
    latest_path.write_text(payload, encoding="utf-8")
    return task_path, latest_path
def train_detector_models(
    *,
    track_data_dir=DEFAULT_TRACK_DATA_DIR,
    audio_data_dir=DEFAULT_AUDIO_DATA_DIR,
    artifact_dir=DEFAULT_ARTIFACT_DIR,
    motion_model_path=DEFAULT_MOTION_MODEL_PATH,
    audio_model_path=DEFAULT_AUDIO_MODEL_PATH,
    sync_model_path=DEFAULT_SYNC_MODEL_PATH,
    manifest_path=DEFAULT_MANIFEST_PATH,
    max_sync_ms=500.0,
    paired_data_path=DEFAULT_TRAINING_PAIRED_DATA_PATH,
    runtime_task_dir=DEFAULT_RUNTIME_TASK_DIR,
):
    motion_module = load_module("training_motion_analysis", MOTION_ANALYSIS_PATH)
    audio_module = load_module("training_audio_analysis", AUDIO_ANALYSIS_PATH)
    motion_records = list(motion_module.iter_track_vectors(Path(track_data_dir)) or [])
    audio_records = list(audio_module.iter_audio_vectors(Path(audio_data_dir)) or [])
    motion_sync_validation = sync_validation_summary(motion_records)
    audio_sync_validation = sync_validation_summary(audio_records)
    paired_records = build_paired_records(motion_records, audio_records, max_sync_ms=max_sync_ms)
    audio_reuse = paired_audio_reuse_summary(paired_records)
    samples = samples_from_pairs(paired_records)
    paired_data_path = write_paired_data(paired_data_path, paired_records, track_data_dir=track_data_dir, audio_data_dir=audio_data_dir, max_sync_ms=max_sync_ms)
    motion_model = train_logistic(
        samples,
        lambda sample: vector_from_map(sample["motion_features"], MOTION_FEATURES),
        "motion_label",
        MOTION_FEATURES,
    )
    motion_model["target"] = {"detector": "motion", "label": "person"}
    audio_model = train_logistic(
        samples,
        lambda sample: vector_from_map(sample["audio_features"], AUDIO_FEATURES),
        "audio_label",
        AUDIO_FEATURES,
    )
    audio_model["target"] = {"detector": "audio", "label": "confirmed_speech"}
    sync_model = train_logistic(
        samples,
        lambda sample: vector_from_map(sample["sync_features"], SYNC_FEATURES),
        "sync_label",
        SYNC_FEATURES,
    )
    sync_model["target"] = {"detector": "camera_audio_sync", "label": "within_target_window"}
    artifact_dir = Path(artifact_dir)
    generated_at = _datetime.datetime.now(_datetime.timezone.utc).isoformat()
    artifact_run_id = f"train-{stable_split_key(generated_at):08x}"
    artifact_version = {
        "artifact_run_id": artifact_run_id,
        "generated_at": generated_at,
        "source_manifest_path": str(manifest_path),
        "runtime_reload_contract": "detectors reload by artifact_run_id and generated_at",
    }
    for model in (motion_model, audio_model, sync_model):
        model["artifact_version"] = artifact_version
        model["interpretation_contract"] = model_interpretation_contract()
    manifest = {
        "type": "camera_audio_training_manifest",
        "schema": "training_pipeline_v1",
        "status": "ready" if samples else "no_samples",
        "generated_at": generated_at,
        "artifact_version": artifact_version,
        "source": {
            "track_data_dir": str(track_data_dir),
            "audio_data_dir": str(audio_data_dir),
            "motion_record_count": len(motion_records),
            "audio_record_count": len(audio_records),
            "paired_sample_count": len(samples),
            "paired_data_path": str(paired_data_path),
            "max_sync_ms": max_sync_ms,
        },
        "sync_validation": {
            "motion": motion_sync_validation,
            "audio": audio_sync_validation,
            "paired_sample_count": len(samples),
        },
        "audio_interpretation": {
            "total_audio_vectors": len(audio_records),
            "confirmed_speech_vectors": sum(
                1
                for record in audio_records
                if record.get("speech_detected") is True and record.get("confirmed") is not False
            ),
            "overlay_observation_vectors": sum(
                1
                for record in audio_records
                if record.get("confirmed") is False or record.get("record_kind") == "overlay_observation"
            ),
            "overlay_observations_are_not_confirmed_speech": True,
        },
        "pair_quality": {
            "audio_reuse": audio_reuse,
            "nearest_audio_pairing_can_reuse_chunks": True,
        },
        "models": {
            "motion": str(motion_model_path),
            "audio": str(audio_model_path),
            "sync": str(sync_model_path),
        },
        "task_packages": {},
        "runtime_artifacts": {
            "motion_model": str(motion_model_path),
            "audio_model": str(audio_model_path),
            "sync_model": str(sync_model_path),
            "training_manifest": str(manifest_path),
            "paired_training_data": str(paired_data_path),
            "runtime_task_dir": str(runtime_task_dir),
        },
        "runtime_artifact_priority": runtime_artifact_priority_contract(),
        "model_interpretation_contract": model_interpretation_contract(),
        "optimization": {
            "sync_first_sampling": True,
            "session_level_validation_split": True,
            "int8_quantized_weight_copy": True,
            "runtime_dependency": "stdlib_json_only",
        },
    }
    task_path, latest_task_path = write_detector_task_package(runtime_task_dir, manifest, motion_model, audio_model, sync_model)
    manifest["task_packages"] = {
        "runtime_task": str(task_path),
        "latest_runtime_task": str(latest_task_path),
    }
    write_json(motion_model_path, motion_model)
    write_json(audio_model_path, audio_model)
    write_json(sync_model_path, sync_model)
    write_json(manifest_path, manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description="Train lightweight detector weight artifacts from synchronized camera/audio JSONL data.")
    parser.add_argument("--track-data-dir", type=Path, default=DEFAULT_TRACK_DATA_DIR)
    parser.add_argument("--audio-data-dir", type=Path, default=DEFAULT_AUDIO_DATA_DIR)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--motion-model-path", type=Path, default=DEFAULT_MOTION_MODEL_PATH)
    parser.add_argument("--audio-model-path", type=Path, default=DEFAULT_AUDIO_MODEL_PATH)
    parser.add_argument("--sync-model-path", type=Path, default=DEFAULT_SYNC_MODEL_PATH)
    parser.add_argument("--manifest-path", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--paired-data-path", type=Path, default=DEFAULT_TRAINING_PAIRED_DATA_PATH)
    parser.add_argument("--runtime-task-dir", type=Path, default=DEFAULT_RUNTIME_TASK_DIR)
    parser.add_argument("--max-sync-ms", type=float, default=500.0)
    args = parser.parse_args()
    manifest = train_detector_models(
        track_data_dir=args.track_data_dir,
        audio_data_dir=args.audio_data_dir,
        artifact_dir=args.artifact_dir,
        motion_model_path=args.motion_model_path,
        audio_model_path=args.audio_model_path,
        sync_model_path=args.sync_model_path,
        manifest_path=args.manifest_path,
        paired_data_path=args.paired_data_path,
        runtime_task_dir=args.runtime_task_dir,
        max_sync_ms=args.max_sync_ms,
    )
    print(
        "CAMERA_AUDIO_TRAINING_PIPELINE_WRITTEN "
        f"status={manifest['status']} "
        f"pairs={manifest['source']['paired_sample_count']} "
        f"motion={manifest['models']['motion']} "
        f"audio={manifest['models']['audio']} "
        f"sync={manifest['models']['sync']}"
    )


if __name__ == "__main__":
    main()








