import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def load_local_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name}: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


gpu_assist_module = load_local_module("gpu_assist", ROOT / "gpu_assist.py")
GpuAssist = gpu_assist_module.GpuAssist
np = gpu_assist_module.np
object_session_provider_attempts = gpu_assist_module.object_session_provider_attempts
ort = gpu_assist_module.ort
parse_yolo_object_detections = gpu_assist_module.parse_yolo_object_detections

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None


def main():
    parser = argparse.ArgumentParser(description="Check GPU assist readiness.")
    parser.add_argument(
        "--require-gpu",
        action="store_true",
        help="Exit with code 2 when CUDA GPU assist is not available.",
    )
    args = parser.parse_args()

    assist = GpuAssist()
    status = assist.status()
    status["default_runtime_contract_verified"] = (
        status["default_runtime_enabled"] is False
        and status["requires_explicit_enable"] is True
        and status["gpu_doctor_required_for_gpu_claim"] is True
    )
    status["onnxruntime_installed"] = ort is not None
    status["opencv_version"] = getattr(cv2, "__version__", None) if cv2 is not None else None
    status["has_cuda_namespace"] = bool(cv2 is not None and hasattr(cv2, "cuda"))
    status["has_cuda_hog"] = bool(
        cv2 is not None
        and hasattr(cv2, "cuda_HOG")
        and hasattr(cv2.cuda_HOG, "create")
    )
    status["provider_priority_verified"] = status["provider_priority"] == [
        "directml_onnx",
        "cuda_opencv",
        "cpu_opencv",
    ]
    cpu_attempts = object_session_provider_attempts(False)
    status["cpu_object_provider_fallback_verified"] = cpu_attempts == [
        ("cpu_onnx", ["CPUExecutionProvider"])
    ]
    if np is not None:
        fake_output = np.zeros((1, 84, 1), dtype=np.float32)
        fake_output[0, 0, 0] = 100.0
        fake_output[0, 1, 0] = 100.0
        fake_output[0, 2, 0] = 50.0
        fake_output[0, 3, 0] = 40.0
        fake_output[0, 4 + 56, 0] = 0.91
        parsed = parse_yolo_object_detections(
            [fake_output],
            (200, 200, 3),
            (320, 180),
            ratio=1.0,
            pad_x=0,
            pad_y=0,
            min_confidence=0.5,
        )
        status["object_label_parser_verified"] = bool(parsed and parsed[0]["class_name"] == "chair")
    else:
        status["object_label_parser_verified"] = False

    print("GPU_ASSIST_STATUS " + json.dumps(status, ensure_ascii=True, sort_keys=True))
    if args.require_gpu and not status["available"]:
        print("GPU_ASSIST_NOT_READY install a CUDA-enabled OpenCV build and rerun CameraInterface.cmd gpu-doctor")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
