"""Lab 4, variant 5: MultiPathNet object detection on Oxford-IIIT Pet heads (cat vs dog).

Trains (or loads with --model) a detector on frozen MobileNetV2 features: a light RPN for proposals and the
MultiPathNet head (multi-level skip pooling, foveal context regions, integral loss). Then evaluates mAP@0.5.
"""

import argparse
import json
import logging
import tarfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import cv2
import keras
import matplotlib.pyplot as plt
import numpy as np
import tensorflow as tf
from keras import ops
from matplotlib.axes import Axes
from numpy.typing import NDArray

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_DIR = BASE_DIR / "outputs"
DEFAULT_MODEL = OUTPUT_DIR / "multipathnet.keras"
HISTORY_PATH = OUTPUT_DIR / "history.json"
DATASET_PATH = DATA_DIR / "pets.npz"
IMAGES_URL = "https://thor.robots.ox.ac.uk/pets/images.tar.gz"
ANNOTATIONS_URL = "https://thor.robots.ox.ac.uk/pets/annotations.tar.gz"

CLASS_NAMES = ("cat", "dog")
CLASS_COLORS = ("#2a78d6", "#eb6834")
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
MUTED_INK = "#52514e"
TRUTH_COLOR = "#1baf7a"

SEED = 17
IMAGE_SIZE = 224
TRAIN_SIZE = 1500
TEST_SIZE = 500
FEATURE_LAYERS = ("block_5_add", "block_12_add", "out_relu")
FEATURE_BATCH = 64
EVAL_BATCH = 64

ANCHOR_SIZES = (0.15, 0.3, 0.5)
ANCHOR_RATIOS = (0.7, 1.0, 1.4)
RPN_GRID = 14
BOX_WEIGHTS = (10.0, 10.0, 5.0, 5.0)
RPN_POS_IOU = 0.6
RPN_NEG_IOU = 0.3
RPN_CHANNELS = 128
RPN_BATCH = 32
RPN_EPOCHS = 20
RPN_LR = 1e-3
RPN_BUDGET_S = 300.0

PROPOSALS = 32
JITTERED_GT = 3
TRAIN_PROPOSALS = PROPOSALS - 1 - JITTERED_GT
JITTER = 0.1
PROPOSAL_NMS = 0.6

FOVEAL_SCALES = (1.0, 1.5, 2.0, 4.0)
INTEGRAL_THRESHOLDS = (0.5, 0.55, 0.6, 0.65, 0.7)
BASELINE_THRESHOLDS = (0.5,)
POOL_SIZE = 5
LEVEL_CHANNELS = (32, 64, 128)
PATH_UNITS = 256
FC_UNITS = 512
DROPOUT = 0.3
FOREGROUND_IOU = 0.5
HEAD_BATCH = 16
HEAD_EPOCHS = 12
HEAD_LR = 1e-3
HEAD_BUDGET_S = 600.0
BASELINE_BUDGET_S = 300.0
LOG_EVERY = 20

DETECTION_NMS = 0.5
SCORE_THRESHOLD = 0.05
DETECTIONS_PER_IMAGE = 10
MATCH_IOU = 0.5
EXAMPLES = 8
LABEL_SCORE = 0.5
FIGURE_DPI = 100

Images = NDArray[np.uint8]
Boxes = NDArray[np.float32]
Labels = NDArray[np.int64]
Features = list[NDArray[np.float32]]
Data = tuple[Images, Boxes, Labels, Images, Boxes, Labels]


# Box geometry (boxes are x_min, y_min, x_max, y_max in [0, 1])


def iou(first: NDArray[np.float32], second: NDArray[np.float32]) -> NDArray[np.float32]:
    """Pairwise IoU of boxes broadcast against each other along all leading axes."""
    top_left = np.maximum(first[..., :2], second[..., :2])
    bottom_right = np.minimum(first[..., 2:], second[..., 2:])
    inter = np.prod(np.clip(bottom_right - top_left, 0, None), axis=-1)
    area = lambda b: np.prod(b[..., 2:] - b[..., :2], axis=-1)  # noqa: E731
    return inter / (area(first) + area(second) - inter + 1e-9)


