import datetime as _datetime
import importlib.util
import json
import math
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

from motion_core import analyze_motion, blend_frames


PROCESS_SIZE = (320, 180)
DEFAULT_BACKGROUND_BLEND = 0.08
DEFAULT_TRACK_SESSION_MAX_BYTES = 64 * 1024 * 1024
TRACK_HISTORY_LIMIT = 24
TRACK_MISS_LIMIT = 5
TRACK_ASSIGN_DISTANCE = 42
TRACK_COLORS = ["#ffd166", "#58d19b", "#4dabf7", "#ff6b6b", "#c77dff", "#f783ac", "#69db7c", "#ffa94d"]
DEFAULT_MOTION_PROFILE_PATH = Path(__file__).resolve().parent / "motion_profile.json"
DEFAULT_MOTION_MODEL_PATH = Path(__file__).resolve().parent / "motion_model_weights.json"
DEFAULT_SAMPLE_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "SampleData"
DEFAULT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FACE_LANDMARKER_MODEL_PATH = DEFAULT_SAMPLE_DATA_DIR / "face_landmarker.task"
DEFAULT_RUNTIME_DETECTOR_TASK_PATH = Path(__file__).resolve().parents[2] / "data" / "runtimeTasks" / "camera-audio-detector-latest.task"
DEFAULT_FACE_DEBUG_CROP_DIR = DEFAULT_ROOT / "data" / "testData" / "faceDebugCrops"
_MOTION_MODEL_CACHE = {"path": None, "mtime": None, "model": None}
_FACE_CASCADE_CACHE = {}
_FACE_LANDMARKER_CACHE = {"key": None, "landmarker": None, "mp": None, "status": "not_loaded"}
FACE_CASCADE_NAMES = [
    "haarcascade_frontalface_default.xml",
    "haarcascade_frontalface_alt2.xml",
    "haarcascade_frontalface_alt.xml",
    "haarcascade_frontalface_alt_tree.xml",
    "haarcascade_profileface.xml",
]
EYE_CASCADE_NAMES = [
    "haarcascade_eye.xml",
    "haarcascade_eye_tree_eyeglasses.xml",
    "haarcascade_lefteye_2splits.xml",
    "haarcascade_righteye_2splits.xml",
]
TRACK_VECTOR_SCHEMA = "track_vector_v3"

PAIRED_DATA_IO_PATH = Path(__file__).resolve().parents[2] / "analyzer" / "paired_data_io.py"
_paired_spec = importlib.util.spec_from_file_location("paired_data_io", PAIRED_DATA_IO_PATH)
paired_data_io = importlib.util.module_from_spec(_paired_spec)
_paired_spec.loader.exec_module(paired_data_io)
DEFAULT_PAIRED_DATA_PATH = paired_data_io.DEFAULT_PAIRED_DATA_PATH

@dataclass(frozen=True)
class MotionSettings:
    sensitivity: int = 26
    min_motion_ratio: float = 0.02
    min_region_pixels: int = 12
    blur_kernel_size: int = 5
    morphology_open_iterations: int = 1
    morphology_close_iterations: int = 1
    dilate_iterations: int = 1
    min_region_density: float = 0.08
    background_blend: float = DEFAULT_BACKGROUND_BLEND
    confirmation_frames: int = 1
    max_global_motion_ratio: float = 0.55
    global_brightness_shift_threshold: float = 8
    person_only: bool = False
    person_min_confidence: float = 0.45
    person_min_detection_iou: float = 0.0
    person_min_detection_coverage: float = 0.0
    person_max_detection_area_ratio: float = 6.0
    person_shape_min_confidence: float = 0.45
    person_shape_fallback_enabled: bool = True
    person_min_aspect_ratio: float = 0.18
    person_max_aspect_ratio: float = 1.15
    person_min_height_ratio: float = 0.14
    micro_motion_enabled: bool = False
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
    face_refinement_enabled: bool = True
    face_refinement_interval_frames: int = 3
    face_refinement_max_per_frame: int = 3
    face_refinement_min_size_ratio: float = 0.05
    face_detail_eye_anchor_enabled: bool = True
    face_detector_enabled: bool = False
    face_min_confidence: float = 0.55
    face_min_size_ratio: float = 0.08
    face_detector_scale_factor: float = 1.08
    face_detector_min_neighbors: int = 3
    track_assignment_min_iou: float = 0.08
    track_assignment_iou_weight: float = 18.0
    track_label_memory_frames: int = 6
    track_min_person_evidence_hits: int = 2
    gpu_assist_enabled: bool = False
    gpu_person_detector_enabled: bool = False
    v2_1_body_parts_enabled: bool = True
    v2_2_object_enabled: bool = True
    v2_2_onnx_enabled: bool = False
    v3_face_parts_enabled: bool = True
    v3_face_landmarker_enabled: bool = False
    v3_face_landmarker_interval_frames: int = 15
    v3_face_landmarker_model_path: str = str(DEFAULT_FACE_LANDMARKER_MODEL_PATH)
    face_debug_crop_enabled: bool = False
    face_debug_crop_dir: str = str(DEFAULT_FACE_DEBUG_CROP_DIR)
    face_debug_crop_max_per_session: int = 200
    face_debug_crop_min_interval_frames: int = 10
    face_debug_crop_jpeg_quality: int = 82
    motion_point_sample_interval: int = 14
    max_motion_points: int = 72
    max_motion_regions: int = 4
    semantic_cache_iou_threshold: float = 0.92


@dataclass(frozen=True)
class MotionTrackView:
    track_id: int
    color: str
    centroid: tuple[float, float]
    history: list[tuple[float, float]]
    bounds: tuple[int, int, int, int]
    motion_points: list[tuple[int, int]]
    hits: int
    object_label: str
    object_confidence: float
    vector: dict[str, object]


@dataclass(frozen=True)
class MotionOverlay:
    state_text: str
    score_text: str
    fps: float
    tracks: list[MotionTrackView]



def load_model_from_detector_task(task_path: Path | str, model_key: str) -> dict[str, object]:
    path = Path(task_path)
    try:
        package = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if package.get("schema") != "camera_audio_detector_task_package_v1":
        return {}
    models = package.get("models") if isinstance(package.get("models"), dict) else {}
    model = models.get(model_key) if isinstance(models, dict) else None
    if not isinstance(model, dict):
        return {}
    if model.get("schema") != "detector_weight_model_v1" or model.get("status") not in {"ready", "single_class"}:
        return {}
    model = dict(model)
    model["loaded_from_task_package"] = str(path)
    return model


def runtime_artifact_contract() -> dict[str, object]:
    runtime_task_exists = DEFAULT_RUNTIME_DETECTOR_TASK_PATH.exists()
    json_model_exists = DEFAULT_MOTION_MODEL_PATH.exists()
    selected_source = "runtime_task_package" if runtime_task_exists else "json_weight_model" if json_model_exists else "shape_baseline_only"
    return {
        "priority": [
            "data/runtimeTasks/camera-audio-detector-latest.task",
            "Camera/motion detector/motion_model_weights.json",
            "Camera/motion detector/motion_profile.json",
            "motion_v1_shape_baseline",
        ],
        "selected_source": selected_source,
        "runtime_task_path": str(DEFAULT_RUNTIME_DETECTOR_TASK_PATH),
        "runtime_task_exists": runtime_task_exists,
        "json_weight_model_path": str(DEFAULT_MOTION_MODEL_PATH),
        "json_weight_model_exists": json_model_exists,
        "profile_path": str(Path(__file__).resolve().parent / "motion_profile.json"),
        "profile_exists": (Path(__file__).resolve().parent / "motion_profile.json").exists(),
    }


def learned_motion_model_contract() -> dict[str, object]:
    return {
        "role": "bounded_confidence_adjustment",
        "baseline": "motion_v1_shape",
        "not_neural_network": True,
        "not_final_person_or_object_recognition": True,
        "runtime_format": "stdlib_json_logistic_weights",
        "uses_quantized_weight_copy": True,
    }


def load_motion_weight_model(model_path: Path | str = DEFAULT_MOTION_MODEL_PATH) -> dict[str, object]:
    candidates = []
    if Path(model_path) == DEFAULT_MOTION_MODEL_PATH and DEFAULT_RUNTIME_DETECTOR_TASK_PATH.exists():
        candidates.append((DEFAULT_RUNTIME_DETECTOR_TASK_PATH, "task"))
    candidates.append((Path(model_path), "json"))
    for path, kind in candidates:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        cache_key = f"{kind}:{path}"
        if _MOTION_MODEL_CACHE["path"] == cache_key and _MOTION_MODEL_CACHE["mtime"] == mtime:
            return _MOTION_MODEL_CACHE["model"] or {}
        if kind == "task":
            model = load_model_from_detector_task(path, "motion")
        else:
            try:
                model = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                model = {}
            if model.get("schema") != "detector_weight_model_v1" or model.get("status") not in {"ready", "single_class"}:
                model = {}
        if model:
            _MOTION_MODEL_CACHE.update({"path": cache_key, "mtime": mtime, "model": model})
            return model
    return {}
