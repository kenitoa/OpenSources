import datetime as _datetime
import importlib.util
import json
import math
import os
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from audio_core import AudioAnalysis, analyze_pcm16_audio


DEFAULT_AUDIO_PROFILE_PATH = Path(__file__).resolve().parent / "audio_profile.json"
DEFAULT_AUDIO_MODEL_PATH = Path(__file__).resolve().parent / "audio_model_weights.json"
DEFAULT_RUNTIME_DETECTOR_TASK_PATH = Path(__file__).resolve().parents[2] / "data" / "runtimeTasks" / "camera-audio-detector-latest.task"
_AUDIO_MODEL_CACHE = {"path": None, "mtime": None, "model": None}
DEFAULT_AUDIO_DATA_DIR = Path(__file__).resolve().parents[2] / "data" / "rowData"
PAIRED_DATA_IO_PATH = Path(__file__).resolve().parents[2] / "analyzer" / "paired_data_io.py"
_paired_spec = importlib.util.spec_from_file_location("paired_data_io", PAIRED_DATA_IO_PATH)
paired_data_io = importlib.util.module_from_spec(_paired_spec)
_paired_spec.loader.exec_module(paired_data_io)
DEFAULT_PAIRED_DATA_PATH = paired_data_io.DEFAULT_PAIRED_DATA_PATH
DEFAULT_AUDIO_SESSION_MAX_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True)
class AudioSettings:
    rms_threshold: float = 0.015
    peak_threshold: float = 0.04
    confirmation_chunks: int = 2
    silence_hold_chunks: int = 8
    min_event_chunks: int = 2
    clipping_ratio_threshold: float = 0.01


@dataclass(frozen=True)
class AudioDetection:
    state_text: str
    score_text: str
    vector: dict[str, object] | None
    analysis: AudioAnalysis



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
    json_model_exists = DEFAULT_AUDIO_MODEL_PATH.exists()
    selected_source = "runtime_task_package" if runtime_task_exists else "json_weight_model" if json_model_exists else "signal_baseline_only"
    return {
        "priority": [
            "data/runtimeTasks/camera-audio-detector-latest.task",
            "Audio/audio detector/audio_model_weights.json",
            "Audio/audio detector/audio_profile.json",
            "rms_peak_zcr_baseline",
        ],
        "selected_source": selected_source,
        "runtime_task_path": str(DEFAULT_RUNTIME_DETECTOR_TASK_PATH),
        "runtime_task_exists": runtime_task_exists,
        "json_weight_model_path": str(DEFAULT_AUDIO_MODEL_PATH),
        "json_weight_model_exists": json_model_exists,
        "profile_path": str(Path(__file__).resolve().parent / "audio_profile.json"),
        "profile_exists": (Path(__file__).resolve().parent / "audio_profile.json").exists(),
    }


def learned_audio_model_contract() -> dict[str, object]:
    return {
        "role": "bounded_confidence_adjustment",
        "baseline": "rms_peak_zcr_frame_evidence",
        "not_neural_network": True,
        "not_stt": True,
        "not_semantic_or_emotion_analysis": True,
        "runtime_format": "stdlib_json_logistic_weights",
        "uses_quantized_weight_copy": True,
    }


def load_audio_weight_model(model_path: Path | str = DEFAULT_AUDIO_MODEL_PATH) -> dict[str, object]:
    candidates = []
    if Path(model_path) == DEFAULT_AUDIO_MODEL_PATH and DEFAULT_RUNTIME_DETECTOR_TASK_PATH.exists():
        candidates.append((DEFAULT_RUNTIME_DETECTOR_TASK_PATH, "task"))
    candidates.append((Path(model_path), "json"))
    for path, kind in candidates:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        cache_key = f"{kind}:{path}"
        if _AUDIO_MODEL_CACHE["path"] == cache_key and _AUDIO_MODEL_CACHE["mtime"] == mtime:
            return _AUDIO_MODEL_CACHE["model"] or {}
        if kind == "task":
            model = load_model_from_detector_task(path, "audio")
        else:
            try:
                model = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                model = {}
            if model.get("schema") != "detector_weight_model_v1" or model.get("status") not in {"ready", "single_class"}:
                model = {}
        if model:
            _AUDIO_MODEL_CACHE.update({"path": cache_key, "mtime": mtime, "model": model})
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


