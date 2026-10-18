"""Lab 2, variant 6: image registration with a hand-written SURF descriptor.

SURF detection, description and L2 matching are numpy only. OpenCV warps images, fits the transform with RANSAC
and checks the custom matcher against BFMatcher.
"""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import cv2
import matplotlib.image as mpimg
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.axes import Axes
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import NDArray

logger = logging.getLogger(__name__)

Image = NDArray[np.float64]
Floats = NDArray[np.float64]
Pairs = NDArray[np.intp]
Coord = NDArray[np.intp] | int

BASE_DIR = Path(__file__).parent
INPUT_DIR = BASE_DIR / "input"
OUTPUT_DIR = BASE_DIR / "outputs"

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
MUTED_INK = "#52514e"
SERIES_COLORS = ("#2a78d6", "#eb6834")

MAX_PIXEL = 255.0
GRAY_WEIGHTS = np.array([0.299, 0.587, 0.114])
FIGURE_DPI = 60
JPEG_QUALITY = 60
RNG_SEED = 0

# Fast-Hessian detector: filter sizes per octave and the sampling step of that octave.
OCTAVE_FILTERS = ((9, 15, 21, 27), (15, 27, 39, 51), (27, 51, 75, 99))
OCTAVE_STEPS = (1, 2, 4)
BASE_SCALE = 1.2 / 9
HESSIAN_WEIGHT = 0.9
RESPONSE_FLOOR = 1e-6
MAX_KEYPOINTS = 400
WINDOW_MARGIN = 15

# Orientation assignment and descriptor layout, in units of the keypoint scale.
ORIENT_RADIUS = 6
ORIENT_SIGMA = 2.0
ORIENT_WINDOW = np.pi / 3
ORIENT_STEP = 0.15
DESC_GRID = 20
DESC_CELLS = 4
DESC_SIGMA = 3.3

RATIO = 0.75
MIN_MATCHES = 3
RANSAC_THRESHOLD = 3.0
RANSAC_ITERATIONS = 2000
DRAW_SCALE = 6.0
FULL_TURN = 360.0
HALF_TURN = 180.0


@dataclass(frozen=True)
class Case:
    """Known distortion: rotation about the centre, a shift, then a lighting change on the copy."""

    angle: float
    tx: float
    ty: float
    gamma: float
    gain: float


@dataclass(frozen=True)
class Pose:
    angle: float
    tx: float
    ty: float
    scale: float


CASES = {
    "contrast_high": Case(15.0, 12.0, -8.0, 1.2, 0.9),
    "contrast_low": Case(35.0, -20.0, 15.0, 1.0, 1.4),
    "dark": Case(60.0, 25.0, 20.0, 0.7, 1.3),
    "bright": Case(90.0, -10.0, -18.0, 1.4, 0.8),
}
SWEEP_IMAGE = "contrast_high"
SWEEP_ANGLES = range(0, 181, 15)
NAN_POSE = Pose(np.nan, np.nan, np.nan, np.nan)


@dataclass(frozen=True)
class Keypoints:
    x: Floats
    y: Floats
    scale: Floats
    response: Floats

    def __len__(self) -> int:
        return len(self.x)

    @property
    def points(self) -> Floats:
        return np.column_stack([self.x, self.y])

    def select(self, index: NDArray) -> Self:
        return type(self)(self.x[index], self.y[index], self.scale[index], self.response[index])


@dataclass(frozen=True)
class Features:
    keypoints: Keypoints
    descriptors: NDArray[np.float32]


@dataclass(frozen=True)
class Registration:
    matrix: NDArray | None
    pose: Pose
    inliers: NDArray[np.bool_]


@dataclass(frozen=True)
class Result:
    truth: Pose
    original: Image
    distorted: Image
    original_features: Features
    distorted_features: Features
    pairs: Pairs
    custom: Registration
    opencv_pairs: Pairs
    opencv: Registration
    agreement: float


def load_gray(path: Path) -> Image:
    """Read an RGB image and convert it to grayscale in [0, 255]."""
    raw = mpimg.imread(path)
    scale = 1.0 if raw.dtype == np.uint8 else MAX_PIXEL
    return raw[..., :3].astype(np.float64) * scale @ GRAY_WEIGHTS


