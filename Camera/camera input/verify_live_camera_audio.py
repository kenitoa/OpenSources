import argparse
import datetime as _datetime
import importlib.util
import json
import math
import os
import queue
import subprocess
import sys
import time
import wave
from dataclasses import replace
from pathlib import Path

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None

try:
    import sounddevice as sd
except Exception as exc:
    sd = None
    SOUNDDEVICE_ERROR = str(exc)
else:
    SOUNDDEVICE_ERROR = ""

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parents[1]
CAMERA_ROOT = ROOT / "Camera"
AUDIO_ROOT = ROOT / "Audio"
DATA_ROOT = ROOT / "data"
RAW_AUDIO_DIR = DATA_ROOT / "rowData"
PAIRED_DATA_PATH = DATA_ROOT / "camera-audio-pairs.jsonl"
TEST_DATA_ROOT = DATA_ROOT / "testData" / "liveTests"
TEST_RAW_AUDIO_DIR = TEST_DATA_ROOT / "rowData"
TEST_FILTERING_AUDIO_DIR = TEST_DATA_ROOT / "filteringData"
TEST_PAIRED_DATA_PATH = TEST_DATA_ROOT / "camera-audio-pairs.jsonl"
MOTION_DIR = CAMERA_ROOT / "motion detector"
AUDIO_DETECTOR_DIR = AUDIO_ROOT / "audio detector"
MIKE_INPUTER_DIR = AUDIO_ROOT / "Mike inputer"
ANALYZER_SCRIPT = ROOT / "analyzer" / "run_realtime_pipeline.py"
LIVE_TEST_RESULT_PATH = TEST_DATA_ROOT / "last-live-test-result.json"

def load_local_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name}: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


load_local_module("motion_core", MOTION_DIR / "motion_core.py")
motion_tracker_module = load_local_module("motion_tracker_feature", MOTION_DIR / "motion_tracker_feature.py")
MotionSettings = motion_tracker_module.MotionSettings
MotionTrackerFeature = motion_tracker_module.MotionTrackerFeature
motion_settings_from_profile = motion_tracker_module.motion_settings_from_profile
load_local_module("audio_core", AUDIO_DETECTOR_DIR / "audio_core.py")
audio_detector_module = load_local_module("audio_detector_feature", AUDIO_DETECTOR_DIR / "audio_detector_feature.py")
AudioDetectorFeature = audio_detector_module.AudioDetectorFeature
audio_settings_from_profile = audio_detector_module.audio_settings_from_profile
microphone_devices_module = load_local_module("microphone_devices", MIKE_INPUTER_DIR / "microphone_devices.py")
list_microphone_input_devices = microphone_devices_module.list_microphone_input_devices

DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_BLOCK_SIZE = 1024
DEFAULT_DURATION_SECONDS = 60.0
BACKENDS = [
    ("MSMF", cv2.CAP_MSMF if cv2 is not None else 1400),
    ("DSHOW", cv2.CAP_DSHOW if cv2 is not None else 700),
    ("ANY", cv2.CAP_ANY if cv2 is not None else 0),
]


def get_optional_int_env(name):
    raw = os.environ.get(name)
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def split_device_label(label):
    parts = [part.strip() for part in str(label).split("|")]
    index = int(parts[0])
    name = parts[1] if len(parts) > 1 else "Unknown microphone"
    return index, name, str(label)


def audio_device_selection_snapshot(devices, selected_index, *, requested_index=None):
    selected = next((device for device in devices if device["index"] == selected_index), None)
    if selected_index is None:
        basis = "none"
    elif requested_index is not None and selected_index == requested_index:
        basis = "configured_index"
    elif selected is not None:
        basis = "filtered_recordable_candidate"
    else:
        basis = "unknown"
    return {
        "requested_index": requested_index,
        "selected_index": selected_index,
        "selected_name": selected["name"] if selected is not None else "",
        "candidate_count": len(devices),
        "candidate_indexes": [device["index"] for device in devices],
        "requested_index_honored": None if requested_index is None else selected_index == requested_index,
        "selection_basis": basis,
    }


