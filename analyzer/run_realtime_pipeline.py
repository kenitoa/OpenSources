import argparse
import datetime as _datetime
import hashlib
import importlib.util
import json
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
ANALYZER_ROOT = Path(__file__).resolve().parent
CAMERA_ROOT = WORKSPACE_ROOT / "Camera"
AUDIO_ROOT = WORKSPACE_ROOT / "Audio"
DEFAULT_PAIRED_DATA_PATH = WORKSPACE_ROOT / "data" / "camera-audio-pairs.jsonl"
DEFAULT_TRACK_DATA_DIR = DEFAULT_PAIRED_DATA_PATH
DEFAULT_AUDIO_DATA_DIR = DEFAULT_PAIRED_DATA_PATH
DEFAULT_PAIR_ARCHIVE_DIR = WORKSPACE_ROOT / "data" / "pairArchives"
DEFAULT_RAW_DATA_DIR = WORKSPACE_ROOT / "data" / "rowData"
DEFAULT_FILTERING_DATA_DIR = WORKSPACE_ROOT / "data" / "filteringData"
DEFAULT_TRANSFORM_MANIFEST_PATH = WORKSPACE_ROOT / "data" / "audio-transform-manifest.jsonl"
DEFAULT_TRAINING_PAIRED_DATA_PATH = WORKSPACE_ROOT / "data" / "trainingData" / "camera-audio-training-pairs.jsonl"
DEFAULT_STATE_PATH = ANALYZER_ROOT / "realtime_pipeline_state.json"
ANALYZE_SCRIPT = ANALYZER_ROOT / "analyze_camera_audio.py"
TRAINING_SCRIPT = ANALYZER_ROOT / "training_pipeline.py"
TRANSFORM_SCRIPT = WORKSPACE_ROOT / "Transform" / "audio_voice_transform.py"
DEFAULT_MOTION_PROFILE_PATH = CAMERA_ROOT / "motion detector" / "motion_profile.json"
DEFAULT_AUDIO_PROFILE_PATH = AUDIO_ROOT / "audio detector" / "audio_profile.json"
DEFAULT_PROFILE_PATH = ANALYZER_ROOT / "camera_audio_profile.json"
DEFAULT_FEEDBACK_PATH = ANALYZER_ROOT / "detector_feedback.json"
DEFAULT_MOTION_FEEDBACK_PATH = CAMERA_ROOT / "motion detector" / "camera_audio_feedback.json"
DEFAULT_AUDIO_FEEDBACK_PATH = AUDIO_ROOT / "audio detector" / "camera_audio_feedback.json"
DEFAULT_ARTIFACT_DIR = ANALYZER_ROOT / "training_artifacts"
DEFAULT_MOTION_MODEL_PATH = CAMERA_ROOT / "motion detector" / "motion_model_weights.json"
DEFAULT_AUDIO_MODEL_PATH = AUDIO_ROOT / "audio detector" / "audio_model_weights.json"
DEFAULT_SYNC_MODEL_PATH = DEFAULT_ARTIFACT_DIR / "sync_model_weights.json"
DEFAULT_MANIFEST_PATH = DEFAULT_ARTIFACT_DIR / "training_manifest.json"
DEFAULT_RUNTIME_TASK_DIR = WORKSPACE_ROOT / "data" / "runtimeTasks"
LEGACY_SOURCE_PATTERNS = ("track-session-*.jsonl", "audio-session-*.jsonl")
RAW_AUDIO_SOURCE_PATTERN = "*.wav"
SOURCE_PATTERNS = (*LEGACY_SOURCE_PATTERNS, RAW_AUDIO_SOURCE_PATTERN)
SOURCE_HASH_CHUNK_BYTES = 1024 * 1024
PRODUCTION_TEST_WAV_PREFIXES = ("live-camera-audio-test-",)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def utc_now():
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def read_state(path):
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return state if isinstance(state, dict) else {}


