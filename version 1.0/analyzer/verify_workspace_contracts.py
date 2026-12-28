import json
import importlib.util
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


REQUIRED_GITIGNORE_PATTERNS = {
    "data/camera-audio-pairs.jsonl",
    "data/audio-transform-manifest.jsonl",
    "data/pairArchives/*.jsonl",
    "data/rowData/*.wav",
    "data/filteringData/*.wav",
    "data/runtimeTasks/*.task",
    "data/trainingData/*.jsonl",
    "data/testData/**",
    "*.onnx",
    "data/SampleData/*.task",
    "__pycache__/",
}

HIGH_RISK_VERIFIER_CONTRACTS = {
    "analyzer/verify_realtime_pipeline.py": ["TemporaryDirectory", "training_paired_data_path", "raw_data_dir"],
    "analyzer/verify_training_pipeline.py": ["TemporaryDirectory", "paired_data_path"],
    "analyzer/verify_camera_audio_analyzer.py": ["TemporaryDirectory"],
    "Transform/verify_audio_voice_transform.py": ["TemporaryDirectory", "source_dir", "manifest_path"],
    "analyzer/verify_storage_policy.py": ["TemporaryDirectory", "production_test_wav_count"],
    "Camera/camera input/verify_profile_automation.py": ["TemporaryDirectory", "old_audio_data_dir"],
    "Audio/Mike inputer/verify_mike_inputer.py": ["TemporaryDirectory", "paired_path"],
    "Audio/audio detector/verify_audio_detector.py": ["TemporaryDirectory", "paired_path"],
}