def choose_audio_device(sample_rate, channels, block_size, requested_index=None):
    labels = list_microphone_input_devices(
        sd,
        sample_rate=sample_rate,
        channels=channels,
        block_size=block_size,
        require_recordable=True,
    )
    devices = [
        {"index": index, "name": name, "label": label}
        for index, name, label in (split_device_label(label) for _idx, label in labels)
    ]
    if not devices:
        return None, devices, audio_device_selection_snapshot(devices, None, requested_index=requested_index)
    indexes = {device["index"] for device in devices}
    if requested_index is not None and requested_index in indexes:
        selected = requested_index
    else:
        selected = devices[0]["index"]
    return selected, devices, audio_device_selection_snapshot(devices, selected, requested_index=requested_index)


def open_camera(camera_index):
    if cv2 is None:
        return None, None
    for backend_name, backend_id in BACKENDS:
        capture = cv2.VideoCapture(camera_index, backend_id)
        if capture is None or not capture.isOpened():
            if capture is not None:
                capture.release()
            continue
        capture.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        capture.set(cv2.CAP_PROP_FPS, 30)
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        ok, frame = capture.read()
        if ok and frame is not None:
            return capture, backend_name
        capture.release()
    return None, None


def pcm16_level(raw_bytes):
    if not raw_bytes:
        return 0.0, 0.0
    usable = len(raw_bytes) - (len(raw_bytes) % 2)
    if usable <= 0:
        return 0.0, 0.0
    samples = memoryview(raw_bytes[:usable]).cast("h")
    if not samples:
        return 0.0, 0.0
    peak = max(abs(sample) for sample in samples)
    square_sum = sum(sample * sample for sample in samples)
    rms = math.sqrt(square_sum / len(samples))
    return min(100.0, rms / 32768.0 * 100.0), min(100.0, peak / 32768.0 * 100.0)


def drain_audio(audio_queue, wave_writer, detector, audio_settings, sample_rate, channels, stats):
    drained = 0
    while True:
        try:
            raw = audio_queue.get_nowait()
        except queue.Empty:
            break
        if not raw:
            continue
        wave_writer.writeframes(raw)
        detection = detector.process_chunk(
            raw,
            sample_rate=sample_rate,
            channels=channels,
            settings=audio_settings,
            timestamp=time.time(),
            monotonic_ns=time.monotonic_ns(),
        )
        stats["audio_chunks"] += 1
        stats["audio_bytes"] += len(raw)
        if detection.analysis.speech_detected:
            stats["speech_chunks"] += 1
        if detection.vector is not None:
            stats["audio_vectors"] += 1
        level, peak = pcm16_level(raw)
        stats["audio_peak_percent"] = max(stats["audio_peak_percent"], peak)
        stats["audio_rms_percent"] = max(stats["audio_rms_percent"], level)
        drained += 1
    return drained


