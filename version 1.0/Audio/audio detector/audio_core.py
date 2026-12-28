import math
from array import array
from dataclasses import dataclass


PCM16_MAX = 32768.0
PCM16_CLIP_SAMPLE = 32000
PCM16_WIDTH_BYTES = 2


@dataclass(frozen=True)
class AudioAnalysis:
    sample_count: int
    duration_seconds: float
    rms: float
    peak: float
    dbfs: float
    zero_crossing_rate: float
    speech_detected: bool
    silence_detected: bool
    clipping_detected: bool
    clipping_ratio: float
    frame_count: int = 0
    speech_frame_count: int = 0
    speech_frame_rate: float = 0.0
    stable_speech_detected: bool = False


def pcm16_samples(raw_bytes: bytes) -> array:
    usable_length = len(raw_bytes) - (len(raw_bytes) % PCM16_WIDTH_BYTES)
    samples = array("h")
    if usable_length > 0:
        samples.frombytes(raw_bytes[:usable_length])
    return samples


def analyze_pcm16_audio(
    raw_bytes: bytes,
    *,
    sample_rate: int,
    channels: int = 1,
    rms_threshold: float = 0.015,
    peak_threshold: float = 0.04,
    clipping_ratio_threshold: float = 0.01,
) -> AudioAnalysis:
    samples = pcm16_samples(raw_bytes)
    if not samples:
        return AudioAnalysis(
            sample_count=0,
            duration_seconds=0.0,
            rms=0.0,
            peak=0.0,
            dbfs=-120.0,
            zero_crossing_rate=0.0,
            speech_detected=False,
            silence_detected=True,
            clipping_detected=False,
            clipping_ratio=0.0,
        )

    absolute_samples = [abs(sample) for sample in samples]
    square_sum = sum(sample * sample for sample in samples)
    rms = min(1.0, math.sqrt(square_sum / len(samples)) / PCM16_MAX)
    peak = min(1.0, max(absolute_samples) / PCM16_MAX)
    dbfs = -120.0 if rms <= 0 else max(-120.0, 20.0 * math.log10(rms))
    clipping_count = sum(1 for sample in absolute_samples if sample >= PCM16_CLIP_SAMPLE)
    clipping_ratio = clipping_count / len(samples)
    zero_crossing_rate = count_zero_crossings(samples) / max(1, len(samples) - 1)
    effective_channels = max(1, int(channels))
    effective_sample_rate = max(1, int(sample_rate))
    duration_seconds = len(samples) / (effective_sample_rate * effective_channels)
    frame_evidence = analyze_frame_speech_evidence(
        samples,
        sample_rate=effective_sample_rate,
        channels=effective_channels,
        rms_threshold=rms_threshold,
        peak_threshold=peak_threshold,
    )
    speech_detected = rms >= rms_threshold and peak >= peak_threshold
    if frame_evidence["frame_count"] >= 2:
        speech_detected = speech_detected and frame_evidence["speech_frame_rate"] >= 0.25

    return AudioAnalysis(
        sample_count=len(samples),
        duration_seconds=duration_seconds,
        rms=rms,
        peak=peak,
        dbfs=dbfs,
        zero_crossing_rate=zero_crossing_rate,
        speech_detected=speech_detected,
        silence_detected=not speech_detected,
        clipping_detected=clipping_ratio >= clipping_ratio_threshold,
        clipping_ratio=clipping_ratio,
        frame_count=frame_evidence["frame_count"],
        speech_frame_count=frame_evidence["speech_frame_count"],
        speech_frame_rate=frame_evidence["speech_frame_rate"],
        stable_speech_detected=frame_evidence["stable_speech_detected"],
    )


def count_zero_crossings(samples: array) -> int:
    crossings = 0
    previous_sign = 0
    for sample in samples:
        if sample > 0:
            current_sign = 1
        elif sample < 0:
            current_sign = -1
        else:
            continue
        if previous_sign != 0 and current_sign != previous_sign:
            crossings += 1
        previous_sign = current_sign
    return crossings


def analyze_frame_speech_evidence(
    samples: array,
    *,
    sample_rate: int,
    channels: int,
    rms_threshold: float,
    peak_threshold: float,
    frame_ms: int = 20,
) -> dict[str, object]:
    samples_per_frame = max(1, int(sample_rate * frame_ms / 1000.0) * max(1, channels))
    if not samples or len(samples) < samples_per_frame:
        return {
            "frame_count": 0,
            "speech_frame_count": 0,
            "speech_frame_rate": 0.0,
            "stable_speech_detected": False,
        }
    frame_count = 0
    speech_frame_count = 0
    longest_run = 0
    current_run = 0
    for offset in range(0, len(samples) - samples_per_frame + 1, samples_per_frame):
        frame = samples[offset : offset + samples_per_frame]
        frame_count += 1
        square_sum = sum(sample * sample for sample in frame)
        frame_rms = min(1.0, math.sqrt(square_sum / len(frame)) / PCM16_MAX)
        frame_peak = min(1.0, max(abs(sample) for sample in frame) / PCM16_MAX)
        is_speech_frame = frame_rms >= rms_threshold * 0.85 and frame_peak >= peak_threshold * 0.85
        if is_speech_frame:
            speech_frame_count += 1
            current_run += 1
            longest_run = max(longest_run, current_run)
        else:
            current_run = 0
    speech_frame_rate = speech_frame_count / max(1, frame_count)
    return {
        "frame_count": frame_count,
        "speech_frame_count": speech_frame_count,
        "speech_frame_rate": speech_frame_rate,
        "stable_speech_detected": speech_frame_rate >= 0.25 and longest_run >= min(3, frame_count),
    }