def score_weight_model(model: dict[str, object], feature_values: dict[str, float]) -> float | None:
    features = model.get("features")
    normalization = model.get("normalization") if isinstance(model.get("normalization"), dict) else {}
    payload = model.get("model") if isinstance(model.get("model"), dict) else {}
    weights = payload.get("weights")
    if not isinstance(features, list) or not isinstance(weights, list):
        return None
    means = normalization.get("mean") if isinstance(normalization.get("mean"), list) else [0.0] * len(features)
    scales = normalization.get("scale") if isinstance(normalization.get("scale"), list) else [1.0] * len(features)
    score = float(payload.get("bias", 0.0) or 0.0)
    for index, name in enumerate(features):
        try:
            value = float(feature_values.get(str(name), 0.0) or 0.0)
            mean = float(means[index]) if index < len(means) else 0.0
            raw_scale = float(scales[index]) if index < len(scales) else 1.0
            scale = raw_scale if raw_scale != 0.0 else 1.0
            weight = float(weights[index]) if index < len(weights) else 0.0
        except (TypeError, ValueError):
            continue
        score += weight * ((value - mean) / scale)
    if score < -60:
        return 0.0
    if score > 60:
        return 1.0
    return 1.0 / (1.0 + math.exp(-score))

def dependencies_ready() -> bool:
    return np is not None


def get_int_env(name, default, *, minimum=None, maximum=None):
    raw_value = os.environ.get(name)
    if raw_value in (None, ""):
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


def get_track_session_max_bytes():
    return get_int_env("CAMERA_INTERFACE_TRACK_SESSION_MAX_BYTES", DEFAULT_TRACK_SESSION_MAX_BYTES, minimum=4096)


def load_motion_profile(profile_path: Path | str = DEFAULT_MOTION_PROFILE_PATH) -> dict[str, object]:
    path = Path(profile_path)
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if profile.get("type") != "motion_analyzer_profile":
        return {}
    recommendations = profile.get("recommendations")
    return recommendations if isinstance(recommendations, dict) else {}


def motion_settings_from_profile(profile_path: Path | str = DEFAULT_MOTION_PROFILE_PATH) -> MotionSettings:
    recommendations = load_motion_profile(profile_path)
    defaults = MotionSettings()
    if not recommendations:
        return defaults
    values = {}
    for field_name, default_value in defaults.__dict__.items():
        raw_value = recommendations.get(field_name, default_value)
        try:
            if isinstance(default_value, bool):
                values[field_name] = bool(raw_value)
            elif isinstance(default_value, int):
                values[field_name] = int(raw_value)
            elif isinstance(default_value, float):
                values[field_name] = float(raw_value)
            else:
                values[field_name] = raw_value
        except (TypeError, ValueError):
            values[field_name] = default_value
    return MotionSettings(**values)


class MotionTrackerFeature:
    def __init__(self, track_data_dir: Path | str | None = None, session_max_bytes: int | None = None, paired_data_path: Path | str | None = None):
        if not dependencies_ready():
            raise RuntimeError("NumPy is required for motion tracking.")
        self.previous_gray = None
        self.tracks = {}
        self.next_track_id = 1
        self.frame_count = 0
        self.fps_started_at = time.perf_counter()
        self.session_id = uuid.uuid4().hex[:12]
        self.track_data_dir = None
        self.paired_data_path = Path(paired_data_path) if paired_data_path is not None else DEFAULT_PAIRED_DATA_PATH
        self.track_data_path = self.paired_data_path
        self.track_data_stamp = None
        self.track_data_part = 1
        self.session_max_bytes = int(session_max_bytes or get_track_session_max_bytes())
        self.face_debug_crop_count = 0

    def reset(self):
        self.previous_gray = None
        self.clear_tracks()
        self.frame_count = 0
        self.fps_started_at = time.perf_counter()
        self.session_id = uuid.uuid4().hex[:12]
        self.track_data_path = None
        self.track_data_stamp = None
        self.track_data_part = 1
        self.face_debug_crop_count = 0

    def clear_tracks(self):
        self.tracks = {}
        self.next_track_id = 1

    def process_frame(self, frame, settings: MotionSettings) -> MotionOverlay:
        gray = prepare_gray(frame)
        previous_gray = self.previous_gray
        result = None
        if previous_gray is not None:
            result = analyze_motion(
                previous_gray,
                gray,
                pixel_threshold=settings.sensitivity,
                min_motion_ratio=settings.min_motion_ratio,
                point_sample_interval=settings.motion_point_sample_interval,
                max_motion_points=settings.max_motion_points,
                min_region_pixels=settings.min_region_pixels,
                max_regions=settings.max_motion_regions,
                blur_kernel_size=settings.blur_kernel_size,
                morphology_open_iterations=settings.morphology_open_iterations,
                morphology_close_iterations=settings.morphology_close_iterations,
                dilate_iterations=settings.dilate_iterations,
                min_region_density=settings.min_region_density,
                max_global_motion_ratio=settings.max_global_motion_ratio,
                global_brightness_shift_threshold=settings.global_brightness_shift_threshold,
            )
            self.previous_gray = blend_frames(previous_gray, gray, settings.background_blend)
        else:
            self.previous_gray = gray

        self.frame_count += 1
        timestamp = time.time()
        monotonic_ns = time.monotonic_ns()
        elapsed = max(0.001, time.perf_counter() - self.fps_started_at)
        fps = self.frame_count / elapsed

        if result is None or not result.motion_detected:
            self._age_tracks(set())
            reason = result.suppressed_reason if result is not None else None
            state = f"stable ({reason})" if reason else "stable"
            return MotionOverlay(state, "v1/v2/v3 waiting", fps, [])

        tracks = self._assign_tracks(
            result.regions,
            timestamp=timestamp,
            monotonic_ns=monotonic_ns,
            frame_index=self.frame_count,
            settings=settings,
            frame=gray,
            previous_gray=previous_gray,
            current_gray=gray,
            compute_source={"model": "motion_v1_shape", "frame_prepare": "cpu_resize"},
        )
        confirmed = [track for track in tracks if track.hits >= settings.confirmation_frames]
        visible = [track for track in confirmed if track.object_label == "person"] if settings.person_only else confirmed
        self._record_track_vectors(visible, fps=fps)
        state = "tracking" if visible else "confirming"
        person_count = sum(1 for track in visible if track.object_label == "person")
        non_person_count = sum(1 for track in visible if track.object_label != "person")
        score = f"v1 person {person_count} / non-person {non_person_count} / v2/v3 optimized / regions {len(result.regions)}"
        return MotionOverlay(state, score, fps, visible)

    def _assign_tracks(
        self,
        regions,
        *,
        timestamp: float | None = None,
        monotonic_ns: int | None = None,
        frame_index: int | None = None,
        person_detections: list[dict[str, object]] | None = None,
        object_detections: list[dict[str, object]] | None = None,
        face_detections: list[dict[str, object]] | None = None,
        settings: MotionSettings | None = None,
        compute_source: dict[str, object] | None = None,
        frame=None,
        previous_gray=None,
        current_gray=None,
    ):
        timestamp = time.time() if timestamp is None else timestamp
        monotonic_ns = time.monotonic_ns() if monotonic_ns is None else int(monotonic_ns)
        frame_index = self.frame_count if frame_index is None else frame_index
        settings = settings or MotionSettings()
        compute_source = compute_source or {"model": "motion_v1_shape"}
        assigned_track_ids = set()
        views = []
        face_refinement_budget = {"remaining": max(0, int(settings.face_refinement_max_per_frame))}
        for region in regions:
            track_id = self._match_track(region, assigned_track_ids, settings)
            if track_id is None:
                track_id = self.next_track_id
                self.next_track_id += 1
                self.tracks[track_id] = {
                    "id": track_id,
                    "color": TRACK_COLORS[(track_id - 1) % len(TRACK_COLORS)],
                    "history": [],
                    "hits": 0,
                    "misses": 0,
                    "start_centroid": region.centroid,
                    "last_centroid": None,
                    "last_timestamp": None,
                    "bounds": region.bounds,
                }
            assigned_track_ids.add(track_id)
            track = self.tracks[track_id]
            previous_centroid = track.get("last_centroid")
            previous_timestamp = track.get("last_timestamp")
            track["hits"] = int(track.get("hits", 0)) + 1
            track["misses"] = 0
            track["last_centroid"] = region.centroid
            track["last_timestamp"] = timestamp
            track["bounds"] = region.bounds
            history = [*track.get("history", []), region.centroid][-TRACK_HISTORY_LIMIT:]
            track["history"] = history

            classification = classify_region_person_v1(region.bounds, settings)
            classification, recognition_meta = stabilize_track_label(track, classification, settings)
            object_label = classification["label"]
            object_confidence = classification["confidence"]
            semantic_layers, semantic_meta = build_or_reuse_semantic_layers(track, region.bounds, object_label, classification, settings, frame=frame, frame_index=frame_index, refinement_budget=face_refinement_budget)
            v2_1_body_parts = semantic_layers.get("v2_1_body_parts")
            v3_face_parts = semantic_layers.get("v3_face_parts")
            v2_2_object = semantic_layers.get("v2_2_object")
            v3_face_micro_changes = build_face_micro_changes_v3_1(previous_gray, current_gray, v3_face_parts, settings, track)
            vector_v3_face_parts = self._attach_face_debug_crop_evidence(
                frame,
                v3_face_parts,
                settings,
                track=track,
                frame_index=frame_index,
                track_id=track_id,
            )
            vector = build_track_vector(
                session_id=self.session_id,
                track_id=track_id,
                frame_index=frame_index,
                timestamp=timestamp,
                monotonic_ns=monotonic_ns,
                region=region,
                previous_centroid=previous_centroid,
                previous_timestamp=previous_timestamp,
                start_centroid=track.get("start_centroid") or region.centroid,
                motion_point_count=len(region.motion_points),
                hits=track["hits"],
                object_label=object_label,
                object_confidence=object_confidence,
                classification=classification,
                v2_1_body_parts=v2_1_body_parts,
                v2_2_object=v2_2_object,
                v3_face_parts=vector_v3_face_parts,
                v3_face_micro_changes=v3_face_micro_changes,
                semantic_meta=semantic_meta,
                recognition_meta=recognition_meta,
                compute_source=compute_source,
            )
            views.append(MotionTrackView(track_id, track["color"], region.centroid, history, region.bounds, region.motion_points, track["hits"], object_label, object_confidence, vector))
        self._age_tracks(assigned_track_ids)
        return views

    def _attach_face_debug_crop_evidence(
        self,
        frame,
        v3_face_parts: dict[str, object] | None,
        settings: MotionSettings,
        *,
        track: dict[str, object],
        frame_index: int,
        track_id: int,
    ) -> dict[str, object] | None:
        if not settings.face_debug_crop_enabled or not isinstance(v3_face_parts, dict):
            return v3_face_parts
        if cv2 is None or frame is None:
            return v3_face_parts
        if self.face_debug_crop_count >= max(0, int(settings.face_debug_crop_max_per_session)):
            return v3_face_parts
        reasons = face_debug_crop_reasons(v3_face_parts)
        if not reasons:
            return v3_face_parts
        last_frame = track.get("last_face_debug_crop_frame")
        if last_frame is not None and int(frame_index) - int(last_frame) < max(1, int(settings.face_debug_crop_min_interval_frames)):
            return v3_face_parts
        metadata = write_face_debug_crops(
            frame,
            v3_face_parts,
            settings,
            session_id=self.session_id,
            frame_index=frame_index,
            track_id=track_id,
            crop_index=self.face_debug_crop_count + 1,
            reasons=reasons,
        )
        if metadata is None:
            return v3_face_parts
        self.face_debug_crop_count += 1
        track["last_face_debug_crop_frame"] = int(frame_index)
        updated = dict(v3_face_parts)
        updated["debug_crop"] = metadata
        return updated

    def _match_track(self, region, assigned_track_ids, settings: MotionSettings):
        best_track_id = None
        best_score = float("inf")
        for track_id, track in self.tracks.items():
            if track_id in assigned_track_ids:
                continue
            last_centroid = track.get("last_centroid")
            if last_centroid is None:
                continue
            distance = centroid_distance(region.centroid, last_centroid)
            iou = bounds_iou(region.bounds, track.get("bounds", region.bounds))
            score = distance - iou * settings.track_assignment_iou_weight
            if distance <= TRACK_ASSIGN_DISTANCE and score < best_score:
                best_track_id = track_id
                best_score = score
        return best_track_id

    def _age_tracks(self, assigned_track_ids):
        stale = []
        for track_id, track in self.tracks.items():
            if track_id in assigned_track_ids:
                continue
            track["misses"] = int(track.get("misses", 0)) + 1
            if track["misses"] > TRACK_MISS_LIMIT:
                stale.append(track_id)
        for track_id in stale:
            self.tracks.pop(track_id, None)

    def _record_track_vectors(self, tracks: list[MotionTrackView], *, fps: float):
        if not tracks or self.paired_data_path is None:
            return
        self.track_data_path = self.paired_data_path
        for track in tracks:
            record = dict(track.vector)
            record["fps"] = round(float(fps), 3)
            pair_id = f"{self.session_id}:frame:{record.get('frame_index')}:track:{record.get('track_id')}"
            paired_data_io.append_track_line(
                self.paired_data_path,
                record,
                pair_id=pair_id,
                line_index=1,
                source={"session_id": self.session_id, "record_source": "motion_tracker"},
            )
    def _ensure_track_data_path(self):
        self.track_data_dir.mkdir(parents=True, exist_ok=True)
        if self.track_data_stamp is None:
            self.track_data_stamp = _datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        if self.track_data_path is None:
            suffix = "" if self.track_data_part == 1 else f"-part{self.track_data_part:04d}"
            self.track_data_path = self.track_data_dir / f"track-session-{self.track_data_stamp}-{self.session_id}{suffix}.jsonl"
            self._write_session_start(self.track_data_path, rotate_reason="max_bytes" if self.track_data_part > 1 else None)
        return self.track_data_path

    def _write_session_start(self, path: Path, *, rotate_reason: str | None):
        metadata = {
            "type": "session_start",
            "session_id": self.session_id,
            "session_part": self.track_data_part,
            "created_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
            "process_size": {"width": PROCESS_SIZE[0], "height": PROCESS_SIZE[1]},
            "schema": TRACK_VECTOR_SCHEMA,
            "model": {"name": "motion_v1_v2_v3_layered_presence", "version": 3, "purpose": "v1_person_gate_v2_1_body_parts_v2_2_object_v3_face_parts"},
            "session_limits": {"max_bytes": self.session_max_bytes, "rotate_reason": rotate_reason},
        }
        with path.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(metadata, ensure_ascii=False, separators=(",", ":")) + "\n")