def learned_speech_probability(analysis: AudioAnalysis) -> float | None:
    return score_weight_model(load_audio_weight_model(), {
        "rms": analysis.rms,
        "peak": analysis.peak,
        "dbfs_norm": max(0.0, min(1.0, (analysis.dbfs + 120.0) / 120.0)),
        "zero_crossing_rate": analysis.zero_crossing_rate,
        "duration_seconds": analysis.duration_seconds,
        "clipping_ratio": analysis.clipping_ratio,
        "speech_frame_rate": analysis.speech_frame_rate,
    })

def dependencies_ready() -> bool:
    return True


def get_int_env(*names, default, minimum=None, maximum=None):
    for name in names:
        raw_value = os.environ.get(name)
        if raw_value in (None, ""):
            continue
        try:
            value = int(raw_value)
        except ValueError:
            continue
        if minimum is not None:
            value = max(minimum, value)
        if maximum is not None:
            value = min(maximum, value)
        return value
    return default


def get_audio_session_max_bytes():
    return get_int_env(
        "CAMERA_INTERFACE_AUDIO_SESSION_MAX_BYTES",
        "AUDIO_INTERFACE_SESSION_MAX_BYTES",
        default=DEFAULT_AUDIO_SESSION_MAX_BYTES,
        minimum=4096,
    )


