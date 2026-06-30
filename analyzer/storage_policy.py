import argparse
import json
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = WORKSPACE_ROOT / "data"

TRACKED_PATHS = {
    "active_pair_jsonl": DATA_ROOT / "camera-audio-pairs.jsonl",
    "pair_archives": DATA_ROOT / "pairArchives",
    "raw_wav": DATA_ROOT / "rowData",
    "filtered_wav": DATA_ROOT / "filteringData",
    "runtime_tasks": DATA_ROOT / "runtimeTasks",
    "training_data": DATA_ROOT / "trainingData",
    "test_data": DATA_ROOT / "testData",
}

RETENTION_CONTRACT = {
    "schema": "camera_interface_storage_policy_v1",
    "default_action": "preserve_local_evidence",
    "automatic_delete_enabled": False,
    "manual_cleanup_required": True,
    "active_pair_rotation": "size_based_to_data/pairArchives",
    "production_test_wav_policy": "exclude_live_camera_audio_test_prefix_from_default_production_transform_and_realtime_sources",
    "local_only_review_required_before_sharing": True,
}


def iter_files(path):
    path = Path(path)
    if not path.exists():
        return []
    if path.is_file():
        return [path]
    return [item for item in path.rglob("*") if item.is_file()]


def path_summary(name, path):
    files = iter_files(path)
    total_bytes = 0
    newest_mtime = 0.0
    for item in files:
        try:
            stat = item.stat()
        except OSError:
            continue
        total_bytes += int(stat.st_size)
        newest_mtime = max(newest_mtime, float(stat.st_mtime))
    return {
        "name": name,
        "path": str(path),
        "exists": Path(path).exists(),
        "file_count": len(files),
        "total_bytes": total_bytes,
        "newest_mtime": newest_mtime,
    }


def storage_report(root=WORKSPACE_ROOT):
    root = Path(root)
    data_root = root / "data"
    paths = {
        "active_pair_jsonl": data_root / "camera-audio-pairs.jsonl",
        "pair_archives": data_root / "pairArchives",
        "raw_wav": data_root / "rowData",
        "filtered_wav": data_root / "filteringData",
        "runtime_tasks": data_root / "runtimeTasks",
        "training_data": data_root / "trainingData",
        "test_data": data_root / "testData",
    }
    summaries = [path_summary(name, path) for name, path in paths.items()]
    raw_files = iter_files(paths["raw_wav"])
    filtered_files = iter_files(paths["filtered_wav"])
    production_test_wavs = [path for path in raw_files if path.name.startswith("live-camera-audio-test-")]
    production_test_filtered_wavs = [path for path in filtered_files if path.name.startswith("live-camera-audio-test-")]
    return {
        "schema": "camera_interface_storage_report_v1",
        "workspace_root": str(root),
        "retention_contract": RETENTION_CONTRACT,
        "paths": summaries,
        "total_tracked_bytes": sum(item["total_bytes"] for item in summaries),
        "production_test_wav_count": len(production_test_wavs),
        "production_test_wav_paths": [str(path) for path in production_test_wavs],
        "production_test_filtered_wav_count": len(production_test_filtered_wavs),
        "production_test_filtered_wav_paths": [str(path) for path in production_test_filtered_wavs],
        "cleanup_guidance": {
            "safe_default": "do_not_delete_automatically",
            "review_local_only_policy": "data/LOCAL_ONLY.md",
            "review_active_paths": "data/ACTIVE_PATHS.md",
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Report local camera/audio storage usage without deleting evidence.")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report = storage_report()
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    else:
        print(
            "STORAGE_POLICY_REPORT "
            f"schema={report['schema']} "
            f"total_tracked_bytes={report['total_tracked_bytes']} "
            f"production_test_wavs={report['production_test_wav_count']} "
            f"production_test_filtered_wavs={report['production_test_filtered_wav_count']} "
            f"automatic_delete_enabled={str(report['retention_contract']['automatic_delete_enabled']).lower()} "
            f"default_action={report['retention_contract']['default_action']}"
        )


if __name__ == "__main__":
    main()