def encode(reference: NDArray[np.float32], target: NDArray[np.float32]) -> NDArray[np.float32]:
    """Box regression targets (dx, dy, dw, dh) of `target` relative to `reference`."""
    ref_size = np.maximum(reference[..., 2:] - reference[..., :2], 1e-6)
    tgt_size = np.maximum(target[..., 2:] - target[..., :2], 1e-6)
    shift = ((target[..., :2] + target[..., 2:]) - (reference[..., :2] + reference[..., 2:])) / 2 / ref_size
    return np.concatenate([shift, np.log(tgt_size / ref_size)], axis=-1) * np.array(BOX_WEIGHTS)


def decode(reference: NDArray[np.float32], deltas: keras.KerasTensor) -> keras.KerasTensor:
    """Inverse of `encode`, clipped to the image."""
    reference = ops.convert_to_tensor(reference, dtype="float32")
    deltas = deltas / ops.convert_to_tensor(BOX_WEIGHTS, dtype="float32")
    size = reference[..., 2:] - reference[..., :2]
    centre = (reference[..., :2] + reference[..., 2:]) / 2 + deltas[..., :2] * size
    half = size * ops.exp(ops.minimum(deltas[..., 2:], 4.0)) / 2
    return ops.clip(ops.concatenate([centre - half, centre + half], axis=-1), 0.0, 1.0)


def to_yxyx(boxes: keras.KerasTensor) -> keras.KerasTensor:
    return ops.stack([boxes[..., 1], boxes[..., 0], boxes[..., 3], boxes[..., 2]], axis=-1)


def make_anchors() -> Boxes:
    """Anchors for every cell of the RPN grid, ordered (row, column, anchor type)."""
    centres = (np.arange(RPN_GRID) + 0.5) / RPN_GRID
    cy, cx = np.meshgrid(centres, centres, indexing="ij")
    sizes = np.array([(s * np.sqrt(r), s / np.sqrt(r)) for s in ANCHOR_SIZES for r in ANCHOR_RATIOS])
    centre = np.stack([cx, cy], axis=-1)[:, :, None, :]
    half = sizes[None, None] / 2
    return np.concatenate([centre - half, centre + half], axis=-1).reshape(-1, 4).astype(np.float32)


# Layers