def integral_image(img: Image) -> Image:
    """Summed-area table with a zero row and column in front."""
    table = np.zeros((img.shape[0] + 1, img.shape[1] + 1))
    table[1:, 1:] = img.cumsum(axis=0).cumsum(axis=1)
    return table


def box_sum(table: Image, top: Coord, left: Coord, rows: Coord, cols: Coord) -> Floats:
    """Sum over rectangles [top, top+rows) x [left, left+cols); coordinates broadcast and are clipped."""
    height, width = table.shape[0] - 1, table.shape[1] - 1
    r0, r1 = np.clip(top, 0, height), np.clip(top + rows, 0, height)
    c0, c1 = np.clip(left, 0, width), np.clip(left + cols, 0, width)
    return table[r1, c1] - table[r0, c1] - table[r1, c0] + table[r0, c0]


def hessian_response(table: Image, size: int, step: int) -> Floats:
    """Determinant of the box-filter Hessian on a grid with the given step; zero near the border."""
    height, width = table.shape[0] - 1, table.shape[1] - 1
    r = np.arange(0, height, step)[:, None]
    c = np.arange(0, width, step)[None, :]
    lobe, half = size // 3, (size - 1) // 2
    dxx = box_sum(table, r - lobe + 1, c - half, 2 * lobe - 1, size)
    dxx -= 3 * box_sum(table, r - lobe + 1, c - lobe // 2, 2 * lobe - 1, lobe)
    dyy = box_sum(table, r - half, c - lobe + 1, size, 2 * lobe - 1)
    dyy -= 3 * box_sum(table, r - lobe // 2, c - lobe + 1, lobe, 2 * lobe - 1)
    dxy = box_sum(table, r - lobe, c + 1, lobe, lobe) + box_sum(table, r + 1, c - lobe, lobe, lobe)
    dxy -= box_sum(table, r - lobe, c - lobe, lobe, lobe) + box_sum(table, r + 1, c + 1, lobe, lobe)
    det = (dxx * dyy - (HESSIAN_WEIGHT * dxy) ** 2) / size**4
    margin = size // 2 + 1
    valid_r = (r >= margin) & (r < height - margin)
    valid_c = (c >= margin) & (c < width - margin)
    return np.where(valid_r & valid_c, det, 0.0)


def detect_octave(table: Image, octave: int) -> Keypoints:
    """3x3x3 non-maximum suppression over the middle two filter sizes of one octave."""
    sizes = OCTAVE_FILTERS[octave]
    step = OCTAVE_STEPS[octave]
    stack = np.stack([hessian_response(table, size, step) for size in sizes])
    local_max = sliding_window_view(stack, (3, 3, 3)).max(axis=(-3, -2, -1))
    centre = stack[1:-1, 1:-1, 1:-1]
    layer, iy, ix = np.nonzero((centre == local_max) & (centre > RESPONSE_FLOOR))
    scale = np.array(sizes)[layer + 1] * BASE_SCALE
    return Keypoints((ix + 1.0) * step, (iy + 1.0) * step, scale, centre[layer, iy, ix])


def concat_keypoints(parts: list[Keypoints]) -> Keypoints:
    return Keypoints(
        np.concatenate([p.x for p in parts]),
        np.concatenate([p.y for p in parts]),
        np.concatenate([p.scale for p in parts]),
        np.concatenate([p.response for p in parts]),
    )


def inside_window(kps: Keypoints, shape: tuple[int, ...]) -> NDArray[np.bool_]:
    """True where the whole rotated descriptor window fits inside the image."""
    reach = WINDOW_MARGIN * kps.scale
    fits_x = (kps.x - reach >= 0) & (kps.x + reach < shape[1])
    fits_y = (kps.y - reach >= 0) & (kps.y + reach < shape[0])
    return fits_x & fits_y


def detect(table: Image) -> Keypoints:
    """Fast-Hessian keypoints, strongest MAX_KEYPOINTS whose descriptor window fits."""
    kps = concat_keypoints([detect_octave(table, octave) for octave in range(len(OCTAVE_FILTERS))])
    kps = kps.select(inside_window(kps, (table.shape[0] - 1, table.shape[1] - 1)))
    return kps.select(np.argsort(kps.response)[::-1][:MAX_KEYPOINTS])


def haar_size(scale: Floats, factor: float) -> NDArray[np.intp]:
    """Even wavelet side close to factor * scale."""
    return np.maximum(2, 2 * np.rint(factor * scale / 2)).astype(np.intp)


def haar_responses(table: Image, y: Floats, x: Floats, size: NDArray[np.intp]) -> tuple[Floats, Floats]:
    """Horizontal and vertical Haar wavelet responses (right minus left, bottom minus top) at rounded positions."""
    yi, xi = np.rint(y).astype(np.intp), np.rint(x).astype(np.intp)
    half = size // 2
    dx = box_sum(table, yi - half, xi, 2 * half, half) - box_sum(table, yi - half, xi - half, 2 * half, half)
    dy = box_sum(table, yi, xi - half, half, 2 * half) - box_sum(table, yi - half, xi - half, half, 2 * half)
    return dx, dy


def dominant_angle(dx: Floats, dy: Floats) -> Floats:
    """Direction of the strongest summed response inside a sliding pi/3 window."""
    phi = np.arctan2(dy, dx)[:, None, :]
    centres = np.arange(0.0, 2 * np.pi, ORIENT_STEP)[None, :, None]
    wrapped = (phi - centres + np.pi) % (2 * np.pi) - np.pi
    inside = np.abs(wrapped) < ORIENT_WINDOW / 2
    sum_x = (inside * dx[:, None, :]).sum(axis=-1)
    sum_y = (inside * dy[:, None, :]).sum(axis=-1)
    best = np.argmax(sum_x**2 + sum_y**2, axis=1)
    rows = np.arange(len(best))
    return np.arctan2(sum_y[rows, best], sum_x[rows, best])


def orientation(table: Image, kps: Keypoints) -> Floats:
    """Dominant orientation (radians, image axes) from Gaussian-weighted Haar responses in a circle."""
    offsets = np.arange(-ORIENT_RADIUS, ORIENT_RADIUS + 1)
    oi, oj = np.meshgrid(offsets, offsets, indexing="ij")
    disc = oi**2 + oj**2 < ORIENT_RADIUS**2
    oi, oj = oi[disc], oj[disc]
    scale = kps.scale[:, None]
    dx, dy = haar_responses(table, kps.y[:, None] + oi * scale, kps.x[:, None] + oj * scale, haar_size(scale, 4))
    weight = np.exp(-(oi**2 + oj**2) / (2 * ORIENT_SIGMA**2))
    return dominant_angle(dx * weight, dy * weight)


def cell_features(du: Floats, dv: Floats) -> Floats:
    """Per sub-region sums of du, dv, |du|, |dv|, flattened to 4 * cells^2 values per keypoint."""
    count, per_cell = du.shape[0], DESC_GRID // DESC_CELLS
    shape = (count, DESC_CELLS, per_cell, DESC_CELLS, per_cell)
    parts = [a.reshape(shape).sum(axis=(2, 4)) for a in (du, dv, np.abs(du), np.abs(dv))]
    return np.stack(parts, axis=-1).reshape(count, -1)


def describe(table: Image, kps: Keypoints, theta: Floats) -> NDArray[np.float32]:
    """64-d SURF descriptor: Haar responses on a grid rotated by theta, expressed in the keypoint frame."""
    axis = np.arange(DESC_GRID) - DESC_GRID / 2 + 0.5
    u, v = np.meshgrid(axis, axis)
    scale = kps.scale[:, None, None]
    cos, sin = np.cos(theta)[:, None, None], np.sin(theta)[:, None, None]
    y = kps.y[:, None, None] + scale * (u * sin + v * cos)
    x = kps.x[:, None, None] + scale * (u * cos - v * sin)
    dx, dy = haar_responses(table, y, x, haar_size(scale, 2))
    weight = np.exp(-(u**2 + v**2) / (2 * DESC_SIGMA**2))
    features = cell_features((dx * cos + dy * sin) * weight, (dy * cos - dx * sin) * weight)
    norm = np.maximum(np.linalg.norm(features, axis=1, keepdims=True), np.finfo(np.float64).eps)
    return (features / norm).astype(np.float32)


def extract(img: Image) -> Features:
    table = integral_image(img / MAX_PIXEL)
    kps = detect(table)
    return Features(kps, describe(table, kps, orientation(table, kps)))


def match_l2(a: NDArray[np.float32], b: NDArray[np.float32], ratio: float = RATIO) -> Pairs:
    """Nearest neighbour in b for every row of a by Euclidean distance, kept if it passes Lowe's ratio test."""
    if len(b) < 2:  # noqa: PLR2004
        return np.empty((0, 2), dtype=np.intp)
    a, b = a.astype(np.float64), b.astype(np.float64)
    squared = (a**2).sum(axis=1)[:, None] + (b**2).sum(axis=1)[None, :] - 2 * a @ b.T
    dist = np.sqrt(np.maximum(squared, 0.0))
    two = np.argpartition(dist, 1, axis=1)[:, :2]
    nearest = np.take_along_axis(dist, two, axis=1)
    order = np.argsort(nearest, axis=1)
    two, nearest = np.take_along_axis(two, order, axis=1), np.take_along_axis(nearest, order, axis=1)
    keep = nearest[:, 0] < ratio * nearest[:, 1]
    return np.column_stack([np.nonzero(keep)[0], two[keep, 0]]).astype(np.intp)


def opencv_match(a: NDArray[np.float32], b: NDArray[np.float32]) -> Pairs:
    """Reference result: BFMatcher kNN with the same ratio test (verification only)."""
    knn = cv2.BFMatcher(cv2.NORM_L2).knnMatch(a, b, k=2)
    good = [(m.queryIdx, m.trainIdx) for m, n in knn if m.distance < RATIO * n.distance]
    return np.array(good, dtype=np.intp).reshape(-1, 2)


def pair_agreement(a: Pairs, b: Pairs) -> float:
    """Share of matches (union of both sets) that both matchers found."""
    first, second = set(map(tuple, a.tolist())), set(map(tuple, b.tolist()))
    union = first | second
    return len(first & second) / len(union) if union else 1.0


def image_centre(img: Image) -> tuple[float, float]:
    return (img.shape[1] - 1) / 2, (img.shape[0] - 1) / 2


def pose_from_matrix(matrix: NDArray, centre: tuple[float, float]) -> Pose:
    """Rotation angle (degrees, same sign as cv2.getRotationMatrix2D), scale and displacement of the centre."""
    cx, cy = centre
    moved_x = matrix[0, 0] * cx + matrix[0, 1] * cy + matrix[0, 2]
    moved_y = matrix[1, 0] * cx + matrix[1, 1] * cy + matrix[1, 2]
    angle = np.degrees(np.arctan2(matrix[0, 1], matrix[0, 0]))
    return Pose(float(angle), float(moved_x - cx), float(moved_y - cy), float(np.hypot(matrix[0, 0], matrix[0, 1])))


def register(a: Features, b: Features, pairs: Pairs, centre: tuple[float, float]) -> Registration:
    """Similarity transform (rotation, translation, scale) from matched points with RANSAC outlier rejection."""
    matrix, mask = None, None
    if len(pairs) >= MIN_MATCHES:
        src = a.keypoints.points[pairs[:, 0]].astype(np.float32)
        dst = b.keypoints.points[pairs[:, 1]].astype(np.float32)
        matrix, mask = cv2.estimateAffinePartial2D(
            src,
            dst,
            method=cv2.RANSAC,
            ransacReprojThreshold=RANSAC_THRESHOLD,
            maxIters=RANSAC_ITERATIONS,
        )
    if matrix is None or mask is None:
        return Registration(None, NAN_POSE, np.zeros(len(pairs), dtype=bool))
    return Registration(matrix, pose_from_matrix(matrix, centre), mask.ravel().astype(bool))


def relight(img: Image, gamma: float, gain: float) -> Image:
    return np.clip(MAX_PIXEL * gain * (img / MAX_PIXEL) ** gamma, 0.0, MAX_PIXEL)


def distort(img: Image, case: Case) -> Image:
    """Lighting change, then rotation about the centre and a shift; the ground truth is `case` itself."""
    matrix = cv2.getRotationMatrix2D(image_centre(img), case.angle, 1.0)
    matrix[:, 2] += np.array([case.tx, case.ty])
    height, width = img.shape
    return np.asarray(cv2.warpAffine(relight(img, case.gamma, case.gain), matrix, (width, height)), dtype=np.float64)


def evaluate(original: Image, features: Features, case: Case) -> Result:
    distorted = distort(original, case)
    distorted_features = extract(distorted)
    centre = image_centre(original)
    pairs = match_l2(features.descriptors, distorted_features.descriptors)
    reference = opencv_match(features.descriptors, distorted_features.descriptors)
    return Result(
        truth=Pose(case.angle, case.tx, case.ty, 1.0),
        original=original,
        distorted=distorted,
        original_features=features,
        distorted_features=distorted_features,
        pairs=pairs,
        custom=register(features, distorted_features, pairs, centre),
        opencv_pairs=reference,
        opencv=register(features, distorted_features, reference, centre),
        agreement=pair_agreement(pairs, reference),
    )


def angle_error(estimated: float, truth: float) -> float:
    """Signed difference wrapped to [-180, 180)."""
    return (estimated - truth + HALF_TURN) % FULL_TURN - HALF_TURN


def shift_error(result: Result, reg: Registration) -> float:
    return float(np.hypot(reg.pose.tx - result.truth.tx, reg.pose.ty - result.truth.ty))


def run_sweep(original: Image) -> list[Result]:
    """Same image rotated by SWEEP_ANGLES with no shift and no lighting change."""
    features = extract(original)
    return [evaluate(original, features, Case(float(a), 0.0, 0.0, 1.0, 1.0)) for a in SWEEP_ANGLES]


def to_u8(img: Image) -> NDArray[np.uint8]:
    return np.rint(np.clip(img, 0.0, MAX_PIXEL)).astype(np.uint8)


def inlier_matches_image(result: Result) -> NDArray[np.uint8]:
    """Side-by-side original and distorted image with the RANSAC inlier matches drawn."""
    kps_a, kps_b = result.original_features.keypoints, result.distorted_features.keypoints
    to_cv = [
        [cv2.KeyPoint(float(x), float(y), DRAW_SCALE * float(s)) for x, y, s in zip(k.x, k.y, k.scale, strict=True)]
        for k in (kps_a, kps_b)
    ]
    matches = [
        cv2.DMatch(int(i), int(j), 0.0) for (i, j), ok in zip(result.pairs, result.custom.inliers, strict=True) if ok
    ]
    return cv2.drawMatches(  # type: ignore[call-overload,no-any-return]
        to_u8(result.original),
        to_cv[0],
        to_u8(result.distorted),
        to_cv[1],
        matches,
        None,
        flags=cv2.DrawMatchesFlags_NOT_DRAW_SINGLE_POINTS,
    )


def aligned_back(result: Result) -> Image:
    """Distorted image warped with the inverse of the estimated transform."""
    if result.custom.matrix is None:
        return result.distorted
    height, width = result.distorted.shape
    inverse = cv2.invertAffineTransform(result.custom.matrix)
    return np.asarray(cv2.warpAffine(result.distorted, inverse, (width, height)), dtype=np.float64)


def save_figure(fig: plt.Figure, path: Path) -> None:
    pil_kwargs = {"quality": JPEG_QUALITY} if path.suffix == ".jpg" else None
    fig.savefig(path, dpi=FIGURE_DPI, facecolor=SURFACE, pil_kwargs=pil_kwargs)
    plt.close(fig)
    logger.info("saved %s", path.name)


def show_panel(ax: Axes, img: NDArray[np.uint8], title: str) -> None:
    ax.imshow(img, cmap="gray", vmin=0, vmax=255, interpolation="nearest")
    ax.set_title(title, fontsize=8, color=INK)
    ax.axis("off")


def plot_registration(name: str, result: Result) -> None:
    """Inlier matches on top; original, distorted, distorted aligned back, and the alignment error below."""
    aligned = aligned_back(result)
    fig = plt.figure(figsize=(12, 7))
    grid = fig.add_gridspec(2, 4, height_ratios=(1.3, 1))
    header = f"{name}: {result.custom.inliers.sum()} inliers"
    show_panel(fig.add_subplot(grid[0, :]), inlier_matches_image(result), header)
    panels = [
        ("original", result.original),
        ("distorted", result.distorted),
        ("aligned back", aligned),
        ("|original - aligned|", np.abs(result.original - aligned)),
    ]
    for col, (title, img) in enumerate(panels):
        show_panel(fig.add_subplot(grid[1, col]), to_u8(img), title)
    fig.tight_layout()
    save_figure(fig, OUTPUT_DIR / f"{name}_registration.jpg")


def style_axis(ax: Axes, label: str) -> None:
    ax.set_ylabel(label, color=MUTED_INK)
    ax.set_facecolor(SURFACE)
    ax.grid(axis="y", color="#e6e5e1", linewidth=0.6)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)


def plot_sweep(sweep: list[Result]) -> None:
    """Angle error and inlier count against the applied rotation."""
    angles = list(SWEEP_ANGLES)
    errors = [abs(angle_error(r.custom.pose.angle, r.truth.angle)) for r in sweep]
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    top.plot(angles, errors, marker="o", color=SERIES_COLORS[0])
    style_axis(top, "|angle error| (deg)")
    bottom.plot(angles, [r.custom.inliers.sum() for r in sweep], marker="o", color=SERIES_COLORS[1])
    style_axis(bottom, "RANSAC inliers")
    bottom.set_xlabel("applied rotation (deg)", color=MUTED_INK)
    fig.suptitle(f"Rotation sweep on {SWEEP_IMAGE}", color=INK)
    fig.tight_layout()
    save_figure(fig, OUTPUT_DIR / "rotation_sweep.png")


def md_table(header: list[str], rows: list[list[str]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return [*lines, *("| " + " | ".join(row) + " |" for row in rows), ""]


def transform_rows(results: dict[str, Result]) -> list[list[str]]:
    rows = []
    for name, r in results.items():
        p, t = r.custom.pose, r.truth
        rows.append(
            [
                name,
                f"{t.angle:.1f} / {p.angle:.2f}",
                f"{angle_error(p.angle, t.angle):+.2f}",
                f"{t.tx:.1f} / {p.tx:.2f}",
                f"{t.ty:.1f} / {p.ty:.2f}",
                f"{shift_error(r, r.custom):.2f}",
                f"{p.scale:.3f}",
            ],
        )
    return rows


def match_rows(results: dict[str, Result]) -> list[list[str]]:
    rows = []
    for name, r in results.items():
        inliers = int(r.custom.inliers.sum())
        rows.append(
            [
                name,
                str(len(r.original_features.keypoints)),
                str(len(r.distorted_features.keypoints)),
                str(len(r.pairs)),
                str(inliers),
                f"{100 * inliers / max(len(r.pairs), 1):.0f}",
                str(len(r.opencv_pairs)),
                f"{100 * r.agreement:.1f}",
                f"{angle_error(r.opencv.pose.angle, r.truth.angle):+.2f}",
                f"{shift_error(r, r.opencv):.2f}",
            ],
        )
    return rows


def sweep_rows(sweep: list[Result]) -> list[list[str]]:
    return [
        [
            f"{r.truth.angle:.0f}",
            f"{r.custom.pose.angle:.2f}",
            f"{angle_error(r.custom.pose.angle, r.truth.angle):+.2f}",
            str(len(r.pairs)),
            str(int(r.custom.inliers.sum())),
        ]
        for r in sweep
    ]


def write_metrics_md(results: dict[str, Result], sweep: list[Result]) -> None:
    lines = ["# Metrics (generated by lab_2.py)", "", "## Recovered transform (truth / estimate), custom matcher", ""]
    lines += md_table(
        ["image", "angle (deg)", "angle err", "tx (px)", "ty (px)", "shift err (px)", "scale"],
        transform_rows(results),
    )
    lines += ["## Matching statistics and OpenCV verification", ""]
    lines += md_table(
        [
            "image",
            "kp original",
            "kp distorted",
            "ratio-test matches",
            "inliers",
            "inliers %",
            "BFMatcher matches",
            "agreement %",
            "BF angle err",
            "BF shift err (px)",
        ],
        match_rows(results),
    )
    lines += [f"## Rotation sweep on {SWEEP_IMAGE} (no shift, no lighting change)", ""]
    lines += md_table(["rotation", "estimated", "error", "matches", "inliers"], sweep_rows(sweep))
    (OUTPUT_DIR / "metrics.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    cv2.setRNGSeed(RNG_SEED)
    OUTPUT_DIR.mkdir(exist_ok=True)
    results: dict[str, Result] = {}
    for name, case in CASES.items():
        original = load_gray(INPUT_DIR / f"{name}.jpg")
        results[name] = evaluate(original, extract(original), case)
        plot_registration(name, results[name])
    sweep = run_sweep(load_gray(INPUT_DIR / f"{SWEEP_IMAGE}.jpg"))
    plot_sweep(sweep)
    write_metrics_md(results, sweep)


if __name__ == "__main__":
    main()
