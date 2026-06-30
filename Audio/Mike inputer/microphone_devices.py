import re
import time


MICROPHONE_NAME_TERMS = (
    "microphone",
    "mic",
    "\ub9c8\uc774\ud06c",
)
BUILTIN_MICROPHONE_NAME_TERMS = (
    "microphone array",
    "mic array",
    "internal",
    "built-in",
    "built in",
    "integrated",
    "\ub0b4\uc7a5",
    "\ub9c8\uc774\ud06c \ubc30\uc5f4",
)
EXTERNAL_MICROPHONE_NAME_TERMS = (
    "usb",
    "bluetooth",
    "wireless",
    "headset",
    "external",
    "pnp",
)
NON_MICROPHONE_NAME_TERMS = (
    "speaker",
    "\uc2a4\ud53c\ucee4",
    "stereo mix",
    "\uc2a4\ud14c\ub808\uc624 \ubbf9\uc2a4",
    "sound mapper",
    "\uc0ac\uc6b4\ub4dc \ub9e4\ud37c",
    "primary sound capture",
    "\uc8fc \uc0ac\uc6b4\ub4dc \ucea1\ucc98",
    "loopback",
    "output",
)
HOST_API_PRIORITY = {
    "mme": 0,
    "windows wasapi": 1,
    "windows directsound": 2,
    "windows wdm-ks": 3,
}


def device_name(device):
    try:
        name = str(device.get("name", "")).strip()
    except AttributeError:
        name = ""
    return name or "Unknown microphone"


def input_channel_count(device):
    try:
        return int(device.get("max_input_channels", 0) or 0)
    except (AttributeError, TypeError, ValueError):
        return 0


def hostapi_name(sounddevice_module, device):
    try:
        hostapi_index = int(device.get("hostapi", -1))
    except (AttributeError, TypeError, ValueError):
        return ""
    if hostapi_index < 0 or not hasattr(sounddevice_module, "query_hostapis"):
        return ""
    try:
        hostapis = sounddevice_module.query_hostapis()
        hostapi = hostapis[hostapi_index]
    except Exception:
        return ""
    try:
        return str(hostapi.get("name", "")).strip()
    except AttributeError:
        return ""


def default_input_device_indexes(sounddevice_module):
    indexes = []
    default = getattr(sounddevice_module, "default", None)
    default_device = getattr(default, "device", None)
    if isinstance(default_device, (list, tuple)) and default_device:
        try:
            if int(default_device[0]) >= 0:
                indexes.append(int(default_device[0]))
        except (TypeError, ValueError):
            pass

    if hasattr(sounddevice_module, "query_hostapis"):
        try:
            for hostapi in sounddevice_module.query_hostapis():
                value = hostapi.get("default_input_device", -1)
                if value is not None and int(value) >= 0:
                    indexes.append(int(value))
        except Exception:
            pass

    seen = set()
    result = []
    for index in indexes:
        if index not in seen:
            seen.add(index)
            result.append(index)
    return result


def is_microphone_name(name):
    normalized = name.lower()
    if any(term in normalized for term in NON_MICROPHONE_NAME_TERMS):
        return False
    return any(term in normalized for term in MICROPHONE_NAME_TERMS)


def is_builtin_microphone_name(name):
    normalized = name.lower()
    return any(term in normalized for term in BUILTIN_MICROPHONE_NAME_TERMS)


def is_external_microphone_name(name):
    normalized = name.lower()
    if is_builtin_microphone_name(name):
        return False
    return any(term in normalized for term in EXTERNAL_MICROPHONE_NAME_TERMS)


def is_microphone_input_device(device):
    return input_channel_count(device) > 0 and is_microphone_name(device_name(device))


def normalize_microphone_identity(name):
    normalized = name.lower()
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def format_microphone_label(index, device, sounddevice_module=None):
    name = device_name(device)
    channels = input_channel_count(device)
    hostapi = hostapi_name(sounddevice_module, device) if sounddevice_module is not None else ""
    suffix = f" | {hostapi}" if hostapi else ""
    return f"{index} | {name} | inputs {channels}{suffix}"


def microphone_sort_key(sounddevice_module, index, device):
    hostapi = hostapi_name(sounddevice_module, device).lower()
    default_indexes = default_input_device_indexes(sounddevice_module)
    return (
        0 if is_builtin_microphone_name(device_name(device)) else 1,
        0 if index in default_indexes else 1,
        default_indexes.index(index) if index in default_indexes else 999,
        HOST_API_PRIORITY.get(hostapi, 10),
        normalize_microphone_identity(device_name(device)),
        index,
    )


def can_record_from_device(sounddevice_module, index, *, sample_rate, channels, block_size):
    if sounddevice_module is None or not hasattr(sounddevice_module, "InputStream"):
        return True
    frames_seen = 0

    def callback(indata, frames, time_info, status):
        nonlocal frames_seen
        frames_seen += int(frames or 0)

    stream = None
    try:
        stream = sounddevice_module.InputStream(
            device=index,
            samplerate=sample_rate,
            channels=channels,
            dtype="int16",
            blocksize=block_size,
            callback=callback,
        )
        stream.start()
        time.sleep(0.12)
    except Exception:
        return False
    finally:
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
    return frames_seen > 0


def iter_microphone_input_devices(sounddevice_module):
    if sounddevice_module is None:
        return []
    try:
        devices = list(sounddevice_module.query_devices())
    except Exception:
        return []
    return [
        (index, device)
        for index, device in enumerate(devices)
        if is_microphone_input_device(device)
    ]


def list_microphone_input_devices(
    sounddevice_module,
    *,
    sample_rate=16000,
    channels=1,
    block_size=256,
    require_recordable=False,
    deduplicate=True,
):
    candidates = []
    for index, device in iter_microphone_input_devices(sounddevice_module):
        if require_recordable and not can_record_from_device(
            sounddevice_module,
            index,
            sample_rate=sample_rate,
            channels=channels,
            block_size=block_size,
        ):
            continue
        candidates.append((index, device))

    sorted_candidates = sorted(
        candidates,
        key=lambda item: microphone_sort_key(sounddevice_module, item[0], item[1]),
    )
    if not deduplicate:
        selected = sorted_candidates
    else:
        selected_by_identity = {}
        for index, device in sorted_candidates:
            identity = normalize_microphone_identity(device_name(device))
            selected_by_identity.setdefault(identity, (index, device))
        selected = list(selected_by_identity.values())

    selected = sorted(
        selected,
        key=lambda item: microphone_sort_key(sounddevice_module, item[0], item[1]),
    )
    return [(index, format_microphone_label(index, device, sounddevice_module)) for index, device in selected]
