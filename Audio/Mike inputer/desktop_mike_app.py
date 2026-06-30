import datetime as _datetime
import importlib.util
import json
import math
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import wave
from array import array
from pathlib import Path
from tkinter import messagebox, ttk

try:
    import sounddevice as sd
    SOUNDDEVICE_IMPORT_ERROR = ""
except Exception as exc:
    sd = None
    SOUNDDEVICE_IMPORT_ERROR = str(exc)


APP_DIR = Path(__file__).resolve().parent
AUDIO_ROOT = APP_DIR.parent
WORKSPACE_ROOT = AUDIO_ROOT.parent
CAMERA_ROOT = WORKSPACE_ROOT / "Camera"
ROOT_LAUNCHER = WORKSPACE_ROOT / "CameraInterface.cmd"
AUDIO_DATA_DIR = WORKSPACE_ROOT / "data" / "rowData"
AUDIO_DETECTOR_DIR = AUDIO_ROOT / "audio detector"


def load_local_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name}: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


microphone_devices_module = load_local_module("microphone_devices", APP_DIR / "microphone_devices.py")
list_microphone_input_devices = microphone_devices_module.list_microphone_input_devices

try:
    load_local_module("audio_core", AUDIO_DETECTOR_DIR / "audio_core.py")
    audio_detector_module = load_local_module("audio_detector_feature", AUDIO_DETECTOR_DIR / "audio_detector_feature.py")
    AudioDetectorFeature = audio_detector_module.AudioDetectorFeature
    AudioSettings = audio_detector_module.AudioSettings
    audio_settings_from_profile = audio_detector_module.audio_settings_from_profile
    audio_detector_ready = audio_detector_module.dependencies_ready
except (ImportError, RuntimeError):
    AudioDetectorFeature = None
    AudioSettings = None
    audio_settings_from_profile = None

    def audio_detector_ready():
        return False

DEFAULT_SAMPLE_RATE = 16000
DEFAULT_CHANNELS = 1
DEFAULT_BLOCK_SIZE = 1024
PCM16_WIDTH_BYTES = 2
LEVEL_QUEUE_LIMIT = 32
DETECTOR_QUEUE_LIMIT = 64
UI_REFRESH_MS = 50
MIKE_INPUTER_CAPTURE_CONTRACT = {
    "owner": "Audio/Mike inputer",
    "mode": "standalone_microphone",
    "recording_switch": "manual_record_button",
    "wav_output": "data/rowData",
    "detector_output": "data/camera-audio-pairs.jsonl",
    "detector_context": {
        "collection_mode": "standalone_microphone",
        "record_all_chunks": False,
        "enabled_by_env": "AUDIO_INTERFACE_DETECTOR_ENABLED",
    },
    "standalone_detector_default": False,
}


def mike_inputer_capture_contract():
    return json.loads(json.dumps(MIKE_INPUTER_CAPTURE_CONTRACT, ensure_ascii=True))


def get_int_env(name, default, *, minimum=None, maximum=None):
    raw_value = os.environ.get(name)
    if raw_value is None or raw_value == "":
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


def get_optional_int_env(name):
    raw_value = os.environ.get(name)
    if raw_value is None or raw_value == "":
        return None
    try:
        value = int(raw_value)
    except ValueError:
        return None
    return value if value >= 0 else None


def get_sample_rate():
    return get_int_env("AUDIO_INTERFACE_SAMPLE_RATE", DEFAULT_SAMPLE_RATE, minimum=8000, maximum=192000)


def get_channels():
    return get_int_env("AUDIO_INTERFACE_CHANNELS", DEFAULT_CHANNELS, minimum=1, maximum=2)


def get_block_size():
    return get_int_env("AUDIO_INTERFACE_BLOCK_SIZE", DEFAULT_BLOCK_SIZE, minimum=128, maximum=8192)


def get_device_index():
    return get_optional_int_env("AUDIO_INTERFACE_DEVICE_INDEX")


def get_detector_enabled():
    return get_bool_env("AUDIO_INTERFACE_DETECTOR_ENABLED", False)


def format_device_label(index, device):
    name = str(device.get("name", "Unknown microphone")).strip() or "Unknown microphone"
    channels = int(device.get("max_input_channels", 0) or 0)
    return f"{index} | {name} | inputs {channels}"


def parse_device_label(label):
    if label is None:
        return None
    first = str(label).split("|", 1)[0].strip()
    try:
        value = int(first)
    except ValueError:
        return None
    return value if value >= 0 else None


