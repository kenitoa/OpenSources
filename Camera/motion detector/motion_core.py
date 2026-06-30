from dataclasses import dataclass

import numpy as np

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None


@dataclass(frozen=True)
class MotionRegion:
    changed_pixels: int
    motion_ratio: float
    centroid: tuple[float, float]
    bounds: tuple[int, int, int, int]
    motion_points: list[tuple[int, int]]
    micro_motion: dict[str, object] | None = None


@dataclass(frozen=True)
class MotionResult:
    motion_detected: bool
    changed_pixels: int
    total_pixels: int
    motion_ratio: float
    centroid: tuple[float, float] | None
    motion_points: list[tuple[int, int]]
    regions: list[MotionRegion]
    suppressed_reason: str | None = None


def clamp_number(value: float, minimum: float, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return minimum
    return min(maximum, max(minimum, number))


def analyze_motion(
    previous_gray: np.ndarray,
    current_gray: np.ndarray,
    *,
    pixel_threshold: float,
    min_motion_ratio: float,
    point_sample_interval: int = 10,
    max_motion_points: int = 240,
    min_region_pixels: int = 12,
    max_regions: int = 12,
    blur_kernel_size: int = 5,
    morphology_open_iterations: int = 1,
    morphology_close_iterations: int = 1,
    dilate_iterations: int = 1,
    min_region_density: float = 0.02,
    compensate_lighting: bool = True,
    max_global_motion_ratio: float = 0.55,
    global_brightness_shift_threshold: float = 8,
) -> MotionResult:
    if previous_gray is None or current_gray is None:
        raise ValueError("Both previous and current frames are required.")
    if previous_gray.shape != current_gray.shape:
        raise ValueError("Frame shapes do not match.")

    threshold = int(clamp_number(pixel_threshold, 1, 255))
    min_ratio = clamp_number(min_motion_ratio, 0, 1)
    sample_interval = max(1, int(clamp_number(point_sample_interval, 1, 512)))
    max_points = max(1, int(clamp_number(max_motion_points, 1, 4000)))
    min_region_area = max(1, int(clamp_number(min_region_pixels, 1, previous_gray.size)))
    region_limit = max(1, int(clamp_number(max_regions, 1, 64)))
    blur_kernel = normalize_odd_kernel(blur_kernel_size)
    open_iterations = max(0, int(clamp_number(morphology_open_iterations, 0, 8)))
    close_iterations = max(0, int(clamp_number(morphology_close_iterations, 0, 8)))
    dilation_iterations = max(0, int(clamp_number(dilate_iterations, 0, 8)))
    density_floor = clamp_number(min_region_density, 0, 1)
    global_motion_limit = clamp_number(max_global_motion_ratio, 0.05, 1)
    brightness_shift_threshold = clamp_number(global_brightness_shift_threshold, 0, 255)

    previous_prepared = preprocess_gray(previous_gray, blur_kernel)
    current_prepared = preprocess_gray(current_gray, blur_kernel)
    brightness_shift = 0.0
    if compensate_lighting:
        current_prepared, brightness_shift = compensate_global_brightness(previous_prepared, current_prepared)

    difference = np.abs(current_prepared.astype(np.int16) - previous_prepared.astype(np.int16))
    changed = refine_motion_mask(
        difference >= threshold,
        open_iterations=open_iterations,
        close_iterations=close_iterations,
        dilate_iterations=dilation_iterations,
    )
    ys, xs = np.nonzero(changed)
    changed_pixels = int(xs.size)
    total_pixels = int(previous_gray.size)
    motion_ratio = 0.0 if total_pixels == 0 else changed_pixels / total_pixels

    if changed_pixels == 0:
        return MotionResult(False, 0, total_pixels, motion_ratio, None, [], [])

    if (
        motion_ratio >= global_motion_limit
        and abs(brightness_shift) >= brightness_shift_threshold
    ):
        return MotionResult(
            False,
            changed_pixels,
            total_pixels,
            motion_ratio,
            None,
            [],
            [],
            suppressed_reason="global_brightness_shift",
        )

    centroid = (float(xs.mean()), float(ys.mean()))
    motion_points = [
        (int(x), int(y))
        for x, y in zip(xs[::sample_interval], ys[::sample_interval])
    ][:max_points]
    regions = find_motion_regions(
        changed,
        sample_interval=sample_interval,
        max_points_per_region=max(8, max_points // region_limit),
        min_region_pixels=min_region_area,
        max_regions=region_limit,
        min_region_density=density_floor,
    )
    motion_detected = changed_pixels > 0 and motion_ratio >= min_ratio and bool(regions)

    return MotionResult(
        motion_detected=motion_detected,
        changed_pixels=changed_pixels,
        total_pixels=total_pixels,
        motion_ratio=motion_ratio,
        centroid=centroid,
        motion_points=motion_points,
        regions=regions,
    )


def normalize_odd_kernel(value: float) -> int:
    size = int(clamp_number(value, 0, 31))
    if size < 3:
        return 0
    if size % 2 == 0:
        size += 1
    return size


def preprocess_gray(gray: np.ndarray, blur_kernel_size: int) -> np.ndarray:
    if cv2 is None or blur_kernel_size <= 1:
        return gray
    return cv2.GaussianBlur(gray, (blur_kernel_size, blur_kernel_size), 0)


def compensate_global_brightness(
    previous_gray: np.ndarray,
    current_gray: np.ndarray,
) -> tuple[np.ndarray, float]:
    brightness_shift = float(np.median(current_gray.astype(np.int16) - previous_gray.astype(np.int16)))
    if abs(brightness_shift) < 1:
        return current_gray, brightness_shift

    adjusted = np.clip(current_gray.astype(np.float32) - brightness_shift, 0, 255)
    return adjusted.astype(np.uint8), brightness_shift


def refine_motion_mask(
    changed_mask: np.ndarray,
    *,
    open_iterations: int,
    close_iterations: int,
    dilate_iterations: int,
) -> np.ndarray:
    if cv2 is None:
        return changed_mask

    mask = changed_mask.astype("uint8") * 255
    kernel = np.ones((3, 3), dtype=np.uint8)
    if open_iterations:
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=open_iterations)
    if close_iterations:
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=close_iterations)
    if dilate_iterations:
        mask = cv2.dilate(mask, kernel, iterations=dilate_iterations)
    return mask > 0


