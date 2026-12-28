# Models

This folder stores optional ONNX detector models.

Default YOLO ONNX detector path:

```text
Camera/motion detector/models/person_detector.onnx
```

Installed default model:

- File: `person_detector.onnx`
- Source metadata: `person_detector.source.json`
- Model family: YOLOv8n ONNX
- Expected use: COCO person and object detection.

Expected model shape:

- YOLO-style ONNX detector.
- Input: RGB image tensor, NCHW, float32, normalized to 0..1.
- Default input size: 640 x 640.
- Person class id: 0.
- Non-person classes: COCO object names are used for first-level object labels.

If this model is missing, person candidate detection falls back to CUDA HOG when available or CPU HOG otherwise. General object names require this ONNX model, but they do not require DirectML because CPU ONNX is used as the fallback provider.
