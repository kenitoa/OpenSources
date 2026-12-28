# Test Data

This folder is for bounded verifier and live-test artifacts.

`CameraInterface.cmd live-test` writes under `data/testData/liveTests` by default:

- raw test WAV: `data/testData/liveTests/rowData`
- filtered test WAV: `data/testData/liveTests/filteringData`
- test pair JSONL: `data/testData/liveTests/camera-audio-pairs.jsonl`
- face debug crop evidence: `data/testData/liveTests/faceDebugCrops`
- test analyzer outputs: `data/testData/liveTests/analyzer`
- test runtime task packages: `data/testData/liveTests/runtimeTasks`
- latest current-run live device evidence: `data/testData/liveTests/last-live-test-result.json`

Face debug crops are small processed-frame ROI images for uncertain face detections. They are not full-frame recordings and the vector JSONL stores only their paths and reasons.

Production analyzer defaults do not use this folder. Use it as disposable local evidence.