def read_text(path):
    return Path(path).read_text(encoding="utf-8")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git_status_contract():
    git_dir = ROOT / ".git"
    completed = subprocess.run(
        ["git", "status", "--short"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=10,
    )
    status_works = completed.returncode == 0
    return {
        "schema": "workspace_git_status_contract_v1",
        "git_dir_exists": git_dir.exists(),
        "git_status_works": status_works,
        "fallback_required": not status_works,
        "fallback": "file_readback_and_verifier_commands",
        "stderr": (completed.stderr or "").strip().splitlines()[:1],
    }


def verify_git_contract():
    contract = git_status_contract()
    assert contract["git_dir_exists"] is True
    assert contract["git_status_works"] is False
    assert contract["fallback_required"] is True
    assert contract["fallback"] == "file_readback_and_verifier_commands"


def verify_log_current_state():
    root_log = read_text(ROOT / "logs.md")
    current = read_text(ROOT / "logs" / "CURRENT_STATE.md")
    assert "CURRENT_STATE.md" in root_log
    assert "first log to read" in current
    assert "data/testData/liveTests" in current
    assert "git status" in current


def verify_gitignore_and_local_only_policy():
    gitignore = read_text(ROOT / ".gitignore")
    patterns = {line.strip() for line in gitignore.splitlines() if line.strip() and not line.startswith("#")}
    missing = sorted(REQUIRED_GITIGNORE_PATTERNS - patterns)
    assert not missing, missing

    local_only = read_text(ROOT / "data" / "LOCAL_ONLY.md")
    assert "data/camera-audio-pairs.jsonl" in local_only
    assert "data/rowData/*.wav" in local_only
    assert "data/filteringData/*.wav" in local_only
    assert "data/testData/**" in local_only
    assert "before sharing" in local_only


def verify_live_test_separation_docs():
    test_readme = read_text(ROOT / "data" / "testData" / "README.md")
    camera_readme = read_text(ROOT / "Camera" / "camera input" / "README.md")
    assert "data/testData/liveTests" in test_readme
    assert "Production analyzer defaults do not use this folder" in test_readme
    assert "data/testData/liveTests" in camera_readme
    assert "last-live-test-result.json" in camera_readme
    assert "current-run" in camera_readme


def verify_active_path_contract_docs():
    current = read_text(ROOT / "logs" / "CURRENT_STATE.md")
    active = read_text(ROOT / "data" / "ACTIVE_PATHS.md")
    data_readme = read_text(ROOT / "data" / "README.md")
    assert "data/ACTIVE_PATHS.md" in current
    assert "data/camera-audio-pairs.jsonl" in active
    assert "data/testData/liveTests/**" in active
    assert "`Camera/track data`" in active
    assert "`Audio/audio data`" in active
    assert "not the current active targets" in active
    assert "data/ACTIVE_PATHS.md" in data_readme
    assert "production code constants" in active
    assert "live-camera-audio-test-" in active


def verify_active_path_code_constants():
    realtime = load_module("verify_contract_realtime", ROOT / "analyzer" / "run_realtime_pipeline.py")
    training = load_module("verify_contract_training", ROOT / "analyzer" / "training_pipeline.py")
    paired = load_module("verify_contract_paired", ROOT / "analyzer" / "paired_data_io.py")
    transform = load_module("verify_contract_transform", ROOT / "Transform" / "audio_voice_transform.py")
    storage = load_module("verify_contract_storage", ROOT / "analyzer" / "storage_policy.py")
    assert realtime.DEFAULT_PAIRED_DATA_PATH == ROOT / "data" / "camera-audio-pairs.jsonl"
    assert realtime.DEFAULT_RAW_DATA_DIR == ROOT / "data" / "rowData"
    assert realtime.DEFAULT_FILTERING_DATA_DIR == ROOT / "data" / "filteringData"
    assert realtime.DEFAULT_RUNTIME_TASK_DIR == ROOT / "data" / "runtimeTasks"
    assert training.DEFAULT_TRAINING_PAIRED_DATA_PATH == ROOT / "data" / "trainingData" / "camera-audio-training-pairs.jsonl"
    assert paired.DEFAULT_PAIRED_DATA_PATH == ROOT / "data" / "camera-audio-pairs.jsonl"
    assert transform.DEFAULT_SOURCE_DIR == ROOT / "data" / "rowData"
    assert transform.DEFAULT_FILTERING_DATA_DIR == ROOT / "data" / "filteringData"
    assert storage.TRACKED_PATHS["raw_wav"] == ROOT / "data" / "rowData"
    camera_text = read_text(ROOT / "Camera" / "camera input" / "desktop_camera_app.py")
    mike_text = read_text(ROOT / "Audio" / "Mike inputer" / "desktop_mike_app.py")
    live_test_text = read_text(ROOT / "Camera" / "camera input" / "verify_live_camera_audio.py")
    assert 'RAW_AUDIO_DATA_DIR = DATA_ROOT / "rowData"' in camera_text
    assert 'AUDIO_DATA_DIR = WORKSPACE_ROOT / "data" / "rowData"' in mike_text
    assert 'TEST_DATA_ROOT = DATA_ROOT / "testData" / "liveTests"' in live_test_text


def verify_storage_policy_and_source_exclusion():
    storage_text = read_text(ROOT / "analyzer" / "storage_policy.py")
    realtime_text = read_text(ROOT / "analyzer" / "run_realtime_pipeline.py")
    transform_text = read_text(ROOT / "Transform" / "audio_voice_transform.py")
    audio_analysis_text = read_text(ROOT / "analyzer" / "audio_analysis.py")
    assert "camera_interface_storage_policy_v1" in storage_text
    assert '"automatic_delete_enabled": False' in storage_text
    assert "production_test_wav_count" in storage_text
    assert "PRODUCTION_TEST_WAV_PREFIXES" in realtime_text
    assert "ignored_test_wav_count" in realtime_text
    assert "PRODUCTION_TEST_WAV_PREFIXES" in transform_text
    assert "ignored_test_wav_count" in transform_text
    assert "PRODUCTION_TEST_WAV_PREFIXES" in audio_analysis_text
    assert "ignored_test_wav_count" in audio_analysis_text


def verify_live_runtime_health_contract():
    live_test_text = read_text(ROOT / "Camera" / "camera input" / "verify_live_camera_audio.py")
    assert "LIVE_TEST_RESULT_PATH" in live_test_text
    assert "live_camera_audio_current_run_v1" in live_test_text
    assert "requires_rerun_for_current_device_claim" in live_test_text
    assert "does_not_prove_long_running_gui_feel" in live_test_text


def verify_verifier_real_data_isolation():
    for relative_path, required_terms in HIGH_RISK_VERIFIER_CONTRACTS.items():
        text = read_text(ROOT / relative_path)
        for term in required_terms:
            assert term in text, f"{relative_path} missing isolation marker {term!r}"
    live_test_text = read_text(ROOT / "Camera" / "camera input" / "verify_live_camera_audio.py")
    assert "TEST_DATA_ROOT" in live_test_text
    assert "artifact_scope" in live_test_text
    assert "--production-data" in live_test_text


def main():
    verify_git_contract()
    verify_log_current_state()
    verify_gitignore_and_local_only_policy()
    verify_live_test_separation_docs()
    verify_active_path_contract_docs()
    verify_active_path_code_constants()
    verify_storage_policy_and_source_exclusion()
    verify_live_runtime_health_contract()
    verify_verifier_real_data_isolation()
    print("WORKSPACE_CONTRACT_VERIFICATION_PASSED git=fallback local_only=ok live_test=testData storage=ok paths=ok")


if __name__ == "__main__":
    main()
