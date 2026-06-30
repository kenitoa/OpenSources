# Row Data

This folder stores app-runtime raw data.

## Files

- `*.wav`: original raw WAV recordings before voice enhancement.

Camera overlay recording and standalone microphone recording write WAV files here directly. The transform reads WAV files and writes enhanced copies to `data/filteringData` without modifying the originals.

Runtime detector `.task` packages do not belong here anymore. They are written to `data/runtimeTasks`. Pretrained MediaPipe model files belong in `data/SampleData`.