def prepare_gray(frame):
    if cv2 is not None:
        resized = cv2.resize(frame, PROCESS_SIZE)
        return cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    array = np.asarray(frame)
    if array.ndim == 3:
        gray = (array[:, :, 0].astype(np.float32) * 0.114 + array[:, :, 1].astype(np.float32) * 0.587 + array[:, :, 2].astype(np.float32) * 0.299).astype(np.uint8)
    else:
        gray = array.astype(np.uint8)
    height, width = gray.shape[:2]
    target_width, target_height = PROCESS_SIZE
    y_index = np.clip((np.arange(target_height) * height / target_height).astype(int), 0, height - 1)
    x_index = np.clip((np.arange(target_width) * width / target_width).astype(int), 0, width - 1)
    return gray[y_index][:, x_index]


def centroid_distance(first, second):
    return math.hypot(float(first[0]) - float(second[0]), float(first[1]) - float(second[1]))


def bounds_iou(first, second):
    ax, ay, aw, ah = first
    bx, by, bw, bh = second
    left = max(ax, bx)
    top = max(ay, by)
    right = min(ax + aw, bx + bw)
    bottom = min(ay + ah, by + bh)
    intersection = max(0, right - left) * max(0, bottom - top)
    union = aw * ah + bw * bh - intersection
    return 0.0 if union <= 0 else intersection / union


def bounds_to_dict(bounds):
    x, y, width, height = bounds
    return {"x": int(round(x)), "y": int(round(y)), "width": int(round(width)), "height": int(round(height)), "area": int(round(width * height))}


def relative_box(bounds, x1, y1, x2, y2):
    x, y, width, height = bounds
    left = x + width * x1
    top = y + height * y1
    right = x + width * x2
    bottom = y + height * y2
    return bounds_to_dict((left, top, max(1, right - left), max(1, bottom - top)))


def classify_region_person_v1(bounds: tuple[int, int, int, int], settings: MotionSettings) -> dict[str, object]:
    x, y, width, height = bounds
    area = max(1, width * height)
    aspect_ratio = width / max(1, height)
    height_ratio = height / PROCESS_SIZE[1]
    width_ratio = width / PROCESS_SIZE[0]
    upright_score = 1.0 - min(1.0, abs(aspect_ratio - 0.45) / 0.75)
    height_score = min(1.0, height_ratio / max(0.01, settings.person_min_height_ratio))
    width_penalty = 0.25 if width_ratio > 0.55 else 0.0
    shape_confidence = max(0.0, min(1.0, 0.2 + upright_score * 0.45 + height_score * 0.35 - width_penalty))
    model_probability = score_weight_model(load_motion_weight_model(), {
        "motion_ratio": 0.0,
        "changed_pixels_norm": 0.0,
        "aspect_ratio": aspect_ratio,
        "height_ratio": height_ratio,
        "width_ratio": width_ratio,
        "area_ratio": area / max(1.0, PROCESS_SIZE[0] * PROCESS_SIZE[1]),
        "object_confidence": shape_confidence,
        "speed_norm": 0.0,
        "person_evidence_rate": 0.0,
    })
    source = "motion_v1_shape"
    confidence = shape_confidence
    if model_probability is not None:
        confidence = max(0.0, min(1.0, shape_confidence * 0.78 + model_probability * 0.22))
    shape_looks_person = settings.person_min_aspect_ratio <= aspect_ratio <= settings.person_max_aspect_ratio and height_ratio >= settings.person_min_height_ratio and shape_confidence >= settings.person_shape_min_confidence
    looks_person = settings.person_min_aspect_ratio <= aspect_ratio <= settings.person_max_aspect_ratio and height_ratio >= settings.person_min_height_ratio and confidence >= settings.person_min_confidence
    if model_probability is not None and model_probability >= 0.88 and height_ratio >= settings.person_min_height_ratio * 0.8:
        looks_person = True
    elif model_probability is not None and model_probability <= 0.12 and not shape_looks_person:
        looks_person = False
    elif shape_looks_person:
        looks_person = True
    label = "person" if looks_person else "non_person"
    return {
        "label": label,
        "confidence": round(confidence, 6),
        "source": source,
        "interpretation_contract": {
            "basis": "shape_features_from_motion_region",
            "environment_dependent": True,
            "requires_environment_validation": True,
            "not_final_person_identity": True,
            "not_detector_backed_final_label": True,
        },
        "features": {"aspect_ratio": round(aspect_ratio, 6), "height_ratio": round(height_ratio, 6), "width_ratio": round(width_ratio, 6), "area": int(area), "shape_confidence": round(shape_confidence, 6)},
        "learned_model": {
            "available": model_probability is not None,
            "person_probability": None if model_probability is None else round(model_probability, 6),
            "path": str(load_motion_weight_model().get("loaded_from_task_package") or DEFAULT_MOTION_MODEL_PATH),
            "contract": learned_motion_model_contract(),
        },
        "thresholds": {"person_min_confidence": settings.person_min_confidence, "person_min_aspect_ratio": settings.person_min_aspect_ratio, "person_max_aspect_ratio": settings.person_max_aspect_ratio, "person_min_height_ratio": settings.person_min_height_ratio},
    }


