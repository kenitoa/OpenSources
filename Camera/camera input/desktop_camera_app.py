import datetime as _datetime
import contextlib
import importlib.util
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None

if cv2 is not None:
    try:
        cv2.setLogLevel(0)
    except AttributeError:
        pass


APP_DIR = Path(__file__).resolve().parent
ROOT_DIR = APP_DIR.parent
ROOT_LAUNCHER = ROOT_DIR.parent / "CameraInterface.cmd"
MOTION_DIR = ROOT_DIR / "motion detector"
DATA_ROOT = ROOT_DIR.parent / "data"
PAIR_DATA_PATH = DATA_ROOT / "camera-audio-pairs.jsonl"
RAW_AUDIO_DATA_DIR = DATA_ROOT / "rowData"
MOTION_PROFILE_PATH = MOTION_DIR / "motion_profile.json"
ANALYZER_SCRIPT = ROOT_DIR.parent / "analyzer" / "run_realtime_pipeline.py"
AUDIO_ROOT = ROOT_DIR.parent / "Audio"
AUDIO_DATA_DIR = RAW_AUDIO_DATA_DIR
AUDIO_DETECTOR_DIR = AUDIO_ROOT / "audio detector"
AUDIO_PROFILE_PATH = AUDIO_DETECTOR_DIR / "audio_profile.json"
MIKE_INPUTER_DIR = AUDIO_ROOT / "Mike inputer"


def load_local_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name}: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

try:
    load_local_module("motion_core", MOTION_DIR / "motion_core.py")
    motion_tracker_module = load_local_module("motion_tracker_feature", MOTION_DIR / "motion_tracker_feature.py")
    PROCESS_SIZE = motion_tracker_module.PROCESS_SIZE
    MotionSettings = motion_tracker_module.MotionSettings
    MotionTrackerFeature = motion_tracker_module.MotionTrackerFeature
    motion_dependencies_ready = motion_tracker_module.dependencies_ready
    motion_settings_from_profile = motion_tracker_module.motion_settings_from_profile
    MOTION_IMPORT_ERROR = ""
except (ImportError, RuntimeError) as exc:
    MOTION_IMPORT_ERROR = str(exc)
    PROCESS_SIZE = (320, 180)
    MotionTrackerFeature = None
    motion_settings_from_profile = None

    @dataclass(frozen=True)
    class MotionSettings:
        sensitivity: int = 26
        min_motion_ratio: float = 0.02
        min_region_pixels: int = 12
        blur_kernel_size: int = 5
        morphology_open_iterations: int = 1
        morphology_close_iterations: int = 2
        dilate_iterations: int = 1
        min_region_density: float = 0.08
        background_blend: float = 0.08
        confirmation_frames: int = 2
        max_global_motion_ratio: float = 0.55
        global_brightness_shift_threshold: float = 8
        person_only: bool = True
        person_min_confidence: float = 0.45
        person_min_detection_iou: float = 0.12
        person_min_detection_coverage: float = 0.45
        person_max_detection_area_ratio: float = 6.0
        person_shape_min_confidence: float = 0.62
        person_shape_fallback_enabled: bool = False
        person_min_aspect_ratio: float = 0.22
        person_max_aspect_ratio: float = 1.2
        person_min_height_ratio: float = 0.14
        micro_motion_enabled: bool = True
        micro_pixel_threshold: int = 4
        micro_min_changed_pixels: int = 3
        micro_min_region_ratio: float = 0.001
        micro_upper_region_ratio: float = 0.45
        micro_box_expansion_ratio: float = 0.08
        micro_face_enabled: bool = True
        micro_face_box_top_ratio: float = 0.06
        micro_face_box_width_ratio: float = 0.65
        micro_face_box_height_ratio: float = 0.34
        micro_face_min_changed_pixels: int = 2
        micro_face_min_region_ratio: float = 0.0005
        micro_face_point_limit: int = 48
        face_detector_enabled: bool = True
        face_min_confidence: float = 0.55
        face_min_size_ratio: float = 0.08
        face_detector_scale_factor: float = 1.08
        face_detector_min_neighbors: int = 3
        track_assignment_min_iou: float = 0.08
        track_assignment_iou_weight: float = 18.0
        track_label_memory_frames: int = 8
        track_min_person_evidence_hits: int = 1
        gpu_assist_enabled: bool = False
        gpu_person_detector_enabled: bool = False
        v2_1_body_parts_enabled: bool = True
        v2_2_object_enabled: bool = True
        v2_2_onnx_enabled: bool = False
        v3_face_parts_enabled: bool = True
        v3_face_landmarker_enabled: bool = False
        motion_point_sample_interval: int = 14
        max_motion_points: int = 72
        max_motion_regions: int = 4
        semantic_cache_iou_threshold: float = 0.92

    def motion_dependencies_ready():
        return False

try:
    import sounddevice as sd
    AUDIO_IMPORT_ERROR = ""
except Exception as exc:
    sd = None
    AUDIO_IMPORT_ERROR = str(exc)

try:
    load_local_module("audio_core", AUDIO_DETECTOR_DIR / "audio_core.py")
    audio_detector_module = load_local_module("audio_detector_feature", AUDIO_DETECTOR_DIR / "audio_detector_feature.py")
    AudioDetectorFeature = audio_detector_module.AudioDetectorFeature
    audio_settings_from_profile = audio_detector_module.audio_settings_from_profile
    audio_detector_ready = audio_detector_module.dependencies_ready
    AUDIO_DETECTOR_IMPORT_ERROR = ""
except (ImportError, RuntimeError) as exc:
    AUDIO_DETECTOR_IMPORT_ERROR = str(exc)
    AudioDetectorFeature = None
    audio_settings_from_profile = None

    def audio_detector_ready():
        return False

microphone_devices_module = load_local_module("microphone_devices", MIKE_INPUTER_DIR / "microphone_devices.py")
is_builtin_microphone_name = microphone_devices_module.is_builtin_microphone_name
is_external_microphone_name = microphone_devices_module.is_external_microphone_name
iter_microphone_input_devices = microphone_devices_module.iter_microphone_input_devices
list_microphone_input_devices = microphone_devices_module.list_microphone_input_devices


SNAPSHOT_DIR = APP_DIR / "snapshots"
BACKENDS = [
    ("MSMF", cv2.CAP_MSMF if cv2 is not None else 1400),
    ("DSHOW", cv2.CAP_DSHOW if cv2 is not None else 700),
]
FALLBACK_BACKENDS = [
    *BACKENDS,
    ("ANY", cv2.CAP_ANY if cv2 is not None else 0),
]
DEFAULT_CAMERA_INDEX = 0
DEFAULT_CAMERA_TARGET_FPS = 30.0
DEFAULT_CAMERA_FRAME_WIDTH = 640
DEFAULT_CAMERA_FRAME_HEIGHT = 480
DEFAULT_CAMERA_BUFFER_SIZE = 1
DEFAULT_CAMERA_DRAIN_FRAMES = 1
FRAME_READ_ATTEMPTS = 4
DEFAULT_AUTO_ANALYZE_INTERVAL_SECONDS = 300.0
DEFAULT_AUTO_ANALYZE_TIMEOUT_SECONDS = 120.0
DEFAULT_PROFILE_RELOAD_STABLE_SECONDS = 3.0
DEFAULT_PROFILE_RELOAD_MIN_SECONDS = 30.0
DEFAULT_PROFILE_RELOAD_MIN_RECORD_DELTA = 24
DEFAULT_PROFILE_LOW_DATA_MAX_HOLD_SECONDS = 120.0
DEFAULT_PROFILE_MEANINGFUL_CHANGE_RATIO = 0.10
PROFILE_WATCH_INTERVAL_MS = 1000
DEFAULT_AUDIO_SAMPLE_RATE = 16000
DEFAULT_AUDIO_CHANNELS = 1
DEFAULT_AUDIO_BLOCK_SIZE = 1024
PCM16_WIDTH_BYTES = 2
AUDIO_LEVEL_QUEUE_LIMIT = 32
AUDIO_DETECTOR_QUEUE_LIMIT = 64
AUDIO_RECORD_QUEUE_LIMIT = 256
AUDIO_WAVEFORM_POINTS = 48
AUDIO_FORCE_RECONNECT_INTERVAL_MS = 1000
AUDIO_CALLBACK_STALE_SECONDS = 1.5
AUDIO_FORCE_RECONNECT_MIN_SECONDS = 3.0
AUDIO_SIGNAL_SCAN_SECONDS = 0.45
AUDIO_EXTERNAL_PROBE_SECONDS = 0.18
AUDIO_EXTERNAL_PROBE_INTERVAL_MS = 10000
AUDIO_SIGNAL_SCAN_MIN_PEAK_PERCENT = 0.05
AUDIO_RECORD_WRITER_JOIN_TIMEOUT_SECONDS = 2.0
CAMERA_AUDIO_CAPTURE_CONTRACT = {
    "owner": "Camera/camera input",
    "mode": "camera_motion_overlay_audio",
    "recording_switch": "motion_overlay_checkbox",
    "wav_output": "data/rowData",
    "detector_output": "data/camera-audio-pairs.jsonl",
    "detector_context": {
        "collection_mode": "motion_overlay",
        "record_all_chunks": True,
        "requires_motion_session_id": False,
    },
    "standalone_detector_default": False,
}


def camera_audio_capture_contract():
    return json.loads(json.dumps(CAMERA_AUDIO_CAPTURE_CONTRACT, ensure_ascii=True))


def device_selection_contract():
    return {
        "schema": "camera_audio_device_selection_contract_v1",
        "camera": {
            "env": "CAMERA_INTERFACE_CAMERA_INDEX",
            "default_index": DEFAULT_CAMERA_INDEX,
            "backend_order": [name for name, _backend in FALLBACK_BACKENDS],
            "live_validation_required": True,
        },
        "audio": {
            "env_order": ["CAMERA_INTERFACE_AUDIO_DEVICE_INDEX", "AUDIO_INTERFACE_DEVICE_INDEX"],
            "candidate_source": "Audio/Mike inputer/microphone_devices.py",
            "requires_filtered_microphone_candidate": True,
            "requires_recordable_stream_for_live_test": True,
            "configured_index_used_only_when_candidate_visible": True,
            "selected_label_visible_in_ui": True,
        },
    }


