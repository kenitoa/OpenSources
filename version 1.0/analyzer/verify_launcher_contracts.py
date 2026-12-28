import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "CameraInterface.cmd"
CURRENT_STATE = ROOT / "logs" / "CURRENT_STATE.md"
ACTIVE_PATHS = ROOT / "data" / "ACTIVE_PATHS.md"


def launcher_text():
    return LAUNCHER.read_text(encoding="utf-8")


def verify_python_info_command(text):
    assert 'if /I "%~1"=="python-info"' in text
    assert "CAMERA_INTERFACE_PYTHON_INFO executable=" in text
    completed = subprocess.run(
        ["cmd", "/c", "CameraInterface.cmd", "python-info"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "CAMERA_INTERFACE_PYTHON_INFO executable=" in completed.stdout
    assert "version=" in completed.stdout


def verify_foreground_command(text):
    assert 'if /I "%~1"=="run-foreground"' in text
    assert '"%CAMERA_ROOT%camera input\\desktop_camera_app.py"' in text
    assert "exit /b %ERRORLEVEL%" in text


def verify_gpu_uninstall_guard(text):
    uninstall_index = text.index("-m pip uninstall -y opencv-python opencv-contrib-python opencv-python-headless")
    guard_index = text.index("CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL")
    assert guard_index < uninstall_index
    assert 'if /I not "%CAMERA_INTERFACE_ALLOW_OPENCV_UNINSTALL%"=="1"' in text
    assert "Refusing to uninstall OpenCV packages without explicit opt-in." in text
    assert "-m pip freeze" in text[:uninstall_index]


def verify_doctor_runs_contract_verifiers(text):
    doctor_match = re.search(r'if /I "%~1"=="doctor" \((.*?)\n\)', text, re.S)
    assert doctor_match, "doctor block not found"
    doctor = doctor_match.group(1)
    assert "verify_workspace_contracts.py" in doctor
    assert "verify_launcher_contracts.py" in doctor
    assert "verify_storage_policy.py" in doctor


def verify_storage_report_command(text):
    assert 'if /I "%~1"=="storage-report"' in text
    assert "storage_policy.py" in text


def verify_active_path_docs():
    current = CURRENT_STATE.read_text(encoding="utf-8")
    active = ACTIVE_PATHS.read_text(encoding="utf-8")
    assert "data/ACTIVE_PATHS.md" in current
    assert "data/camera-audio-pairs.jsonl" in active
    assert "data/testData/liveTests/**" in active
    assert "`Camera/track data`" in active
    assert "not the current active targets" in active


def main():
    text = launcher_text()
    verify_python_info_command(text)
    verify_foreground_command(text)
    verify_gpu_uninstall_guard(text)
    verify_doctor_runs_contract_verifiers(text)
    verify_storage_report_command(text)
    verify_active_path_docs()
    print("LAUNCHER_CONTRACT_VERIFICATION_PASSED python_info=ok foreground=ok gpu_guard=ok active_paths=ok storage=ok")


if __name__ == "__main__":
    main()