def live_runtime_health_contract(
    *,
    artifact_scope,
    camera_index,
    elapsed,
    backend_name,
    audio_selection,
    stats,
    audio_expected_chunks,
    audio_queue_limit,
    audio_queue_remaining,
    audio_drain_complete,
    analyzer_status,
    wav_path,
    paired_data_path,
):
    return {
        "schema": "live_camera_audio_current_run_v1",
        "generated_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
        "artifact_scope": artifact_scope,
        "current_run_only": True,
        "expires_when_device_or_permission_changes": True,
        "requires_rerun_for_current_device_claim": True,
        "duration_seconds": round(float(elapsed), 3),
        "camera": {
            "index": int(camera_index),
            "backend": backend_name,
            "frames": int(stats["frames"]),
            "opened_this_run": True,
        },
        "audio": {
            "device_index": audio_selection["selected_index"],
            "device_name": audio_selection["selected_name"],
            "candidate_count": audio_selection["candidate_count"],
            "candidate_indexes": audio_selection["candidate_indexes"],
            "selection_basis": audio_selection["selection_basis"],
            "requested_index": audio_selection["requested_index"],
            "requested_index_honored": audio_selection["requested_index_honored"],
            "callback_chunks": int(stats["audio_callback_chunks"]),
            "expected_chunks": int(audio_expected_chunks),
            "processed_chunks": int(stats["audio_chunks"]),
            "queue_limit": int(audio_queue_limit),
            "queue_max_depth": int(stats["audio_queue_max_depth"]),
            "queue_remaining": int(audio_queue_remaining),
            "drain_complete": bool(audio_drain_complete),
            "overflows": int(stats["audio_overflows"]),
        },
        "detector_health": {
            "motion_vectors": int(stats["motion_vectors"]),
            "person_tracks": int(stats["person_tracks"]),
            "micro_face_vectors": int(stats["micro_face_vectors"]),
            "face_debug_crop_events": int(stats.get("face_debug_crop_events", 0)),
            "audio_vectors": int(stats["audio_vectors"]),
            "speech_chunks": int(stats["speech_chunks"]),
            "analyzer_status": analyzer_status,
        },
        "gui_runtime_contract": {
            "bounded_live_test_covers_device_io": True,
            "does_not_prove_long_running_gui_feel": True,
            "long_running_gui_requires_run_foreground_or_user_observation": True,
            "queue_drain_is_required_for_runtime_health": True,
        },
        "artifacts": {
            "wav": str(wav_path),
            "paired": str(paired_data_path),
        },
    }