def find_motion_regions(
    changed_mask: np.ndarray,
    *,
    sample_interval: int,
    max_points_per_region: int,
    min_region_pixels: int,
    max_regions: int,
    min_region_density: float = 0.0,
) -> list[MotionRegion]:
    total_pixels = int(changed_mask.size)
    if total_pixels == 0:
        return []

    if cv2 is None:
        ys, xs = np.nonzero(changed_mask)
        if xs.size < min_region_pixels:
            return []
        width = int(xs.max() - xs.min() + 1)
        height = int(ys.max() - ys.min() + 1)
        density = float(xs.size / max(1, width * height))
        if density < min_region_density:
            return []
        points = [(int(x), int(y)) for x, y in zip(xs[::sample_interval], ys[::sample_interval])][:max_points_per_region]
        return [
            MotionRegion(
                changed_pixels=int(xs.size),
                motion_ratio=float(xs.size / total_pixels),
                centroid=(float(xs.mean()), float(ys.mean())),
                bounds=(int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)),
                motion_points=points,
            )
        ]

    labels_count, labels, stats, centroids = cv2.connectedComponentsWithStats(changed_mask.astype("uint8"), 8)
    regions = []
    for label in range(1, labels_count):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area < min_region_pixels:
            continue
        width = int(stats[label, cv2.CC_STAT_WIDTH])
        height = int(stats[label, cv2.CC_STAT_HEIGHT])
        density = float(area / max(1, width * height))
        if density < min_region_density:
            continue

        ys, xs = np.nonzero(labels == label)
        points = [(int(x), int(y)) for x, y in zip(xs[::sample_interval], ys[::sample_interval])][:max_points_per_region]
        regions.append(
            MotionRegion(
                changed_pixels=area,
                motion_ratio=float(area / total_pixels),
                centroid=(float(centroids[label][0]), float(centroids[label][1])),
                bounds=(
                    int(stats[label, cv2.CC_STAT_LEFT]),
                    int(stats[label, cv2.CC_STAT_TOP]),
                    int(stats[label, cv2.CC_STAT_WIDTH]),
                    int(stats[label, cv2.CC_STAT_HEIGHT]),
                ),
                motion_points=points,
            )
        )

    regions.sort(key=lambda region: region.changed_pixels, reverse=True)
    return regions[:max_regions]


def blend_frames(previous_gray: np.ndarray, current_gray: np.ndarray, alpha: float) -> np.ndarray:
    if previous_gray.shape != current_gray.shape:
        raise ValueError("Frame shapes do not match.")
    amount = clamp_number(alpha, 0, 1)
    blended = previous_gray.astype(np.float32) * (1 - amount) + current_gray.astype(np.float32) * amount
    return blended.astype(np.uint8)