def stabilize_track_label(track: dict[str, object], classification: dict[str, object], settings: MotionSettings) -> tuple[dict[str, object], dict[str, object]]:
    window = max(1, int(settings.track_label_memory_frames or 1))
    raw_label = str(classification.get("label") or "non_person")
    raw_confidence = float(classification.get("confidence", 0.0) or 0.0)
    history = list(track.get("label_history") or [])
    history.append({"label": raw_label, "confidence": raw_confidence})
    history = history[-window:]
    track["label_history"] = history
    person_hits = sum(1 for item in history if item.get("label") == "person")
    non_person_hits = len(history) - person_hits
    person_evidence_rate = person_hits / max(1, len(history))
    stable_label = "person" if person_hits >= max(1, settings.track_min_person_evidence_hits) else raw_label
    temporal_status = "stable" if stable_label == raw_label and len(history) >= min(window, 2) else "warming_up"
    if raw_label == "non_person" and person_hits >= max(2, settings.track_min_person_evidence_hits) and person_evidence_rate >= 0.60:
        stable_label = "person"
        temporal_status = "recovered_by_track_history"
    confidence = raw_confidence
    if stable_label == "person" and raw_label == "person" and person_hits >= settings.track_min_person_evidence_hits:
        confidence = min(1.0, raw_confidence + min(0.08, person_evidence_rate * 0.05))
    elif raw_label == "person" and person_hits < settings.track_min_person_evidence_hits:
        confidence = max(0.0, raw_confidence * 0.92)
    stabilized = dict(classification)
    stabilized["label"] = stable_label
    stabilized["confidence"] = round(confidence, 6)
    meta = {
        "model": "track_temporal_label_memory_v1",
        "raw_label": raw_label,
        "stable_label": stable_label,
        "temporal_status": temporal_status,
        "window_frames": window,
        "history_count": len(history),
        "person_evidence_hits": person_hits,
        "non_person_evidence_hits": non_person_hits,
        "person_evidence_rate": round(person_evidence_rate, 6),
        "raw_confidence": round(raw_confidence, 6),
        "stable_confidence": round(confidence, 6),
        "sync_priority": "do_not_delay_timestamp_pairing",
    }
    return stabilized, meta

def build_body_parts_v2_1(bounds: tuple[int, int, int, int], classification: dict[str, object]) -> dict[str, object]:
    base_confidence = float(classification.get("confidence", 0.35) or 0.35)
    parts = {
        "head": relative_box(bounds, 0.34, 0.00, 0.66, 0.14),
        "face": relative_box(bounds, 0.30, 0.02, 0.70, 0.16),
        "neck": relative_box(bounds, 0.42, 0.12, 0.58, 0.20),
        "left_shoulder": relative_box(bounds, 0.18, 0.16, 0.43, 0.26),
        "right_shoulder": relative_box(bounds, 0.57, 0.16, 0.82, 0.26),
        "torso": relative_box(bounds, 0.25, 0.20, 0.75, 0.58),
        "left_upper_arm": relative_box(bounds, 0.10, 0.23, 0.28, 0.47),
        "right_upper_arm": relative_box(bounds, 0.72, 0.23, 0.90, 0.47),
        "left_forearm": relative_box(bounds, 0.05, 0.44, 0.25, 0.67),
        "right_forearm": relative_box(bounds, 0.75, 0.44, 0.95, 0.67),
        "left_hand": relative_box(bounds, 0.02, 0.62, 0.22, 0.75),
        "right_hand": relative_box(bounds, 0.78, 0.62, 0.98, 0.75),
        "left_fingers": relative_box(bounds, 0.00, 0.68, 0.18, 0.78),
        "right_fingers": relative_box(bounds, 0.82, 0.68, 1.00, 0.78),
        "hips": relative_box(bounds, 0.28, 0.54, 0.72, 0.70),
        "left_thigh": relative_box(bounds, 0.30, 0.66, 0.48, 0.86),
        "right_thigh": relative_box(bounds, 0.52, 0.66, 0.70, 0.86),
        "left_lower_leg": relative_box(bounds, 0.28, 0.82, 0.48, 0.98),
        "right_lower_leg": relative_box(bounds, 0.52, 0.82, 0.72, 0.98),
        "left_foot": relative_box(bounds, 0.22, 0.94, 0.50, 1.00),
        "right_foot": relative_box(bounds, 0.50, 0.94, 0.78, 1.00),
    }
    return {
        "model": "v2_1_body_parts",
        "source": "proportional_body_map_from_v1_person_box",
        "landmark_basis": "mediapipe_pose_33_landmark_layout_approximated",
        "confidence": round(max(0.15, min(0.75, base_confidence * 0.72)), 6),
        "parts": parts,
        "notes": "Estimated body-part regions, not keypoint landmarks. Use pose and face landmark models for precise joints/fingers/face mesh.",
    }


def build_face_parts_from_face_bounds(bounds: tuple[int, int, int, int], *, base_confidence: float, source: str, precision: str, actual_face_detection: bool = False, refinement: dict[str, object] | None = None) -> dict[str, object]:
    detail_parts = {
        "face": box_from_bounds(bounds),
        "forehead": relative_box(bounds, 0.20, 0.00, 0.80, 0.18),
        "left_eyebrow": relative_box(bounds, 0.16, 0.20, 0.42, 0.31),
        "right_eyebrow": relative_box(bounds, 0.58, 0.20, 0.84, 0.31),
        "left_eye": relative_box(bounds, 0.18, 0.32, 0.42, 0.48),
        "right_eye": relative_box(bounds, 0.58, 0.32, 0.82, 0.48),
        "left_iris": relative_box(bounds, 0.27, 0.36, 0.35, 0.45),
        "right_iris": relative_box(bounds, 0.65, 0.36, 0.73, 0.45),
        "nose_bridge": relative_box(bounds, 0.44, 0.30, 0.56, 0.58),
        "nose_tip": relative_box(bounds, 0.40, 0.54, 0.60, 0.70),
        "left_cheek": relative_box(bounds, 0.12, 0.50, 0.38, 0.74),
        "right_cheek": relative_box(bounds, 0.62, 0.50, 0.88, 0.74),
        "mouth": relative_box(bounds, 0.32, 0.72, 0.68, 0.90),
        "upper_lip": relative_box(bounds, 0.34, 0.70, 0.66, 0.80),
        "lower_lip": relative_box(bounds, 0.34, 0.80, 0.66, 0.92),
        "left_ear": relative_box(bounds, -0.08, 0.30, 0.12, 0.72),
        "right_ear": relative_box(bounds, 0.88, 0.30, 1.08, 0.72),
        "chin": relative_box(bounds, 0.34, 0.88, 0.66, 1.00),
        "jaw": relative_box(bounds, 0.18, 0.82, 0.82, 1.00),
    }
    payload = {
        "model": "v3_face_parts",
        "source": source,
        "precision": precision,
        "actual_face_detection": bool(actual_face_detection),
        "landmark_basis": "mediapipe_face_landmarker_478_landmark_layout_approximated",
        "confidence": round(max(0.10, min(0.86, float(base_confidence))), 6),
        "parts": detail_parts,
        "requires_face_landmarker_for_final_label": not bool(actual_face_detection),
        "notes": "Estimated face-part regions unless source is mediapipe_face_landmarker.",
    }
    if isinstance(refinement, dict):
        payload["v3_face_refinement"] = refinement
    return payload


def build_face_parts_v3(v2_1_body_parts: dict[str, object]) -> dict[str, object] | None:
    parts = v2_1_body_parts.get("parts") if isinstance(v2_1_body_parts, dict) else None
    if not isinstance(parts, dict) or "face" not in parts:
        return None
    face = parts["face"]
    if not isinstance(face, dict):
        return None
    bounds = (
        int(face.get("x", 0) or 0),
        int(face.get("y", 0) or 0),
        max(1, int(face.get("width", 1) or 1)),
        max(1, int(face.get("height", 1) or 1)),
    )
    face_confidence = float(v2_1_body_parts.get("confidence", 0.35) or 0.35)
    return build_face_parts_from_face_bounds(
        bounds,
        base_confidence=face_confidence * 0.78,
        source="proportional_face_map_from_v2_1_face_box",
        precision="estimated_proportional_roi",
        actual_face_detection=False,
    )


def bounds_from_points(points: list[tuple[float, float]], padding: float = 0.0) -> tuple[int, int, int, int]:
    xs = [float(point[0]) for point in points]
    ys = [float(point[1]) for point in points]
    left = math.floor(min(xs) - padding)
    top = math.floor(min(ys) - padding)
    right = math.ceil(max(xs) + padding)
    bottom = math.ceil(max(ys) + padding)
    return int(left), int(top), max(1, int(right - left)), max(1, int(bottom - top))


def box_from_bounds(bounds: tuple[int, int, int, int]) -> dict[str, int]:
    x, y, width, height = bounds
    return {"x": int(x), "y": int(y), "width": int(width), "height": int(height)}


