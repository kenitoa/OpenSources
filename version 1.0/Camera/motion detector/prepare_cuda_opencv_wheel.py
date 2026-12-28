import argparse
import os
import shutil
import sys
import sysconfig
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WHEEL_DIR = Path(__file__).resolve().parent / "gpu wheels"
DEFAULT_ENV_FILE = ROOT / "camera input" / "opencv_cuda_wheel.cmd"


def python_tag() -> str:
    return f"cp{sys.version_info.major}{sys.version_info.minor}"


def platform_tag() -> str:
    platform = sysconfig.get_platform().replace("-", "_").replace(".", "_")
    if platform == "win_amd64":
        return "win_amd64"
    return platform


def validate_wheel_path(path: Path):
    if path.suffix.lower() != ".whl":
        raise ValueError("CUDA OpenCV artifact must be a .whl file.")
    if not path.exists():
        raise ValueError(f"Wheel file does not exist: {path}")

    name = path.name
    py_tag = python_tag()
    plat_tag = platform_tag()
    if py_tag not in name:
        raise ValueError(f"Wheel name does not look compatible with this Python tag: {py_tag}")
    if plat_tag not in name:
        raise ValueError(f"Wheel name does not look compatible with this platform tag: {plat_tag}")
    lower_name = name.lower()
    if "opencv" not in lower_name and "cv2" not in lower_name:
        raise ValueError("Wheel name does not look like an OpenCV wheel.")


def copy_source_wheel(source: Path, wheel_dir: Path) -> Path:
    validate_wheel_path(source)
    wheel_dir.mkdir(parents=True, exist_ok=True)
    target = wheel_dir / source.name
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    return target


def download_wheel(url: str, wheel_dir: Path) -> Path:
    file_name = url.rstrip("/").split("/")[-1]
    if not file_name:
        raise ValueError("Wheel URL must end with a .whl file name.")
    target = wheel_dir / file_name
    wheel_dir.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(url, target)
    try:
        validate_wheel_path(target)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return target


def write_env_file(wheel_path: Path, env_file: Path):
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(
        f'@echo off\nset "OPENCV_CUDA_WHEEL={wheel_path}"\n',
        encoding="ascii",
    )


def main():
    parser = argparse.ArgumentParser(description="Prepare a CUDA-enabled OpenCV wheel for CameraInterface.cmd install-gpu.")
    parser.add_argument("--source", default=os.environ.get("OPENCV_CUDA_WHEEL_SOURCE"))
    parser.add_argument("--url", default=os.environ.get("OPENCV_CUDA_WHEEL_URL"))
    parser.add_argument("--wheel-dir", default=str(DEFAULT_WHEEL_DIR))
    parser.add_argument("--env-file", default=str(DEFAULT_ENV_FILE))
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()

    wheel_dir = Path(args.wheel_dir)
    env_file = Path(args.env_file)

    if args.source and args.url:
        print("Use either --source or --url, not both.")
        return 2
    if not args.source and not args.url:
        print("No CUDA OpenCV wheel source was provided.")
        print("Set OPENCV_CUDA_WHEEL_SOURCE to a local .whl path, or OPENCV_CUDA_WHEEL_URL to a trusted .whl URL.")
        print(f"Required Python tag: {python_tag()}")
        print(f"Required platform tag: {platform_tag()}")
        print("GPU_WHEEL_NOT_PREPARED cpu_fallback_safe=true")
        return 0

    try:
        if args.source:
            source = Path(args.source)
            if args.validate_only:
                validate_wheel_path(source)
                print(f"OPENCV_CUDA_WHEEL_VALID path={source.resolve()}")
                return 0
            wheel_path = copy_source_wheel(source, wheel_dir)
        else:
            if args.validate_only:
                raise ValueError("--validate-only requires --source, not --url.")
            wheel_path = download_wheel(args.url, wheel_dir)

        validate_wheel_path(wheel_path)
        write_env_file(wheel_path.resolve(), env_file)
    except Exception as exc:
        print(f"GPU_WHEEL_NOT_PREPARED reason={exc}")
        print("CPU fallback remains safe. Provide a compatible CUDA OpenCV wheel and try again.")
        return 2

    print(f"OPENCV_CUDA_WHEEL_READY path={wheel_path.resolve()}")
    print(f"OPENCV_CUDA_WHEEL_ENV file={env_file.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