def load_audio_profile(profile_path: Path | str = DEFAULT_AUDIO_PROFILE_PATH) -> dict[str, object]:
    try:
        profile = json.loads(Path(profile_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if profile.get("type") != "audio_analyzer_profile":
        return {}
    recommendations = profile.get("recommendations")
    return recommendations if isinstance(recommendations, dict) else {}


def audio_settings_from_profile(profile_path: Path | str = DEFAULT_AUDIO_PROFILE_PATH) -> AudioSettings:
    recommendations = load_audio_profile(profile_path)
    defaults = AudioSettings()
    if not recommendations:
        return defaults
    return AudioSettings(
        rms_threshold=float(recommendations.get("rms_threshold", defaults.rms_threshold)),
        peak_threshold=float(recommendations.get("peak_threshold", defaults.peak_threshold)),
        confirmation_chunks=int(recommendations.get("confirmation_chunks", defaults.confirmation_chunks)),
        silence_hold_chunks=int(recommendations.get("silence_hold_chunks", defaults.silence_hold_chunks)),
        min_event_chunks=int(recommendations.get("min_event_chunks", defaults.min_event_chunks)),
        clipping_ratio_threshold=float(
            recommendations.get("clipping_ratio_threshold", defaults.clipping_ratio_threshold)
        ),
    )


class AudioDetectorFeature:
    def __init__(
        self,
        audio_data_dir: Path | str | None = None,
        session_context: dict[str, object] | None = None,
        session_max_bytes: int | None = None,
        paired_data_path: Path | str | None = None,
    ):
        self.audio_data_dir = Path(audio_data_dir) if audio_data_dir is not None else DEFAULT_AUDIO_DATA_DIR
        self.paired_data_path = Path(paired_data_path) if paired_data_path is not None else DEFAULT_PAIRED_DATA_PATH
        self.session_context = dict(session_context or {})
        self.session_max_bytes = int(session_max_bytes or get_audio_session_max_bytes())
        self.session_id = uuid.uuid4().hex[:12]
        self.session_path = None
        self.session_stamp = None
        self.session_part = 1
        self.chunk_index = 0
        self.next_event_id = 1
        self.active_event_id = None
        self.active_hits = 0
        self.silence_chunks = 0
        self.event_chunk_count = 0
        self.started_at = time.time()
        self.started_at_monotonic_ns = time.monotonic_ns()

    def reset(self, session_context: dict[str, object] | None = None):
        if session_context is not None:
            self.session_context = dict(session_context)
        self.session_id = uuid.uuid4().hex[:12]
        self.session_path = None
        self.session_stamp = None
        self.session_part = 1
        self.chunk_index = 0
        self.next_event_id = 1
        self.active_event_id = None
        self.active_hits = 0
        self.silence_chunks = 0
        self.event_chunk_count = 0
        self.started_at = time.time()
        self.started_at_monotonic_ns = time.monotonic_ns()

    def set_session_context(self, session_context: dict[str, object] | None, *, reset: bool = False):
        self.session_context = dict(session_context or {})
        if reset:
            self.reset(self.session_context)

    def process_chunk(
        self,
        raw_bytes: bytes,
        *,
        sample_rate: int,
        channels: int,
        settings: AudioSettings | None = None,
        timestamp: float | None = None,
        monotonic_ns: int | None = None,
    ) -> AudioDetection:
        settings = settings or AudioSettings()
        timestamp = time.time() if timestamp is None else timestamp
        monotonic_ns = time.monotonic_ns() if monotonic_ns is None else int(monotonic_ns)
        self.chunk_index += 1
        analysis = analyze_pcm16_audio(
            raw_bytes,
            sample_rate=sample_rate,
            channels=channels,
            rms_threshold=settings.rms_threshold,
            peak_threshold=settings.peak_threshold,
            clipping_ratio_threshold=settings.clipping_ratio_threshold,
        )
        model_probability = learned_speech_probability(analysis)
        strong_signal = analysis.rms >= settings.rms_threshold * 1.25 or analysis.peak >= settings.peak_threshold * 1.25
        weak_signal = analysis.rms < settings.rms_threshold * 1.15 and analysis.peak < settings.peak_threshold * 1.15
        if model_probability is not None and model_probability >= 0.85 and not analysis.speech_detected and not weak_signal:
            analysis = replace(analysis, speech_detected=True, silence_detected=False)
        elif model_probability is not None and model_probability <= 0.08 and analysis.speech_detected and not strong_signal:
            analysis = replace(analysis, speech_detected=False, silence_detected=True)
        record_all_chunks = bool(self.session_context.get("record_all_chunks"))

        if analysis.speech_detected:
            self.active_hits += 1
            self.silence_chunks = 0
            if self.active_event_id is None:
                self.active_event_id = self.next_event_id
                self.next_event_id += 1
                self.event_chunk_count = 0
        else:
            self.silence_chunks += 1
            if self.silence_chunks > settings.silence_hold_chunks:
                self.active_event_id = None
                self.active_hits = 0
                self.event_chunk_count = 0

        confirmed = (
            self.active_event_id is not None
            and self.active_hits >= max(1, settings.confirmation_chunks)
            and analysis.speech_detected
        )
        if confirmed:
            self.event_chunk_count += 1
            vector = build_audio_vector(
                session_id=self.session_id,
                session_context=self.session_context,
                event_id=self.active_event_id,
                chunk_index=self.chunk_index,
                timestamp=timestamp,
                monotonic_ns=monotonic_ns,
                sample_rate=sample_rate,
                channels=channels,
                active_hits=self.active_hits,
                silence_chunks=self.silence_chunks,
                event_chunk_count=self.event_chunk_count,
                analysis=analysis,
            )
            self._record_audio_vector(vector, settings)
            return AudioDetection(
                state_text="speech",
                score_text=f"rms {analysis.rms * 100:.1f}% / peak {analysis.peak * 100:.1f}%",
                vector=vector,
                analysis=analysis,
            )

        if record_all_chunks:
            vector = build_audio_vector(
                session_id=self.session_id,
                session_context=self.session_context,
                event_id=self.active_event_id or 0,
                chunk_index=self.chunk_index,
                timestamp=timestamp,
                monotonic_ns=monotonic_ns,
                sample_rate=sample_rate,
                channels=channels,
                active_hits=self.active_hits,
                silence_chunks=self.silence_chunks,
                event_chunk_count=self.event_chunk_count,
                analysis=analysis,
                confirmed=False,
            )
            self._record_audio_vector(vector, settings)
            state = "speaking_observed" if analysis.speech_detected else "ambient_observed"
            return AudioDetection(
                state_text=state,
                score_text=f"rms {analysis.rms * 100:.1f}% / peak {analysis.peak * 100:.1f}%",
                vector=vector,
                analysis=analysis,
            )

        state = "confirming" if self.active_event_id is not None else "quiet"
        return AudioDetection(
            state_text=state,
            score_text=f"rms {analysis.rms * 100:.1f}% / peak {analysis.peak * 100:.1f}%",
            vector=None,
            analysis=analysis,
        )

    def _record_audio_vector(self, vector: dict[str, object], settings: AudioSettings):
        record = {"type": "audio_vector", **vector}
        self.session_path = self.paired_data_path
        pair_id = f"{self.session_id}:chunk:{record.get('chunk_index')}:event:{record.get('event_id')}"
        try:
            paired_data_io.append_audio_line(
                self.paired_data_path,
                record,
                pair_id=pair_id,
                line_index=2,
                source={"session_id": self.session_id, "record_source": "audio_detector"},
            )
        except OSError:
            self.session_path = None
    def _ensure_session_path(self, settings: AudioSettings):
        if self.session_path is not None:
            return self.session_path
        try:
            self.audio_data_dir.mkdir(parents=True, exist_ok=True)
            if self.session_stamp is None:
                self.session_stamp = _datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.session_path = self._session_path_for_part()
            self._write_session_start(settings)
        except OSError:
            self.session_path = None
            return None
        return self.session_path

    def _rotate_session_if_needed(self, settings: AudioSettings, *, incoming_bytes: int):
        path = self._ensure_session_path(settings)
        if path is None:
            return None
        try:
            current_size = path.stat().st_size
        except OSError:
            self.session_path = None
            return None
        if current_size > 0 and current_size + incoming_bytes > self.session_max_bytes:
            self.session_part += 1
            self.session_path = self._session_path_for_part()
            try:
                self._write_session_start(settings, rotate_reason="max_bytes")
            except OSError:
                self.session_path = None
                return None
        return self.session_path

    def _session_path_for_part(self):
        if self.session_part <= 1:
            return self.audio_data_dir / f"audio-session-{self.session_stamp}-{self.session_id}.jsonl"
        return self.audio_data_dir / (
            f"audio-session-{self.session_stamp}-{self.session_id}-part{self.session_part:04d}.jsonl"
        )

    def _write_session_start(self, settings: AudioSettings, *, rotate_reason: str | None = None):
        metadata = {
            "type": "session_start",
            "session_id": self.session_id,
            "session_part": self.session_part,
            "created_at": _datetime.datetime.now(_datetime.timezone.utc).isoformat(),
            "schema": "audio_vector_v1",
            "context": self.session_context,
            "session_limits": {
                "max_bytes": self.session_max_bytes,
                "rotate_reason": rotate_reason,
            },
            "settings": {
                "rms_threshold": settings.rms_threshold,
                "peak_threshold": settings.peak_threshold,
                "confirmation_chunks": settings.confirmation_chunks,
                "silence_hold_chunks": settings.silence_hold_chunks,
                "min_event_chunks": settings.min_event_chunks,
                "clipping_ratio_threshold": settings.clipping_ratio_threshold,
            },
        }
        with self.session_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(metadata, ensure_ascii=True, separators=(",", ":")) + "\n")


def build_audio_vector(
    *,
    session_id: str,
    session_context: dict[str, object] | None = None,
    event_id: int,
    chunk_index: int,
    timestamp: float,
    monotonic_ns: int | None,
    sample_rate: int,
    channels: int,
    active_hits: int,
    silence_chunks: int,
    event_chunk_count: int,
    analysis: AudioAnalysis,
    confirmed: bool = True,
) -> dict[str, object]:
    vector = {
        "schema": "audio_vector_v1",
        "session_id": session_id,
        "context": dict(session_context or {}),
        "event_id": int(event_id),
        "chunk_index": int(chunk_index),
        "timestamp": round(float(timestamp), 6),
        "timestamp_monotonic_ns": int(monotonic_ns or 0),
        "sync": {"clock": "time.time+time.monotonic_ns", "timestamp_source": "audio_callback_chunk"},
        "processing_contract": {
            "path": "live_pcm_callback",
            "input": "raw_pcm16_microphone_chunk",
            "uses_filtered_wav": False,
            "filtered_wav_role": "offline_analyzer_review_only",
            "detection_basis": "rms_peak_zcr_frame_evidence",
            "not_stt": True,
            "not_semantic_or_emotion_analysis": True,
        },
        "runtime_artifact_contract": runtime_artifact_contract(),
        "model_interpretation_contract": learned_audio_model_contract(),
        "sample_rate": int(sample_rate),
        "channels": int(channels),
        "duration_seconds": round(float(analysis.duration_seconds), 6),
        "sample_count": int(analysis.sample_count),
        "active_hits": int(active_hits),
        "silence_chunks": int(silence_chunks),
        "event_chunk_count": int(event_chunk_count),
        "confirmed": bool(confirmed),
        "record_kind": "confirmed_speech" if confirmed else "overlay_observation",
        "rms": round(float(analysis.rms), 8),
        "peak": round(float(analysis.peak), 8),
        "dbfs": round(float(analysis.dbfs), 6),
        "zero_crossing_rate": round(float(analysis.zero_crossing_rate), 8),
        "speech_detected": bool(analysis.speech_detected),
        "clipping_detected": bool(analysis.clipping_detected),
        "clipping_ratio": round(float(analysis.clipping_ratio), 8),
        "frame_evidence": {
            "frame_ms": 20,
            "frame_count": int(analysis.frame_count),
            "speech_frame_count": int(analysis.speech_frame_count),
            "speech_frame_rate": round(float(analysis.speech_frame_rate), 6),
            "stable_speech_detected": bool(analysis.stable_speech_detected),
        },
    }
    vector["secondary_labels"] = build_audio_secondary_labels(analysis)
    return vector


def build_audio_secondary_labels(analysis: AudioAnalysis) -> dict[str, object]:
    return {
        "level": 2,
        "basis": "motion_overlay_person_context",
        "speech": {
            "label": "speaking" if analysis.speech_detected else "not_speaking",
            "available": True,
            "confidence": speech_confidence(analysis),
            "source": "audio_rms_peak_frame_evidence",
        },
        "tone": classify_tone_proxy(analysis),
    }


def speech_confidence(analysis: AudioAnalysis) -> float:
    if not analysis.speech_detected:
        return 0.3
    rms_score = min(1.0, analysis.rms / 0.08)
    peak_score = min(1.0, analysis.peak / 0.18)
    frame_score = min(1.0, max(0.0, analysis.speech_frame_rate))
    return round(max(0.45, min(0.92, rms_score * 0.35 + peak_score * 0.35 + frame_score * 0.30)), 6)


def classify_tone_proxy(analysis: AudioAnalysis) -> dict[str, object]:
    if not analysis.speech_detected:
        return {
            "label": "not_observed",
            "available": False,
            "confidence": 0.0,
            "source": "audio_rms_peak_zcr",
            "interpretation_contract": tone_proxy_contract(),
        }
    if analysis.clipping_detected or analysis.peak >= 0.65:
        label = "loud_or_clipped"
        confidence = 0.65
    elif analysis.rms >= 0.08:
        label = "strong_voice"
        confidence = 0.6
    elif analysis.zero_crossing_rate >= 0.18:
        label = "sharp_or_noisy_voice"
        confidence = 0.45
    else:
        label = "normal_voice"
        confidence = 0.5
    return {
        "label": label,
        "available": True,
        "confidence": confidence,
        "source": "audio_rms_peak_zcr",
        "interpretation_contract": tone_proxy_contract(),
        "rms": round(float(analysis.rms), 8),
        "peak": round(float(analysis.peak), 8),
        "zero_crossing_rate": round(float(analysis.zero_crossing_rate), 8),
    }


def tone_proxy_contract() -> dict[str, object]:
    return {
        "basis": "rms_peak_zcr_signal_proxy",
        "not_stt": True,
        "not_semantic_analysis": True,
        "not_emotion_analysis": True,
        "not_speaker_identity": True,
        "not_language_understanding": True,
    }