def box_around_center(cx: float, cy: float, width: float, height: float) -> dict[str, int]:
    width = max(1.0, float(width))
    height = max(1.0, float(height))
    left = max(0.0, min(float(PROCESS_SIZE[0] - 1), float(cx) - width * 0.5))
    top = max(0.0, min(float(PROCESS_SIZE[1] - 1), float(cy) - height * 0.5))
    right = max(left + 1.0, min(float(PROCESS_SIZE[0]), left + width))
    bottom = max(top + 1.0, min(float(PROCESS_SIZE[1]), top + height))
    return bounds_to_dict((left, top, right - left, bottom - top))


def build_face_parts_from_landmark_points(points, *, source: str = "mediapipe_face_landmarker", confidence: float = 0.82, blendshapes: dict[str, object] | None = None) -> dict[str, object] | None:
    valid_points = []
    for point in points or []:
        if point is None or len(point) < 2:
            continue
        try:
            valid_points.append((float(point[0]), float(point[1])))
        except (TypeError, ValueError):
            continue
    if not valid_points:
        return None
    groups = {
        "left_eyebrow": [70, 63, 105, 66],
        "right_eyebrow": [336, 296, 334, 293],
        "left_eye": [33, 133, 159, 145],
        "right_eye": [362, 263, 386, 374],
        "left_iris": [468, 469, 470, 471, 472],
        "right_iris": [473, 474, 475, 476, 477],
        "nose_bridge": [6, 168, 197],
        "nose_tip": [1, 4, 5],
        "mouth": [61, 291, 13, 14],
        "upper_lip": [13, 0, 267, 37],
        "lower_lip": [14, 17, 84, 314],
        "chin": [152],
        "jaw": [172, 152, 397],
    }
    face_bounds = bounds_from_points(valid_points, padding=2.0)
    parts = {"face": box_from_bounds(face_bounds)}
    for name, indexes in groups.items():
        selected = [valid_points[index] for index in indexes if index < len(valid_points)]
        if selected:
            parts[name] = box_from_bounds(bounds_from_points(selected, padding=1.0))
    return {
        "model": "v3_face_parts",
        "source": source,
        "precision": "actual_landmark_points",
        "actual_face_detection": True,
        "landmark_basis": "mediapipe_face_landmarker_478_landmarks",
        "confidence": round(max(0.10, min(0.95, float(confidence))), 6),
        "parts": parts,
        "blendshapes": blendshapes or {},
        "requires_face_landmarker_for_final_label": False,
        "v3_face_refinement": {
            "status": "detected",
            "source": source,
            "precision": "actual_landmark_points",
            "landmark_count": len(valid_points),
            "sync_priority": "bounded_optional_refinement_after_frame_timestamp",
        },
    }


def get_face_cascade(name: str):
    if cv2 is None:
        return None
    if name in _FACE_CASCADE_CACHE:
        return _FACE_CASCADE_CACHE[name]
    cascade_path = Path(getattr(cv2, "data", object()).haarcascades) / name if hasattr(cv2, "data") else None
    if cascade_path is None or not cascade_path.exists():
        _FACE_CASCADE_CACHE[name] = None
        return None
    cascade = cv2.CascadeClassifier(str(cascade_path))
    if cascade.empty():
        cascade = None
    _FACE_CASCADE_CACHE[name] = cascade
    return cascade


def detect_haar_boxes(gray_image, cascade_names: list[str], settings: MotionSettings, min_size: int, *, mirror_profile: bool = False) -> list[tuple[tuple[int, int, int, int], str]]:
    if cv2 is None or gray_image is None:
        return []
    height, width = gray_image.shape[:2]
    detected: list[tuple[tuple[int, int, int, int], str]] = []
    for cascade_name in cascade_names:
        cascade = get_face_cascade(cascade_name)
        if cascade is None:
            continue
        boxes = cascade.detectMultiScale(
            gray_image,
            scaleFactor=float(settings.face_detector_scale_factor),
            minNeighbors=int(settings.face_detector_min_neighbors),
            minSize=(max(1, int(min_size)), max(1, int(min_size))),
        )
        for bx, by, bw, bh in boxes:
            detected.append(((int(bx), int(by), max(1, int(bw)), max(1, int(bh))), cascade_name))
        if mirror_profile and cascade_name == "haarcascade_profileface.xml":
            flipped = cv2.flip(gray_image, 1)
            flipped_boxes = cascade.detectMultiScale(
                flipped,
                scaleFactor=float(settings.face_detector_scale_factor),
                minNeighbors=int(settings.face_detector_min_neighbors),
                minSize=(max(1, int(min_size)), max(1, int(min_size))),
            )
            for bx, by, bw, bh in flipped_boxes:
                detected.append(((int(width - bx - bw), int(by), max(1, int(bw)), max(1, int(bh))), cascade_name + ":mirrored"))
    return detected


def dedupe_boxes_by_iou(boxes: list[tuple[int, int, int, int]], threshold: float = 0.35) -> list[tuple[int, int, int, int]]:
    kept: list[tuple[int, int, int, int]] = []
    for box in sorted(boxes, key=lambda item: int(item[2]) * int(item[3]), reverse=True):
        if all(bounds_iou(box, previous) < threshold for previous in kept):
            kept.append(box)
    return kept