@keras.saving.register_keras_serializable(package="lab4")
class Proposals(keras.layers.Layer):
    """Turns RPN outputs into a fixed number of NMS-filtered proposal boxes (zero-padded)."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.anchors = make_anchors()

    def call(self, inputs: list[keras.KerasTensor]) -> keras.KerasTensor:
        objectness, deltas = inputs
        boxes = decode(self.anchors[None], deltas)
        selected, *_ = tf.image.combined_non_max_suppression(
            to_yxyx(boxes)[:, :, None, :],
            ops.sigmoid(objectness)[:, :, None],
            PROPOSALS,
            PROPOSALS,
            iou_threshold=PROPOSAL_NMS,
            score_threshold=0.0,
            clip_boxes=False,
        )
        return to_yxyx(selected)

    def compute_output_shape(self, input_shape: list[tuple]) -> tuple:
        return (input_shape[0][0], PROPOSALS, 4)


@keras.saving.register_keras_serializable(package="lab4")
class RoIPool(keras.layers.Layer):
    """Pools every feature map over each RoI, enlarged by `scale` around its centre (foveal region)."""

    def __init__(self, scale: float = 1.0, **kwargs: object) -> None:
        super().__init__(**kwargs)
        self.scale = scale

    def call(self, inputs: list[keras.KerasTensor]) -> keras.KerasTensor:
        *maps, rois = inputs
        batch, count = tf.shape(rois)[0], rois.shape[1]
        flat = tf.reshape(rois, (-1, 4))
        centre, half = (flat[:, :2] + flat[:, 2:]) / 2, (flat[:, 2:] - flat[:, :2]) * self.scale / 2
        boxes = to_yxyx(tf.concat([centre - half, centre + half], axis=-1))
        index = tf.repeat(tf.range(batch), count)
        pooled = [tf.image.crop_and_resize(m, boxes, index, (POOL_SIZE, POOL_SIZE)) for m in maps]
        features = POOL_SIZE * POOL_SIZE * sum(m.shape[-1] for m in maps)
        return tf.reshape(tf.concat(pooled, axis=-1), (batch, count, features))

    def compute_output_shape(self, input_shape: list[tuple]) -> tuple:
        *maps, rois = input_shape
        return (rois[0], rois[1], POOL_SIZE * POOL_SIZE * sum(m[-1] for m in maps))

    def get_config(self) -> dict:
        return {**super().get_config(), "scale": self.scale}


# Model building


def build_extractor() -> keras.Model:
    """Frozen ImageNet MobileNetV2 taking raw uint8-range images, returning three feature maps (strides 8, 16, 32)."""
    base = keras.applications.MobileNetV2((IMAGE_SIZE, IMAGE_SIZE, 3), include_top=False, weights="imagenet")
    images = keras.Input((IMAGE_SIZE, IMAGE_SIZE, 3))
    maps = keras.Model(base.input, [base.get_layer(name).output for name in FEATURE_LAYERS])(
        keras.layers.Rescaling(1 / 127.5, offset=-1)(images)
    )
    extractor = keras.Model(images, maps, name="extractor")
    extractor.trainable = False
    return extractor


def build_rpn(shapes: list[tuple]) -> keras.Model:
    """Small FPN-style RPN over the stride-16 and stride-32 maps: objectness logit and box deltas per anchor."""
    layers = keras.layers
    mid, top = keras.Input(shapes[1][1:]), keras.Input(shapes[2][1:])
    lateral = layers.Conv2D(RPN_CHANNELS, 1, activation="relu")(mid)
    upsampled = layers.UpSampling2D(2, interpolation="bilinear")(layers.Conv2D(RPN_CHANNELS, 1, activation="relu")(top))
    x = layers.Conv2D(RPN_CHANNELS, 3, padding="same", activation="relu")(layers.Add()([lateral, upsampled]))
    per_cell = len(ANCHOR_SIZES) * len(ANCHOR_RATIOS)
    objectness = layers.Reshape((-1,), name="obj")(layers.Conv2D(per_cell, 1)(x))
    deltas = layers.Reshape((-1, 4), name="box")(layers.Conv2D(4 * per_cell, 1)(x))
    return keras.Model([mid, top], [objectness, deltas], name="rpn")


def build_head(shapes: list[tuple], *, multipath: bool) -> keras.Model:
    """Detection head. multipath: skip pooling from all levels, 4 foveal paths, integral loss over IoU thresholds."""
    layers = keras.layers
    levels = range(len(shapes)) if multipath else (len(shapes) - 1,)
    scales = FOVEAL_SCALES if multipath else (1.0,)
    thresholds = INTEGRAL_THRESHOLDS if multipath else BASELINE_THRESHOLDS
    maps = [keras.Input(s[1:]) for s in shapes]
    rois = keras.Input((PROPOSALS, 4))
    projected = [layers.Conv2D(LEVEL_CHANNELS[i], 1, activation="relu")(maps[i]) for i in levels]
    paths = [layers.Dense(PATH_UNITS, activation="relu")(RoIPool(s)([*projected, rois])) for s in scales]
    x = layers.Concatenate()(paths) if len(paths) > 1 else paths[0]
    x = layers.Dropout(DROPOUT)(layers.Dense(FC_UNITS, activation="relu")(x))
    logits = layers.Reshape((PROPOSALS, len(thresholds), len(CLASS_NAMES) + 1), name="cls")(
        layers.Dense(len(thresholds) * (len(CLASS_NAMES) + 1))(x)
    )
    deltas = layers.Dense(4, name="box")(x)
    return keras.Model([*maps, rois], [logits, deltas], name="multipath_head" if multipath else "baseline_head")


def assemble(extractor: keras.Model, rpn: keras.Model, head: keras.Model) -> keras.Model:
    """End-to-end detector: image -> (class logits, box deltas, proposals)."""
    images = keras.Input((IMAGE_SIZE, IMAGE_SIZE, 3))
    maps = extractor(images)
    rois = Proposals()(rpn(maps[1:]))
    logits, deltas = head([*maps, rois])
    return keras.Model(images, [logits, deltas, rois], name="multipathnet")


# Losses


def smooth_l1(diff: keras.KerasTensor) -> keras.KerasTensor:
    magnitude = ops.abs(diff)
    return ops.where(magnitude < 1.0, 0.5 * magnitude**2, magnitude - 0.5)


@keras.saving.register_keras_serializable(package="lab4")
def masked_box_loss(y_true: keras.KerasTensor, y_pred: keras.KerasTensor) -> keras.KerasTensor:
    """Smooth-L1 on boxes whose mask (first target channel) is set, averaged over the masked ones."""
    mask = y_true[..., 0]
    per_box = ops.sum(smooth_l1(y_true[..., 1:] - y_pred), axis=-1) * mask
    return ops.sum(per_box, axis=-1) / ops.maximum(ops.sum(mask, axis=-1), 1.0)


@keras.saving.register_keras_serializable(package="lab4")
def objectness_loss(y_true: keras.KerasTensor, y_pred: keras.KerasTensor) -> keras.KerasTensor:
    """Balanced BCE: positives (1) and negatives (0) are averaged separately; ignored anchors (-1) are skipped."""
    positive, negative = ops.cast(y_true == 1, "float32"), ops.cast(y_true == 0, "float32")
    bce = ops.binary_crossentropy(positive, y_pred, from_logits=True)
    mean = lambda mask: ops.sum(bce * mask, axis=-1) / ops.maximum(ops.sum(mask, axis=-1), 1.0)  # noqa: E731
    return mean(positive) + mean(negative)


@keras.saving.register_keras_serializable(package="lab4")
def integral_loss(y_true: keras.KerasTensor, y_pred: keras.KerasTensor) -> keras.KerasTensor:
    """Classification loss summed over the IoU thresholds (one softmax classifier per threshold)."""
    ce = keras.losses.sparse_categorical_crossentropy(ops.cast(y_true, "int32"), y_pred, from_logits=True)
    return ops.sum(ce, axis=-1)


# Data loading


def read_annotations(tar_path: Path) -> dict[str, tuple[int, list[float]]]:
    """Head box (normalised x_min, y_min, x_max, y_max) and class of every annotated image."""
    found = {}
    with tarfile.open(tar_path) as tar:
        for member in tar:
            if not member.name.endswith(".xml"):
                continue
            root = ET.fromstring(tar.extractfile(member).read())  # noqa: S314
            size, box = root.find("size"), root.find("object/bndbox")
            w, h = float(size.findtext("width")), float(size.findtext("height"))
            x0, y0, x1, y1 = (float(box.findtext(k)) for k in ("xmin", "ymin", "xmax", "ymax"))
            label = CLASS_NAMES.index(root.findtext("object/name"))
            found[Path(member.name).stem] = (label, [x0 / w, y0 / h, x1 / w, y1 / h])
    return found


def read_images(tar_path: Path, names: set[str]) -> dict[str, Images]:
    found = {}
    with tarfile.open(tar_path) as tar:
        for member in tar:
            stem = Path(member.name).stem
            if member.isfile() and stem in names and member.name.endswith(".jpg"):
                raw = np.frombuffer(tar.extractfile(member).read(), np.uint8)
                image = cv2.cvtColor(cv2.imdecode(raw, cv2.IMREAD_COLOR), cv2.COLOR_BGR2RGB)
                found[stem] = cv2.resize(image, (IMAGE_SIZE, IMAGE_SIZE), interpolation=cv2.INTER_AREA)
    return found


def download(url: str, path: Path) -> None:
    if not path.exists():
        logger.info("downloading %s", url)
        path.parent.mkdir(exist_ok=True)
        urllib.request.urlretrieve(url, path)  # noqa: S310


def build_dataset() -> None:
    """Random train/test subset of the annotated Oxford-IIIT Pet images, cached as one .npz file."""
    images_tar, annotations_tar = DATA_DIR / "images.tar.gz", DATA_DIR / "annotations.tar.gz"
    download(IMAGES_URL, images_tar)
    download(ANNOTATIONS_URL, annotations_tar)
    annotations = read_annotations(annotations_tar)
    names = sorted(annotations)
    rng = np.random.default_rng(SEED)
    chosen = [names[i] for i in rng.permutation(len(names))[: TRAIN_SIZE + TEST_SIZE]]
    images = read_images(images_tar, set(chosen))
    np.savez(
        DATASET_PATH,
        images=np.stack([images[n] for n in chosen]),
        boxes=np.array([annotations[n][1] for n in chosen], np.float32),
        labels=np.array([annotations[n][0] for n in chosen], np.int64),
    )


def load_data() -> Data:
    if not DATASET_PATH.exists():
        build_dataset()
    with np.load(DATASET_PATH) as cached:
        images, boxes, labels = cached["images"], cached["boxes"], cached["labels"]
    split = slice(None, TRAIN_SIZE), slice(TRAIN_SIZE, None)
    return (*(a[split[0]] for a in (images, boxes, labels)), *(a[split[1]] for a in (images, boxes, labels)))


def extract_features(extractor: keras.Model, images: Images) -> Features:
    return [np.asarray(f, np.float32) for f in extractor.predict(images, batch_size=FEATURE_BATCH, verbose=0)]


# Training


class TimeBudget(keras.callbacks.Callback):
    """Logs training speed and stops once the wall-clock budget is spent."""

    def __init__(self, budget_s: float) -> None:
        super().__init__()
        self.budget_s = budget_s
        self.start = time.perf_counter()
        self.steps = 0

    def on_train_batch_end(self, batch: int, logs: dict[str, float] | None = None) -> None:  # noqa: ARG002
        self.steps += 1
        elapsed = time.perf_counter() - self.start
        if self.steps % LOG_EVERY == 0:
            logger.info("step %d  %.2f s/step  %.0f s elapsed", self.steps, elapsed / self.steps, elapsed)
        if elapsed > self.budget_s:
            logger.warning("time budget reached, stopping")
            self.model.stop_training = True


def rpn_targets(gt_boxes: Boxes) -> tuple[NDArray[np.float32], NDArray[np.float32]]:
    """Per-anchor objectness labels (1 / 0 / -1 ignored) and masked box-delta targets."""
    anchors = make_anchors()
    overlap = iou(anchors[None], gt_boxes[:, None])
    labels = np.full(overlap.shape, -1.0, np.float32)
    labels[overlap < RPN_NEG_IOU] = 0
    labels[overlap >= RPN_POS_IOU] = 1
    labels[np.arange(len(gt_boxes)), overlap.argmax(axis=1)] = 1
    deltas = encode(anchors[None], gt_boxes[:, None])
    return labels, np.concatenate([(labels == 1)[..., None], deltas], axis=-1).astype(np.float32)


def train_rpn(rpn: keras.Model, train: tuple[Features, Boxes], test: tuple[Features, Boxes]) -> dict:
    (features, boxes), (test_features, test_boxes) = train, test
    steps = RPN_EPOCHS * -(-len(boxes) // RPN_BATCH)
    rpn.compile(
        keras.optimizers.Adam(keras.optimizers.schedules.CosineDecay(RPN_LR, steps)),
        loss={"obj": objectness_loss, "box": masked_box_loss},
    )
    labels, deltas = rpn_targets(boxes)
    test_labels, test_deltas = rpn_targets(test_boxes)
    history = rpn.fit(
        features[1:],
        {"obj": labels, "box": deltas},
        batch_size=RPN_BATCH,
        epochs=RPN_EPOCHS,
        validation_data=(test_features[1:], {"obj": test_labels, "box": test_deltas}),
        callbacks=[TimeBudget(RPN_BUDGET_S)],
        verbose=2,
    )
    return history.history


def propose(rpn: keras.Model, features: Features) -> Boxes:
    proposer = keras.Model(rpn.inputs, Proposals()(rpn.outputs))
    return np.asarray(proposer.predict(features[1:], batch_size=EVAL_BATCH, verbose=0), np.float32)


def proposal_recall(proposals: Boxes, gt_boxes: Boxes) -> float:
    """Share of images where some proposal overlaps the ground-truth box enough to count as a hit."""
    return float((iou(proposals, gt_boxes[:, None]).max(axis=1) >= MATCH_IOU).mean())


def training_rois(proposals: Boxes, gt_boxes: Boxes, rng: np.random.Generator) -> Boxes:
    """Proposals plus the ground-truth box and a few jittered copies, as in Fast R-CNN training."""
    size = (gt_boxes[:, 2:] - gt_boxes[:, :2])[:, None]
    noise = rng.uniform(-JITTER, JITTER, (len(gt_boxes), JITTERED_GT, 4)).astype(np.float32)
    jittered = np.clip(gt_boxes[:, None] + noise * np.tile(size, (1, 1, 2)), 0, 1)
    return np.concatenate([proposals[:, :TRAIN_PROPOSALS], gt_boxes[:, None], jittered], axis=1)


def head_targets(rois: Boxes, gt_boxes: Boxes, labels: Labels, thresholds: tuple[float, ...]) -> dict:
    """Class target per IoU threshold (0 = background) and masked box deltas for foreground RoIs."""
    overlap = iou(rois, gt_boxes[:, None])
    classes = np.where(overlap[..., None] >= np.array(thresholds), labels[:, None, None] + 1, 0).astype(np.int32)
    foreground = (overlap >= FOREGROUND_IOU)[..., None]
    deltas = np.where(foreground, encode(rois, gt_boxes[:, None]), 0)
    return {"cls": classes, "box": np.concatenate([foreground, deltas], axis=-1).astype(np.float32)}


def train_head(
    head: keras.Model,
    train: tuple[Features, Boxes, Boxes, Labels],
    test: tuple[Features, Boxes, Boxes, Labels],
    thresholds: tuple[float, ...],
    budget_s: float,
) -> dict:
    steps = HEAD_EPOCHS * -(-len(train[1]) // HEAD_BATCH)
    head.compile(
        keras.optimizers.Adam(keras.optimizers.schedules.CosineDecay(HEAD_LR, steps)),
        loss={"cls": integral_loss, "box": masked_box_loss},
    )
    (features, rois, boxes, labels), (test_features, test_rois, test_boxes, test_labels) = train, test
    history = head.fit(
        [*features, rois],
        head_targets(rois, boxes, labels, thresholds),
        batch_size=HEAD_BATCH,
        epochs=HEAD_EPOCHS,
        validation_data=(
            [*test_features, test_rois],
            head_targets(test_rois, test_boxes, test_labels, thresholds),
        ),
        callbacks=[TimeBudget(budget_s)],
        verbose=2,
    )
    return history.history


# Evaluation


def detect(model: keras.Model, images: Images) -> dict[str, NDArray]:
    """Final detections per image: boxes (x_min, y_min, x_max, y_max), scores and classes, best first."""
    logits, deltas, rois = model.predict(images, batch_size=EVAL_BATCH, verbose=0)
    scores = ops.mean(ops.softmax(logits, axis=-1), axis=2)[..., 1:]
    boxes = decode(rois, deltas)
    kept, kept_scores, classes, valid = tf.image.combined_non_max_suppression(
        to_yxyx(boxes)[:, :, None, :],
        scores,
        PROPOSALS,
        DETECTIONS_PER_IMAGE,
        iou_threshold=DETECTION_NMS,
        score_threshold=SCORE_THRESHOLD,
        clip_boxes=False,
    )
    return {
        "boxes": ops.convert_to_numpy(to_yxyx(kept)),
        "scores": ops.convert_to_numpy(kept_scores),
        "classes": ops.convert_to_numpy(classes).astype(np.int64),
        "valid": ops.convert_to_numpy(valid),
        "proposals": np.asarray(rois),
    }


def average_precision(scores: NDArray[np.float32], hits: NDArray[np.bool_], total: int) -> float:
    """Area under the precision/recall curve (all-point interpolation)."""
    order = np.argsort(-scores)
    true_pos = np.cumsum(hits[order])
    false_pos = np.cumsum(~hits[order])
    recall = np.concatenate([[0.0], true_pos / total, [1.0]])
    precision = np.concatenate([[0.0], true_pos / np.maximum(true_pos + false_pos, 1), [0.0]])
    precision = np.maximum.accumulate(precision[::-1])[::-1]
    changed = np.flatnonzero(recall[1:] != recall[:-1])
    return float(np.sum((recall[changed + 1] - recall[changed]) * precision[changed + 1]))


def score_detections(found: dict[str, NDArray], gt_boxes: Boxes, gt_labels: Labels) -> dict[str, float]:
    """AP per class, mAP and top-1 accuracy (best detection has the right class and overlaps the box)."""
    slots = np.arange(found["scores"].shape[1])[None] < found["valid"][:, None]
    overlap = iou(found["boxes"], gt_boxes[:, None])
    correct = slots & (found["classes"] == gt_labels[:, None]) & (overlap >= MATCH_IOU)
    hits = correct & (np.cumsum(correct, axis=1) == 1)
    result = {}
    for cls, name in enumerate(CLASS_NAMES):
        mask = slots & (found["classes"] == cls)
        result[f"AP {name}"] = average_precision(found["scores"][mask], hits[mask], int((gt_labels == cls).sum()))
    result["mAP"] = float(np.mean(list(result.values())))
    result["top1 accuracy"] = float(correct[:, 0].mean())
    result["proposal recall"] = proposal_recall(found["proposals"], gt_boxes)
    return result


# Plots


def style_axes(ax: Axes) -> None:
    ax.set_facecolor(SURFACE)
    ax.grid(axis="y", color="#e6e5e1", linewidth=0.6)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)


def save_figure(fig: plt.Figure, name: str) -> None:
    fig.savefig(OUTPUT_DIR / name, dpi=FIGURE_DPI, facecolor=SURFACE)
    plt.close(fig)
    logger.info("saved %s", name)


def plot_history() -> None:
    if not HISTORY_PATH.exists():
        return
    history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    fig, axes = plt.subplots(1, 2, figsize=(11, 4))
    for ax, stage, title in zip(axes, ("rpn", "multipath"), ("RPN", "MultiPathNet head"), strict=True):
        ax.set_title(title, color=MUTED_INK, fontsize=10)
        ax.plot(history[stage]["loss"], color=CLASS_COLORS[0], label="train")
        ax.plot(history[stage]["val_loss"], color=CLASS_COLORS[1], label="validation")
        ax.set_xlabel("epoch")
        ax.set_ylabel("loss", color=MUTED_INK)
        style_axes(ax)
    axes[1].plot(history["baseline"]["val_loss"], color=MUTED_INK, linestyle="--", label="baseline validation")
    axes[1].legend(frameon=False)
    fig.suptitle("Training curves", color=INK)
    fig.tight_layout()
    save_figure(fig, "training_curves.png")


def draw_box(ax: Axes, box: NDArray[np.float32], color: str, label: str | None = None, **style: object) -> None:
    x0, y0, x1, y1 = box * IMAGE_SIZE
    ax.add_patch(plt.Rectangle((x0, y0), x1 - x0, y1 - y0, fill=False, color=color, linewidth=2, **style))
    if label:
        ax.text(x0, max(y0 - 3, 8), label, color=color, fontsize=9, fontweight="bold")


def plot_detection(ax: Axes, image: Images, truth: tuple[Boxes, int], found: dict[str, NDArray], index: int) -> None:
    ax.imshow(image)
    ax.axis("off")
    draw_box(ax, truth[0], TRUTH_COLOR, linestyle="--")
    best = [i for i, score in enumerate(found["scores"][index]) if score >= LABEL_SCORE]
    for i in best:
        cls = found["classes"][index][i]
        draw_box(ax, found["boxes"][index][i], CLASS_COLORS[cls], f"{CLASS_NAMES[cls]} {found['scores'][index][i]:.2f}")
    ax.set_title(f"truth: {CLASS_NAMES[truth[1]]}", color=MUTED_INK, fontsize=9)


def plot_detections(model: keras.Model, images: Images, gt_boxes: Boxes, gt_labels: Labels) -> None:
    found = detect(model, images[:EXAMPLES])
    fig, axes = plt.subplots(2, EXAMPLES // 2, figsize=(14, 7.5))
    for i, ax in enumerate(axes.ravel()):
        plot_detection(ax, images[i], (gt_boxes[i], gt_labels[i]), found, i)
    fig.suptitle("Test detections (solid: predicted, dashed green: ground truth)", color=INK)
    fig.tight_layout()
    save_figure(fig, "detections.png")


def write_metrics_md(multipath: dict[str, float], baseline: dict[str, float]) -> None:
    lines = [
        "# Metrics (generated by lab_4.py)",
        "",
        f"Test split: {TEST_SIZE} images, IoU threshold {MATCH_IOU}.",
        "",
        "| metric | MultiPathNet | baseline (single level, single scale, one IoU threshold) |",
        "|---|---|---|",
        *(f"| {name} | {value:.4f} | {baseline[name]:.4f} |" for name, value in multipath.items()),
    ]
    (OUTPUT_DIR / "metrics.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# Pipeline


def stage_inputs(
    rpn: keras.Model, features: tuple[Features, Features], data: Data, rng: np.random.Generator
) -> tuple[tuple, tuple]:
    """Features and RoIs for the head: training RoIs include ground truth, test RoIs are pure proposals."""
    f_train, f_test = features
    _, b_train, y_train, _, b_test, y_test = data
    p_train, p_test = propose(rpn, f_train), propose(rpn, f_test)
    recall = proposal_recall(p_train, b_train), proposal_recall(p_test, b_test)
    logger.info("proposal recall: train %.3f, test %.3f", *recall)
    return (f_train, training_rois(p_train, b_train, rng), b_train, y_train), (f_test, p_test, b_test, y_test)


def train_all(data: Data) -> tuple[keras.Model, dict]:
    keras.utils.set_random_seed(SEED)
    extractor = build_extractor()
    shapes = extractor.output_shape
    f_train = extract_features(extractor, data[0])
    f_test = extract_features(extractor, data[3])
    rpn = build_rpn(shapes)
    histories = {"rpn": train_rpn(rpn, (f_train, data[1]), (f_test, data[4]))}
    train, test = stage_inputs(rpn, (f_train, f_test), data, np.random.default_rng(SEED))
    head = build_head(shapes, multipath=True)
    histories["multipath"] = train_head(head, train, test, INTEGRAL_THRESHOLDS, HEAD_BUDGET_S)
    baseline = build_head(shapes, multipath=False)
    histories["baseline"] = train_head(baseline, train, test, BASELINE_THRESHOLDS, BASELINE_BUDGET_S)
    histories["baseline_scores"] = score_detections(
        detect(assemble(extractor, rpn, baseline), data[3]), data[4], data[5]
    )
    return assemble(extractor, rpn, head), histories


def load_or_train(model_path: Path | None, data: Data) -> keras.Model:
    if model_path is not None:
        logger.info("loading %s, skipping training", model_path)
        return keras.models.load_model(model_path, compile=False)
    model, histories = train_all(data)
    HISTORY_PATH.write_text(json.dumps(histories), encoding="utf-8")
    model.save(DEFAULT_MODEL)
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, help="saved detector; skips building and training")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    OUTPUT_DIR.mkdir(exist_ok=True)
    data = load_data()
    model = load_or_train(args.model, data)
    _, _, _, x_test, b_test, y_test = data
    plot_history()
    plot_detections(model, x_test, b_test, y_test)
    baseline = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))["baseline_scores"]
    write_metrics_md(score_detections(detect(model, x_test), b_test, y_test), baseline)


if __name__ == "__main__":
    main()
