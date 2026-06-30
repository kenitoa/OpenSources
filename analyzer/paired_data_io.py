import datetime as _datetime
import json
import os
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = WORKSPACE_ROOT / "data"
DEFAULT_PAIRED_DATA_PATH = DATA_ROOT / "camera-audio-pairs.jsonl"
DEFAULT_PAIR_ARCHIVE_DIR = DATA_ROOT / "pairArchives"
DEFAULT_PAIR_MAX_BYTES = 12 * 1024 * 1024
PAIR_LINE_SCHEMA = "camera_audio_pair_line_v1"
PAIR_HEADER_SCHEMA = "camera_audio_pair_lines_v1"
TRACK_ROLE = "track data"
AUDIO_ROLE = "audio data"


def utc_now():
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def get_pair_max_bytes():
    raw_value = os.environ.get("CAMERA_INTERFACE_PAIR_JSONL_MAX_BYTES")
    if raw_value in (None, ""):
        return DEFAULT_PAIR_MAX_BYTES
    try:
        value = int(raw_value)
    except ValueError:
        return DEFAULT_PAIR_MAX_BYTES
    return max(0, value)


def is_default_pair_path(path):
    try:
        return Path(path).resolve() == DEFAULT_PAIRED_DATA_PATH.resolve()
    except OSError:
        return Path(path) == DEFAULT_PAIRED_DATA_PATH


def archive_path_for_pair_file(path):
    stamp = _datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    DEFAULT_PAIR_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    candidate = DEFAULT_PAIR_ARCHIVE_DIR / f"camera-audio-pairs-{stamp}.jsonl"
    suffix = 2
    while candidate.exists():
        candidate = DEFAULT_PAIR_ARCHIVE_DIR / f"camera-audio-pairs-{stamp}-{suffix}.jsonl"
        suffix += 1
    return candidate


def rotate_pair_file_if_needed(path, *, incoming_bytes):
    path = Path(path)
    if not is_default_pair_path(path):
        return None
    max_bytes = get_pair_max_bytes()
    if max_bytes <= 0 or not path.exists():
        return None
    try:
        current_size = path.stat().st_size
    except OSError:
        return None
    if current_size <= 0 or current_size + int(incoming_bytes or 0) <= max_bytes:
        return None
    archive_path = archive_path_for_pair_file(path)
    path.replace(archive_path)
    return archive_path


def pair_line_paths(path):
    path = Path(path)
    if not is_default_pair_path(path):
        return [path]
    paths = []
    if DEFAULT_PAIR_ARCHIVE_DIR.exists():
        paths.extend(sorted(DEFAULT_PAIR_ARCHIVE_DIR.glob("camera-audio-pairs-*.jsonl")))
    paths.append(path)
    return paths


def make_pair_line(*, role, record, pair_id=None, line_index=None, sync=None, source=None):
    record = dict(record or {})
    return {
        "type": "camera_audio_pair_line",
        "schema": PAIR_LINE_SCHEMA,
        "pair_id": pair_id,
        "line_index": line_index,
        "role": role,
        "timestamp_monotonic_ns": int(record.get("timestamp_monotonic_ns", 0) or 0),
        "generated_at": utc_now(),
        "sync": dict(sync or {}),
        "source": dict(source or {}),
        "record": record,
    }


def write_pair_header(path, *, mode="w", purpose="camera_audio_two_line_records"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    header = {
        "type": "session_start",
        "schema": PAIR_HEADER_SCHEMA,
        "created_at": utc_now(),
        "purpose": purpose,
        "line_contract": [TRACK_ROLE, AUDIO_ROLE],
    }
    with path.open(mode, encoding="utf-8") as handle:
        handle.write(json.dumps(header, ensure_ascii=True, separators=(",", ":")) + "\n")
    return path


def append_pair_line(path, *, role, record, pair_id=None, line_index=None, sync=None, source=None):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = make_pair_line(role=role, record=record, pair_id=pair_id, line_index=line_index, sync=sync, source=source)
    payload = json.dumps(line, ensure_ascii=True, separators=(",", ":")) + "\n"
    rotate_pair_file_if_needed(path, incoming_bytes=len(payload.encode("utf-8")))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(payload)
    return line


def append_track_line(path, record, *, pair_id=None, line_index=1, sync=None, source=None):
    return append_pair_line(path, role=TRACK_ROLE, record=record, pair_id=pair_id, line_index=line_index, sync=sync, source=source)


def append_audio_line(path, record, *, pair_id=None, line_index=2, sync=None, source=None):
    return append_pair_line(path, role=AUDIO_ROLE, record=record, pair_id=pair_id, line_index=line_index, sync=sync, source=source)


def iter_pair_lines(path):
    for source_path in pair_line_paths(path):
        source_path = Path(source_path)
        if not source_path.exists() or not source_path.is_file():
            continue
        try:
            handle = source_path.open("r", encoding="utf-8")
        except OSError:
            continue
        with handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if payload.get("type") != "camera_audio_pair_line":
                    continue
                record = payload.get("record")
                if isinstance(record, dict):
                    yield payload


def iter_records_by_role(path, role):
    for payload in iter_pair_lines(path) or []:
        if payload.get("role") == role:
            record = dict(payload.get("record") or {})
            if role == AUDIO_ROLE and "_audio_schema" not in record:
                record["_audio_schema"] = record.get("schema") or "audio_vector_v1"
            yield record


def iter_track_records(path=DEFAULT_PAIRED_DATA_PATH):
    yield from iter_records_by_role(path, TRACK_ROLE)


def iter_audio_records(path=DEFAULT_PAIRED_DATA_PATH):
    yield from iter_records_by_role(path, AUDIO_ROLE)


def write_two_line_pairs(path, paired_records, *, purpose="paired_camera_audio_training_data"):
    path = Path(path)
    if is_default_pair_path(path):
        raise ValueError("Refusing to rewrite runtime evidence. Use data/trainingData for normalized training pairs.")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for index, pair in enumerate(paired_records, start=1):
            camera = pair.get("camera") if isinstance(pair.get("camera"), dict) else {}
            audio = pair.get("audio") if isinstance(pair.get("audio"), dict) else {}
            sync = pair.get("sync") if isinstance(pair.get("sync"), dict) else {}
            source = pair.get("source") if isinstance(pair.get("source"), dict) else {}
            track_line = make_pair_line(role=TRACK_ROLE, record=camera, pair_id=index, line_index=1, sync=sync, source=source)
            audio_line = make_pair_line(role=AUDIO_ROLE, record=audio, pair_id=index, line_index=2, sync=sync, source=source)
            handle.write(json.dumps(track_line, ensure_ascii=True, separators=(",", ":")) + "\n")
            handle.write(json.dumps(audio_line, ensure_ascii=True, separators=(",", ":")) + "\n")
    return path

