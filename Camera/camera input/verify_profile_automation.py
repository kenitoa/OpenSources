import argparse
import importlib.util
import json
import tempfile
import time
import wave
from pathlib import Path


APP_PATH = Path(__file__).resolve().parent / "desktop_camera_app.py"


def load_app_module():
    spec = importlib.util.spec_from_file_location("desktop_camera_app", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def signature(values):
    return json.dumps(values, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


class FakeLabel:
    def __init__(self):
        self.text = ""

    def configure(self, **kwargs):
        if "text" in kwargs:
            self.text = kwargs["text"]

    def cget(self, name):
        if name == "text":
            return self.text
        return ""


class FakeRoot:
    def __init__(self):
        self.scheduled = []

    def after(self, milliseconds, callback):
        if milliseconds == 0:
            callback()
            return None
        self.scheduled.append((milliseconds, callback))
        return len(self.scheduled)


class FakeVar:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value



class FakeCombo:
    def __init__(self):
        self.values = []

    def configure(self, **kwargs):
        if "values" in kwargs:
            self.values = list(kwargs["values"])

class FakeAudioDetector:
    def __init__(self):
        self.process_count = 0
        self.reset_context = None

    def reset(self, session_context=None):
        self.reset_context = session_context

    def process_chunk(self, raw, *, sample_rate, channels, settings):
        self.process_count += 1

        class Result:
            state_text = "speech"
            score_text = "rms 18.3% / peak 18.3%"

        return Result()


class FakeMotionTracker:
    session_id = "motion-test"
    track_data_dir = object()
    track_data_path = object()

    def reset(self):
        self.session_id = "motion-reset"
        self.track_data_path = object()


class FakeOverlay:
    tracks = [object()]


class FakeInputData:
    def __init__(self, raw):
        self.raw = raw

    def copy(self):
        return self

    def tobytes(self):
        return self.raw

class FakeSoundDevice:
    def __init__(self, raw):
        self.raw = raw

    def InputStream(self, **kwargs):
        return FakeInputStream(self.raw, kwargs["callback"])


class FakeInputStream:
    def __init__(self, raw, callback):
        self.raw = raw
        self.callback = callback
        self.stopped = False
        self.closed = False

    def start(self):
        self.callback(FakeInputData(self.raw), None, None, None)

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


def test_profile_decisions(module):
    base = signature({"sensitivity": 40, "min_motion_ratio": 0.02, "person_only": True})
    same = signature({"sensitivity": 40, "min_motion_ratio": 0.02, "person_only": True})
    small = signature({"sensitivity": 41, "min_motion_ratio": 0.02, "person_only": True})
    large = signature({"sensitivity": 50, "min_motion_ratio": 0.02, "person_only": True})
    boolean = signature({"sensitivity": 40, "min_motion_ratio": 0.02, "person_only": False})

    assert module.profile_update_decision(
        base,
        same,
        100,
        200,
        24,
        elapsed_since_reload=10,
        low_data_max_hold_seconds=120,
        meaningful_change_ratio=0.10,
    ) == (False, "same_recommendations")
    assert module.profile_update_decision(
        base,
        small,
        100,
        110,
        24,
        elapsed_since_reload=10,
        low_data_max_hold_seconds=120,
        meaningful_change_ratio=0.10,
    ) == (False, "low_data_hold")
    assert module.profile_update_decision(
        base,
        small,
        100,
        110,
        24,
        elapsed_since_reload=130,
        low_data_max_hold_seconds=120,
        meaningful_change_ratio=0.10,
    ) == (True, "low_data_hold_expired")
    assert module.profile_update_decision(
        base,
        large,
        100,
        110,
        24,
        elapsed_since_reload=10,
        low_data_max_hold_seconds=120,
        meaningful_change_ratio=0.10,
    ) == (True, "meaningful_change")
    assert module.profile_update_decision(
        base,
        boolean,
        100,
        110,
        24,
        elapsed_since_reload=10,
        low_data_max_hold_seconds=120,
        meaningful_change_ratio=0.10,
    ) == (True, "meaningful_change")
    assert module.profile_update_decision(
        base,
        small,
        100,
        124,
        24,
        elapsed_since_reload=10,
        low_data_max_hold_seconds=120,
        meaningful_change_ratio=0.10,
    ) == (True, "enough_records")


def test_camera_audio_capture_contract(module):
    contract = module.camera_audio_capture_contract()
    assert contract["owner"] == "Camera/camera input"
    assert contract["mode"] == "camera_motion_overlay_audio"
    assert contract["recording_switch"] == "motion_overlay_checkbox"
    assert contract["wav_output"] == "data/rowData"
    assert contract["detector_output"] == "data/camera-audio-pairs.jsonl"
    assert contract["detector_context"]["collection_mode"] == "motion_overlay"
    assert contract["detector_context"]["record_all_chunks"] is True
    assert contract["standalone_detector_default"] is False


def test_device_selection_and_async_contracts(module):
    selection = module.device_selection_contract()
    assert selection["schema"] == "camera_audio_device_selection_contract_v1"
    assert selection["camera"]["env"] == "CAMERA_INTERFACE_CAMERA_INDEX"
    assert selection["camera"]["live_validation_required"] is True
    assert selection["audio"]["env_order"] == ["CAMERA_INTERFACE_AUDIO_DEVICE_INDEX", "AUDIO_INTERFACE_DEVICE_INDEX"]
    assert selection["audio"]["configured_index_used_only_when_candidate_visible"] is True
    assert selection["audio"]["requires_recordable_stream_for_live_test"] is True

    async_contract = module.audio_async_contract()
    assert async_contract["schema"] == "camera_audio_async_contract_v1"
    assert async_contract["background_probe"]["keeps_current_stream_connected"] is True
    assert async_contract["watchdog"]["enabled_when_motion_overlay_on"] is True
    assert async_contract["queues"]["callback_must_not_block"] is True
    assert async_contract["queues"]["drop_counters_required"] is True
    assert async_contract["bounded_live_test_required_after_audio_changes"] is True

    queue_contract = module.audio_recording_queue_contract()
    assert queue_contract["schema"] == "camera_audio_recording_queue_contract_v1"
    assert queue_contract["record_queue_limit"] == module.AUDIO_RECORD_QUEUE_LIMIT
    assert queue_contract["stop_uses_queue_drain"] is True
    assert "flush_complete" in queue_contract["stop_summary_fields"]


def test_auto_analyze_schedule_contract(module):
    contract = module.auto_analyze_schedule_contract()
    assert contract["runner"] == "analyzer/run_realtime_pipeline.py"
    assert contract["interval_env"] == "CAMERA_INTERFACE_ANALYZE_INTERVAL_SECONDS"
    assert contract["default_interval_seconds"] == 300.0
    assert contract["minimum_interval_seconds"] == 300.0
    assert module.DEFAULT_AUTO_ANALYZE_INTERVAL_SECONDS == 300.0
    assert contract["default_timeout_seconds"] == 120.0
    assert contract["shutdown_force_run"] is True


def test_dependency_readiness_report(module):
    report = module.dependency_readiness_report()
    assert report["schema"] == "camera_interface_dependency_readiness_v1"
    assert report["fallbacks_are_reduced_functionality"] is True
    assert report["camera"]["opencv_available"] == (module.cv2 is not None)
    assert report["motion"]["tracker_class_available"] == (module.MotionTrackerFeature is not None)
    assert report["audio"]["sounddevice_available"] == (module.sd is not None)
    assert report["gpu"]["default_gpu_assist_enabled"] is False
    assert report["gpu"]["default_person_detector_enabled"] is False
    assert report["gpu"]["default_v2_2_onnx_enabled"] is False
    assert report["gpu"]["requires_gpu_doctor_for_gpu_claim"] is True


def test_local_import_contract(module):
    workspace = module.ROOT_DIR.parent
    checked_files = [
        module.APP_DIR / "desktop_camera_app.py",
        module.APP_DIR / "verify_live_camera_audio.py",
        workspace / "Audio" / "Mike inputer" / "desktop_mike_app.py",
        workspace / "Camera" / "motion analyzer" / "verify_motion_analyzer.py",
        workspace / "analyzer" / "verify_motion_analysis.py",
        workspace / "Camera" / "motion detector" / "verify_gpu_assist.py",
    ]
    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        assert "sys.path.insert" not in text, str(path)


def test_scheduled_analyzer_cycle(module):
    app = module.CameraInputApp.__new__(module.CameraInputApp)
    app.closed = False
    app.auto_analyze_enabled = True
    app.auto_analyze_interval_ms = 100
    app.auto_analyze_timeout_seconds = 60
    app.analyzer_running = False
    app.analyzer_last_ok = None
    app.analyzer_last_message = ""
    app.analyzer_last_finished_at = None
    app.profile_last_status = module.read_motion_profile_status()
    app.profile_summary = FakeLabel()
    app.root = FakeRoot()

    app.schedule_auto_analyzer()
    assert app.root.scheduled, "auto analyzer was not scheduled"
    delay, callback = app.root.scheduled.pop(0)
    assert delay == 100
    callback()

    deadline = time.monotonic() + 90
    while app.analyzer_running and time.monotonic() < deadline:
        time.sleep(0.05)

    assert not app.analyzer_running, "auto analyzer did not finish"
    assert app.analyzer_last_ok is True, app.analyzer_last_message


def test_audio_accumulates_when_motion_overlay_is_checked(module):
    app = module.CameraInputApp.__new__(module.CameraInputApp)
    app.audio_detector_queue = module.queue.Queue()
    app.audio_level_queue = module.queue.Queue()
    app.audio_record_lock = module.threading.Lock()
    app.audio_recording = False
    app.audio_auto_recording = False
    app.audio_record_queue = module.queue.Queue(maxsize=module.AUDIO_RECORD_QUEUE_LIMIT)
    app.audio_record_stop_event = module.threading.Event()
    app.audio_record_writer_thread = None
    app.audio_record_path = None
    app.audio_record_started_at = None
    app.audio_record_chunk_count = 0
    app.audio_record_bytes_count = 0
    app.audio_record_dropped_chunks = 0
    app.audio_record_error = ""
    app.last_audio_record_summary = None
    app.audio_detector = FakeAudioDetector()
    app.audio_settings = None
    app.audio_enabled = False
    app.motion_enabled = FakeVar(False)
    app.audio_summary = FakeLabel()
    app.audio_record_button = FakeLabel()
    app.audio_stream = object()
    app.closed = False
    app.root = FakeRoot()
    app.audio_watchdog_scheduled = False
    app.audio_last_callback_at = None
    app.audio_last_force_reconnect_at = 0.0
    app.audio_force_reconnect_attempts = 0
    app.audio_sample_rate = 16000
    app.audio_channels = 1
    app.audio_last_state = ""
    app.audio_last_score = ""
    app.audio_level = 0.0
    app.audio_peak = 0.0
    app.audio_waveform = []
    app.audio_level_dropped_chunks = 0
    app.audio_detector_dropped_chunks = 0
    app.motion_vectors_saved_count = 0
    raw = (6000).to_bytes(2, "little", signed=True) * 64
    temp_dir = tempfile.TemporaryDirectory()
    old_audio_data_dir = module.AUDIO_DATA_DIR
    module.AUDIO_DATA_DIR = Path(temp_dir.name)

    app.audio_callback(FakeInputData(raw), None, None, None)
    assert app.audio_detector_queue.empty(), "audio vectors queued while motion overlay was off"

    app.motion_tracker = FakeMotionTracker()
    app.motion_enabled.set(True)
    app.sync_audio_with_motion_overlay()
    assert app.audio_detector.reset_context["collection_mode"] == "motion_overlay"
    assert app.audio_detector.reset_context["motion_session_id"] == "motion-test"
    assert app.audio_detector.reset_context["record_all_chunks"] is True
    assert app.audio_recording is True
    assert app.audio_auto_recording is True
    assert app.audio_record_button.cget("text") == "음성 WAV 자동 저장"
    assert app.audio_watchdog_scheduled is True

    app.audio_callback(FakeInputData(raw), None, None, None)
    assert not app.audio_detector_queue.empty(), "audio vectors were not queued while motion overlay was on"
    app.drain_audio_queues()
    assert app.audio_detector.process_count == 1
    assert app.audio_level > 0.0
    assert app.audio_peak > 0.0
    assert app.audio_waveform, "audio waveform visualization was not updated"

    app.update_motion_audio_capture_state(FakeOverlay())
    assert app.motion_vectors_saved_count == 1
    target = app.stop_audio_recording()
    assert target is not None and target.exists(), "streaming WAV recording was not written"
    with wave.open(str(target), "rb") as wav_file:
        assert wav_file.getnframes() > 0, "streaming WAV recording has no frames"
    assert app.last_audio_record_summary["flush_complete"] is True
    assert app.last_audio_record_summary["queue_remaining"] == 0
    assert app.last_audio_record_summary["writer_alive_after_join"] is False
    assert app.last_audio_record_summary["wav_frames"] >= app.last_audio_record_summary["expected_frames"]
    module.AUDIO_DATA_DIR = old_audio_data_dir
    temp_dir.cleanup()


def test_overlay_checkbox_records_without_motion_tracker(module):
    app = module.CameraInputApp.__new__(module.CameraInputApp)
    app.audio_detector_queue = module.queue.Queue()
    app.audio_level_queue = module.queue.Queue()
    app.audio_record_lock = module.threading.Lock()
    app.audio_recording = False
    app.audio_auto_recording = False
    app.audio_record_queue = module.queue.Queue(maxsize=module.AUDIO_RECORD_QUEUE_LIMIT)
    app.audio_record_stop_event = module.threading.Event()
    app.audio_record_writer_thread = None
    app.audio_record_path = None
    app.audio_record_started_at = None
    app.audio_record_chunk_count = 0
    app.audio_record_bytes_count = 0
    app.audio_record_dropped_chunks = 0
    app.audio_record_error = ""
    app.last_audio_record_summary = None
    app.audio_detector = None
    app.audio_settings = None
    app.audio_enabled = False
    app.motion_enabled = FakeVar(True)
    app.motion_tracker = None
    app.audio_summary = FakeLabel()
    app.audio_record_button = FakeLabel()
    app.audio_stream = object()
    app.closed = False
    app.root = FakeRoot()
    app.audio_watchdog_scheduled = False
    app.audio_last_callback_at = None
    app.audio_last_force_reconnect_at = 0.0
    app.audio_force_reconnect_attempts = 0
    app.audio_sample_rate = 16000
    app.audio_channels = 1
    app.audio_last_state = ""
    app.audio_last_score = ""
    app.audio_level = 0.0
    app.audio_peak = 0.0
    app.audio_waveform = []
    app.audio_level_dropped_chunks = 0
    app.audio_detector_dropped_chunks = 0
    raw = (5000).to_bytes(2, "little", signed=True) * 128
    temp_dir = tempfile.TemporaryDirectory()
    old_audio_data_dir = module.AUDIO_DATA_DIR
    module.AUDIO_DATA_DIR = Path(temp_dir.name)
    try:
        app.sync_audio_with_motion_overlay()
        assert app.audio_recording is True
        assert app.audio_auto_recording is True
        assert app.audio_record_button.cget("text") == "음성 WAV 자동 저장"
        app.audio_callback(FakeInputData(raw), None, None, None)
        target = app.stop_audio_recording()
        assert target is not None and target.exists(), "overlay checkbox recording did not create a WAV"
        with wave.open(str(target), "rb") as wav_file:
            assert wav_file.getnframes() > 0, "overlay checkbox WAV has no frames"
        assert app.last_audio_record_summary["flush_complete"] is True
    finally:
        module.AUDIO_DATA_DIR = old_audio_data_dir
        temp_dir.cleanup()

def test_start_audio_keeps_callback_timestamp(module):
    raw = (4000).to_bytes(2, "little", signed=True) * 64
    old_sd = module.sd
    try:
        module.sd = FakeSoundDevice(raw)
        app = module.CameraInputApp.__new__(module.CameraInputApp)
        app.audio_stream = None
        app.audio_enabled = True
        app.audio_devices = [(6, "6 | Test Microphone | inputs 1")]
        app.current_audio_device = FakeVar("6 | Test Microphone | inputs 1")
        app.audio_summary = FakeLabel()
        app.audio_sample_rate = 16000
        app.audio_channels = 1
        app.audio_block_size = 1024
        app.audio_level_queue = module.queue.Queue()
        app.audio_detector_queue = module.queue.Queue()
        app.audio_record_lock = module.threading.Lock()
        app.audio_recording = False
        app.audio_record_queue = module.queue.Queue(maxsize=module.AUDIO_RECORD_QUEUE_LIMIT)
        app.audio_record_stop_event = module.threading.Event()
        app.audio_record_writer_thread = None
        app.audio_record_path = None
        app.audio_record_started_at = None
        app.audio_record_chunk_count = 0
        app.audio_record_bytes_count = 0
        app.audio_record_dropped_chunks = 0
        app.audio_record_error = ""
        app.audio_detector = None
        app.motion_enabled = FakeVar(False)
        app.motion_tracker = None
        app.audio_level_dropped_chunks = 0
        app.audio_detector_dropped_chunks = 0
        app.audio_last_callback_at = None

        assert app.start_audio() is True
        assert app.audio_last_callback_at is not None
        assert not app.audio_level_queue.empty(), "audio callback did not produce a level update"
    finally:
        module.sd = old_sd


def test_audio_refresh_prefers_builtin_and_adds_external_signal(module):
    old_list_audio_input_devices = module.list_audio_input_devices
    try:
        builtin = "6 | Microphone Array | inputs 2 | MME"
        external = "23 | USB Microphone | inputs 1 | MME"
        devices = [(6, builtin), (23, external)]
        module.list_audio_input_devices = lambda **_kwargs: devices

        app = module.CameraInputApp.__new__(module.CameraInputApp)
        app.audio_enabled = True
        app.audio_stream = object()
        app.audio_devices = []
        app.audio_scan_candidates = []
        app.external_microphone_probe_running = False
        app.external_microphone_probe_scheduled = False
        app.last_audio_device_selection = module.audio_device_selection_snapshot([], None)
        app.current_audio_device = FakeVar("")
        app.audio_select = FakeCombo()
        app.audio_summary = FakeLabel()
        app.audio_sample_rate = 16000
        app.audio_channels = 1
        app.audio_block_size = 1024
        app.closed = False
        app.root = FakeRoot()

        refreshed = app.refresh_audio_devices()
        assert refreshed == [(6, builtin)]
        assert app.current_audio_device.get() == builtin
        assert app.audio_select.values == [builtin]
        assert app.last_audio_device_selection["selected_index"] == 6
        assert app.last_audio_device_selection["selected_label"] == builtin
        assert app.last_audio_device_selection["selection_basis"] == "filtered_candidate"

        added = app.finish_external_microphone_probe(
            [{"index": 23, "label": external, "level": 1.25, "peak": 3.5, "status": "ok"}]
        )
        assert added and added[0]["index"] == 23
        assert app.audio_devices == [(6, builtin), (23, external)]
        assert app.audio_select.values == [builtin, external]
    finally:
        module.list_audio_input_devices = old_list_audio_input_devices

def test_audio_waveform_points(module):
    silence = (0).to_bytes(2, "little", signed=True) * 16
    assert module.pcm16_waveform_points(silence, point_count=4) == [0.0, 0.0, 0.0, 0.0]

    high = (12000).to_bytes(2, "little", signed=True)
    low = (-12000).to_bytes(2, "little", signed=True)
    waveform = module.pcm16_waveform_points((high + low) * 8, point_count=8)
    assert len(waveform) == 8
    assert all(-1.0 <= point <= 1.0 for point in waveform)
    assert max(abs(point) for point in waveform) > 0.30, "waveform lost alternating voice peaks"


def test_profile_reload_resyncs_audio_context(module):
    app = module.CameraInputApp.__new__(module.CameraInputApp)
    app.default_motion_settings = module.MotionSettings()
    app.sensitivity = FakeVar(0)
    app.min_area = FakeVar(0)
    app.region_min_pixels = FakeVar(0)
    app.motion_tracker = FakeMotionTracker()
    app.audio_detector = FakeAudioDetector()
    app.audio_detector_queue = module.queue.Queue()
    app.audio_stream = object()
    app.audio_summary = FakeLabel()
    app.audio_record_button = FakeLabel()
    app.audio_record_lock = module.threading.Lock()
    app.audio_recording = False
    app.audio_auto_recording = False
    app.audio_record_queue = module.queue.Queue(maxsize=module.AUDIO_RECORD_QUEUE_LIMIT)
    app.audio_record_stop_event = module.threading.Event()
    app.audio_record_writer_thread = None
    app.audio_record_path = None
    app.audio_record_started_at = None
    app.audio_record_chunk_count = 0
    app.audio_record_bytes_count = 0
    app.audio_record_dropped_chunks = 0
    app.audio_record_error = ""
    app.last_audio_record_summary = None
    app.audio_record_started_at = None
    app.audio_enabled = False
    app.closed = False
    app.root = FakeRoot()
    app.audio_watchdog_scheduled = False
    app.audio_last_callback_at = None
    app.audio_last_force_reconnect_at = 0.0
    app.audio_force_reconnect_attempts = 0
    app.audio_sample_rate = 16000
    app.audio_channels = 1
    app.motion_enabled = FakeVar(True)
    temp_dir = tempfile.TemporaryDirectory()
    old_audio_data_dir = module.AUDIO_DATA_DIR
    module.AUDIO_DATA_DIR = Path(temp_dir.name)

    app.apply_motion_settings(module.MotionSettings(), reset_tracker=True)
    app.sync_audio_with_motion_overlay()
    assert app.audio_detector.reset_context["motion_session_id"] == "motion-reset"
    if app.audio_recording:
        app.stop_audio_recording()
    module.AUDIO_DATA_DIR = old_audio_data_dir
    temp_dir.cleanup()


def run_fast_verification():
    module = load_app_module()
    test_camera_audio_capture_contract(module)
    test_device_selection_and_async_contracts(module)
    test_auto_analyze_schedule_contract(module)
    test_dependency_readiness_report(module)
    test_local_import_contract(module)
    test_profile_decisions(module)
    test_audio_waveform_points(module)
    test_overlay_checkbox_records_without_motion_tracker(module)
    test_start_audio_keeps_callback_timestamp(module)
    test_audio_refresh_prefers_builtin_and_adds_external_signal(module)
    test_scheduled_analyzer_cycle(module)
    test_audio_accumulates_when_motion_overlay_is_checked(module)
    test_profile_reload_resyncs_audio_context(module)
    status = module.read_motion_profile_status()
    print(f"PROFILE_AUTOMATION_VERIFICATION_PASSED status={status['status']} records={status['record_count']}")


def run_live_tk(seconds):
    import tkinter as tk

    module = load_app_module()
    root = tk.Tk()
    app = module.CameraInputApp(root)
    deadline = time.monotonic() + seconds
    seen = []

    def poll_status():
        try:
            text = app.profile_summary.cget("text")
        except tk.TclError:
            return
        if text and (not seen or seen[-1] != text):
            seen.append(text)
        if time.monotonic() < deadline:
            root.after(500, poll_status)

    def finish():
        try:
            app.close()
        except tk.TclError:
            pass

    root.after(500, poll_status)
    root.after(int(seconds * 1000), finish)
    root.mainloop()

    if app.analyzer_last_ok is not True:
        raise AssertionError(
            f"live Tk session did not finish analyzer successfully: "
            f"last_ok={app.analyzer_last_ok} message={app.analyzer_last_message!r} seen={seen}"
        )
    print(
        f"PROFILE_AUTOMATION_LIVE_TK_PASSED "
        f"seconds={seconds:g} analyzer='{app.analyzer_last_message}' last='{seen[-1]}'"
    )


def main():
    parser = argparse.ArgumentParser(description="Verify camera profile automation.")
    parser.add_argument("--live-tk-seconds", type=float, default=0.0)
    args = parser.parse_args()
    if args.live_tk_seconds > 0:
        run_live_tk(args.live_tk_seconds)
    else:
        run_fast_verification()


if __name__ == "__main__":
    main()
