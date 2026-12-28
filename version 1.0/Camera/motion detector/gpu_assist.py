import os
from dataclasses import asdict, dataclass
from pathlib import Path

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None
    np = None

try:
    import onnxruntime as ort
except ModuleNotFoundError:
    ort = None


DEFAULT_PERSON_MODEL_PATH = Path(__file__).resolve().parent / "models" / "person_detector.onnx"
PERSON_CLASS_ID = 0
PERSON_MODEL_SIZE = 640
COCO_CLASS_NAMES = [
    "person",
    "bicycle",
    "car",
    "motorcycle",
    "airplane",
    "bus",
    "train",
    "truck",
    "boat",
    "traffic_light",
    "fire_hydrant",
    "stop_sign",
    "parking_meter",
    "bench",
    "bird",
    "cat",
    "dog",
    "horse",
    "sheep",
    "cow",
    "elephant",
    "bear",
    "zebra",
    "giraffe",
    "backpack",
    "umbrella",
    "handbag",
    "tie",
    "suitcase",
    "frisbee",
    "skis",
    "snowboard",
    "sports_ball",
    "kite",
    "baseball_bat",
    "baseball_glove",
    "skateboard",
    "surfboard",
    "tennis_racket",
    "bottle",
    "wine_glass",
    "cup",
    "fork",
    "knife",
    "spoon",
    "bowl",
    "banana",
    "apple",
    "sandwich",
    "orange",
    "broccoli",
    "carrot",
    "hot_dog",
    "pizza",
    "donut",
    "cake",
    "chair",
    "couch",
    "potted_plant",
    "bed",
    "dining_table",
    "toilet",
    "tv",
    "laptop",
    "mouse",
    "remote",
    "keyboard",
    "cell_phone",
    "microwave",
    "oven",
    "toaster",
    "sink",
    "refrigerator",
    "book",
    "clock",
    "vase",
    "scissors",
    "teddy_bear",
    "hair_drier",
    "toothbrush",
]


@dataclass(frozen=True)
class GpuAssistStatus:
    requested: bool
    available: bool
    active_provider: str
    provider_priority: list[str]
    frame_prepare: str
    person_detector: str
    object_detector: str
    reason: str
    directml_available: bool
    directml_model_ready: bool
    cpu_onnx_model_ready: bool
    object_model_ready: bool
    cuda_available: bool
    cuda_device_count: int
    default_runtime_enabled: bool
    requires_explicit_enable: bool
    gpu_doctor_required_for_gpu_claim: bool