def detect_eye_pair(gray, face_bounds: tuple[int, int, int, int], settings: MotionSettings) -> tuple[list[tuple[int, int, int, int]], int, str]:
    if cv2 is None or gray is None:
        return [], 0, "opencv_eye_cascade_unavailable"
    fbx, fby, fbw, fbh = face_bounds
    eye_top = fby + int(fbh * 0.12)
    eye_height = max(1, int(fbh * 0.56))
    eye_roi = gray[eye_top : eye_top + eye_height, fbx : fbx + fbw]
    if eye_roi.size == 0:
        return [], 0, "invalid_eye_roi"
    min_size = max(4, min(fbw, fbh) // 10)
    raw_boxes = detect_haar_boxes(eye_roi, EYE_CASCADE_NAMES, settings, min_size)
    absolute = []
    for (ex, ey, ew, eh), _source in raw_boxes:
        ax, ay = fbx + ex, eye_top + ey
        center_y_ratio = ((ay + eh * 0.5) - fby) / max(1, fbh)
        if 0.15 <= center_y_ratio <= 0.68:
            absolute.append((ax, ay, ew, eh))
    deduped = dedupe_boxes_by_iou(absolute, threshold=0.25)
    candidates = sorted(deduped, key=lambda item: item[0])
    if len(candidates) < 2:
        return candidates, len(deduped), "opencv_multi_eye_cascade"
    best_pair = None
    best_score = -1.0
    for left_index, left in enumerate(candidates[:-1]):
        for right in candidates[left_index + 1 :]:
            left_cx = left[0] + left[2] * 0.5
            right_cx = right[0] + right[2] * 0.5
            distance_ratio = (right_cx - left_cx) / max(1, fbw)
            if distance_ratio < 0.18:
                continue
            y_gap = abs((left[1] + left[3] * 0.5) - (right[1] + right[3] * 0.5)) / max(1, fbh)
            score = distance_ratio - y_gap
            if score > best_score:
                best_score = score
                best_pair = [left, right]
    if best_pair is None:
        return candidates[:2], len(deduped), "opencv_multi_eye_cascade"
    return best_pair, len(deduped), "opencv_multi_eye_cascade"


def refine_face_parts_with_haar(frame, person_bounds: tuple[int, int, int, int], v3_face_parts: dict[str, object] | None, settings: MotionSettings) -> dict[str, object] | None:
    if not settings.face_refinement_enabled or frame is None or cv2 is None or np is None:
        return v3_face_parts
    if all(get_face_cascade(name) is None for name in FACE_CASCADE_NAMES):
        return attach_face_refinement_status(v3_face_parts, "unavailable", "opencv_haar_cascade_missing")
    roi = clipped_person_face_search_roi(person_bounds, frame.shape)
    if roi is None:
        return attach_face_refinement_status(v3_face_parts, "skipped", "invalid_person_roi")
    x, y, width, height = roi
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if len(frame.shape) == 3 else frame
    roi_gray = gray[y : y + height, x : x + width]
    min_size = max(8, int(min(width, height) * settings.face_refinement_min_size_ratio))
    detections = detect_haar_boxes(roi_gray, FACE_CASCADE_NAMES, settings, min_size, mirror_profile=True)
    detection_source = "opencv_haar_face_local_roi"
    if len(detections) == 0:
        full_min_size = max(8, int(min(gray.shape[0], gray.shape[1]) * settings.face_refinement_min_size_ratio))
        full_detections = detect_haar_boxes(gray, FACE_CASCADE_NAMES, settings, full_min_size, mirror_profile=True)
        if len(full_detections) == 0:
            return attach_face_refinement_status(v3_face_parts, "no_detection", "opencv_haar_face")
        px, py, pw, ph = person_bounds
        target_x = px + pw * 0.5
        target_y = py + ph * 0.18
        best = min(
            full_detections,
            key=lambda item: math.hypot((int(item[0][0]) + int(item[0][2]) * 0.5) - target_x, (int(item[0][1]) + int(item[0][3]) * 0.5) - target_y),
        )
        (fx, fy, fw, fh), cascade_source = best
        face_bounds = (fx, fy, max(1, fw), max(1, fh))
        detection_source = "opencv_haar_face_full_process_frame:" + cascade_source
    else:
        best = max(detections, key=lambda item: int(item[0][2]) * int(item[0][3]))
        (fx, fy, fw, fh), cascade_source = best
        face_bounds = (x + fx, y + fy, max(1, fw), max(1, fh))
        detection_source = "opencv_haar_face_local_roi:" + cascade_source
    refinement = {
        "status": "detected",
        "source": detection_source,
        "precision": "actual_face_eye_roi",
        "sync_priority": "bounded_optional_refinement_after_frame_timestamp",
        "search_roi": box_from_bounds(roi),
        "face_bounds": box_from_bounds(face_bounds),
    }
    refined = build_face_parts_from_face_bounds(
        face_bounds,
        base_confidence=0.74,
        source=detection_source,
        precision="actual_face_eye_roi",
        actual_face_detection=True,
        refinement=refinement,
    )
    eye_boxes, eye_detection_count, eye_source = detect_eye_pair(gray, face_bounds, settings)
    if len(eye_boxes) >= 2:
        refined["parts"]["left_eye"] = box_from_bounds(eye_boxes[0])
        refined["parts"]["right_eye"] = box_from_bounds(eye_boxes[1])
        refinement["eye_detection_count"] = eye_detection_count
        refinement["eye_detection_source"] = eye_source
        if settings.face_detail_eye_anchor_enabled:
            apply_eye_anchored_face_detail(refined, face_bounds, eye_boxes)
            refinement["detail_anchor"] = "opencv_haar_eye_pair"
            refinement["eye_anchored_detail"] = True
    return refined


def apply_eye_anchored_face_detail(face_parts: dict[str, object], face_bounds: tuple[int, int, int, int], eye_boxes: list[tuple[int, int, int, int]]) -> dict[str, object]:
    if not isinstance(face_parts, dict) or len(eye_boxes) < 2:
        return face_parts
    parts = face_parts.get("parts")
    if not isinstance(parts, dict):
        return face_parts
    left_eye, right_eye = eye_boxes[:2]
    lex, ley, lew, leh = left_eye
    rex, rey, rew, reh = right_eye
    left_cx = lex + lew * 0.5
    left_cy = ley + leh * 0.5
    right_cx = rex + rew * 0.5
    right_cy = rey + reh * 0.5
    eye_distance = max(1.0, abs(right_cx - left_cx))
    eye_mid_x = (left_cx + right_cx) * 0.5
    eye_mid_y = (left_cy + right_cy) * 0.5
    fbx, fby, fbw, fbh = face_bounds
    detail = {
        "source": "opencv_haar_eye_pair_geometry",
        "eye_distance": round(float(eye_distance), 3),
        "eye_midpoint": {"x": round(float(eye_mid_x), 3), "y": round(float(eye_mid_y), 3)},
        "final_label": "geometry_refinement_not_landmark",
    }
    parts["left_iris"] = box_around_center(left_cx, left_cy, max(2.0, lew * 0.36), max(2.0, leh * 0.36))
    parts["right_iris"] = box_around_center(right_cx, right_cy, max(2.0, rew * 0.36), max(2.0, reh * 0.36))
    nose_cx = eye_mid_x
    nose_bridge_cy = eye_mid_y + eye_distance * 0.18
    nose_tip_cy = eye_mid_y + eye_distance * 0.55
    mouth_cy = eye_mid_y + eye_distance * 0.95
    mouth_width = min(fbw * 0.48, eye_distance * 1.15)
    mouth_height = min(fbh * 0.20, eye_distance * 0.36)
    parts["nose_bridge"] = box_around_center(nose_cx, nose_bridge_cy, max(2.0, eye_distance * 0.22), max(3.0, eye_distance * 0.48))
    parts["nose_tip"] = box_around_center(nose_cx, nose_tip_cy, max(3.0, eye_distance * 0.36), max(3.0, eye_distance * 0.28))
    parts["mouth"] = box_around_center(nose_cx, mouth_cy, max(4.0, mouth_width), max(3.0, mouth_height))
    parts["upper_lip"] = box_around_center(nose_cx, mouth_cy - mouth_height * 0.18, max(4.0, mouth_width * 0.88), max(2.0, mouth_height * 0.42))
    parts["lower_lip"] = box_around_center(nose_cx, mouth_cy + mouth_height * 0.24, max(4.0, mouth_width * 0.88), max(2.0, mouth_height * 0.46))
    face_parts["detail_refinement"] = detail
    return face_parts


def attach_face_refinement_status(v3_face_parts: dict[str, object] | None, status: str, source: str) -> dict[str, object] | None:
    if not isinstance(v3_face_parts, dict):
        return v3_face_parts
    updated = dict(v3_face_parts)
    updated["v3_face_refinement"] = {
        "status": status,
        "source": source,
        "precision": str(updated.get("precision", "estimated_proportional_roi")),
        "sync_priority": "fallback_without_delaying_frame_timestamp",
    }
    return updated


def clipped_person_face_search_roi(bounds: tuple[int, int, int, int], shape) -> tuple[int, int, int, int] | None:
    height_limit, width_limit = int(shape[0]), int(shape[1])
    x, y, width, height = bounds
    left = max(0, int(x - width * 0.15))
    top = max(0, int(y - height * 0.05))
    right = min(width_limit, int(x + width * 1.15))
    bottom = min(height_limit, int(y + height * 0.45))
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def should_refresh_face_refinement(track: dict[str, object], frame_index: int | None, settings: MotionSettings) -> bool:
    last_frame = track.get("last_face_refinement_frame")
    if not isinstance(last_frame, int):
        return True
    return int(frame_index or 0) - last_frame >= max(1, int(settings.face_refinement_interval_frames))


def maybe_refine_face_parts(track: dict[str, object], frame, person_bounds: tuple[int, int, int, int], face_parts: dict[str, object] | None, settings: MotionSettings, frame_index: int | None, refinement_budget: dict[str, int]) -> dict[str, object] | None:
    cached = track.get("last_v3_face_parts")
    if not should_refresh_face_refinement(track, frame_index, settings):
        return cached if isinstance(cached, dict) else face_parts
    landmarker_parts = refine_face_parts_with_landmarker(frame, person_bounds, settings, frame_index)
    if landmarker_parts is not None:
        track["last_face_refinement_frame"] = int(frame_index or 0)
        track["last_v3_face_parts"] = landmarker_parts
        return landmarker_parts
    if int(refinement_budget.get("remaining", 0)) <= 0:
        return cached if isinstance(cached, dict) else face_parts
    refinement_budget["remaining"] = int(refinement_budget.get("remaining", 0)) - 1
    refined = refine_face_parts_with_haar(frame, person_bounds, face_parts, settings)
    track["last_face_refinement_frame"] = int(frame_index or 0)
    if isinstance(refined, dict):
        track["last_v3_face_parts"] = refined
    return refined


def refine_face_parts_with_landmarker(frame, person_bounds: tuple[int, int, int, int], settings: MotionSettings, frame_index: int | None) -> dict[str, object] | None:
    if not settings.v3_face_landmarker_enabled or frame is None:
        return None
    if frame_index is not None and int(frame_index) % max(1, int(settings.v3_face_landmarker_interval_frames)) != 0:
        return None
    model_path = settings.v3_face_landmarker_model_path or os.environ.get("CAMERA_INTERFACE_FACE_LANDMARKER_MODEL", "")
    landmarker, mp = get_face_landmarker(model_path)
    if landmarker is None or mp is None:
        return None
    roi = clipped_person_face_search_roi(person_bounds, frame.shape)
    if roi is None:
        return None
    x, y, width, height = roi
    crop = frame[y : y + height, x : x + width]
    rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB) if cv2 is not None and len(crop.shape) == 3 else crop
    try:
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        result = landmarker.detect(image)
    except Exception:
        return None
    landmarks = getattr(result, "face_landmarks", None) or []
    if not landmarks:
        return None
    points = []
    for landmark in landmarks[0]:
        points.append((x + float(landmark.x) * width, y + float(landmark.y) * height))
    blendshapes = {}
    face_blendshapes = getattr(result, "face_blendshapes", None) or []
    if face_blendshapes:
        for category in face_blendshapes[0][:12]:
            blendshapes[str(getattr(category, "category_name", "unknown"))] = round(float(getattr(category, "score", 0.0)), 6)
    return build_face_parts_from_landmark_points(points, source="mediapipe_face_landmarker", confidence=0.88, blendshapes=blendshapes)


def get_face_landmarker(model_path: str):
    key = str(model_path or "")
    if _FACE_LANDMARKER_CACHE.get("key") == key:
        return _FACE_LANDMARKER_CACHE.get("landmarker"), _FACE_LANDMARKER_CACHE.get("mp")
    _FACE_LANDMARKER_CACHE.update({"key": key, "landmarker": None, "mp": None, "status": "not_loaded"})
    if not key or not Path(key).exists():
        _FACE_LANDMARKER_CACHE["status"] = "model_missing"
        return None, None
    try:
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision
        options = vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=key),
            output_face_blendshapes=True,
            num_faces=1,
        )
        landmarker = vision.FaceLandmarker.create_from_options(options)
    except Exception:
        _FACE_LANDMARKER_CACHE["status"] = "load_failed"
        return None, None
    _FACE_LANDMARKER_CACHE.update({"key": key, "landmarker": landmarker, "mp": mp, "status": "ready"})
    return landmarker, mp

