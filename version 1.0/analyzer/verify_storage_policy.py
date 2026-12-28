import importlib.util
import json
import tempfile
from pathlib import Path


POLICY_PATH = Path(__file__).resolve().parent / "storage_policy.py"


def load_policy():
    spec = importlib.util.spec_from_file_location("storage_policy", POLICY_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    policy = load_policy()
    assert policy.RETENTION_CONTRACT["schema"] == "camera_interface_storage_policy_v1"
    assert policy.RETENTION_CONTRACT["automatic_delete_enabled"] is False
    assert policy.RETENTION_CONTRACT["default_action"] == "preserve_local_evidence"
    assert "exclude_live_camera_audio_test_prefix" in policy.RETENTION_CONTRACT["production_test_wav_policy"]

    with tempfile.TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        row_data = root / "data" / "rowData"
        filtering_data = root / "data" / "filteringData"
        row_data.mkdir(parents=True)
        filtering_data.mkdir(parents=True)
        (row_data / "camera-audio-20260630-000000.wav").write_bytes(b"prod")
        (row_data / "live-camera-audio-test-20260630-000000.wav").write_bytes(b"test")
        (filtering_data / "live-camera-audio-test-20260630-000000-filtered.wav").write_bytes(b"filtered-test")
        (root / "data" / "camera-audio-pairs.jsonl").write_text("{}", encoding="utf-8")
        report = policy.storage_report(root)
        assert report["schema"] == "camera_interface_storage_report_v1"
        assert report["retention_contract"]["automatic_delete_enabled"] is False
        assert report["production_test_wav_count"] == 1
        assert report["production_test_filtered_wav_count"] == 1
        assert report["total_tracked_bytes"] >= 4
        json.dumps(report, ensure_ascii=True)

    current_report = policy.storage_report()
    assert current_report["retention_contract"]["manual_cleanup_required"] is True
    assert current_report["cleanup_guidance"]["review_local_only_policy"] == "data/LOCAL_ONLY.md"
    print(
        "STORAGE_POLICY_VERIFICATION_PASSED "
        f"automatic_delete=false production_test_wavs={current_report['production_test_wav_count']} "
        f"production_test_filtered_wavs={current_report['production_test_filtered_wav_count']}"
    )


if __name__ == "__main__":
    main()
