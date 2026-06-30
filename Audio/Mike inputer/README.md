# Mike Inputer

This folder owns the local desktop microphone interface. It opens the selected microphone, displays live input level, records microphone input, and saves confirmed WAV recordings to `data/rowData`.

## Run

Use the single root launcher:

```cmd
CameraInterface.cmd
```

Install dependencies:

```cmd
CameraInterface.cmd install
```

Install or repair only the microphone dependency (`sounddevice`):

```cmd
CameraInterface.cmd install-audio
```

Run the module verification:

```cmd
CameraInterface.cmd doctor
```

Verify the live microphone device:

```cmd
CameraInterface.cmd audio-doctor
```

Analyze saved detector vectors and update the audio detector profile:

```cmd
CameraInterface.cmd analyze
```

## Responsibilities

- List only microphone-named input devices, excluding speaker loopback, stereo mix, sound mapper, and generic capture-driver entries.
- List filtered microphone candidates quickly, prefer the built-in/default microphone first, then validate recording by opening the selected stream.
- Display live microphone level and peak input.
- Record microphone input to WAV under `data/rowData`.
- Monitor microphone level by default.
- Pass confirmed speech vectors to `data/camera-audio-pairs.jsonl` through `audio detector` only when `AUDIO_INTERFACE_DETECTOR_ENABLED=1`.

## Capture Contract

Mike Inputer owns the `standalone_microphone` capture mode. Its recording switch is the manual record button. The code contract is exposed by `mike_inputer_capture_contract()`.

- WAV output: `data/rowData`.
- Detector output: `data/camera-audio-pairs.jsonl`.
- Detector context: `collection_mode="standalone_microphone"`.
- Standalone detector is off by default and turns on only with `AUDIO_INTERFACE_DETECTOR_ENABLED=1`.
- `record_all_chunks=false` for this standalone path; it does not mirror the camera motion-overlay observation stream.

## Notes

- This folder does not implement audio detection logic.
- This folder does not analyze saved audio data.
- Set `AUDIO_INTERFACE_DEVICE_INDEX` before launch when the active microphone is not the default selected device.
- `AUDIO_INTERFACE_DEVICE_INDEX` is honored only when that index is still in the filtered microphone candidate list.
- Default recording settings are `16000 Hz`, mono, signed 16-bit PCM.
- Set `AUDIO_INTERFACE_SAMPLE_RATE`, `AUDIO_INTERFACE_CHANNELS`, or `AUDIO_INTERFACE_BLOCK_SIZE` before launch when a microphone requires different settings.
- Set `AUDIO_INTERFACE_DETECTOR_ENABLED=1` only when you intentionally want standalone microphone detector JSONL outside the camera motion-overlay flow.
- If the app says the audio dependency is missing, run `CameraInterface.cmd install-audio`.
- If installation succeeds but the microphone still does not open, run `CameraInterface.cmd audio-doctor`.