def list_input_devices(sounddevice_module=sd, *, sample_rate=None, channels=None, block_size=None, require_recordable=False):
    return list_microphone_input_devices(
        sounddevice_module,
        sample_rate=sample_rate or get_sample_rate(),
        channels=channels or get_channels(),
        block_size=block_size or get_block_size(),
        require_recordable=require_recordable,
    )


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


class MissingDependencyView:
    def __init__(self, root):
        self.root = root
        root.title("Mike Inputer")
        root.geometry("560x300")
        root.minsize(520, 280)

        frame = ttk.Frame(root, padding=24)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Mike Inputer", font=("Segoe UI", 20, "bold")).pack(anchor="w")
        ttk.Label(
            frame,
            text="데스크톱 마이크 앱을 실행하려면 sounddevice가 필요합니다.",
            padding=(0, 16, 0, 6),
        ).pack(anchor="w")
        ttk.Label(
            frame,
            text="CameraInterface.cmd install을 실행한 뒤 CameraInterface.cmd를 다시 실행하세요.",
            foreground="#555555",
        ).pack(anchor="w")

        ttk.Button(frame, text="의존성 설치 실행", command=self.install_dependencies).pack(anchor="w", pady=(22, 0))

    def install_dependencies(self):
        if not ROOT_LAUNCHER.exists():
            messagebox.showerror("설치 실패", "CameraInterface.cmd 파일을 찾을 수 없습니다.")
            return
        subprocess.Popen([str(ROOT_LAUNCHER), "install"], cwd=str(WORKSPACE_ROOT), shell=True)


