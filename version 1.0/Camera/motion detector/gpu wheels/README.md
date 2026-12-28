# GPU Wheels

Place prepared CUDA-enabled OpenCV wheel files here.

This is the advanced/manual GPU path. The default GPU path is `onnxruntime-directml` installed by:

```cmd
CameraInterface.cmd install-gpu
```

This folder is intentionally not populated with a binary wheel by default. The wheel must match:

- The active Python ABI, for example `cp311`.
- The Windows platform tag, usually `win_amd64`.
- The CUDA runtime used by the OpenCV build.

Use the root launcher to prepare a wheel:

```cmd
set OPENCV_CUDA_WHEEL_SOURCE=C:\path\to\opencv_cuda_cp311_win_amd64.whl
CameraInterface.cmd prepare-gpu-wheel
CameraInterface.cmd install-gpu
```

If no wheel is provided or the wheel is incompatible, the launcher keeps the CPU OpenCV fallback instead of breaking the app.

Or with a trusted direct URL:

```cmd
set OPENCV_CUDA_WHEEL_URL=https://example.invalid/opencv_cuda_cp311_win_amd64.whl
CameraInterface.cmd prepare-gpu-wheel
CameraInterface.cmd install-gpu
```