class GpuAssist:
    def __init__(self, person_model_path: Path | str | None = None):
        self.person_model_path = Path(
            person_model_path
            or os.environ.get("PERSON_DETECTOR_ONNX", DEFAULT_PERSON_MODEL_PATH)
        )
        self.cuda_device_count = detect_cuda_device_count()
        self.cuda_available = self.cuda_device_count > 0 and cuda_upload_ready()
        self.directml_available = directml_provider_available()
        self.object_session, self.object_session_source = self._load_object_session()
        self.directml_session = self.object_session if self.object_session_source == "directml_onnx" else None
        self.directml_model_ready = self.object_session_source == "directml_onnx"
        self.cpu_onnx_model_ready = self.object_session_source == "cpu_onnx"
        self.object_model_ready = self.object_session is not None
        self.active_provider = self._select_active_provider()
        self.available = self.active_provider != "cpu"
        self.reason = self._explain_status()

    def status(self, *, requested: bool = True) -> dict[str, object]:
        return asdict(
            GpuAssistStatus(
                requested=bool(requested),
                available=bool(requested and self.available),
                active_provider=self.active_provider if requested else "cpu",
                provider_priority=["directml_onnx", "cuda_opencv", "cpu_opencv"],
                frame_prepare=self.frame_prepare_source(requested=requested),
                person_detector=self.person_detector_source(requested=requested),
                object_detector=self.object_detector_source(requested=requested),
                reason=self.reason if requested else "gpu_assist_disabled",
                directml_available=bool(self.directml_available),
                directml_model_ready=bool(self.directml_model_ready),
                cpu_onnx_model_ready=bool(self.cpu_onnx_model_ready),
                object_model_ready=bool(self.object_model_ready),
                cuda_available=bool(self.cuda_available),
                cuda_device_count=int(self.cuda_device_count),
                default_runtime_enabled=False,
                requires_explicit_enable=True,
                gpu_doctor_required_for_gpu_claim=True,
            )
        )

    def prepare_gray(self, frame, process_size: tuple[int, int], *, enabled: bool):
        if enabled and self.cuda_available:
            try:
                gpu_frame = cv2.cuda_GpuMat()
                gpu_frame.upload(frame)
                gpu_small = cv2.cuda.resize(gpu_frame, process_size, interpolation=cv2.INTER_AREA)
                gpu_gray = cv2.cuda.cvtColor(gpu_small, cv2.COLOR_BGR2GRAY)
                return gpu_gray.download(), "cuda_opencv"
            except (AttributeError, cv2.error):
                pass

        small = cv2.resize(frame, process_size, interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), "cpu_opencv"

    def detect_people(self, frame, process_size: tuple[int, int], *, enabled: bool, min_confidence: float):
        if enabled and self.object_model_ready:
            detections = [
                detection
                for detection in self._detect_objects_onnx(frame, process_size, min_confidence=min_confidence)
                if detection.get("class_id") == PERSON_CLASS_ID
            ]
            if detections:
                return detections, self.object_session_source

        if enabled and self.cuda_hog_ready():
            detections = self._detect_people_cuda_hog(frame, process_size, min_confidence=min_confidence)
            if detections:
                return detections, "cuda_hog"

        if enabled and not self.object_model_ready:
            return [], self.object_detector_source(requested=True)
        return [], "cpu_hog"

    def detect_objects(self, frame, process_size: tuple[int, int], *, enabled: bool, min_confidence: float):
        if enabled and self.object_model_ready:
            detections = self._detect_objects_onnx(frame, process_size, min_confidence=min_confidence)
            if detections:
                return detections, self.object_session_source
        if enabled:
            return [], self.object_detector_source(requested=True)
        return [], "not_available"

    def cuda_hog_ready(self) -> bool:
        return bool(
            self.cuda_available
            and cv2 is not None
            and hasattr(cv2, "cuda_HOG")
            and hasattr(cv2.cuda_HOG, "create")
        )

    def frame_prepare_source(self, *, requested: bool) -> str:
        if requested and self.cuda_available:
            return "cuda_opencv"
        return "cpu_opencv"

    def person_detector_source(self, *, requested: bool) -> str:
        if not requested:
            return "cpu_hog"
        if self.object_model_ready:
            return self.object_session_source
        if self.cuda_hog_ready():
            return "cuda_hog"
        if self.directml_available:
            return "directml_model_missing"
        return "cpu_hog"

    def object_detector_source(self, *, requested: bool) -> str:
        if not requested:
            return "not_requested"
        if self.object_model_ready:
            return self.object_session_source
        if ort is None:
            return "onnxruntime_unavailable"
        if not self.person_model_path.exists():
            return "onnx_model_missing"
        return "onnx_session_unavailable"

    def _load_object_session(self):
        if ort is None or not self.person_model_path.exists():
            return None, "not_available"
        for source, providers in object_session_provider_attempts(self.directml_available):
            try:
                return (
                    ort.InferenceSession(
                        str(self.person_model_path),
                        providers=providers,
                    ),
                    source,
                )
            except Exception:
                continue
        return None, "not_available"

    def _select_active_provider(self) -> str:
        if self.directml_available:
            return "directml_onnx"
        if self.cuda_available:
            return "cuda_opencv"
        return "cpu"

    def _explain_status(self) -> str:
        if self.directml_model_ready:
            return "directml_model_ready"
        if self.cpu_onnx_model_ready:
            return "cpu_onnx_model_ready"
        if self.directml_available:
            return "directml_available_model_missing"
        if self.cuda_available:
            return "cuda_opencv_ready"
        if ort is None:
            return "onnxruntime_directml_unavailable"
        if self.cuda_device_count <= 0:
            return "no_gpu_provider_ready"
        return "gpu_provider_unavailable"

    def _detect_objects_onnx(self, frame, process_size: tuple[int, int], *, min_confidence: float):
        try:
            input_name = self.object_session.get_inputs()[0].name
            blob, ratio, pad_x, pad_y = make_yolo_blob(frame)
            outputs = self.object_session.run(None, {input_name: blob})
            return parse_yolo_object_detections(
                outputs,
                frame.shape,
                process_size,
                ratio=ratio,
                pad_x=pad_x,
                pad_y=pad_y,
                min_confidence=min_confidence,
            )
        except Exception:
            return []

    def _detect_people_cuda_hog(self, frame, process_size: tuple[int, int], *, min_confidence: float):
        try:
            resized, scale_x, scale_y = resize_for_detector(frame)
            gpu_frame = cv2.cuda_GpuMat()
            gpu_frame.upload(resized)
            hog = cv2.cuda_HOG.create()
            descriptors = hog.getDefaultPeopleDetector()
            hog.setSVMDetector(descriptors)
            rects = hog.detectMultiScale(gpu_frame)
            detections = []
            for rect in normalize_cuda_rects(rects):
                x, y, width, height = rect
                process_bounds = (
                    int((x / scale_x) * (process_size[0] / frame.shape[1])),
                    int((y / scale_y) * (process_size[1] / frame.shape[0])),
                    int((width / scale_x) * (process_size[0] / frame.shape[1])),
                    int((height / scale_y) * (process_size[1] / frame.shape[0])),
                )
                confidence = 0.5
                if confidence >= min_confidence:
                    detections.append(
                        {
                            "source": "cuda_hog",
                            "confidence": confidence,
                            "overlap": 0.0,
                            "bounds": bounds_to_dict(process_bounds),
                        }
                    )
            return detections
        except (AttributeError, cv2.error, TypeError):
            return []


