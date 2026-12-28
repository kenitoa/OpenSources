import argparse
import math
import os
import time

from microphone_devices import can_record_from_device, list_microphone_input_devices

try:
    import sounddevice as sd
except Exception as exc:
    print(f"AUDIO_DOCTOR_SOUNDDEVICE_IMPORT_FAILED {exc}")
    raise SystemExit(1)


DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_BLOCK_SIZE = 256


def get_int_env(*names, default, minimum=None, maximum=None):
    raw_value = None
    for name in names:
        raw_value = os.environ.get(name)
        if raw_value not in {None, ""}:
            break
    if raw_value in {None, ""}:
        return default
    try:
        value = int(raw_value)
    except ValueError:
        return default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def get_optional_device_index():
    raw_value = os.environ.get("CAMERA_INTERFACE_AUDIO_DEVICE_INDEX") or os.environ.get("AUDIO_INTERFACE_DEVICE_INDEX")
    if raw_value in {None, ""}:
        return None
    try:
        value = int(raw_value)
    except ValueError:
        return None
    return value if value >= 0 else None


def calculate_pcm16_level(raw_bytes):
    if not raw_bytes:
        return 0.0, 0.0
    sample_count = len(raw_bytes) - (len(raw_bytes) % 2)
    if sample_count <= 0:
        return 0.0, 0.0
    samples = memoryview(raw_bytes[:sample_count]).cast("h")
    if not samples:
        return 0.0, 0.0
    peak_sample = max(abs(sample) for sample in samples)
    square_sum = sum(sample * sample for sample in samples)
    rms = math.sqrt(square_sum / len(samples))
    return min(100.0, (rms / 32768.0) * 100.0), min(100.0, (peak_sample / 32768.0) * 100.0)

def split_device_label(label):
    parts = [part.strip() for part in str(label).split("|")]
    index = int(parts[0])
    name = parts[1] if len(parts) > 1 else "Unknown microphone"
    channels = 0
    if len(parts) > 2 and parts[2].startswith("inputs "):
        try:
            channels = int(parts[2].replace("inputs ", "", 1))
        except ValueError:
            channels = 0
    return index, name, channels


def list_input_devices(*, sample_rate, input_channels, block_size, require_recordable):
    return [
        split_device_label(label)
        for _index, label in list_microphone_input_devices(
            sd,
            sample_rate=sample_rate,
            channels=input_channels,
            block_size=block_size,
            require_recordable=require_recordable,
        )
    ]


def main():
    parser = argparse.ArgumentParser(description="Verify live microphone access for CameraInterface.")
    parser.add_argument("--list-only", action="store_true", help="Only list input devices; do not open a stream.")
    args = parser.parse_args()

    sample_rate = get_int_env(
        "CAMERA_INTERFACE_AUDIO_SAMPLE_RATE",
        "AUDIO_INTERFACE_SAMPLE_RATE",
        default=DEFAULT_SAMPLE_RATE,
        minimum=8000,
        maximum=192000,
    )
    input_channels = get_int_env(
        "CAMERA_INTERFACE_AUDIO_CHANNELS",
        "AUDIO_INTERFACE_CHANNELS",
        default=DEFAULT_CHANNELS,
        minimum=1,
        maximum=2,
    )
    block_size = get_int_env(
        "CAMERA_INTERFACE_AUDIO_BLOCK_SIZE",
        "AUDIO_INTERFACE_BLOCK_SIZE",
        default=DEFAULT_BLOCK_SIZE,
        minimum=128,
        maximum=8192,
    )

    input_devices = list_input_devices(
        sample_rate=sample_rate,
        input_channels=input_channels,
        block_size=block_size,
        require_recordable=not args.list_only,
    )
    print(f"AUDIO_DOCTOR_INPUT_DEVICES count={len(input_devices)}")
    for index, name, device_channels in input_devices:
        print(f"AUDIO_DOCTOR_INPUT_DEVICE index={index} channels={device_channels} name={name}")
    if not input_devices:
        print("AUDIO_DOCTOR_NO_INPUT_DEVICE")
        return 2
    if args.list_only:
        print("AUDIO_DOCTOR_LIST_ONLY_OK")
        return 0

    selected = get_optional_device_index()
    if selected is None:
        selected = input_devices[0][0]
    valid_indexes = {index for index, _name, _channels in input_devices}
    if selected not in valid_indexes:
        print(f"AUDIO_DOCTOR_SELECTED_DEVICE_NOT_FOUND index={selected}")
        return 3

    if not can_record_from_device(sd, selected, sample_rate=sample_rate, channels=input_channels, block_size=block_size):
        print(f"AUDIO_DOCTOR_STREAM_OPEN_FAILED index={selected} error=recordable microphone probe failed")
        return 4

    chunks = []
    statuses = []

    def callback(indata, frames, time_info, status):
        try:
            chunks.append(indata.copy().tobytes())
        except Exception:
            pass
        if status:
            statuses.append(str(status))

    stream = None
    try:
        stream = sd.InputStream(
            device=selected,
            samplerate=sample_rate,
            channels=input_channels,
            dtype="int16",
            blocksize=block_size,
            callback=callback,
        )
        stream.start()
        time.sleep(0.45)
    except Exception as exc:
        print(f"AUDIO_DOCTOR_STREAM_OPEN_FAILED index={selected} error={exc}")
        return 4
    finally:
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    raw = b"".join(chunks)
    frame_count = len(raw) // 2 // input_channels if input_channels else 0
    level, peak = calculate_pcm16_level(raw)
    status_text = ";".join(statuses[:2]) if statuses else "ok"
    print(
        "AUDIO_DOCTOR_STREAM_OK "
        f"index={selected} sample_rate={sample_rate} channels={input_channels} "
        f"block_size={block_size} frames={frame_count} status={status_text} "
        f"level={level:.4f}% peak={peak:.4f}%"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