def build_or_reuse_semantic_layers(track: dict[str, object], bounds: tuple[int, int, int, int], object_label: str, classification: dict[str, object], settings: MotionSettings, *, frame=None, frame_index: int | None = None, refinement_budget: dict[str, int] | None = None) -> tuple[dict[str, object], dict[str, object]]:
    refinement_budget = refinement_budget if isinstance(refinement_budget, dict) else {"remaining": max(0, int(settings.face_refinement_max_per_frame))}
    cached = track.get("semantic_cache")
    cached_bounds = track.get("semantic_bounds")
    cache_iou = bounds_iou(bounds, cached_bounds) if isinstance(cached_bounds, tuple) else 0.0
    if (
        isinstance(cached, dict)
        and cached.get("object_label") == object_label
        and cache_iou >= settings.semantic_cache_iou_threshold
    ):
        layers = dict(cached.get("layers") or {})
        if object_label == "person" and isinstance(layers.get("v3_face_parts"), dict):
            layers["v3_face_parts"] = maybe_refine_face_parts(track, frame, bounds, layers.get("v3_face_parts"), settings, frame_index, refinement_budget)
        return layers, {
            "semantic_cache": "reused",
            "semantic_cache_iou": round(cache_iou, 6),
            "semantic_cache_iou_threshold": settings.semantic_cache_iou_threshold,
            "motion_point_sample_interval": settings.motion_point_sample_interval,
            "max_motion_points": settings.max_motion_points,
            "max_motion_regions": settings.max_motion_regions,
        }

    layers: dict[str, object] = {}
    if object_label == "person" and settings.v2_1_body_parts_enabled:
        body_parts = build_body_parts_v2_1(bounds, classification)
        layers["v2_1_body_parts"] = body_parts
        if settings.v3_face_parts_enabled:
            face_parts = build_face_parts_v3(body_parts)
            if face_parts is not None:
                face_parts = maybe_refine_face_parts(track, frame, bounds, face_parts, settings, frame_index, refinement_budget)
                layers["v3_face_parts"] = face_parts
    elif object_label != "person" and settings.v2_2_object_enabled:
        layers["v2_2_object"] = classify_non_person_object_v2_2(bounds, classification, frame=frame)

    track["semantic_cache"] = {"object_label": object_label, "layers": layers}
    track["semantic_bounds"] = tuple(bounds)
    return layers, {
        "semantic_cache": "computed",
        "semantic_cache_iou": round(cache_iou, 6),
        "semantic_cache_iou_threshold": settings.semantic_cache_iou_threshold,
        "motion_point_sample_interval": settings.motion_point_sample_interval,
        "max_motion_points": settings.max_motion_points,
        "max_motion_regions": settings.max_motion_regions,
    }


def build_face_micro_changes_v3_1(previous_gray, current_gray, v3_face_parts: dict[str, object] | None, settings: MotionSettings, track: dict[str, object]) -> dict[str, object] | None:
    if not settings.micro_face_enabled:
        return None
    if previous_gray is None or current_gray is None or np is None:
        return None
    if not isinstance(v3_face_parts, dict):
        return None
    parts = v3_face_parts.get("parts")
    if not isinstance(parts, dict):
        return None
    target_names = [
        "left_eyebrow",
        "right_eyebrow",
        "left_eye",
        "right_eye",
        "left_iris",
        "right_iris",
        "nose_bridge",
        "nose_tip",
        "mouth",
        "upper_lip",
        "lower_lip",
        "chin",
    ]
    part_changes = {}
    active_part_count = 0
    changed_total = 0
    pixel_total = 0
    weighted_diff_sum = 0.0
    max_abs_diff = 0.0
    sampled_points = []
    for name in target_names:
        box = parts.get(name)
        if not isinstance(box, dict):
            continue
        stats = micro_change_stats_for_box(previous_gray, current_gray, box, settings)
        if stats is None:
            continue
        part_changes[name] = stats
        changed_total += int(stats["changed_pixels"])
        pixel_total += int(stats["total_pixels"])
        weighted_diff_sum += float(stats["mean_abs_diff"]) * int(stats["total_pixels"])
        max_abs_diff = max(max_abs_diff, float(stats["max_abs_diff"]))
        if stats["active"]:
            active_part_count += 1
        if len(sampled_points) < settings.micro_face_point_limit:
            sampled_points.extend(stats.get("sampled_points", [])[: settings.micro_face_point_limit - len(sampled_points)])
    if not part_changes:
        return None
    change_ratio = changed_total / max(1, pixel_total)
    mean_abs_diff = weighted_diff_sum / max(1, pixel_total)
    history = list(track.get("face_micro_history") or [])
    history.append(change_ratio)
    history = history[-12:]
    track["face_micro_history"] = history
    detected = active_part_count > 0 and changed_total >= settings.micro_face_min_changed_pixels
    return {
        "model": "v3_1_face_micro_changes",
        "source": "frame_diff_inside_v3_face_part_rois",
        "face_part_source": str(v3_face_parts.get("source", "unknown")),
        "face_part_precision": str(v3_face_parts.get("precision", "unknown")),
        "actual_face_detection": bool(v3_face_parts.get("actual_face_detection", False)),
        "interpretation_contract": {
            "measurement": "bounded_roi_frame_diff",
            "not_expression_recognition": True,
            "not_subtle_expression_judgment": True,
            "not_emotion_analysis": True,
            "not_gaze_tracking": True,
        },
        "available": True,
        "detected": bool(detected),
        "active_part_count": int(active_part_count),
        "part_count": int(len(part_changes)),
        "changed_pixels": int(changed_total),
        "total_pixels": int(pixel_total),
        "change_ratio": round(float(change_ratio), 8),
        "mean_abs_diff": round(float(mean_abs_diff), 6),
        "max_abs_diff": round(float(max_abs_diff), 6),
        "history_mean_change_ratio": round(sum(history) / max(1, len(history)), 8),
        "thresholds": {
            "pixel_threshold": int(settings.micro_pixel_threshold),
            "min_changed_pixels": int(settings.micro_face_min_changed_pixels),
            "min_region_ratio": float(settings.micro_face_min_region_ratio),
            "point_limit": int(settings.micro_face_point_limit),
        },
        "parts": part_changes,
        "sampled_points": sampled_points[: settings.micro_face_point_limit],
        "feedback_target": "motion_profile.micro_face_min_region_ratio",
    }


def micro_change_stats_for_box(previous_gray, current_gray, box: dict[str, object], settings: MotionSettings) -> dict[str, object] | None:
    bounds = clipped_box_to_shape(box, current_gray.shape)
    if bounds is None:
        return None
    x, y, width, height = bounds
    previous_roi = previous_gray[y : y + height, x : x + width]
    current_roi = current_gray[y : y + height, x : x + width]
    if previous_roi.size == 0 or current_roi.size == 0:
        return None
    diff = np.abs(current_roi.astype(np.int16) - previous_roi.astype(np.int16))
    mask = diff >= int(settings.micro_pixel_threshold)
    changed_pixels = int(mask.sum())
    total_pixels = int(mask.size)
    change_ratio = changed_pixels / max(1, total_pixels)
    active = changed_pixels >= settings.micro_face_min_changed_pixels and change_ratio >= settings.micro_face_min_region_ratio
    points = []
    if changed_pixels > 0:
        coordinates = np.argwhere(mask)
        step = max(1, int(len(coordinates) / max(1, settings.micro_face_point_limit)))
        for row, col in coordinates[::step][: settings.micro_face_point_limit]:
            points.append({"x": int(x + col), "y": int(y + row)})
    return {
        "bounds": {"x": int(x), "y": int(y), "width": int(width), "height": int(height)},
        "active": bool(active),
        "changed_pixels": changed_pixels,
        "total_pixels": total_pixels,
        "change_ratio": round(float(change_ratio), 8),
        "mean_abs_diff": round(float(diff.mean()), 6),
        "max_abs_diff": round(float(diff.max()), 6),
        "sampled_points": points,
    }


def clipped_box_to_shape(box: dict[str, object], shape) -> tuple[int, int, int, int] | None:
    height_limit, width_limit = int(shape[0]), int(shape[1])
    x = int(round(float(box.get("x", 0) or 0)))
    y = int(round(float(box.get("y", 0) or 0)))
    width = max(1, int(round(float(box.get("width", 1) or 1))))
    height = max(1, int(round(float(box.get("height", 1) or 1))))
    left = max(0, min(width_limit - 1, x))
    top = max(0, min(height_limit - 1, y))
    right = max(left + 1, min(width_limit, x + width))
    bottom = max(top + 1, min(height_limit, y + height))
    if right <= left or bottom <= top:
        return None
    return left, top, right - left, bottom - top


def expanded_box(box: dict[str, object], expansion_ratio: float = 0.12) -> dict[str, int]:
    x = float(box.get("x", 0) or 0)
    y = float(box.get("y", 0) or 0)
    width = max(1.0, float(box.get("width", 1) or 1))
    height = max(1.0, float(box.get("height", 1) or 1))
    pad_x = width * float(expansion_ratio)
    pad_y = height * float(expansion_ratio)
    return bounds_to_dict((x - pad_x, y - pad_y, width + pad_x * 2, height + pad_y * 2))