class MikeInputerApp:
    def __init__(self, root):
        self.root = root
        self.stream = None
        self.device_items = []
        self.current_device = tk.StringVar()
        self.sample_rate = get_sample_rate()
        self.channels = get_channels()
        self.block_size = get_block_size()
        self.running = False
        self.recording = False
        self.closed = False
        self.level_queue = queue.Queue(maxsize=LEVEL_QUEUE_LIMIT)
        self.detector_queue = queue.Queue(maxsize=DETECTOR_QUEUE_LIMIT)
        self.detector_enabled = get_detector_enabled()
        self.audio_detector = (
            AudioDetectorFeature(audio_data_dir=AUDIO_DATA_DIR, paired_data_path=PAIR_DATA_PATH, session_context={"collection_mode": "standalone_mike"})
            if self.detector_enabled and audio_detector_ready()
            else None
        )
        self.audio_settings = audio_settings_from_profile() if audio_settings_from_profile else None
        self.record_lock = threading.Lock()
        self.record_chunks = []
        self.record_started_at = None
        self.last_level = 0.0
        self.last_peak = 0.0
        self.last_detection_state = (
            "audio detector ready"
            if self.audio_detector is not None
            else "standalone monitor only"
        )
        self.last_detection_score = ""
        self.last_status = ""

        root.title("Mike Inputer")
        root.geometry("760x460")
        root.minsize(680, 420)
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.build_ui()
        self.refresh_devices()
        self.start_mike()
        self.schedule_ui_refresh()

    def build_ui(self):
        main = ttk.Frame(self.root, padding=14)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        header = ttk.Frame(main)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="Mike Inputer", font=("Segoe UI", 18, "bold")).grid(row=0, column=0, sticky="w")
        self.status = ttk.Label(header, text="초기화 중", foreground="#555555")
        self.status.grid(row=1, column=0, sticky="w", pady=(4, 0))

        body = ttk.Frame(main)
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=0)

        meter_frame = ttk.Frame(body, padding=(0, 4, 18, 0))
        meter_frame.grid(row=0, column=0, sticky="nsew")
        meter_frame.columnconfigure(0, weight=1)

        self.level_canvas = tk.Canvas(meter_frame, bg="#07090b", height=180, highlightthickness=0)
        self.level_canvas.grid(row=0, column=0, sticky="ew")
        self.level_canvas.create_text(18, 18, text="Live level", fill="#f5f7fa", anchor="w", font=("Segoe UI", 12, "bold"))

        ttk.Label(meter_frame, text="Input level").grid(row=1, column=0, sticky="w", pady=(18, 4))
        self.level_bar = ttk.Progressbar(meter_frame, maximum=100, value=0)
        self.level_bar.grid(row=2, column=0, sticky="ew")
        self.level_text = ttk.Label(meter_frame, text="level 0.0% / peak 0.0%", foreground="#555555")
        self.level_text.grid(row=3, column=0, sticky="w", pady=(8, 0))

        controls = ttk.Frame(body, padding=(12, 0, 0, 0), width=280)
        controls.grid(row=0, column=1, sticky="ns")
        controls.grid_propagate(False)

        ttk.Label(controls, text="마이크").pack(anchor="w")
        self.device_select = ttk.Combobox(controls, state="readonly", textvariable=self.current_device)
        self.device_select.pack(fill="x", pady=(6, 14))
        self.device_select.bind("<<ComboboxSelected>>", lambda _event: self.start_mike())

        ttk.Button(controls, text="마이크 확인", command=self.refresh_devices).pack(fill="x", pady=(0, 8))
        ttk.Button(controls, text="다시 연결", command=self.start_mike).pack(fill="x", pady=(0, 8))
        ttk.Button(controls, text="끄기", command=self.stop_mike).pack(fill="x", pady=(0, 8))
        self.record_button = ttk.Button(controls, text="녹음 시작", command=self.toggle_recording)
        self.record_button.pack(fill="x", pady=(16, 8))

        self.device_summary = ttk.Label(controls, text="마이크 없음", foreground="#555555", wraplength=250)
        self.device_summary.pack(anchor="w", pady=(18, 0))
        self.record_summary = ttk.Label(controls, text="recording off", foreground="#555555", wraplength=250)
        self.record_summary.pack(anchor="w", pady=(8, 0))
        self.detector_summary = ttk.Label(controls, text=self.last_detection_state, foreground="#555555", wraplength=250)
        self.detector_summary.pack(anchor="w", pady=(8, 0))
        self.settings_summary = ttk.Label(
            controls,
            text=f"{self.sample_rate} Hz / {self.channels} ch / block {self.block_size}",
            foreground="#555555",
            wraplength=250,
        )
        self.settings_summary.pack(anchor="w", pady=(8, 0))

    def set_status(self, text):
        self.last_status = text
        self.status.configure(text=text)

    def refresh_devices(self):
        self.device_items = list_input_devices(
            sample_rate=self.sample_rate,
            channels=self.channels,
            block_size=self.block_size,
            require_recordable=False,
        )
        labels = [label for _index, label in self.device_items]
        self.device_select.configure(values=labels)

        env_index = get_device_index()
        selected = None
        if env_index is not None:
            selected = next((label for index, label in self.device_items if index == env_index), None)
        if selected is None and labels:
            selected = labels[0]
        if selected is not None:
            self.current_device.set(selected)
            self.device_summary.configure(text=f"{len(labels)} microphone candidate(s); stream open validates recording")
        else:
            self.current_device.set("")
            self.device_summary.configure(text="마이크 입력 장치를 찾을 수 없습니다.")
        return self.device_items

    def selected_device_index(self):
        env_index = get_device_index()
        label_index = parse_device_label(self.current_device.get())
        valid_indexes = {index for index, _label in self.device_items}
        if env_index is not None and env_index in valid_indexes:
            return env_index
        return label_index if label_index in valid_indexes else None

    def start_mike(self):
        self.stop_mike(clear_status=False)
        if not self.device_items:
            self.refresh_devices()

        device_index = self.selected_device_index()
        if device_index is None:
            self.set_status("마이크 입력 장치를 열 수 없습니다.")
            return

        try:
            self.stream = sd.InputStream(
                device=device_index,
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype="int16",
                blocksize=self.block_size,
                callback=self.audio_callback,
            )
            self.stream.start()
        except Exception as exc:
            self.stream = None
            self.set_status(f"마이크 {device_index}를 열 수 없습니다: {exc}")
            return

        self.running = True
        self.set_status(f"마이크 {device_index} 실행 중")
        self.device_summary.configure(text=f"마이크 {device_index} 연결됨")

    def stop_mike(self, clear_status=True):
        self.running = False
        if self.stream is not None:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            self.stream = None
        if clear_status:
            self.set_status("마이크 꺼짐")

    def audio_callback(self, indata, frames, time_info, status):
        raw = indata.copy().tobytes()
        level, peak = calculate_pcm16_level(raw)
        try:
            self.level_queue.put_nowait((level, peak, str(status) if status else ""))
        except queue.Full:
            pass
        if self.audio_detector is not None:
            try:
                self.detector_queue.put_nowait(raw)
            except queue.Full:
                pass

        with self.record_lock:
            if self.recording:
                self.record_chunks.append(raw)

    def schedule_ui_refresh(self):
        if self.closed:
            return
        self.drain_level_queue()
        self.drain_detector_queue()
        self.draw_level_meter()
        self.root.after(UI_REFRESH_MS, self.schedule_ui_refresh)

    def drain_level_queue(self):
        while True:
            try:
                level, peak, status = self.level_queue.get_nowait()
            except queue.Empty:
                break
            self.last_level = level
            self.last_peak = peak
            if status:
                self.set_status(f"마이크 상태: {status}")
        self.level_bar.configure(value=self.last_level)
        self.level_text.configure(text=f"level {self.last_level:.1f}% / peak {self.last_peak:.1f}%")

    def drain_detector_queue(self):
        if self.audio_detector is None:
            self.detector_summary.configure(text="standalone monitor only / set AUDIO_INTERFACE_DETECTOR_ENABLED=1")
            return
        processed = 0
        while processed < 8:
            try:
                raw = self.detector_queue.get_nowait()
            except queue.Empty:
                break
            detection = self.audio_detector.process_chunk(
                raw,
                sample_rate=self.sample_rate,
                channels=self.channels,
                settings=self.audio_settings,
            )
            self.last_detection_state = detection.state_text
            self.last_detection_score = detection.score_text
            processed += 1
        self.detector_summary.configure(text=f"{self.last_detection_state} / {self.last_detection_score}")

    def draw_level_meter(self):
        width = max(300, self.level_canvas.winfo_width())
        height = max(120, self.level_canvas.winfo_height())
        padding = 18
        meter_width = width - padding * 2
        meter_height = 52
        meter_y = height // 2 - meter_height // 2
        fill_width = meter_width * (self.last_level / 100.0)
        peak_x = padding + meter_width * (self.last_peak / 100.0)

        self.level_canvas.delete("meter")
        self.level_canvas.create_rectangle(
            padding,
            meter_y,
            padding + meter_width,
            meter_y + meter_height,
            outline="#334155",
            fill="#111827",
            tags="meter",
        )
        self.level_canvas.create_rectangle(
            padding,
            meter_y,
            padding + fill_width,
            meter_y + meter_height,
            outline="",
            fill="#22c55e",
            tags="meter",
        )
        self.level_canvas.create_line(peak_x, meter_y - 10, peak_x, meter_y + meter_height + 10, fill="#f59e0b", width=2, tags="meter")
        self.level_canvas.create_text(
            padding,
            meter_y + meter_height + 24,
            text="recording" if self.recording else "monitoring",
            fill="#e5e7eb",
            anchor="w",
            font=("Segoe UI", 10),
            tags="meter",
        )

    def toggle_recording(self):
        if self.recording:
            self.stop_recording()
        else:
            self.start_recording()

    def start_recording(self):
        if not self.running or self.stream is None:
            self.start_mike()
        if self.stream is None:
            messagebox.showwarning("녹음 불가", "열려 있는 마이크 입력이 없습니다.")
            return
        with self.record_lock:
            self.record_chunks = []
            self.record_started_at = _datetime.datetime.now()
            self.recording = True
        self.record_button.configure(text="녹음 저장")
        self.record_summary.configure(text="recording on")
        self.set_status("녹음 중")

    def stop_recording(self):
        with self.record_lock:
            chunks = list(self.record_chunks)
            self.record_chunks = []
            self.recording = False
            started_at = self.record_started_at or _datetime.datetime.now()
            self.record_started_at = None

        self.record_button.configure(text="녹음 시작")
        if not chunks:
            self.record_summary.configure(text="recording off / no audio")
            self.set_status("저장할 오디오가 없습니다.")
            return None

        stamp = started_at.strftime("%Y%m%d-%H%M%S")
        target = AUDIO_DATA_DIR / f"mike-recording-{stamp}.wav"
        write_wav_recording(target, chunks, sample_rate=self.sample_rate, channels=self.channels)
        self.record_summary.configure(text=f"saved {target.name}")
        self.set_status(f"저장됨: {target.name}")
        return target

    def close(self):
        self.closed = True
        if self.recording:
            self.stop_recording()
        self.stop_mike(clear_status=False)
        self.root.destroy()


def main():
    root = tk.Tk()
    if sd is None:
        MissingDependencyView(root)
    else:
        MikeInputerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()