def write_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def file_content_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while True:
            chunk = source.read(SOURCE_HASH_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def same_path(left, right):
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return Path(left) == Path(right)


def is_production_test_wav(path):
    return any(Path(path).name.startswith(prefix) for prefix in PRODUCTION_TEST_WAV_PREFIXES)


def raw_audio_source_files(raw_data_dir):
    directory = Path(raw_data_dir)
    if not directory.exists():
        return [], []
    paths = sorted(path for path in directory.glob(RAW_AUDIO_SOURCE_PATTERN) if path.is_file())
    if not same_path(directory, DEFAULT_RAW_DATA_DIR):
        return paths, []
    included = [path for path in paths if not is_production_test_wav(path)]
    ignored = [path for path in paths if is_production_test_wav(path)]
    return included, ignored


def source_files(track_data_dir, audio_data_dir, *, raw_data_dir=DEFAULT_RAW_DATA_DIR, include_legacy_session_files=False):
    files = []
    seen = set()
    candidates = [Path(track_data_dir), Path(audio_data_dir)]
    default_pair_requested = (
        same_path(track_data_dir, DEFAULT_PAIRED_DATA_PATH)
        or same_path(audio_data_dir, DEFAULT_PAIRED_DATA_PATH)
    )
    if default_pair_requested and not any(candidate.is_file() for candidate in candidates):
        candidates.append(DEFAULT_PAIRED_DATA_PATH)
    include_default_pair_archives = any(
        candidate.is_file() and candidate.resolve() == DEFAULT_PAIRED_DATA_PATH.resolve()
        for candidate in candidates
    )
    for candidate in candidates:
        if candidate.is_file() and str(candidate) not in seen:
            files.append(candidate)
            seen.add(str(candidate))
    raw_paths, _ignored_raw_paths = raw_audio_source_files(raw_data_dir)
    for path in raw_paths:
        if str(path) not in seen:
            files.append(path)
            seen.add(str(path))
    if include_default_pair_archives and DEFAULT_PAIR_ARCHIVE_DIR.exists():
        for path in DEFAULT_PAIR_ARCHIVE_DIR.glob("camera-audio-pairs-*.jsonl"):
            if path.is_file() and str(path) not in seen:
                files.append(path)
                seen.add(str(path))
    if include_legacy_session_files:
        for directory, pattern in ((Path(track_data_dir), LEGACY_SOURCE_PATTERNS[0]), (Path(audio_data_dir), LEGACY_SOURCE_PATTERNS[1])):
            if directory.is_dir():
                for path in directory.glob(pattern):
                    if path.is_file() and str(path) not in seen:
                        files.append(path)
                        seen.add(str(path))
    return sorted(files)


def source_snapshot(track_data_dir, audio_data_dir, *, raw_data_dir=DEFAULT_RAW_DATA_DIR, include_legacy_session_files=False):
    _raw_paths, ignored_raw_paths = raw_audio_source_files(raw_data_dir)
    files = source_files(
        track_data_dir,
        audio_data_dir,
        raw_data_dir=raw_data_dir,
        include_legacy_session_files=include_legacy_session_files,
    )
    latest_mtime = 0.0
    total_bytes = 0
    fingerprints = []
    for path in files:
        try:
            stat = path.stat()
            file_hash = file_content_hash(path)
        except OSError:
            continue
        latest_mtime = max(latest_mtime, stat.st_mtime)
        total_bytes += int(stat.st_size)
        fingerprints.append({
            "path": str(path),
            "size": int(stat.st_size),
            "mtime_ns": int(stat.st_mtime_ns),
            "sha256": file_hash,
        })
    content_digest = hashlib.sha256()
    for item in sorted(fingerprints, key=lambda value: value["path"]):
        content_digest.update(item["path"].encode("utf-8", errors="ignore"))
        content_digest.update(str(item["size"]).encode("ascii"))
        content_digest.update(item["sha256"].encode("ascii"))
    return {
        "file_count": len(files),
        "latest_mtime": latest_mtime,
        "total_bytes": total_bytes,
        "content_hash": content_digest.hexdigest() if fingerprints else "",
        "file_fingerprints": fingerprints,
        "ignored_test_wav_count": len(ignored_raw_paths),
        "ignored_test_wav_paths": [str(path) for path in ignored_raw_paths],
        "legacy_session_files_included": bool(include_legacy_session_files),
    }


def should_run(snapshot, state, *, force):
    if force:
        return True, "forced"
    previous = state.get("last_source_snapshot") if isinstance(state.get("last_source_snapshot"), dict) else {}
    if snapshot.get("file_count", 0) <= 0:
        return False, "no_source_files"
    if snapshot.get("content_hash") != previous.get("content_hash"):
        return True, "source_hash_changed"
    if snapshot.get("latest_mtime") != previous.get("latest_mtime"):
        return True, "source_mtime_changed"
    if snapshot.get("total_bytes") != previous.get("total_bytes"):
        return True, "source_size_changed"
    if snapshot.get("file_count") != previous.get("file_count"):
        return True, "source_count_changed"
    return False, "no_source_change"


def run_realtime_pipeline(
    *,
    track_data_dir=DEFAULT_TRACK_DATA_DIR,
    audio_data_dir=DEFAULT_AUDIO_DATA_DIR,
    paired_data_path=DEFAULT_TRAINING_PAIRED_DATA_PATH,
    raw_data_dir=DEFAULT_RAW_DATA_DIR,
    filtering_data_dir=DEFAULT_FILTERING_DATA_DIR,
    transform_manifest_path=DEFAULT_TRANSFORM_MANIFEST_PATH,
    state_path=DEFAULT_STATE_PATH,
    motion_profile_path=DEFAULT_MOTION_PROFILE_PATH,
    audio_profile_path=DEFAULT_AUDIO_PROFILE_PATH,
    profile_path=DEFAULT_PROFILE_PATH,
    feedback_path=DEFAULT_FEEDBACK_PATH,
    motion_feedback_path=DEFAULT_MOTION_FEEDBACK_PATH,
    audio_feedback_path=DEFAULT_AUDIO_FEEDBACK_PATH,
    artifact_dir=DEFAULT_ARTIFACT_DIR,
    motion_model_path=DEFAULT_MOTION_MODEL_PATH,
    audio_model_path=DEFAULT_AUDIO_MODEL_PATH,
    sync_model_path=DEFAULT_SYNC_MODEL_PATH,
    manifest_path=DEFAULT_MANIFEST_PATH,
    runtime_task_dir=DEFAULT_RUNTIME_TASK_DIR,
    force=False,
    reason="interval",
    include_legacy_session_files=False,
):
    state_path = Path(state_path)
    state = read_state(state_path)
    snapshot = source_snapshot(
        track_data_dir,
        audio_data_dir,
        raw_data_dir=raw_data_dir,
        include_legacy_session_files=include_legacy_session_files,
    )
    run_needed, run_reason = should_run(snapshot, state, force=force)
    result = {
        "type": "camera_audio_realtime_pipeline_run",
        "schema": "realtime_pipeline_state_v1",
        "status": "skipped",
        "reason": run_reason,
        "requested_reason": reason,
        "generated_at": utc_now(),
        "source_snapshot": snapshot,
    }
    if not run_needed:
        state.update({
            "last_checked_at": result["generated_at"],
            "last_result": result,
        })
        write_state(state_path, state)
        return result

    analyzer = load_module("realtime_analyze_camera_audio", ANALYZE_SCRIPT)
    trainer = load_module("realtime_training_pipeline", TRAINING_SCRIPT)
    transformer = load_module("realtime_audio_voice_transform", TRANSFORM_SCRIPT)
    transform_summary = transformer.transform_audio_files(
        source_dir=raw_data_dir,
        raw_data_dir=raw_data_dir,
        filtering_data_dir=filtering_data_dir,
        manifest_path=transform_manifest_path,
        exclude_test_wavs=same_path(raw_data_dir, DEFAULT_RAW_DATA_DIR),
    )
    profile = analyzer.analyze_camera_audio(
        track_data_dir=track_data_dir,
        audio_data_dir=audio_data_dir,
        filtering_data_dir=filtering_data_dir,
        motion_profile_path=motion_profile_path,
        audio_profile_path=audio_profile_path,
        profile_path=profile_path,
        feedback_path=feedback_path,
        motion_feedback_path=motion_feedback_path,
        audio_feedback_path=audio_feedback_path,
    )
    manifest = trainer.train_detector_models(
        track_data_dir=track_data_dir,
        audio_data_dir=audio_data_dir,
        paired_data_path=paired_data_path,
        artifact_dir=artifact_dir,
        motion_model_path=motion_model_path,
        audio_model_path=audio_model_path,
        sync_model_path=sync_model_path,
        manifest_path=manifest_path,
        runtime_task_dir=runtime_task_dir,
    )
    status = "ok" if (
        profile.get("status") == "ok"
        and manifest.get("status") == "ready"
        and transform_summary.get("status") == "ok"
    ) else "partial"
    result.update({
        "status": status,
        "reason": run_reason,
        "analyzer_status": profile.get("status"),
        "training_status": manifest.get("status"),
        "transform_status": transform_summary.get("status"),
        "sync_pairs": profile.get("sync", {}).get("paired_sample_count", 0),
        "training_pairs": manifest.get("source", {}).get("paired_sample_count", 0),
        "audio_transform": transform_summary,
        "detector_outputs": {
            "motion_profile": str(motion_profile_path),
            "audio_profile": str(audio_profile_path),
            "motion_model": manifest.get("models", {}).get("motion"),
            "audio_model": manifest.get("models", {}).get("audio"),
            "sync_model": manifest.get("models", {}).get("sync"),
            "paired_data": manifest.get("source", {}).get("paired_data_path"),
            "raw_audio_data": transform_summary.get("raw_data_dir"),
            "filtered_audio_data": transform_summary.get("filtering_data_dir"),
            "audio_transform_manifest": transform_summary.get("manifest_path"),
        },
    })
    state.update({
        "last_checked_at": result["generated_at"],
        "last_run_at": result["generated_at"],
        "last_source_snapshot": snapshot,
        "last_result": result,
    })
    write_state(state_path, state)
    return result


def main():
    parser = argparse.ArgumentParser(description="Run analyzer+training only when saved camera/audio data changed.")
    parser.add_argument("--track-data-dir", type=Path, default=DEFAULT_TRACK_DATA_DIR)
    parser.add_argument("--audio-data-dir", type=Path, default=DEFAULT_AUDIO_DATA_DIR)
    parser.add_argument("--paired-data-path", type=Path, default=DEFAULT_TRAINING_PAIRED_DATA_PATH)
    parser.add_argument("--raw-data-dir", type=Path, default=DEFAULT_RAW_DATA_DIR)
    parser.add_argument("--filtering-data-dir", type=Path, default=DEFAULT_FILTERING_DATA_DIR)
    parser.add_argument("--transform-manifest-path", type=Path, default=DEFAULT_TRANSFORM_MANIFEST_PATH)
    parser.add_argument("--state-path", type=Path, default=DEFAULT_STATE_PATH)
    parser.add_argument("--motion-profile-path", type=Path, default=DEFAULT_MOTION_PROFILE_PATH)
    parser.add_argument("--audio-profile-path", type=Path, default=DEFAULT_AUDIO_PROFILE_PATH)
    parser.add_argument("--profile-path", type=Path, default=DEFAULT_PROFILE_PATH)
    parser.add_argument("--feedback-path", type=Path, default=DEFAULT_FEEDBACK_PATH)
    parser.add_argument("--motion-feedback-path", type=Path, default=DEFAULT_MOTION_FEEDBACK_PATH)
    parser.add_argument("--audio-feedback-path", type=Path, default=DEFAULT_AUDIO_FEEDBACK_PATH)
    parser.add_argument("--artifact-dir", type=Path, default=DEFAULT_ARTIFACT_DIR)
    parser.add_argument("--motion-model-path", type=Path, default=DEFAULT_MOTION_MODEL_PATH)
    parser.add_argument("--audio-model-path", type=Path, default=DEFAULT_AUDIO_MODEL_PATH)
    parser.add_argument("--sync-model-path", type=Path, default=DEFAULT_SYNC_MODEL_PATH)
    parser.add_argument("--manifest-path", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--runtime-task-dir", type=Path, default=DEFAULT_RUNTIME_TASK_DIR)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--reason", default="interval")
    parser.add_argument("--include-legacy-session-files", action="store_true")
    args = parser.parse_args()
    result = run_realtime_pipeline(
        track_data_dir=args.track_data_dir,
        audio_data_dir=args.audio_data_dir,
        paired_data_path=args.paired_data_path,
        raw_data_dir=args.raw_data_dir,
        filtering_data_dir=args.filtering_data_dir,
        transform_manifest_path=args.transform_manifest_path,
        state_path=args.state_path,
        motion_profile_path=args.motion_profile_path,
        audio_profile_path=args.audio_profile_path,
        profile_path=args.profile_path,
        feedback_path=args.feedback_path,
        motion_feedback_path=args.motion_feedback_path,
        audio_feedback_path=args.audio_feedback_path,
        artifact_dir=args.artifact_dir,
        motion_model_path=args.motion_model_path,
        audio_model_path=args.audio_model_path,
        sync_model_path=args.sync_model_path,
        manifest_path=args.manifest_path,
        runtime_task_dir=args.runtime_task_dir,
        force=args.force,
        reason=args.reason,
        include_legacy_session_files=args.include_legacy_session_files,
    )
    print(
        "CAMERA_AUDIO_REALTIME_PIPELINE_RUN "
        f"status={result['status']} "
        f"reason={result['reason']} "
        f"sync_pairs={result.get('sync_pairs', 0)} "
        f"training_pairs={result.get('training_pairs', 0)} "
        f"audio_processed={result.get('audio_transform', {}).get('processed_count', 0)}"
    )


if __name__ == "__main__":
    main()