def relative_workspace_path(path: Path) -> str:
    path = Path(path)
    try:
        return path.resolve().relative_to(DEFAULT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def face_debug_crop_reasons(v3_face_parts: dict[str, object]) -> list[str]:
    reasons = []
    precision = str(v3_face_parts.get("precision", "unknown"))
    if precision == "estimated_proportional_roi":
        reasons.append("estimated_proportional_roi")
    if v3_face_parts.get("actual_face_detection") is not True:
        reasons.append("actual_face_detection_false")
    refinement = v3_face_parts.get("v3_face_refinement")
    if not isinstance(refinement, dict):
        reasons.append("missing_face_refinement")
    elif refinement.get("status") != "detected":
        reasons.append(f"face_refinement_{refinement.get('status', 'unknown')}")
    if not isinstance(v3_face_parts.get("detail_refinement"), dict):
        reasons.append("eye_pair_detail_missing")
    return reasons


def write_face_debug_crops(
    frame,
    v3_face_parts: dict[str, object],
    settings: MotionSettings,
    *,
    session_id: str,
    frame_index: int,
    track_id: int,
    crop_index: int,
    reasons: list[str],
) -> dict[str, object] | None:
    if cv2 is None or frame is None:
        return None
    parts = v3_face_parts.get("parts")
    if not isinstance(parts, dict) or not isinstance(parts.get("face"), dict):
        return None
    base_dir = Path(settings.face_debug_crop_dir) / f"session-{session_id}"
    base_dir.mkdir(parents=True, exist_ok=True)
    stem = f"frame-{int(frame_index):06d}-track-{int(track_id):04d}-crop-{int(crop_index):04d}"
    target_boxes = {
        "face": expanded_box(parts["face"], 0.14),
        "left_eye": parts.get("left_eye"),
        "right_eye": parts.get("right_eye"),
        "nose_tip": parts.get("nose_tip"),
        "mouth": parts.get("mouth"),
    }
    crops: dict[str, str] = {}
    quality = max(30, min(95, int(settings.face_debug_crop_jpeg_quality)))
    for name, box in target_boxes.items():
        if not isinstance(box, dict):
            continue
        bounds = clipped_box_to_shape(box, frame.shape)
        if bounds is None:
            continue
        x, y, width, height = bounds
        crop = frame[y : y + height, x : x + width]
        if crop.size == 0:
            continue
        crop_path = base_dir / f"{stem}-{name}.jpg"
        ok = cv2.imwrite(str(crop_path), crop, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if ok:
            crops[name] = relative_workspace_path(crop_path)
    if not crops:
        return None
    metadata = {
        "schema": "face_debug_crop_v1",
        "enabled": True,
        "artifact_scope": "bounded_debug_crop",
        "reason": list(reasons),
        "session_id": str(session_id),
        "frame_index": int(frame_index),
        "track_id": int(track_id),
        "crop_index": int(crop_index),
        "process_size": {"width": PROCESS_SIZE[0], "height": PROCESS_SIZE[1]},
        "not_full_frame": True,
        "pixel_basis": "processed_320x180_gray_frame",
        "crops": crops,
        "source_precision": str(v3_face_parts.get("precision", "unknown")),
        "actual_face_detection": bool(v3_face_parts.get("actual_face_detection", False)),
        "storage_contract": {
            "production_default": "disabled",
            "intended_use": "failure_or_uncertain_face_roi_evidence",
            "vector_keeps_only_paths": True,
        },
    }
    meta_path = base_dir / f"{stem}-meta.json"
    meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    metadata["meta_path"] = relative_workspace_path(meta_path)
    return metadata


def classify_non_person_object_v2_2(bounds: tuple[int, int, int, int], classification: dict[str, object], *, frame=None) -> dict[str, object]:
    x, y, width, height = bounds
    aspect_ratio = width / max(1, height)
    height_ratio = height / PROCESS_SIZE[1]
    width_ratio = width / PROCESS_SIZE[0]
    area_ratio = (width * height) / (PROCESS_SIZE[0] * PROCESS_SIZE[1])
    if height_ratio < 0.18 and width_ratio > 0.18:
        name = "book_or_keyboard"
        family = "flat_object"
        confidence = 0.42
    elif width_ratio > 0.35 and height_ratio > 0.18 and aspect_ratio > 1.4:
        name = "monitor_or_table"
        family = "wide_furniture_or_screen"
        confidence = 0.46
    elif 0.55 <= aspect_ratio <= 1.35 and 0.18 <= height_ratio <= 0.55:
        name = "chair_or_box"
        family = "furniture_or_box"
        confidence = 0.44
    elif aspect_ratio < 0.42 and height_ratio > 0.22:
        name = "bottle_or_stand"
        family = "vertical_object"
        confidence = 0.40
    elif area_ratio < 0.02:
        name = "small_object"
        family = "small_object"
        confidence = 0.32
    else:
        name = "unknown_object"
        family = "unknown"
        confidence = 0.25
    return {
        "model": "v2_2_object",
        "source": "shape_prior_coco_style_candidate",
        "name": name,
        "family": family,
        "confidence": round(confidence, 6),
        "features": {"aspect_ratio": round(aspect_ratio, 6), "height_ratio": round(height_ratio, 6), "width_ratio": round(width_ratio, 6), "area_ratio": round(area_ratio, 8)},
        "coco_hint": {"candidate_names": candidate_coco_names_for_family(family), "requires_detector_for_final_label": True},
    }


def candidate_coco_names_for_family(family: str) -> list[str]:
    mapping = {
        "flat_object": ["book", "keyboard", "remote", "cell_phone"],
        "wide_furniture_or_screen": ["tv", "dining_table", "bench"],
        "furniture_or_box": ["chair", "couch", "suitcase"],
        "vertical_object": ["bottle", "vase", "potted_plant"],
        "small_object": ["mouse", "cup", "cell_phone"],
    }
    return mapping.get(family, ["unknown_object"])


def build_track_vector(
    *,
    session_id: str,
    track_id: int,
    frame_index: int,
    timestamp: float,
    monotonic_ns: int | None,
    region,
    previous_centroid,
    previous_timestamp,
    start_centroid,
    motion_point_count: int,
    hits: int,
    object_label: str,
    object_confidence: float,
    classification: dict[str, object],
    v2_1_body_parts: dict[str, object] | None = None,
    v2_2_object: dict[str, object] | None = None,
    v3_face_parts: dict[str, object] | None = None,
    v3_face_micro_changes: dict[str, object] | None = None,
    semantic_meta: dict[str, object] | None = None,
    recognition_meta: dict[str, object] | None = None,
    compute_source: dict[str, object] | None = None,
) -> dict[str, object]:
    previous = previous_centroid if previous_centroid is not None else region.centroid
    dt = 0.0 if previous_timestamp is None else max(0.0, timestamp - previous_timestamp)
    dx = float(region.centroid[0] - previous[0])
    dy = float(region.centroid[1] - previous[1])
    speed = 0.0 if dt <= 0 else math.hypot(dx, dy) / dt
    sx, sy = start_centroid
    bx, by, bw, bh = region.bounds
    vector = {
        "type": "track_vector",
        "schema": TRACK_VECTOR_SCHEMA,
        "model_version": "motion_v1_v2_v3_layered_presence",
        "model_layers": ["v1_person_presence", "v2_1_body_parts", "v2_2_object", "v3_face_parts"],
        "session_id": str(session_id),
        "track_id": int(track_id),
        "frame_index": int(frame_index),
        "timestamp": float(timestamp),
        "timestamp_monotonic_ns": int(monotonic_ns or 0),
        "sync": {"clock": "time.time+time.monotonic_ns", "timestamp_source": "camera_frame_processed"},
        "object_label": object_label,
        "object_confidence": round(float(object_confidence), 6),
        "primary_label": {
            "category": "person" if object_label == "person" else "non_person",
            "name": object_label,
            "confidence": round(float(object_confidence), 6),
            "source": "motion_v1_shape",
            "final_detector_backed": False,
            "requires_detector_for_final_label": True,
            "environment_dependent_shape_gate": True,
        },
        "runtime_artifact_contract": runtime_artifact_contract(),
        "model_interpretation_contract": learned_motion_model_contract(),
        "person_classification": classification,
        "centroid": {"x": round(float(region.centroid[0]), 3), "y": round(float(region.centroid[1]), 3)},
        "normalized_centroid": {"x": round(float(region.centroid[0]) / PROCESS_SIZE[0], 6), "y": round(float(region.centroid[1]) / PROCESS_SIZE[1], 6)},
        "delta": {"x": round(dx, 3), "y": round(dy, 3), "dt": round(dt, 6)},
        "velocity": {"x": 0.0 if dt <= 0 else round(dx / dt, 3), "y": 0.0 if dt <= 0 else round(dy / dt, 3), "speed": round(speed, 3)},
        "displacement_from_start": {"x": round(float(region.centroid[0] - sx), 3), "y": round(float(region.centroid[1] - sy), 3)},
        "bounds": {"x": int(bx), "y": int(by), "width": int(bw), "height": int(bh), "area": int(bw * bh)},
        "changed_pixels": int(region.changed_pixels),
        "motion_ratio": round(float(region.motion_ratio), 8),
        "motion_point_count": int(motion_point_count),
        "hits": int(hits),
    }
    if recognition_meta:
        vector["recognition"] = recognition_meta
    if v2_1_body_parts is not None:
        vector["v2_1_body_parts"] = v2_1_body_parts
    if v2_2_object is not None:
        vector["v2_2_object"] = v2_2_object
    if v3_face_parts is not None:
        vector["v3_face_parts"] = v3_face_parts
    if v3_face_micro_changes is not None:
        vector["v3_face_micro_changes"] = v3_face_micro_changes
    if semantic_meta:
        vector["optimization"] = semantic_meta
    if compute_source:
        vector["compute_source"] = compute_source
    return vector


def should_render_track(track: MotionTrackView) -> bool:
    return True


def classify_expression_label(micro_motion: dict[str, object] | None, vector: dict[str, object] | None = None) -> dict[str, object]:
    return {"label": "not_supported_in_v3_layered", "available": False, "confidence": 0.0, "source": "motion_v1_v2_v3_layered_presence"}


