def audio_async_contract():
    return {
        "schema": "camera_audio_async_contract_v1",
        "background_probe": {
            "enabled": True,
            "interval_ms": AUDIO_EXTERNAL_PROBE_INTERVAL_MS,
            "probe_seconds": AUDIO_EXTERNAL_PROBE_SECONDS,
            "keeps_current_stream_connected": True,
        },
        "watchdog": {
            "enabled_when_motion_overlay_on": True,
            "interval_ms": AUDIO_FORCE_RECONNECT_INTERVAL_MS,
            "stale_callback_seconds": AUDIO_CALLBACK_STALE_SECONDS,
            "minimum_reconnect_gap_seconds": AUDIO_FORCE_RECONNECT_MIN_SECONDS,
        },
        "queues": {
            "level_queue_limit": AUDIO_LEVEL_QUEUE_LIMIT,
            "detector_queue_limit": AUDIO_DETECTOR_QUEUE_LIMIT,
            "record_queue_limit": AUDIO_RECORD_QUEUE_LIMIT,
            "callback_must_not_block": True,
            "drop_counters_required": True,
        },
        "bounded_live_test_required_after_audio_changes": True,
    }


def audio_recording_queue_contract():
    return {
        "schema": "camera_audio_recording_queue_contract_v1",
        "record_queue_limit": AUDIO_RECORD_QUEUE_LIMIT,
        "writer_thread": "background_wave_writer",
        "stop_uses_queue_drain": True,
        "join_timeout_seconds": AUDIO_RECORD_WRITER_JOIN_TIMEOUT_SECONDS,
        "stop_summary_fields": [
            "chunks_queued",
            "bytes_queued",
            "dropped_chunks",
            "queue_remaining",
            "writer_alive_after_join",
            "wav_frames",
            "expected_frames",
            "flush_complete",
        ],
    }


def auto_analyze_schedule_contract():
    return {
        "runner": "analyzer/run_realtime_pipeline.py",
        "enabled_env": "CAMERA_INTERFACE_AUTO_ANALYZE",
        "interval_env": "CAMERA_INTERFACE_ANALYZE_INTERVAL_SECONDS",
        "timeout_env": "CAMERA_INTERFACE_ANALYZE_TIMEOUT_SECONDS",
        "default_enabled": True,
        "default_interval_seconds": DEFAULT_AUTO_ANALYZE_INTERVAL_SECONDS,
        "minimum_interval_seconds": 300.0,
        "default_timeout_seconds": DEFAULT_AUTO_ANALYZE_TIMEOUT_SECONDS,
        "shutdown_force_run": True,
    }


def dependency_readiness_report():
    motion_ready = bool(MotionTrackerFeature is not None and motion_dependencies_ready())
    audio_detector_is_ready = bool(AudioDetectorFeature is not None and audio_detector_ready())
    report = {
        "schema": "camera_interface_dependency_readiness_v1",
        "status": "ready",
        "camera": {
            "opencv_available": cv2 is not None,
            "status": "ready" if cv2 is not None else "missing_opencv",
        },
        "motion": {
            "tracker_class_available": MotionTrackerFeature is not None,
            "dependencies_ready": motion_ready,
            "import_error": MOTION_IMPORT_ERROR,
            "fallback_mode": None if motion_ready else "motion_tracking_disabled",
        },
        "audio": {
            "enabled_by_default": get_audio_enabled(),
            "sounddevice_available": sd is not None,
            "sounddevice_import_error": AUDIO_IMPORT_ERROR,
            "detector_class_available": AudioDetectorFeature is not None,
            "detector_dependencies_ready": audio_detector_is_ready,
            "detector_import_error": AUDIO_DETECTOR_IMPORT_ERROR,
            "fallback_mode": None if sd is not None and audio_detector_is_ready else "audio_capture_or_detection_reduced",
        },
        "gpu": {
            "default_gpu_assist_enabled": MotionSettings().gpu_assist_enabled,
            "default_person_detector_enabled": MotionSettings().gpu_person_detector_enabled,
            "default_v2_2_onnx_enabled": MotionSettings().v2_2_onnx_enabled,
            "requires_gpu_doctor_for_gpu_claim": True,
        },
        "fallbacks_are_reduced_functionality": True,
    }
    if cv2 is None or not motion_ready or (report["audio"]["enabled_by_default"] and (sd is None or not audio_detector_is_ready)):
        report["status"] = "reduced"
    return report


def get_camera_index():
    return get_int_env("CAMERA_INTERFACE_CAMERA_INDEX", DEFAULT_CAMERA_INDEX, minimum=0)


def get_int_env(name, default, *, minimum=None, maximum=None):
    raw_value = os.environ.get(name)
    if raw_value is None:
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


def get_float_env(name, default, *, minimum=None, maximum=None):
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    try:
        value = float(raw_value)
    except ValueError:
        return default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def get_bool_env(name, default):
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    normalized = raw_value.strip().lower()
    if normalized in {"1", "true", "yes", "y", "on"}:
        return True
    if normalized in {"0", "false", "no", "n", "off"}:
        return False
    return default


def get_camera_target_fps():
    return get_float_env("CAMERA_INTERFACE_TARGET_FPS", DEFAULT_CAMERA_TARGET_FPS, minimum=1.0, maximum=120.0)


def get_camera_frame_width():
    return get_int_env("CAMERA_INTERFACE_FRAME_WIDTH", DEFAULT_CAMERA_FRAME_WIDTH, minimum=160)


def get_camera_frame_height():
    return get_int_env("CAMERA_INTERFACE_FRAME_HEIGHT", DEFAULT_CAMERA_FRAME_HEIGHT, minimum=120)


def get_camera_buffer_size():
    return get_int_env("CAMERA_INTERFACE_BUFFER_SIZE", DEFAULT_CAMERA_BUFFER_SIZE, minimum=1, maximum=8)


def get_camera_drain_frames():
    return get_int_env("CAMERA_INTERFACE_DRAIN_FRAMES", DEFAULT_CAMERA_DRAIN_FRAMES, minimum=1, maximum=5)


def get_audio_sample_rate():
    if "CAMERA_INTERFACE_AUDIO_SAMPLE_RATE" in os.environ:
        return get_int_env("CAMERA_INTERFACE_AUDIO_SAMPLE_RATE", DEFAULT_AUDIO_SAMPLE_RATE, minimum=8000, maximum=192000)
    return get_int_env("AUDIO_INTERFACE_SAMPLE_RATE", DEFAULT_AUDIO_SAMPLE_RATE, minimum=8000, maximum=192000)


def get_audio_channels():
    if "CAMERA_INTERFACE_AUDIO_CHANNELS" in os.environ:
        return get_int_env("CAMERA_INTERFACE_AUDIO_CHANNELS", DEFAULT_AUDIO_CHANNELS, minimum=1, maximum=2)
    return get_int_env("AUDIO_INTERFACE_CHANNELS", DEFAULT_AUDIO_CHANNELS, minimum=1, maximum=2)


def get_audio_block_size():
    if "CAMERA_INTERFACE_AUDIO_BLOCK_SIZE" in os.environ:
        return get_int_env("CAMERA_INTERFACE_AUDIO_BLOCK_SIZE", DEFAULT_AUDIO_BLOCK_SIZE, minimum=128, maximum=8192)
    return get_int_env("AUDIO_INTERFACE_BLOCK_SIZE", DEFAULT_AUDIO_BLOCK_SIZE, minimum=128, maximum=8192)


def get_audio_device_index():
    raw_value = os.environ.get("CAMERA_INTERFACE_AUDIO_DEVICE_INDEX")
    if raw_value is None:
        raw_value = os.environ.get("AUDIO_INTERFACE_DEVICE_INDEX")
    if raw_value is None or raw_value == "":
        return None
    try:
        value = int(raw_value)
    except ValueError:
        return None
    return value if value >= 0 else None


def get_audio_enabled():
    return get_bool_env("CAMERA_INTERFACE_AUDIO_ENABLED", True)


def get_auto_analyze_enabled():
    return get_bool_env("CAMERA_INTERFACE_AUTO_ANALYZE", True)


def get_auto_analyze_interval_seconds():
    return get_float_env(
        "CAMERA_INTERFACE_ANALYZE_INTERVAL_SECONDS",
        DEFAULT_AUTO_ANALYZE_INTERVAL_SECONDS,
        minimum=300.0,
    )


def get_auto_analyze_timeout_seconds():
    return get_float_env(
        "CAMERA_INTERFACE_ANALYZE_TIMEOUT_SECONDS",
        DEFAULT_AUTO_ANALYZE_TIMEOUT_SECONDS,
        minimum=10.0,
    )


def get_profile_reload_stable_seconds():
    return get_float_env(
        "CAMERA_INTERFACE_PROFILE_STABLE_SECONDS",
        DEFAULT_PROFILE_RELOAD_STABLE_SECONDS,
        minimum=1.0,
    )


def get_profile_reload_min_seconds():
    return get_float_env(
        "CAMERA_INTERFACE_PROFILE_RELOAD_MIN_SECONDS",
        DEFAULT_PROFILE_RELOAD_MIN_SECONDS,
        minimum=5.0,
    )


def get_profile_reload_min_record_delta():
    return get_int_env(
        "CAMERA_INTERFACE_PROFILE_MIN_RECORD_DELTA",
        DEFAULT_PROFILE_RELOAD_MIN_RECORD_DELTA,
        minimum=0,
    )


def get_profile_low_data_max_hold_seconds():
    return get_float_env(
        "CAMERA_INTERFACE_PROFILE_LOW_DATA_MAX_HOLD_SECONDS",
        DEFAULT_PROFILE_LOW_DATA_MAX_HOLD_SECONDS,
        minimum=30.0,
    )


def get_profile_meaningful_change_ratio():
    return get_float_env(
        "CAMERA_INTERFACE_PROFILE_MEANINGFUL_CHANGE_RATIO",
        DEFAULT_PROFILE_MEANINGFUL_CHANGE_RATIO,
        minimum=0.01,
        maximum=1.0,
    )


def file_mtime(path):
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def list_audio_input_devices(sounddevice_module=sd, *, sample_rate=None, channels=None, block_size=None, require_recordable=False, deduplicate=True):
    return list_microphone_input_devices(
        sounddevice_module,
        sample_rate=sample_rate or get_audio_sample_rate(),
        channels=channels or get_audio_channels(),
        block_size=block_size or get_audio_block_size(),
        require_recordable=require_recordable,
        deduplicate=deduplicate,
    )