def directml_provider_available() -> bool:
    if ort is None:
        return False
    try:
        return "DmlExecutionProvider" in ort.get_available_providers()
    except Exception:
        return False


def object_session_provider_attempts(directml_available: bool) -> list[tuple[str, list[str]]]:
    attempts = []
    if directml_available:
        attempts.append(("directml_onnx", ["DmlExecutionProvider", "CPUExecutionProvider"]))
    attempts.append(("cpu_onnx", ["CPUExecutionProvider"]))
    return attempts


def detect_cuda_device_count() -> int:
    if cv2 is None or not hasattr(cv2, "cuda"):
        return 0
    try:
        return int(cv2.cuda.getCudaEnabledDeviceCount())
    except cv2.error:
        return 0


def cuda_upload_ready() -> bool:
    if cv2 is None or np is None or not hasattr(cv2, "cuda_GpuMat"):
        return False
    try:
        probe = np.zeros((2, 2, 3), dtype=np.uint8)
        gpu_probe = cv2.cuda_GpuMat()
        gpu_probe.upload(probe)
        _ = gpu_probe.download()
        return True
    except cv2.error:
        return False


def make_yolo_blob(frame):
    height, width = frame.shape[:2]
    ratio = min(PERSON_MODEL_SIZE / width, PERSON_MODEL_SIZE / height)
    resized_width = int(round(width * ratio))
    resized_height = int(round(height * ratio))
    pad_x = (PERSON_MODEL_SIZE - resized_width) // 2
    pad_y = (PERSON_MODEL_SIZE - resized_height) // 2

    resized = cv2.resize(frame, (resized_width, resized_height), interpolation=cv2.INTER_AREA)
    canvas = np.full((PERSON_MODEL_SIZE, PERSON_MODEL_SIZE, 3), 114, dtype=np.uint8)
    canvas[pad_y:pad_y + resized_height, pad_x:pad_x + resized_width] = resized
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    blob = rgb.astype(np.float32) / 255.0
    blob = np.transpose(blob, (2, 0, 1))[None, :, :, :]
    return blob, ratio, pad_x, pad_y


def parse_yolo_object_detections(outputs, frame_shape, process_size, *, ratio, pad_x, pad_y, min_confidence):
    if not outputs:
        return []
    output = np.asarray(outputs[0])
    if output.ndim == 3:
        output = output[0]
    if output.ndim != 2:
        return []
    if output.shape[0] in (84, 85):
        output = output.T

    frame_height, frame_width = frame_shape[:2]
    detections = []
    for row in output:
        if row.size < 6:
            continue
        x_center, y_center, width, height = [float(value) for value in row[:4]]
        if row.size >= 85:
            objectness = float(row[4])
            class_scores = row[5:]
            class_id = int(np.argmax(class_scores))
            confidence = objectness * float(class_scores[class_id])
        else:
            class_scores = row[4:]
            class_id = int(np.argmax(class_scores))
            confidence = float(class_scores[class_id])
        if confidence < min_confidence:
            continue
        class_name = COCO_CLASS_NAMES[class_id] if 0 <= class_id < len(COCO_CLASS_NAMES) else f"class_{class_id}"

        left = ((x_center - width / 2) - pad_x) / ratio
        top = ((y_center - height / 2) - pad_y) / ratio
        right = ((x_center + width / 2) - pad_x) / ratio
        bottom = ((y_center + height / 2) - pad_y) / ratio
        left = max(0.0, min(float(frame_width), left))
        top = max(0.0, min(float(frame_height), top))
        right = max(0.0, min(float(frame_width), right))
        bottom = max(0.0, min(float(frame_height), bottom))
        if right <= left or bottom <= top:
            continue

        process_bounds = (
            int(left * (process_size[0] / frame_width)),
            int(top * (process_size[1] / frame_height)),
            int((right - left) * (process_size[0] / frame_width)),
            int((bottom - top) * (process_size[1] / frame_height)),
        )
        detections.append(
            {
                "source": "directml_onnx",
                "class_id": int(class_id),
                "class_name": class_name,
                "confidence": round(confidence, 6),
                "overlap": 0.0,
                "bounds": bounds_to_dict(process_bounds),
            }
        )
    return detections[:32]


def resize_for_detector(frame):
    height, width = frame.shape[:2]
    target_width = min(640, max(320, width))
    scale = target_width / width
    target_height = max(1, int(height * scale))
    resized = cv2.resize(frame, (target_width, target_height), interpolation=cv2.INTER_AREA)
    return resized, scale, scale


def normalize_cuda_rects(rects):
    if rects is None:
        return []
    if isinstance(rects, tuple):
        rects = rects[0]
    if rects is None:
        return []
    return [tuple(int(value) for value in rect[:4]) for rect in rects]


def bounds_to_dict(bounds: tuple[int, int, int, int]) -> dict[str, int]:
    x, y, width, height = bounds
    return {"x": int(x), "y": int(y), "width": int(width), "height": int(height)}
