# Current State

This file is the first log to read before older dated logs.

## Active Structure

- Camera input UI: `Camera/camera input`
- Motion detector runtime: `Camera/motion detector`
- Audio input UI: `Audio/Mike inputer`
- Audio detector runtime: `Audio/audio detector`
- Shared analyzer and training flow: `analyzer`
- Raw production WAV recordings: `data/rowData`
- Filtered production WAV recordings: `data/filteringData`
- Runtime pair JSONL: `data/camera-audio-pairs.jsonl`
- Runtime task packages: `data/runtimeTasks`
- Normalized training output: `data/trainingData`
- Bounded live-test artifacts: `data/testData/liveTests`

## Read Order

1. Read this file for the active structure.
2. Read `data/README.md` for current data ownership.
3. Read `data/ACTIVE_PATHS.md` for the current path contract.
4. Read `data/LOCAL_ONLY.md` before sharing or backing up runtime artifacts.
5. Use dated files under `logs/` only as historical implementation notes.

## Verification Rule

This checkout currently has a `.git` directory, but `git status` is not reliable here. Use explicit verifier commands and direct file readback as the source of truth.