def write_live_runtime_health(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Run a bounded live camera+microphone capture through CameraInterface detectors.")
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_SECONDS)
    parser.add_argument("--camera-index", type=int, default=get_optional_int_env("CAMERA_INTERFACE_CAMERA_INDEX") or 0)
    parser.add_argument("--audio-device", type=int, default=get_optional_int_env("CAMERA_INTERFACE_AUDIO_DEVICE_INDEX"))
    parser.add_argument("--sample-rate", type=int, default=DEFAULT_SAMPLE_RATE)
    parser.add_argument("--channels", type=int, default=DEFAULT_CHANNELS)
    parser.add_argument("--block-size", type=int, default=DEFAULT_BLOCK_SIZE)
    parser.add_argument("--analyze-after", action="store_true")
    parser.add_argument("--production-data", action="store_true")
    args = parser.parse_args()

    if cv2 is None:
        print("LIVE_CAMERA_AUDIO_TEST_FAILED reason=cv2_missing")
        return 2
    if sd is None:
        print(f"LIVE_CAMERA_AUDIO_TEST_FAILED reason=sounddevice_missing error={SOUNDDEVICE_ERROR}")
        return 3

    duration = max(1.0, float(args.duration))
    capture, backend_name = open_camera(args.camera_index)
    if capture is None:
        print(f"LIVE_CAMERA_AUDIO_TEST_FAILED reason=camera_open_failed camera_index={args.camera_index}")
        return 4

    audio_device, audio_devices, audio_selection = choose_audio_device(
        args.sample_rate,
        args.channels,
        args.block_size,
        args.audio_device,
    )
    if audio_device is None:
        capture.release()
        print("LIVE_CAMERA_AUDIO_TEST_FAILED reason=no_recordable_microphone")
        return 5

    raw_audio_dir = RAW_AUDIO_DIR if args.production_data else TEST_RAW_AUDIO_DIR
    filtering_audio_dir = DATA_ROOT / "filteringData" if args.production_data else TEST_FILTERING_AUDIO_DIR
    paired_data_path = PAIRED_DATA_PATH if args.production_data else TEST_PAIRED_DATA_PATH
    test_analyzer_dir = TEST_DATA_ROOT / "analyzer"
    raw_audio_dir.mkdir(parents=True, exist_ok=True)
    stamp = _datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    wav_path = raw_audio_dir / f"live-camera-audio-test-{stamp}.wav"
    face_debug_crop_dir = TEST_DATA_ROOT / "faceDebugCrops" / stamp
    audio_queue: queue.Queue[bytes] = queue.Queue(maxsize=256)
    stats = {
        "frames": 0,
        "motion_vectors": 0,
        "person_tracks": 0,
        "micro_face_vectors": 0,
        "audio_chunks": 0,
        "audio_vectors": 0,
        "speech_chunks": 0,
        "audio_bytes": 0,
        "audio_peak_percent": 0.0,
        "audio_rms_percent": 0.0,
        "audio_callback_chunks": 0,
        "audio_callback_bytes": 0,
        "audio_queue_max_depth": 0,
        "audio_overflows": 0,
        "face_debug_crop_events": 0,
    }

    tracker = MotionTrackerFeature(paired_data_path=paired_data_path)
    settings = motion_settings_from_profile()
    settings = replace(
        settings,
        micro_face_enabled=True,
        micro_face_min_changed_pixels=max(1, settings.micro_face_min_changed_pixels),
        face_debug_crop_enabled=not args.production_data,
        face_debug_crop_dir=str(face_debug_crop_dir),
        face_debug_crop_max_per_session=200,
        face_debug_crop_min_interval_frames=8,
    )
    audio_detector = AudioDetectorFeature(
        audio_data_dir=raw_audio_dir,
        paired_data_path=paired_data_path,
        session_context={
            "collection_mode": "live_camera_audio_test",
            "artifact_scope": "production" if args.production_data else "bounded_test",
            "motion_session_id": tracker.session_id,
            "record_all_chunks": True,
            "paired_data_path": str(paired_data_path),
        },
    )
    audio_settings = audio_settings_from_profile()

    def callback(indata, frames, time_info, status):
        raw = indata.copy().tobytes()
        stats["audio_callback_chunks"] += 1
        stats["audio_callback_bytes"] += len(raw)
        try:
            audio_queue.put_nowait(raw)
            stats["audio_queue_max_depth"] = max(stats["audio_queue_max_depth"], audio_queue.qsize())
        except queue.Full:
            stats["audio_overflows"] += 1

    stream = None
    start = time.monotonic()
    try:
        with wave.open(str(wav_path), "wb") as writer:
            writer.setnchannels(args.channels)
            writer.setsampwidth(2)
            writer.setframerate(args.sample_rate)
            stream = sd.InputStream(
                device=audio_device,
                samplerate=args.sample_rate,
                channels=args.channels,
                dtype="int16",
                blocksize=args.block_size,
                callback=callback,
            )
            stream.start()
            while time.monotonic() - start < duration:
                ok, frame = capture.read()
                if not ok or frame is None:
                    time.sleep(0.01)
                    drain_audio(audio_queue, writer, audio_detector, audio_settings, args.sample_rate, args.channels, stats)
                    continue
                overlay = tracker.process_frame(frame, settings)
                stats["frames"] += 1
                stats["motion_vectors"] += len(overlay.tracks)
                stats["person_tracks"] += sum(1 for track in overlay.tracks if track.object_label == "person")
                stats["micro_face_vectors"] += sum(1 for track in overlay.tracks if isinstance(track.vector.get("v3_face_micro_changes"), dict))
                stats["face_debug_crop_events"] = getattr(tracker, "face_debug_crop_count", 0)
                drain_audio(audio_queue, writer, audio_detector, audio_settings, args.sample_rate, args.channels, stats)
                time.sleep(0.001)
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
                stream = None
            drain_audio(audio_queue, writer, audio_detector, audio_settings, args.sample_rate, args.channels, stats)
    finally:
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        capture.release()

    elapsed = max(0.001, time.monotonic() - start)
    stats["face_debug_crop_events"] = getattr(tracker, "face_debug_crop_count", 0)
    audio_expected_chunks = stats["audio_callback_chunks"] - stats["audio_overflows"]
    audio_queue_remaining = audio_queue.qsize()
    audio_drain_complete = audio_queue_remaining == 0 and stats["audio_chunks"] == audio_expected_chunks
    analyzer_status = "not_requested"
    if args.analyze_after and ANALYZER_SCRIPT.exists():
        command = [sys.executable, str(ANALYZER_SCRIPT), "--force", "--reason", "live-test"]
        if not args.production_data:
            command.extend(
                [
                    "--track-data-dir", str(paired_data_path),
                    "--audio-data-dir", str(paired_data_path),
                    "--paired-data-path", str(TEST_DATA_ROOT / "trainingData" / "camera-audio-training-pairs.jsonl"),
                    "--raw-data-dir", str(raw_audio_dir),
                    "--filtering-data-dir", str(filtering_audio_dir),
                    "--transform-manifest-path", str(TEST_DATA_ROOT / "audio-transform-manifest.jsonl"),
                    "--state-path", str(test_analyzer_dir / "realtime_pipeline_state.json"),
                    "--motion-profile-path", str(TEST_DATA_ROOT / "motion_profile.json"),
                    "--audio-profile-path", str(TEST_DATA_ROOT / "audio_profile.json"),
                    "--profile-path", str(test_analyzer_dir / "camera_audio_profile.json"),
                    "--feedback-path", str(test_analyzer_dir / "detector_feedback.json"),
                    "--motion-feedback-path", str(test_analyzer_dir / "motion_feedback.json"),
                    "--audio-feedback-path", str(test_analyzer_dir / "audio_feedback.json"),
                    "--artifact-dir", str(test_analyzer_dir / "training_artifacts"),
                    "--motion-model-path", str(test_analyzer_dir / "motion_model_weights.json"),
                    "--audio-model-path", str(test_analyzer_dir / "audio_model_weights.json"),
                    "--sync-model-path", str(test_analyzer_dir / "training_artifacts" / "sync_model_weights.json"),
                    "--manifest-path", str(test_analyzer_dir / "training_artifacts" / "training_manifest.json"),
                    "--runtime-task-dir", str(TEST_DATA_ROOT / "runtimeTasks"),
                ]
            )
        completed = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
        analyzer_status = "ok" if completed.returncode == 0 else f"failed:{completed.returncode}"

    artifact_scope = "production" if args.production_data else "bounded_test"
    live_health = live_runtime_health_contract(
        artifact_scope=artifact_scope,
        camera_index=args.camera_index,
        elapsed=elapsed,
        backend_name=backend_name,
        audio_selection=audio_selection,
        stats=stats,
        audio_expected_chunks=audio_expected_chunks,
        audio_queue_limit=audio_queue.maxsize,
        audio_queue_remaining=audio_queue_remaining,
        audio_drain_complete=audio_drain_complete,
        analyzer_status=analyzer_status,
        wav_path=wav_path,
        paired_data_path=paired_data_path,
    )
    if not args.production_data:
        write_live_runtime_health(LIVE_TEST_RESULT_PATH, live_health)

    print(
        "LIVE_CAMERA_AUDIO_TEST_RESULT "
        f"status=ok artifact_scope={artifact_scope} "
        f"duration={elapsed:.2f}s camera_index={args.camera_index} backend={backend_name} "
        f"audio_device={audio_device} audio_devices={len(audio_devices)} "
        f"audio_selection_basis={audio_selection['selection_basis']} "
        f"requested_audio_device={audio_selection['requested_index']} "
        f"requested_audio_honored={audio_selection['requested_index_honored']} "
        f"frames={stats['frames']} "
        f"motion_vectors={stats['motion_vectors']} person_tracks={stats['person_tracks']} "
        f"micro_face_vectors={stats['micro_face_vectors']} face_debug_crops={stats['face_debug_crop_events']} "
        f"audio_chunks={stats['audio_chunks']} "
        f"audio_vectors={stats['audio_vectors']} speech_chunks={stats['speech_chunks']} "
        f"audio_peak={stats['audio_peak_percent']:.4f}% audio_rms={stats['audio_rms_percent']:.4f}% "
        f"audio_callback_chunks={stats['audio_callback_chunks']} "
        f"audio_expected_chunks={audio_expected_chunks} audio_queue_limit={audio_queue.maxsize} "
        f"audio_queue_max_depth={stats['audio_queue_max_depth']} "
        f"audio_queue_remaining={audio_queue_remaining} audio_drain_complete={str(audio_drain_complete).lower()} "
        f"audio_overflows={stats['audio_overflows']} wav={wav_path} paired={paired_data_path} "
        f"health={LIVE_TEST_RESULT_PATH if not args.production_data else 'production_inline'} analyzer={analyzer_status}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