def measure_audio_device_signal(sounddevice_module, device_index, *, sample_rate, channels, block_size, seconds=AUDIO_SIGNAL_SCAN_SECONDS):
    if sounddevice_module is None or not hasattr(sounddevice_module, "InputStream"):
        return 0.0, 0.0, "stream unavailable"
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
        stream = sounddevice_module.InputStream(
            device=device_index,
            samplerate=sample_rate,
            channels=channels,
            dtype="int16",
            blocksize=block_size,
            callback=callback,
        )
        stream.start()
        time.sleep(max(0.1, seconds))
    except Exception as exc:
        return 0.0, 0.0, str(exc)
    finally:
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
    raw = b"".join(chunks)
    level, peak = calculate_pcm16_level(raw)
    status = "; ".join(statuses[:2]) if statuses else "ok"
    return level, peak, status

def parse_audio_device_label(label):
    if label is None:
        return None
    try:
        value = int(str(label).split("|", 1)[0].strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def audio_device_selection_snapshot(devices, selected_index, *, requested_index=None):
    selected_label = ""
    for index, label in devices:
        if index == selected_index:
            selected_label = label
            break
    if selected_index is None:
        basis = "none"
    elif requested_index is not None and selected_index == requested_index:
        basis = "configured_index"
    elif selected_label:
        basis = "filtered_candidate"
    else:
        basis = "unknown"
    return {
        "schema": "audio_device_selection_snapshot_v1",
        "requested_index": requested_index,
        "selected_index": selected_index,
        "selected_label": selected_label,
        "candidate_count": len(devices),
        "candidate_indexes": [index for index, _label in devices],
        "requested_index_honored": (
            None if requested_index is None else bool(selected_index == requested_index)
        ),
        "selection_basis": basis,
        "configured_index_requires_visible_candidate": True,
    }


def calculate_pcm16_level(raw_bytes):
    if not raw_bytes:
        return 0.0, 0.0
    samples = array("h")
    sample_count = len(raw_bytes) - (len(raw_bytes) % PCM16_WIDTH_BYTES)
    samples.frombytes(raw_bytes[:sample_count])
    if not samples:
        return 0.0, 0.0
    peak_sample = max(abs(sample) for sample in samples)
    square_sum = sum(sample * sample for sample in samples)
    rms = math.sqrt(square_sum / len(samples))
    return min(100.0, (rms / 32768.0) * 100.0), min(100.0, (peak_sample / 32768.0) * 100.0)


def pcm16_waveform_points(raw_bytes, point_count=AUDIO_WAVEFORM_POINTS):
    if not raw_bytes or point_count <= 0:
        return []
    samples = array("h")
    sample_count = len(raw_bytes) - (len(raw_bytes) % PCM16_WIDTH_BYTES)
    samples.frombytes(raw_bytes[:sample_count])
    if not samples:
        return []

    bucket_size = max(1, math.ceil(len(samples) / point_count))
    points = []
    for offset in range(0, len(samples), bucket_size):
        bucket = samples[offset : offset + bucket_size]
        if not bucket:
            continue
        strongest = max(bucket, key=lambda sample: abs(sample))
        points.append(max(-1.0, min(1.0, strongest / 32768.0)))
    return points[:point_count]


def write_wav_recording(path, chunks, *, sample_rate, channels):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(PCM16_WIDTH_BYTES)
        wav_file.setframerate(sample_rate)
        for chunk in chunks:
            wav_file.writeframes(chunk)
    return target


def wav_file_summary(path, *, sample_rate, channels):
    target = Path(path) if path is not None else None
    if target is None or not target.exists():
        return {
            "exists": False,
            "frames": 0,
            "duration_seconds": 0.0,
            "sample_rate": sample_rate,
            "channels": channels,
        }
    try:
        with wave.open(str(target), "rb") as wav_file:
            frames = int(wav_file.getnframes())
            wav_rate = int(wav_file.getframerate())
            wav_channels = int(wav_file.getnchannels())
    except (OSError, wave.Error):
        return {
            "exists": False,
            "frames": 0,
            "duration_seconds": 0.0,
            "sample_rate": sample_rate,
            "channels": channels,
        }
    return {
        "exists": True,
        "frames": frames,
        "duration_seconds": frames / max(1, wav_rate),
        "sample_rate": wav_rate,
        "channels": wav_channels,
    }


def audio_recording_stop_summary(
    target,
    *,
    sample_rate,
    channels,
    chunks_queued,
    bytes_queued,
    dropped_chunks,
    queue_remaining,
    writer_alive_after_join,
    error,
):
    wav_summary = wav_file_summary(target, sample_rate=sample_rate, channels=channels)
    bytes_per_frame = max(1, channels) * PCM16_WIDTH_BYTES
    expected_frames = int(bytes_queued // bytes_per_frame)
    flush_complete = (
        wav_summary["exists"]
        and not writer_alive_after_join
        and queue_remaining == 0
        and not error
        and wav_summary["frames"] >= expected_frames
    )
    return {
        "schema": "audio_recording_stop_summary_v1",
        "target": str(target) if target is not None else "",
        "chunks_queued": int(chunks_queued),
        "bytes_queued": int(bytes_queued),
        "dropped_chunks": int(dropped_chunks),
        "queue_remaining": int(queue_remaining),
        "writer_alive_after_join": bool(writer_alive_after_join),
        "writer_join_timeout_seconds": AUDIO_RECORD_WRITER_JOIN_TIMEOUT_SECONDS,
        "error": error or "",
        "wav_exists": bool(wav_summary["exists"]),
        "wav_frames": int(wav_summary["frames"]),
        "wav_duration_seconds": round(float(wav_summary["duration_seconds"]), 6),
        "expected_frames": expected_frames,
        "flush_complete": bool(flush_complete),
    }


def read_motion_profile_status(profile_path=MOTION_PROFILE_PATH):
    try:
        profile = json.loads(Path(profile_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "status": "missing",
            "generated_at": None,
            "record_count": 0,
            "signature": "",
        }

    source = profile.get("source")
    if not isinstance(source, dict):
        source = {}
    recommendations = profile.get("recommendations")
    signature = ""
    if isinstance(recommendations, dict):
        signature = json.dumps(recommendations, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    try:
        record_count = int(source.get("record_count", 0) or 0)
    except (TypeError, ValueError):
        record_count = 0
    return {
        "status": str(profile.get("status", "unknown")),
        "generated_at": profile.get("generated_at"),
        "record_count": record_count,
        "signature": signature,
    }


def read_audio_profile_status(profile_path=AUDIO_PROFILE_PATH):
    try:
        profile = json.loads(Path(profile_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {
            "status": "missing",
            "generated_at": None,
            "record_count": 0,
            "signature": "",
        }
    source = profile.get("source")
    if not isinstance(source, dict):
        source = {}
    recommendations = profile.get("recommendations")
    signature = ""
    if isinstance(recommendations, dict):
        signature = json.dumps(recommendations, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    try:
        record_count = int(source.get("record_count", 0) or 0)
    except (TypeError, ValueError):
        record_count = 0
    return {
        "status": str(profile.get("status", "unknown")),
        "generated_at": profile.get("generated_at"),
        "record_count": record_count,
        "signature": signature,
    }


def profile_update_is_stable(old_signature, new_signature, old_record_count, new_record_count, min_record_delta):
    accept, _reason = profile_update_decision(
        old_signature,
        new_signature,
        old_record_count,
        new_record_count,
        min_record_delta,
        elapsed_since_reload=0.0,
        low_data_max_hold_seconds=float("inf"),
        meaningful_change_ratio=DEFAULT_PROFILE_MEANINGFUL_CHANGE_RATIO,
    )
    return accept


def decode_profile_signature(signature):
    if not signature:
        return {}
    try:
        value = json.loads(signature)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def recommendation_change_ratio(old_signature, new_signature):
    old_values = decode_profile_signature(old_signature)
    new_values = decode_profile_signature(new_signature)
    if not old_values or not new_values:
        return 1.0 if old_signature != new_signature else 0.0

    max_ratio = 0.0
    for key in set(old_values) | set(new_values):
        old_value = old_values.get(key)
        new_value = new_values.get(key)
        if old_value == new_value:
            continue
        if isinstance(old_value, bool) or isinstance(new_value, bool):
            return 1.0
        if isinstance(old_value, (int, float)) and isinstance(new_value, (int, float)):
            denominator = max(abs(float(old_value)), 1.0)
            max_ratio = max(max_ratio, abs(float(new_value) - float(old_value)) / denominator)
        else:
            return 1.0
    return max_ratio


def profile_update_decision(
    old_signature,
    new_signature,
    old_record_count,
    new_record_count,
    min_record_delta,
    *,
    elapsed_since_reload,
    low_data_max_hold_seconds,
    meaningful_change_ratio,
):
    if not new_signature:
        return False, "missing_profile"
    if new_signature == old_signature:
        return False, "same_recommendations"
    if old_record_count <= 0:
        return True, "initial_profile"
    if abs(new_record_count - old_record_count) >= min_record_delta:
        return True, "enough_records"

    change_ratio = recommendation_change_ratio(old_signature, new_signature)
    if change_ratio >= meaningful_change_ratio:
        return True, "meaningful_change"
    if elapsed_since_reload >= low_data_max_hold_seconds:
        return True, "low_data_hold_expired"
    return False, "low_data_hold"


@contextlib.contextmanager
def suppress_native_stderr():
    saved_stderr = None
    null_stderr = None
    try:
        saved_stderr = os.dup(2)
        null_stderr = os.open(os.devnull, os.O_WRONLY)
        os.dup2(null_stderr, 2)
        yield
    except OSError:
        yield
    finally:
        if saved_stderr is not None:
            try:
                os.dup2(saved_stderr, 2)
            except OSError:
                pass
            os.close(saved_stderr)
        if null_stderr is not None:
            os.close(null_stderr)


def frame_to_photo(frame, max_width, max_height):
    height, width = frame.shape[:2]
    scale = min(max_width / width, max_height / height)
    target_width = max(1, int(width * scale))
    target_height = max(1, int(height * scale))
    resized = cv2.resize(frame, (target_width, target_height), interpolation=cv2.INTER_AREA)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
    header = f"P6 {target_width} {target_height} 255\n".encode("ascii")
    return tk.PhotoImage(data=header + rgb.tobytes(), format="PPM"), target_width, target_height


class MissingDependencyView:
    def __init__(self, root):
        self.root = root
        root.title("Camera Input")
        root.geometry("560x300")
        root.minsize(520, 280)

        frame = ttk.Frame(root, padding=24)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Camera Input", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        ttk.Label(
            frame,
            text="OpenCV is required to run the desktop camera input.",
            padding=(0, 16, 0, 6),
        ).pack(anchor="w")
        ttk.Label(
            frame,
            text="Run CameraInterface.cmd install, then start CameraInterface.cmd again.",
            foreground="#555555",
        ).pack(anchor="w")

        ttk.Button(frame, text="Run dependency install", command=self.install_dependencies).pack(anchor="w", pady=(22, 0))

    def install_dependencies(self):
        script = ROOT_LAUNCHER
        if not script.exists():
            messagebox.showerror("Install failed", "CameraInterface.cmd was not found.")
            return
        subprocess.Popen([str(script), "install"], cwd=str(ROOT_DIR), shell=True)


class CameraInputApp:
    def __init__(self, root):
        self.root = root
        self.capture = None
        self.current_frame = None
        self.current_camera = tk.IntVar(value=get_camera_index())
        self.current_backend = None
        self.current_target_fps = get_camera_target_fps()
        self.current_frame_interval_ms = self.frame_interval_ms()
        self.running = False
        self.photo = None
        self.motion_enabled = tk.BooleanVar(value=False)
        self.default_motion_settings = motion_settings_from_profile() if motion_settings_from_profile else None
        default_settings = self.default_motion_settings or MotionSettings()
        self.sensitivity = tk.IntVar(value=default_settings.sensitivity)
        self.min_area = tk.DoubleVar(value=default_settings.min_motion_ratio * 100)
        self.region_min_pixels = tk.IntVar(value=default_settings.min_region_pixels)
        self.motion_tracker = MotionTrackerFeature(paired_data_path=PAIR_DATA_PATH) if motion_dependencies_ready() else None
        self.audio_enabled = get_audio_enabled()
        self.audio_stream = None
        self.audio_devices = []
        self.audio_scan_candidates = []
        self.external_microphone_probe_running = False
        self.external_microphone_probe_scheduled = False
        self.current_audio_device = tk.StringVar()
        self.audio_sample_rate = get_audio_sample_rate()
        self.audio_channels = get_audio_channels()
        self.audio_block_size = get_audio_block_size()
        self.audio_level_queue = queue.Queue(maxsize=AUDIO_LEVEL_QUEUE_LIMIT)
        self.audio_detector_queue = queue.Queue(maxsize=AUDIO_DETECTOR_QUEUE_LIMIT)
        self.audio_record_lock = threading.Lock()
        self.audio_recording = False
        self.audio_auto_recording = False
        self.audio_record_queue = queue.Queue(maxsize=AUDIO_RECORD_QUEUE_LIMIT)
        self.audio_record_stop_event = threading.Event()
        self.audio_record_writer_thread = None
        self.audio_record_path = None
        self.audio_record_started_at = None
        self.audio_record_chunk_count = 0
        self.audio_record_bytes_count = 0
        self.audio_record_dropped_chunks = 0
        self.audio_record_error = ""
        self.last_audio_device_selection = audio_device_selection_snapshot([], None)
        self.last_audio_record_summary = None
        self.audio_level = 0.0
        self.audio_peak = 0.0
        self.audio_waveform = []
        self.audio_last_callback_at = None
        self.audio_last_force_reconnect_at = 0.0
        self.audio_force_reconnect_attempts = 0
        self.audio_watchdog_scheduled = False
        self.audio_level_dropped_chunks = 0
        self.audio_detector_dropped_chunks = 0
        self.audio_detector = (
            AudioDetectorFeature(audio_data_dir=AUDIO_DATA_DIR, paired_data_path=PAIR_DATA_PATH)
            if self.audio_enabled and audio_detector_ready()
            else None
        )
        self.audio_settings = audio_settings_from_profile(AUDIO_PROFILE_PATH) if audio_settings_from_profile else None
        self.audio_last_state = "audio off" if not self.audio_enabled else "audio detector ready"
        self.audio_last_score = ""
        self.audio_motion_context = {}
        self.motion_vectors_saved_count = 0
        self.audio_profile_last_status = read_audio_profile_status()
        self.closed = False
        self.auto_analyze_enabled = get_auto_analyze_enabled()
        self.auto_analyze_interval_ms = int(get_auto_analyze_interval_seconds() * 1000)
        self.auto_analyze_timeout_seconds = get_auto_analyze_timeout_seconds()
        self.profile_reload_stable_seconds = get_profile_reload_stable_seconds()
        self.profile_reload_min_seconds = get_profile_reload_min_seconds()
        self.profile_reload_min_record_delta = get_profile_reload_min_record_delta()
        self.profile_low_data_max_hold_seconds = get_profile_low_data_max_hold_seconds()
        self.profile_meaningful_change_ratio = get_profile_meaningful_change_ratio()
        self.analyzer_running = False
        self.analyzer_last_ok = None
        self.analyzer_last_message = ""
        self.analyzer_last_finished_at = None
        self.profile_pending_mtime = None
        self.profile_pending_since = None
        self.profile_last_reload_at = time.monotonic()
        self.profile_last_mtime = file_mtime(MOTION_PROFILE_PATH)
        self.profile_seen_mtime = self.profile_last_mtime
        profile_status = read_motion_profile_status()
        self.profile_last_record_count = profile_status["record_count"]
        self.profile_last_signature = profile_status["signature"]
        self.profile_last_status = profile_status

        root.title("Camera Input")
        root.geometry("1120x720")
        root.minsize(900, 600)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.build_ui()
        self.refresh_cameras()
        self.start_camera(refresh_devices=False)
        self.schedule_auto_analyzer()
        self.schedule_profile_watch()
        self.start_audio()
        self.schedule_audio_refresh()

    def build_ui(self):
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(0, weight=1)

        self.preview = tk.Canvas(main, bg="#050607", highlightthickness=0)
        self.preview.grid(row=0, column=0, sticky="nsew")
        self.preview.create_text(480, 300, text="Camera standby", fill="#f5f7fa", tags="placeholder")

        panel = ttk.Frame(main, padding=(14, 0, 0, 0), width=280)
        panel.grid(row=0, column=1, sticky="ns")
        panel.grid_propagate(False)

        ttk.Label(panel, text="Camera Input", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        self.status = ttk.Label(panel, text="initializing", foreground="#555555", wraplength=250)
        self.status.pack(anchor="w", pady=(4, 18))

        ttk.Label(panel, text="Camera").pack(anchor="w")
        self.camera_select = ttk.Combobox(panel, state="readonly", textvariable=self.current_camera)
        self.camera_select.pack(fill="x", pady=(6, 14))
        self.camera_select.bind("<<ComboboxSelected>>", lambda _event: self.start_camera(refresh_devices=False))

        ttk.Button(panel, text="Refresh cameras", command=self.refresh_cameras).pack(fill="x", pady=(0, 8))
        ttk.Button(panel, text="Reconnect", command=lambda: self.start_camera(refresh_devices=False)).pack(fill="x", pady=(0, 8))
        ttk.Button(panel, text="Stop", command=self.stop_camera).pack(fill="x", pady=(0, 8))
        ttk.Button(panel, text="Save current frame", command=self.save_snapshot).pack(fill="x", pady=(10, 18))

        ttk.Checkbutton(
            panel,
            text="Motion tracker overlay",
            variable=self.motion_enabled,
            command=self.reset_motion_tracker,
        ).pack(anchor="w", pady=(8, 8))
        ttk.Label(panel, text="Pixel change threshold").pack(anchor="w")
        ttk.Scale(panel, from_=10, to=80, variable=self.sensitivity, orient="horizontal").pack(fill="x", pady=(6, 10))
        ttk.Label(panel, text="Minimum motion area").pack(anchor="w")
        ttk.Scale(panel, from_=0.2, to=10, variable=self.min_area, orient="horizontal").pack(fill="x", pady=(6, 10))
        ttk.Label(panel, text="Minimum track pixels").pack(anchor="w")
        ttk.Scale(panel, from_=4, to=80, variable=self.region_min_pixels, orient="horizontal").pack(fill="x", pady=(6, 10))
        ttk.Button(panel, text="Reset motion baseline", command=self.reset_motion_tracker).pack(fill="x", pady=(0, 8))

        ttk.Separator(panel).pack(fill="x", pady=(14, 12))
        ttk.Label(panel, text="Audio").pack(anchor="w")
        self.audio_select = ttk.Combobox(panel, state="readonly", textvariable=self.current_audio_device)
        self.audio_select.pack(fill="x", pady=(6, 8))
        self.audio_select.bind("<<ComboboxSelected>>", lambda _event: self.start_audio())
        ttk.Button(panel, text="Reconnect microphone", command=self.start_audio).pack(fill="x", pady=(0, 8))
        ttk.Button(panel, text="Auto-find active microphone", command=self.scan_and_select_live_microphone).pack(fill="x", pady=(0, 8))
        self.audio_record_button = ttk.Button(panel, text="음성 WAV 녹음 시작", command=self.toggle_audio_recording)
        self.audio_record_button.pack(fill="x", pady=(0, 8))
        self.audio_meter = tk.Canvas(panel, height=74, bg="#07090b", highlightthickness=0)
        self.audio_meter.pack(fill="x", pady=(0, 8))
        self.audio_meter.bind("<Configure>", lambda _event: self.draw_audio_visualizer())

        self.device_summary = ttk.Label(panel, text="configured camera 0", foreground="#555555")
        self.device_summary.pack(anchor="w", pady=(20, 0))
        self.motion_summary = ttk.Label(panel, text="motion overlay off", foreground="#555555", wraplength=250)
        self.motion_summary.pack(anchor="w", pady=(6, 0))
        self.audio_summary = ttk.Label(panel, text="audio initializing", foreground="#555555", wraplength=250)
        self.audio_summary.pack(anchor="w", pady=(6, 0))
        self.audio_profile_summary = ttk.Label(panel, text="audio profile ready", foreground="#555555", wraplength=250)
        self.audio_profile_summary.pack(anchor="w", pady=(6, 0))
        self.profile_summary = ttk.Label(panel, text=self.profile_status_text("profile ready"), foreground="#555555", wraplength=250)
        self.profile_summary.pack(anchor="w", pady=(6, 0))

    def set_status(self, text):
        self.status.configure(text=text)

    def profile_status_text(self, prefix):
        record_count = self.profile_last_status.get("record_count", 0)
        auto_state = "auto on" if self.auto_analyze_enabled else "auto off"
        return f"{prefix} / {auto_state} / records {record_count}"

    def schedule_auto_analyzer(self):
        if self.closed or not self.auto_analyze_enabled:
            return
        self.root.after(self.auto_analyze_interval_ms, self.run_auto_analyzer)

    def run_auto_analyzer(self):
        if self.closed or not self.auto_analyze_enabled:
            return
        if not self.analyzer_running and ANALYZER_SCRIPT.exists():
            self.analyzer_running = True
            self.profile_summary.configure(text=self.profile_status_text("analyzer running"))
            if hasattr(self, "audio_profile_summary"):
                self.audio_profile_summary.configure(text="camera/audio analyzer running")
            thread = threading.Thread(target=self.run_auto_analyzer_worker, daemon=True)
            thread.start()
        self.schedule_auto_analyzer()

    def run_auto_analyzer_worker(self):
        try:
            completed = subprocess.run(
                [sys.executable, str(ANALYZER_SCRIPT), "--reason", "interval"],
                cwd=str(ROOT_DIR.parent),
                capture_output=True,
                text=True,
                timeout=self.auto_analyze_timeout_seconds,
            )
            ok = completed.returncode == 0
            output = (completed.stdout or completed.stderr or "").strip().splitlines()
            message = output[-1] if output else f"camera/audio realtime pipeline exit {completed.returncode}"
        except subprocess.TimeoutExpired:
            ok = False
            message = "camera/audio realtime pipeline timeout"
        except OSError as exc:
            ok = False
            message = f"camera/audio realtime pipeline error: {exc}"
        try:
            if not self.closed:
                self.root.after(0, lambda: self.finish_auto_analyzer(ok, message))
        except tk.TclError:
            pass

    def finish_auto_analyzer(self, ok, message):
        self.analyzer_running = False
        self.analyzer_last_ok = ok
        self.analyzer_last_message = message
        self.analyzer_last_finished_at = time.monotonic()
        prefix = "analyzer ok" if ok else "analyzer failed"
        self.profile_summary.configure(text=self.profile_status_text(f"{prefix}: {message[:80]}"))
        self.reload_audio_profile()

    def run_shutdown_analyzer(self):
        if not self.auto_analyze_enabled or not ANALYZER_SCRIPT.exists():
            return
        if self.analyzer_running:
            return
        try:
            completed = subprocess.run(
                [sys.executable, str(ANALYZER_SCRIPT), "--force", "--reason", "shutdown"],
                cwd=str(ROOT_DIR.parent),
                capture_output=True,
                text=True,
                timeout=self.auto_analyze_timeout_seconds,
            )
            output = (completed.stdout or completed.stderr or "").strip().splitlines()
            self.analyzer_last_ok = completed.returncode == 0
            self.analyzer_last_message = output[-1] if output else f"camera/audio shutdown pipeline exit {completed.returncode}"
            self.analyzer_last_finished_at = time.monotonic()
        except (subprocess.TimeoutExpired, OSError) as exc:
            self.analyzer_last_ok = False
            self.analyzer_last_message = f"camera/audio shutdown pipeline error: {exc}"
            self.analyzer_last_finished_at = time.monotonic()

    def reload_audio_profile(self):
        self.audio_profile_last_status = read_audio_profile_status()
        if audio_settings_from_profile is not None:
            try:
                self.audio_settings = audio_settings_from_profile(AUDIO_PROFILE_PATH)
            except (OSError, ValueError, TypeError):
                pass
        if hasattr(self, "audio_profile_summary"):
            status = self.audio_profile_last_status.get("status", "unknown")
            records = self.audio_profile_last_status.get("record_count", 0)
            self.audio_profile_summary.configure(text=f"audio profile {status} / records {records}")

    def schedule_profile_watch(self):
        if self.closed:
            return
        self.root.after(PROFILE_WATCH_INTERVAL_MS, self.check_profile_update)

    def check_profile_update(self):
        if self.closed:
            return

        mtime = file_mtime(MOTION_PROFILE_PATH)
        now = time.monotonic()
        if mtime is not None and mtime != self.profile_seen_mtime:
            if self.profile_pending_mtime != mtime:
                self.profile_pending_mtime = mtime
                self.profile_pending_since = now
                self.profile_summary.configure(text=self.profile_status_text("profile changed"))
            elif (
                self.profile_pending_since is not None
                and now - self.profile_pending_since >= self.profile_reload_stable_seconds
                and now - self.profile_last_reload_at >= self.profile_reload_min_seconds
            ):
                self.reload_motion_profile_if_ready(mtime, now)

        self.schedule_profile_watch()

    def reload_motion_profile_if_ready(self, mtime, now):
        new_status = read_motion_profile_status()
        accept_update, update_reason = profile_update_decision(
            self.profile_last_signature,
            new_status["signature"],
            self.profile_last_record_count,
            new_status["record_count"],
            self.profile_reload_min_record_delta,
            elapsed_since_reload=now - self.profile_last_reload_at,
            low_data_max_hold_seconds=self.profile_low_data_max_hold_seconds,
            meaningful_change_ratio=self.profile_meaningful_change_ratio,
        )
        self.profile_seen_mtime = mtime
        self.profile_last_mtime = mtime
        self.profile_pending_mtime = None
        self.profile_pending_since = None

        if not accept_update:
            self.profile_summary.configure(text=self.profile_status_text(f"profile held: {update_reason}"))
            return

        settings = motion_settings_from_profile(MOTION_PROFILE_PATH) if motion_settings_from_profile else MotionSettings()
        self.apply_motion_settings(settings, reset_tracker=True)
        self.sync_audio_with_motion_overlay()
        self.profile_last_reload_at = now
        self.profile_last_status = new_status
        self.profile_last_record_count = new_status["record_count"]
        self.profile_last_signature = new_status["signature"]
        self.profile_summary.configure(text=self.profile_status_text(f"profile reloaded: {update_reason}"))

    def apply_motion_settings(self, settings, *, reset_tracker):
        self.default_motion_settings = settings
        self.sensitivity.set(settings.sensitivity)
        self.min_area.set(settings.min_motion_ratio * 100)
        self.region_min_pixels.set(settings.min_region_pixels)
        if reset_tracker and self.motion_tracker is not None:
            self.motion_tracker.reset()

    def refresh_cameras(self):
        camera_index = get_camera_index()
        self.current_camera.set(camera_index)
        cameras = [camera_index]
        capture, backend_name, frame = self.open_camera(camera_index, allow_any_backend=False)
        if capture is not None:
            capture.release()
            self.device_summary.configure(text=f"configured camera {camera_index} connected")
        else:
            self.device_summary.configure(text=f"configured camera {camera_index} failed")

        self.camera_select.configure(values=cameras)
        return cameras

    def open_camera(self, camera_index, *, allow_any_backend=True):
        backends = FALLBACK_BACKENDS if allow_any_backend else BACKENDS
        for backend_name, backend in backends:
            with suppress_native_stderr():
                capture = cv2.VideoCapture(camera_index, backend)
            if not capture.isOpened():
                capture.release()
                continue
            self.apply_camera_sync_settings(capture)

            for _attempt in range(FRAME_READ_ATTEMPTS):
                with suppress_native_stderr():
                    ok, frame = capture.read()
                if ok and frame is not None:
                    return capture, backend_name, frame

            capture.release()

        return None, None, None

    def apply_camera_sync_settings(self, capture):
        settings = [
            (getattr(cv2, "CAP_PROP_BUFFERSIZE", 38), get_camera_buffer_size()),
            (getattr(cv2, "CAP_PROP_FPS", 5), get_camera_target_fps()),
            (getattr(cv2, "CAP_PROP_FRAME_WIDTH", 3), get_camera_frame_width()),
            (getattr(cv2, "CAP_PROP_FRAME_HEIGHT", 4), get_camera_frame_height()),
        ]
        for prop_id, value in settings:
            try:
                capture.set(prop_id, value)
            except cv2.error:
                pass

    def frame_interval_ms(self):
        target_fps = get_camera_target_fps()
        self.current_target_fps = target_fps
        return max(1, int(round(1000 / target_fps)))

    def read_camera_frame(self):
        if self.capture is None:
            return False, None
        drain_frames = get_camera_drain_frames()
        for _index in range(drain_frames - 1):
            try:
                if not self.capture.grab():
                    break
            except cv2.error:
                break
        try:
            return self.capture.read()
        except cv2.error:
            return False, None

    def start_camera(self, refresh_devices=True):
        self.stop_camera(clear_status=False)
        cameras = self.refresh_cameras() if refresh_devices else [get_camera_index()]

        camera_index = get_camera_index()
        self.current_camera.set(camera_index)
        self.capture, self.current_backend, first_frame = self.open_camera(camera_index)
        if self.capture is None:
            self.set_status(f"Camera {camera_index} could not be opened.")
            self.preview.delete("all")
            self.preview.create_text(480, 300, text="Camera open failed", fill="#f5f7fa")
            return
        self.camera_select.configure(values=[camera_index])
        self.device_summary.configure(text=f"configured camera {camera_index} running")

        self.reset_motion_tracker()
        self.running = True
        self.current_frame_interval_ms = self.frame_interval_ms()
        self.set_status(f"Camera {camera_index} running ({self.current_backend}, {self.current_target_fps:g}fps sync)")
        self.show_frame(first_frame)
        self.root.after(self.current_frame_interval_ms, self.update_frame)

    def stop_camera(self, clear_status=True):
        self.running = False
        if self.capture is not None:
            self.capture.release()
            self.capture = None
        if clear_status:
            self.set_status("Camera stopped")
            self.preview.delete("all")
            self.preview.create_text(480, 300, text="Camera stopped", fill="#f5f7fa")

    def update_frame(self):
        if not self.running or self.capture is None:
            return

        ok, frame = self.read_camera_frame()
        if not ok or frame is None:
            self.set_status("Camera frame could not be read.")
            self.root.after(250, self.update_frame)
            return

        self.show_frame(frame)
        self.root.after(self.current_frame_interval_ms, self.update_frame)

    def show_frame(self, frame):
        self.current_frame = frame
        width = max(320, self.preview.winfo_width() - 8)
        height = max(240, self.preview.winfo_height() - 8)
        self.photo, rendered_width, rendered_height = frame_to_photo(frame, width, height)
        image_x = (width - rendered_width) / 2
        image_y = (height - rendered_height) / 2

        self.preview.delete("all")
        self.preview.create_image(image_x, image_y, image=self.photo, anchor="nw")
        self.draw_motion_overlay(frame, image_x, image_y, rendered_width, rendered_height)

    def draw_motion_overlay(self, frame, image_x, image_y, rendered_width, rendered_height):
        if not self.motion_enabled.get():
            self.motion_summary.configure(text="motion overlay off")
            return
        if self.motion_tracker is None:
            self.motion_summary.configure(text="motion overlay unavailable: run CameraInterface.cmd install")
            return

        overlay = self.motion_tracker.process_frame(
            frame,
            self.build_motion_settings(),
        )
        self.update_motion_audio_capture_state(overlay)
        self.motion_summary.configure(text=f"{overlay.state_text} / {overlay.score_text} / FPS {overlay.fps:.1f}")

        for track in overlay.tracks:
            color = track.color
            for point in track.motion_points:
                x, y = self.map_motion_point(point, image_x, image_y, rendered_width, rendered_height)
                self.preview.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline="")

            if len(track.history) > 1:
                mapped = [
                    self.map_motion_point(point, image_x, image_y, rendered_width, rendered_height)
                    for point in track.history
                ]
                for previous, current in zip(mapped, mapped[1:]):
                    self.preview.create_line(previous[0], previous[1], current[0], current[1], fill=color, width=2)

            bx, by, bw, bh = track.bounds
            left, top = self.map_motion_point((bx, by), image_x, image_y, rendered_width, rendered_height)
            right, bottom = self.map_motion_point((bx + bw, by + bh), image_x, image_y, rendered_width, rendered_height)
            self.preview.create_rectangle(left, top, right, bottom, outline=color, width=2)

            x, y = self.map_motion_point(track.centroid, image_x, image_y, rendered_width, rendered_height)
            self.preview.create_oval(x - 8, y - 8, x + 8, y + 8, fill=color, outline="#050607", width=2)
            self.preview.create_text(x + 12, y - 12, text=f"#{track.track_id}", fill=color, anchor="w", font=("Segoe UI", 11, "bold"))

    def map_motion_point(self, point, image_x, image_y, rendered_width, rendered_height):
        x, y = point
        return (
            image_x + x * (rendered_width / PROCESS_SIZE[0]),
            image_y + y * (rendered_height / PROCESS_SIZE[1]),
        )

    def reset_motion_tracker(self):
        if self.motion_tracker is not None:
            settings = motion_settings_from_profile(MOTION_PROFILE_PATH) if motion_settings_from_profile else self.default_motion_settings
            self.apply_motion_settings(settings, reset_tracker=False)
            self.motion_tracker.reset()
        self.sync_audio_with_motion_overlay()
        self.profile_last_status = read_motion_profile_status()
        self.profile_last_record_count = self.profile_last_status["record_count"]
        self.profile_last_signature = self.profile_last_status["signature"]
        self.profile_seen_mtime = file_mtime(MOTION_PROFILE_PATH)
        self.profile_last_reload_at = time.monotonic()
        self.profile_summary.configure(text=self.profile_status_text("profile reset"))

    def sync_audio_with_motion_overlay(self):
        if self.motion_enabled.get():
            context = {
                "collection_mode": "motion_overlay",
                "motion_session_id": getattr(self.motion_tracker, "session_id", None) if self.motion_tracker is not None else None,
                "paired_data_path": str(PAIR_DATA_PATH),
                "record_all_chunks": True,
            }
            self.audio_motion_context = context
            if self.audio_detector is not None:
                self.audio_detector.reset(session_context=context)
            self.clear_audio_detector_queue()
            self.force_audio_connection_for_overlay()
            self.ensure_overlay_audio_recording()
            self.schedule_overlay_audio_watchdog()
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text="audio linked to overlay checkbox / wav recording")
        else:
            self.audio_motion_context = {}
            self.clear_audio_detector_queue()
            self.stop_overlay_audio_recording()
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text="audio monitor only / motion overlay off")

    def force_audio_connection_for_overlay(self):
        if not self.audio_enabled or sd is None:
            return False
        self.refresh_audio_devices()
        if not self.audio_devices:
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text="microphone not found")
            return False
        self.stop_audio(clear_status=False)
        selected = self.current_audio_device.get()
        ok = self.start_audio(force_refresh=False)
        if ok:
            self.audio_force_reconnect_attempts += 1
            self.schedule_external_microphone_probe(delay_ms=0)
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text=f"audio force-connected: {selected}")
        return ok
    def schedule_overlay_audio_watchdog(self):
        if self.closed:
            return
        if self.audio_watchdog_scheduled:
            return
        self.audio_watchdog_scheduled = True
        self.root.after(AUDIO_FORCE_RECONNECT_INTERVAL_MS, self.watch_overlay_audio_connection)

    def watch_overlay_audio_connection(self):
        self.audio_watchdog_scheduled = False
        if self.closed:
            return
        if not self.motion_enabled.get():
            return
        now = time.monotonic()
        callback_stale = self.audio_last_callback_at is None or (now - self.audio_last_callback_at) > AUDIO_CALLBACK_STALE_SECONDS
        can_retry = (now - self.audio_last_force_reconnect_at) >= AUDIO_FORCE_RECONNECT_MIN_SECONDS
        if (self.audio_stream is None or callback_stale) and can_retry:
            self.audio_last_force_reconnect_at = now
            self.force_audio_connection_for_overlay()
            self.ensure_overlay_audio_recording()
        self.schedule_overlay_audio_watchdog()

    def ensure_overlay_audio_recording(self):
        if not self.motion_enabled.get():
            return
        if not self.audio_recording:
            self.start_audio_recording(auto_started=True)
        elif self.audio_auto_recording:
            self.audio_record_button.configure(text="음성 WAV 자동 저장")

    def stop_overlay_audio_recording(self):
        if self.audio_auto_recording and self.audio_recording:
            self.stop_audio_recording()
        self.audio_auto_recording = False

    def update_motion_audio_capture_state(self, overlay):
        tracks = getattr(overlay, "tracks", [])
        if (
            tracks
            and self.motion_tracker is not None
            and getattr(self.motion_tracker, "track_data_path", None) is not None
        ):
            self.motion_vectors_saved_count += len(tracks)
            if self.audio_detector is not None:
                motion_session_id = getattr(self.motion_tracker, "session_id", None)
                if self.audio_motion_context.get("motion_session_id") != motion_session_id:
                    self.sync_audio_with_motion_overlay()
            return
        if not tracks:
            return

    def audio_capture_should_accumulate(self):
        return self.audio_detector is not None and self.motion_enabled.get()

    def clear_audio_detector_queue(self):
        while True:
            try:
                self.audio_detector_queue.get_nowait()
            except queue.Empty:
                break

    def build_motion_settings(self):
        defaults = self.default_motion_settings or MotionSettings()
        return MotionSettings(
            sensitivity=self.sensitivity.get(),
            min_motion_ratio=self.min_area.get() / 100,
            min_region_pixels=self.region_min_pixels.get(),
            blur_kernel_size=defaults.blur_kernel_size,
            morphology_open_iterations=defaults.morphology_open_iterations,
            morphology_close_iterations=defaults.morphology_close_iterations,
            dilate_iterations=defaults.dilate_iterations,
            min_region_density=defaults.min_region_density,
            background_blend=defaults.background_blend,
            confirmation_frames=defaults.confirmation_frames,
            max_global_motion_ratio=defaults.max_global_motion_ratio,
            global_brightness_shift_threshold=defaults.global_brightness_shift_threshold,
            person_only=defaults.person_only,
            person_min_confidence=defaults.person_min_confidence,
            person_min_detection_iou=defaults.person_min_detection_iou,
            person_min_detection_coverage=defaults.person_min_detection_coverage,
            person_max_detection_area_ratio=defaults.person_max_detection_area_ratio,
            person_shape_min_confidence=defaults.person_shape_min_confidence,
            person_shape_fallback_enabled=defaults.person_shape_fallback_enabled,
            person_min_aspect_ratio=defaults.person_min_aspect_ratio,
            person_max_aspect_ratio=defaults.person_max_aspect_ratio,
            person_min_height_ratio=defaults.person_min_height_ratio,
            micro_motion_enabled=defaults.micro_motion_enabled,
            micro_pixel_threshold=defaults.micro_pixel_threshold,
            micro_min_changed_pixels=defaults.micro_min_changed_pixels,
            micro_min_region_ratio=defaults.micro_min_region_ratio,
            micro_upper_region_ratio=defaults.micro_upper_region_ratio,
            micro_box_expansion_ratio=defaults.micro_box_expansion_ratio,
            micro_face_enabled=defaults.micro_face_enabled,
            micro_face_box_top_ratio=defaults.micro_face_box_top_ratio,
            micro_face_box_width_ratio=defaults.micro_face_box_width_ratio,
            micro_face_box_height_ratio=defaults.micro_face_box_height_ratio,
            micro_face_min_changed_pixels=defaults.micro_face_min_changed_pixels,
            micro_face_min_region_ratio=defaults.micro_face_min_region_ratio,
            micro_face_point_limit=defaults.micro_face_point_limit,
            face_detector_enabled=defaults.face_detector_enabled,
            face_min_confidence=defaults.face_min_confidence,
            face_min_size_ratio=defaults.face_min_size_ratio,
            face_detector_scale_factor=defaults.face_detector_scale_factor,
            face_detector_min_neighbors=defaults.face_detector_min_neighbors,
            track_assignment_min_iou=defaults.track_assignment_min_iou,
            track_assignment_iou_weight=defaults.track_assignment_iou_weight,
            track_label_memory_frames=defaults.track_label_memory_frames,
            track_min_person_evidence_hits=defaults.track_min_person_evidence_hits,
            gpu_assist_enabled=defaults.gpu_assist_enabled,
            gpu_person_detector_enabled=defaults.gpu_person_detector_enabled,
            v2_1_body_parts_enabled=defaults.v2_1_body_parts_enabled,
            v2_2_object_enabled=defaults.v2_2_object_enabled,
            v2_2_onnx_enabled=defaults.v2_2_onnx_enabled,
            v3_face_parts_enabled=defaults.v3_face_parts_enabled,
            v3_face_landmarker_enabled=defaults.v3_face_landmarker_enabled,
            motion_point_sample_interval=defaults.motion_point_sample_interval,
            max_motion_points=defaults.max_motion_points,
            max_motion_regions=defaults.max_motion_regions,
            semantic_cache_iou_threshold=defaults.semantic_cache_iou_threshold,
        )

    def all_audio_scan_candidates(self):
        self.audio_scan_candidates = list_audio_input_devices(
            sample_rate=self.audio_sample_rate,
            channels=self.audio_channels,
            block_size=self.audio_block_size,
            require_recordable=False,
            deduplicate=False,
        )
        return self.audio_scan_candidates

    def audio_label_name(self, label):
        parts = str(label or "").split("|")
        if len(parts) >= 2:
            return parts[1].strip()
        return str(label or "").strip()

    def is_builtin_audio_label(self, label):
        return is_builtin_microphone_name(self.audio_label_name(label))

    def is_external_audio_label(self, label):
        name = self.audio_label_name(label)
        return is_external_microphone_name(name) or not is_builtin_microphone_name(name)

    def update_audio_select_values(self):
        labels = [label for _index, label in self.audio_devices]
        if hasattr(self, "audio_select"):
            self.audio_select.configure(values=labels)
        return labels

    def add_audio_device_item(self, index, label):
        if index in {existing_index for existing_index, _label in self.audio_devices}:
            return False
        self.audio_devices.append((index, label))
        self.update_audio_select_values()
        return True

    def scan_external_microphone_candidates(self):
        if sd is None:
            return []
        visible_indexes = {index for index, _label in self.audio_devices}
        results = []
        for index, label in self.all_audio_scan_candidates():
            if index in visible_indexes:
                continue
            if not self.is_external_audio_label(label):
                continue
            level, peak, status = measure_audio_device_signal(
                sd,
                index,
                sample_rate=self.audio_sample_rate,
                channels=self.audio_channels,
                block_size=self.audio_block_size,
                seconds=AUDIO_EXTERNAL_PROBE_SECONDS,
            )
            if peak >= AUDIO_SIGNAL_SCAN_MIN_PEAK_PERCENT or level >= AUDIO_SIGNAL_SCAN_MIN_PEAK_PERCENT:
                results.append(
                    {
                        "index": index,
                        "label": label,
                        "level": level,
                        "peak": peak,
                        "status": status,
                    }
                )
        results.sort(key=lambda item: (item["peak"], item["level"]), reverse=True)
        return results

    def schedule_external_microphone_probe(self, delay_ms=AUDIO_EXTERNAL_PROBE_INTERVAL_MS):
        if getattr(self, "closed", False) or not getattr(self, "audio_enabled", False) or sd is None:
            return
        if getattr(self, "external_microphone_probe_scheduled", False):
            if delay_ms == 0:
                self.start_external_microphone_probe()
            return
        if getattr(self, "external_microphone_probe_running", False):
            return
        if not hasattr(self, "root"):
            return
        self.external_microphone_probe_scheduled = True
        self.root.after(delay_ms, self.start_external_microphone_probe)

    def start_external_microphone_probe(self):
        self.external_microphone_probe_scheduled = False
        if getattr(self, "closed", False) or not getattr(self, "audio_enabled", False) or sd is None:
            return
        if getattr(self, "external_microphone_probe_running", False):
            return
        self.external_microphone_probe_running = True
        thread = threading.Thread(target=self.external_microphone_probe_worker, daemon=True)
        thread.start()

    def external_microphone_probe_worker(self):
        try:
            results = self.scan_external_microphone_candidates()
        except Exception as exc:
            results = [{"error": str(exc)}]
        self.root.after(0, lambda: self.finish_external_microphone_probe(results))

    def finish_external_microphone_probe(self, results):
        self.external_microphone_probe_running = False
        if not results:
            if getattr(self, "audio_stream", None) is not None:
                self.schedule_external_microphone_probe()
            return []
        if "error" in results[0]:
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text=f"external microphone probe failed: {results[0]['error']}")
            return []
        added = []
        for item in results:
            if self.add_audio_device_item(item["index"], item["label"]):
                added.append(item)
        if added and hasattr(self, "audio_summary"):
            best = added[0]
            self.audio_summary.configure(
                text=(
                    f"external microphone detected: {best['index']} / "
                    f"level {best['level']:.2f}% / peak {best['peak']:.2f}%"
                )
            )
        return added

    def scan_live_microphone_candidates(self):
        return self.scan_external_microphone_candidates()

    def select_best_live_microphone(self):
        results = self.scan_external_microphone_candidates()
        if not results:
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text="external microphone signal not found")
            return None
        self.finish_external_microphone_probe(results)
        return results[0]

    def scan_and_select_live_microphone(self):
        if not self.audio_enabled or sd is None:
            if hasattr(self, "audio_summary"):
                self.audio_summary.configure(text="live microphone scan unavailable")
            return False
        self.schedule_external_microphone_probe(delay_ms=0)
        if hasattr(self, "audio_summary"):
            self.audio_summary.configure(text="external microphone scan running; current microphone stays connected")
        return True
    def refresh_audio_devices(self):
        all_devices = self.all_audio_scan_candidates()
        previous_indexes = {index for index, _label in getattr(self, "audio_devices", [])}
        by_index = {index: (index, label) for index, label in all_devices}
        configured_index = get_audio_device_index()
        current_label = self.current_audio_device.get()
        current_index = parse_audio_device_label(current_label)

        selected = None
        if configured_index is not None:
            selected = by_index.get(configured_index)
        if selected is None and current_index is not None:
            selected = by_index.get(current_index)
        if selected is None:
            selected = next((item for item in all_devices if self.is_builtin_audio_label(item[1])), None)
        if selected is None and all_devices:
            selected = all_devices[0]

        visible = []
        visible_indexes = set()

        def add_visible(item):
            if item is None:
                return
            index, label = item
            if index in visible_indexes:
                return
            visible_indexes.add(index)
            visible.append((index, label))

        add_visible(selected)
        for item in all_devices:
            index, label = item
            if index in previous_indexes and index not in visible_indexes:
                add_visible(item)

        self.audio_devices = visible
        labels = self.update_audio_select_values()
        if selected is not None:
            self.current_audio_device.set(selected[1])
        elif labels:
            self.current_audio_device.set(labels[0])
        else:
            self.current_audio_device.set("")
        selected_index = selected[0] if selected is not None else parse_audio_device_label(self.current_audio_device.get())
        self.last_audio_device_selection = audio_device_selection_snapshot(
            self.audio_devices,
            selected_index,
            requested_index=configured_index,
        )
        return self.audio_devices
    def selected_audio_device_index(self):
        configured_index = get_audio_device_index()
        label_index = parse_audio_device_label(self.current_audio_device.get())
        valid_indexes = {index for index, _label in self.audio_devices}
        if configured_index is not None and configured_index in valid_indexes:
            return configured_index
        return label_index if label_index in valid_indexes else None

    def start_audio(self, force_refresh=False):
        self.stop_audio(clear_status=False)
        if not self.audio_enabled:
            self.audio_summary.configure(text="audio disabled")
            return False
        if sd is None:
            self.audio_summary.configure(text="audio unavailable: run CameraInterface.cmd install")
            return False
        if force_refresh or not self.audio_devices:
            self.refresh_audio_devices()
        device_index = self.selected_audio_device_index()
        if device_index is None:
            self.audio_summary.configure(text="audio input device not found")
            return False
        try:
            self.audio_last_callback_at = time.monotonic()
            self.last_audio_device_selection = audio_device_selection_snapshot(
                self.audio_devices,
                device_index,
                requested_index=get_audio_device_index(),
            )
            self.audio_stream = sd.InputStream(
                device=device_index,
                samplerate=self.audio_sample_rate,
                channels=self.audio_channels,
                dtype="int16",
                blocksize=self.audio_block_size,
                callback=self.audio_callback,
            )
            self.audio_stream.start()
        except Exception as exc:
            self.audio_stream = None
            self.audio_summary.configure(text=f"audio open failed: {exc}")
            if force_refresh:
                self.refresh_audio_devices()
            return False
        label = self.last_audio_device_selection.get("selected_label") or str(device_index)
        self.audio_summary.configure(text=f"audio {device_index} monitoring / {label}")
        self.schedule_external_microphone_probe()
        return True

    def stop_audio(self, clear_status=True):
        if self.audio_stream is not None:
            try:
                self.audio_stream.stop()
                self.audio_stream.close()
            except Exception:
                pass
            self.audio_stream = None
        if clear_status and hasattr(self, "audio_summary"):
            self.audio_summary.configure(text="audio stopped")

    def audio_callback(self, indata, frames, time_info, status):
        raw = indata.copy().tobytes()
        callback_monotonic = time.monotonic()
        callback_monotonic_ns = time.monotonic_ns()
        callback_timestamp = time.time()
        self.audio_last_callback_at = callback_monotonic
        level, peak = calculate_pcm16_level(raw)
        waveform = pcm16_waveform_points(raw)
        try:
            self.audio_level_queue.put_nowait((level, peak, waveform, str(status) if status else ""))
        except queue.Full:
            self.audio_level_dropped_chunks += 1
        if self.audio_capture_should_accumulate():
            try:
                self.audio_detector_queue.put_nowait((raw, callback_timestamp, callback_monotonic_ns))
            except queue.Full:
                self.audio_detector_dropped_chunks += 1
        with self.audio_record_lock:
            recording = self.audio_recording
            record_queue = self.audio_record_queue
        if recording:
            try:
                record_queue.put_nowait(raw)
                self.audio_record_chunk_count += 1
                self.audio_record_bytes_count += len(raw)
            except queue.Full:
                self.audio_record_dropped_chunks += 1

    def schedule_audio_refresh(self):
        if self.closed:
            return
        self.drain_audio_queues()
        self.root.after(50, self.schedule_audio_refresh)

    def drain_audio_queues(self):
        status_text = ""
        while True:
            try:
                level, peak, waveform, status_text = self.audio_level_queue.get_nowait()
            except queue.Empty:
                break
            self.audio_level = level
            self.audio_peak = peak
            self.audio_waveform = waveform

        if not self.audio_capture_should_accumulate():
            self.clear_audio_detector_queue()
            if not self.motion_enabled.get():
                self.audio_last_state = "audio monitor only"
                self.audio_last_score = "motion overlay off"
            elif self.motion_tracker is None:
                self.audio_last_state = "audio monitor only"
                self.audio_last_score = "motion tracker unavailable"
            else:
                self.audio_last_state = "audio linked"
                self.audio_last_score = "motion overlay on"
        processed = 0
        while self.audio_capture_should_accumulate() and processed < 8:
            try:
                raw = self.audio_detector_queue.get_nowait()
                if isinstance(raw, tuple):
                    raw, audio_timestamp, audio_monotonic_ns = raw
                else:
                    audio_timestamp, audio_monotonic_ns = None, None
            except queue.Empty:
                break
            try:
                detection = self.audio_detector.process_chunk(
                    raw,
                    sample_rate=self.audio_sample_rate,
                    channels=self.audio_channels,
                    settings=self.audio_settings,
                    timestamp=audio_timestamp,
                    monotonic_ns=audio_monotonic_ns,
                )
            except TypeError as exc:
                if "timestamp" not in str(exc) and "monotonic_ns" not in str(exc):
                    raise
                detection = self.audio_detector.process_chunk(
                    raw,
                    sample_rate=self.audio_sample_rate,
                    channels=self.audio_channels,
                    settings=self.audio_settings,
                )
            self.audio_last_state = detection.state_text
            self.audio_last_score = detection.score_text
            processed += 1

        if hasattr(self, "audio_summary"):
            if sd is None:
                self.audio_summary.configure(text="audio unavailable: run CameraInterface.cmd install")
            elif status_text:
                self.audio_summary.configure(text=f"audio status: {status_text}")
            else:
                record_state = "wav recording" if self.audio_recording else "monitoring"
                drop_state = ""
                if self.audio_level_dropped_chunks or self.audio_detector_dropped_chunks or self.audio_record_dropped_chunks:
                    drop_state = (
                        f" / dropped level {self.audio_level_dropped_chunks}"
                        f" detector {self.audio_detector_dropped_chunks}"
                        f" record {self.audio_record_dropped_chunks}"
                    )
                self.audio_summary.configure(
                    text=(
                        f"{self.audio_last_state} / {self.audio_last_score} / "
                        f"level {self.audio_level:.1f}% / peak {self.audio_peak:.1f}% / {record_state}{drop_state}"
                    )
                )
        self.draw_audio_visualizer()

    def draw_audio_visualizer(self):
        if not hasattr(self, "audio_meter"):
            return
        width = max(220, self.audio_meter.winfo_width())
        height = max(64, self.audio_meter.winfo_height())
        padding = 8
        bar_top = height - 18
        bar_width = width - padding * 2
        level_width = bar_width * (self.audio_level / 100.0)
        peak_x = padding + bar_width * (self.audio_peak / 100.0)
        active = self.audio_stream is not None
        status_text = "REC" if self.audio_recording else ("MIC" if active else "OFF")
        status_color = "#ef4444" if self.audio_recording else ("#22c55e" if active else "#64748b")

        self.audio_meter.delete("all")
        self.audio_meter.create_rectangle(0, 0, width, height, fill="#07090b", outline="")
        self.audio_meter.create_oval(padding, padding, padding + 12, padding + 12, fill=status_color, outline="")
        self.audio_meter.create_text(
            padding + 18,
            padding + 6,
            text=status_text,
            fill="#e5e7eb",
            anchor="w",
            font=("Segoe UI", 9, "bold"),
        )

        middle_y = height // 2
        if len(self.audio_waveform) > 1:
            step = bar_width / max(1, len(self.audio_waveform) - 1)
            max_wave = max(abs(value) for value in self.audio_waveform) or 0.0
            visual_gain = min(24.0, max(1.0, 0.72 / max(max_wave, 0.03)))
            line_points = []
            for index, value in enumerate(self.audio_waveform):
                x = padding + index * step
                y = middle_y - max(-1.0, min(1.0, value * visual_gain)) * 22
                line_points.extend((x, y))
            self.audio_meter.create_line(*line_points, fill="#38bdf8", width=2, smooth=True)
            if max_wave > 0:
                self.audio_meter.create_text(
                    width - padding,
                    padding + 6,
                    text=f"x{visual_gain:.1f}",
                    fill="#94a3b8",
                    anchor="e",
                    font=("Segoe UI", 8),
                )
        else:
            self.audio_meter.create_line(padding, middle_y, width - padding, middle_y, fill="#334155", width=1)

        self.audio_meter.create_rectangle(padding, bar_top, width - padding, bar_top + 8, fill="#111827", outline="#334155")
        self.audio_meter.create_rectangle(padding, bar_top, padding + level_width, bar_top + 8, fill="#22c55e", outline="")
        self.audio_meter.create_line(peak_x, bar_top - 3, peak_x, bar_top + 11, fill="#f59e0b", width=2)

    def toggle_audio_recording(self):
        if self.audio_recording:
            self.stop_audio_recording()
        else:
            self.start_audio_recording()

    def audio_record_writer_loop(self, target, record_queue, stop_event):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(target), "wb") as wav_file:
                wav_file.setnchannels(self.audio_channels)
                wav_file.setsampwidth(PCM16_WIDTH_BYTES)
                wav_file.setframerate(self.audio_sample_rate)
                while not stop_event.is_set() or not record_queue.empty():
                    try:
                        chunk = record_queue.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    wav_file.writeframes(chunk)
                    try:
                        wav_file._file.flush()
                    except Exception:
                        pass
                    record_queue.task_done()
        except Exception as exc:
            self.audio_record_error = str(exc)

    def start_audio_recording(self, auto_started=False):
        if self.audio_recording:
            if auto_started and self.audio_auto_recording:
                self.audio_record_button.configure(text="음성 WAV 자동 저장")
            return True
        if self.audio_stream is None:
            self.start_audio()
        if self.audio_stream is None:
            if auto_started:
                if hasattr(self, "audio_summary"):
                    self.audio_summary.configure(text="auto audio recording failed: microphone not open")
            else:
                messagebox.showwarning("Recording unavailable", "No microphone input is open.")
            return False

        started_at = _datetime.datetime.now()
        stamp = started_at.strftime("%Y%m%d-%H%M%S")
        target = AUDIO_DATA_DIR / f"camera-audio-{stamp}.wav"
        record_queue = queue.Queue(maxsize=AUDIO_RECORD_QUEUE_LIMIT)
        stop_event = threading.Event()
        writer_thread = threading.Thread(
            target=self.audio_record_writer_loop,
            args=(target, record_queue, stop_event),
            daemon=True,
        )
        with self.audio_record_lock:
            self.audio_record_queue = record_queue
            self.audio_record_stop_event = stop_event
            self.audio_record_writer_thread = writer_thread
            self.audio_record_path = target
            self.audio_record_started_at = started_at
            self.audio_record_chunk_count = 0
            self.audio_record_bytes_count = 0
            self.audio_record_dropped_chunks = 0
            self.audio_record_error = None
            self.audio_auto_recording = bool(auto_started)
            self.audio_recording = True
        writer_thread.start()
        label = "음성 WAV 자동 저장" if auto_started else "음성 WAV 녹음 중지"
        self.audio_record_button.configure(text=label)
        if hasattr(self, "audio_summary"):
            mode = "auto recording" if auto_started else "recording"
            self.audio_summary.configure(text=f"audio {mode}: {target.name}")
        return True

    def stop_audio_recording(self):
        if not self.audio_recording:
            self.audio_record_button.configure(text="음성 WAV 녹음 시작")
            return None
        with self.audio_record_lock:
            stop_event = self.audio_record_stop_event
            writer_thread = self.audio_record_writer_thread
            target = self.audio_record_path
            started_at = self.audio_record_started_at
            chunks = self.audio_record_chunk_count
            bytes_queued = getattr(self, "audio_record_bytes_count", 0)
            dropped = self.audio_record_dropped_chunks
            error = self.audio_record_error
            record_queue = self.audio_record_queue
            self.audio_recording = False
            self.audio_auto_recording = False
            self.audio_record_queue = None
            self.audio_record_stop_event = None
            self.audio_record_writer_thread = None
            self.audio_record_path = None
        if stop_event is not None:
            stop_event.set()
        if writer_thread is not None:
            writer_thread.join(timeout=AUDIO_RECORD_WRITER_JOIN_TIMEOUT_SECONDS)
        queue_remaining = record_queue.qsize() if record_queue is not None else 0
        writer_alive = bool(writer_thread is not None and writer_thread.is_alive())
        if not error:
            error = self.audio_record_error
        self.last_audio_record_summary = audio_recording_stop_summary(
            target,
            sample_rate=self.audio_sample_rate,
            channels=self.audio_channels,
            chunks_queued=chunks,
            bytes_queued=bytes_queued,
            dropped_chunks=dropped,
            queue_remaining=queue_remaining,
            writer_alive_after_join=writer_alive,
            error=error,
        )
        duration = 0.0 if started_at is None else max(0.0, (_datetime.datetime.now() - started_at).total_seconds())
        self.audio_record_button.configure(text="음성 WAV 녹음 시작")
        if hasattr(self, "audio_summary"):
            if error:
                self.audio_summary.configure(text=f"audio recording failed: {error}")
            elif target is not None:
                flush_state = "flush complete" if self.last_audio_record_summary["flush_complete"] else "flush pending"
                self.audio_summary.configure(
                    text=(
                        f"audio saved: {target.name} / {duration:.1f}s / chunks {chunks} "
                        f"/ dropped {dropped} / {flush_state}"
                    )
                )
            else:
                self.audio_summary.configure(text="audio recording stopped")
        return target

    def save_snapshot(self):
        if self.current_frame is None:
            messagebox.showwarning("Save unavailable", "No camera frame is available to save.")
            return

        SNAPSHOT_DIR.mkdir(exist_ok=True)
        stamp = _datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = SNAPSHOT_DIR / f"camera-snapshot-{stamp}.png"
        cv2.imwrite(str(target), self.current_frame)
        self.set_status(f"Saved: {target.name}")

    def close(self):
        self.closed = True
        if self.audio_recording:
            self.stop_audio_recording()
        self.stop_audio(clear_status=False)
        self.stop_camera(clear_status=False)
        self.run_shutdown_analyzer()
        self.root.destroy()


def main():
    root = tk.Tk()
    if cv2 is None:
        MissingDependencyView(root)
    else:
        app = CameraInputApp(root)
        if len(sys.argv) > 1 and sys.argv[1].lower() == "motion":
            app.motion_enabled.set(True)
            app.reset_motion_tracker()
    root.mainloop()


if __name__ == "__main__":
    main()










