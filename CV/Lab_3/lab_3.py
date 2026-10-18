"""Lab 3, variant 6: Siamese network on a ResNet-50 feature extractor, Fashion-MNIST.

Trains (or loads with --model) the Siamese model, then plots reference distances and a t-SNE of the embeddings.
"""

import argparse
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path

os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")

import keras
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.axes import Axes
from numpy.typing import NDArray
from sklearn.manifold import TSNE

logger = logging.getLogger(__name__)

Images = NDArray[np.float32]
Labels = NDArray[np.int64]

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "outputs"
DEFAULT_MODEL = OUTPUT_DIR / "siamese.keras"
HISTORY_PATH = OUTPUT_DIR / "history.json"

CLASS_NAMES = (
    "T-shirt",
    "Trouser",
    "Pullover",
    "Dress",
    "Coat",
    "Sandal",
    "Shirt",
    "Sneaker",
    "Bag",
    "Ankle boot",
)
CLASS_COLORS = (
    "#2a78d6",
    "#eb6834",
    "#1baf7a",
    "#eda100",
    "#9d5bd2",
    "#d6407a",
    "#4fb3c8",
    "#7a7a2a",
    "#5b5bd6",
    "#3a3a3a",
)
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
MUTED_INK = "#52514e"

SEED = 17
INPUT_SHAPE = (28, 28, 1)
IMAGE_SIZE = 32
EMBEDDING_DIM = 64
BASE_NAME = "embedding_cnn"
PRETRAINED_WEIGHTS = "imagenet"
CHANNEL_MEANS = (123.68, 116.78, 103.94)
CLASSIFIER_BATCH = 128
CLASSIFIER_EPOCHS = 2
CLASSIFIER_LR = 5e-4
CLASSIFIER_BUDGET_S = 1500.0
VALIDATION_SIZE = 2000
BATCH_SIZE = 128
EPOCHS = 4
STEPS_PER_EPOCH = 60
VALIDATION_PAIRS = 1024
SIAMESE_BUDGET_S = 240.0
FINETUNE_LR = 1e-4
FINETUNE_BATCH = 32
FINETUNE_EPOCHS = 3
FINETUNE_STEPS = 80
FINETUNE_BUDGET_S = 480.0
LOG_EVERY = 20
EVAL_PAIRS = 3840
TSNE_POINTS = 10000
HEAD_TRAIN_SIZE = 20000
HEAD_EPOCHS = 30
REFERENCE_CLASSES = (0, 9)
REFERENCE_SAMPLES = 100
FIGURE_DPI = 100
BAR_WIDTH = 0.38


@keras.saving.register_keras_serializable(package="lab3")
class AbsDiff(keras.layers.Layer):
    """Element-wise |a - b| of two embeddings."""

    def call(self, inputs: list[keras.KerasTensor]) -> keras.KerasTensor:
        first, second = inputs
        return keras.ops.abs(first - second)


# Data loading


def load_data() -> tuple[Images, Labels, Images, Labels]:
    (x_train, y_train), (x_test, y_test) = keras.datasets.fashion_mnist.load_data()
    to_images = lambda x: (x.astype(np.float32) / 255.0)[..., None]  # noqa: E731
    return to_images(x_train), y_train.astype(np.int64), to_images(x_test), y_test.astype(np.int64)


def group_by_class(labels: Labels) -> list[NDArray[np.intp]]:
    return [np.flatnonzero(labels == c) for c in range(len(CLASS_NAMES))]


# Batch generator


def sample_pairs(
    images: Images, by_class: list[NDArray[np.intp]], size: int, rng: np.random.Generator
) -> tuple[Images, Images, NDArray[np.float32]]:
    """Half same-class pairs (target 1), half pairs from two different classes (target 0)."""
    targets = (np.arange(size) % 2).astype(np.float32)
    first_cls = rng.integers(len(by_class), size=size)
    offset = rng.integers(1, len(by_class), size=size)
    second_cls = np.where(targets == 1, first_cls, (first_cls + offset) % len(by_class))
    pick = lambda cls: np.array([rng.choice(by_class[c]) for c in cls])  # noqa: E731
    return images[pick(first_cls)], images[pick(second_cls)], targets


class PairGenerator(keras.utils.PyDataset):
    """Yields ([image_a, image_b], same_class); batch i is seeded by i so epochs are reproducible."""

    def __init__(self, images: Images, labels: Labels, steps: int, batch_size: int, seed: int) -> None:
        super().__init__()
        self.images = images
        self.by_class = group_by_class(labels)
        self.steps = steps
        self.batch_size = batch_size
        self.seed = seed

    def __len__(self) -> int:
        return self.steps

    def __getitem__(self, index: int) -> tuple[tuple[Images, Images], NDArray[np.float32]]:
        rng = np.random.default_rng((self.seed, index))
        a, b, y = sample_pairs(self.images, self.by_class, self.batch_size, rng)
        return (a, b), y


# Base CNN


def build_base() -> keras.Model:
    """ResNet-50 on the resized, mean-shifted 3-channel image, ending in a unit-length dense embedding (no softmax)."""
    inputs = keras.Input(INPUT_SHAPE)
    x = keras.layers.Resizing(IMAGE_SIZE, IMAGE_SIZE)(inputs)
    x = keras.layers.Concatenate()([keras.layers.Rescaling(255.0, offset=-mean)(x) for mean in CHANNEL_MEANS])
    backbone = keras.applications.ResNet50(weights=PRETRAINED_WEIGHTS, include_top=False, input_tensor=x)
    pooled = keras.layers.GlobalAveragePooling2D()(backbone.output)
    embedding = keras.layers.UnitNormalization()(keras.layers.Dense(EMBEDDING_DIM)(pooled))
    return keras.Model(inputs, embedding, name=BASE_NAME)


# Siamese network


def build_siamese(base: keras.Model) -> keras.Model:
    """Two inputs through the same base model, merged as [|a-b|, a*b] and classified by dense layers."""
    first, second = keras.Input(INPUT_SHAPE), keras.Input(INPUT_SHAPE)
    emb_a, emb_b = base(first), base(second)
    merged = keras.layers.Concatenate()([AbsDiff()([emb_a, emb_b]), keras.layers.Multiply()([emb_a, emb_b])])
    hidden = keras.layers.Dense(32, activation="relu")(merged)
    model = keras.Model([first, second], keras.layers.Dense(1, activation="sigmoid")(hidden), name="siamese")
    model.compile(optimizer=keras.optimizers.Adam(1e-3), loss="binary_crossentropy", metrics=["accuracy"])
    return model


# Training loop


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


def train_classifier(base: keras.Model, x_train: Images, y_train: Labels, x_test: Images, y_test: Labels) -> dict:
    """Stage 1: fit the base CNN with a temporary softmax head so its embeddings separate the classes."""
    outputs = keras.layers.Dense(len(CLASS_NAMES), activation="softmax")(base.output)
    classifier = keras.Model(base.input, outputs)
    total_steps = CLASSIFIER_EPOCHS * -(-len(x_train) // CLASSIFIER_BATCH)
    schedule = keras.optimizers.schedules.CosineDecay(CLASSIFIER_LR, total_steps)
    classifier.compile(keras.optimizers.Adam(schedule), "sparse_categorical_crossentropy", metrics=["accuracy"])
    history = classifier.fit(
        x_train,
        y_train,
        batch_size=CLASSIFIER_BATCH,
        epochs=CLASSIFIER_EPOCHS,
        validation_data=(x_test[:VALIDATION_SIZE], y_test[:VALIDATION_SIZE]),
        callbacks=[TimeBudget(CLASSIFIER_BUDGET_S)],
        verbose=2,
    )
    _, test_accuracy = classifier.evaluate(x_test, y_test, batch_size=CLASSIFIER_BATCH, verbose=0)
    return {**history.history, "test_accuracy": [float(test_accuracy)]}


def train_siamese(model: keras.Model, x_train: Images, y_train: Labels, x_test: Images, y_test: Labels) -> dict:
    """Stage 2: fit the pair head on top of the (frozen) shared base."""
    train_gen = PairGenerator(x_train, y_train, STEPS_PER_EPOCH, BATCH_SIZE, SEED)
    val_gen = PairGenerator(x_test, y_test, VALIDATION_PAIRS // BATCH_SIZE, BATCH_SIZE, SEED + 1)
    history = model.fit(
        train_gen, validation_data=val_gen, epochs=EPOCHS, callbacks=[TimeBudget(SIAMESE_BUDGET_S)], verbose=2
    )
    return history.history


def finetune_siamese(model: keras.Model, x_train: Images, y_train: Labels, x_test: Images, y_test: Labels) -> dict:
    """Stage 3: unfreeze the shared base and train the whole Siamese model on pairs with a small learning rate."""
    model.get_layer(BASE_NAME).trainable = True
    model.compile(optimizer=keras.optimizers.Adam(FINETUNE_LR), loss="binary_crossentropy", metrics=["accuracy"])
    train_gen = PairGenerator(x_train, y_train, FINETUNE_STEPS, FINETUNE_BATCH, SEED + 3)
    val_gen = PairGenerator(x_test, y_test, VALIDATION_PAIRS // FINETUNE_BATCH, FINETUNE_BATCH, SEED + 1)
    history = model.fit(
        train_gen,
        validation_data=val_gen,
        epochs=FINETUNE_EPOCHS,
        callbacks=[TimeBudget(FINETUNE_BUDGET_S)],
        verbose=2,
    )
    return history.history


# Evaluation


def embed(base: keras.Model, images: Images) -> NDArray[np.float32]:
    return np.asarray(base.predict(images, batch_size=256, verbose=0), dtype=np.float32)


def pair_accuracy(model: keras.Model, x_test: Images, y_test: Labels) -> float:
    gen = PairGenerator(x_test, y_test, EVAL_PAIRS // BATCH_SIZE, BATCH_SIZE, SEED + 2)
    return float(model.evaluate(gen, verbose=0, return_dict=True)["accuracy"])


def classification_accuracy(
    x_train: Images, y_train: Labels, x_test: Images, y_test: Labels, base: keras.Model
) -> float:
    """Softmax head on frozen embeddings: checks the embeddings separate the classes."""
    keras.utils.set_random_seed(SEED)
    head = keras.Sequential([keras.layers.Input((EMBEDDING_DIM,)), keras.layers.Dense(len(CLASS_NAMES), "softmax")])
    head.compile("adam", "sparse_categorical_crossentropy", metrics=["accuracy"])
    features = embed(base, x_train[:HEAD_TRAIN_SIZE])
    mean, std = features.mean(0), features.std(0) + 1e-6
    head.fit((features - mean) / std, y_train[:HEAD_TRAIN_SIZE], epochs=HEAD_EPOCHS, batch_size=128, verbose=0)
    _, accuracy = head.evaluate((embed(base, x_test) - mean) / std, y_test, verbose=0)
    return float(accuracy)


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
    fig, axes = plt.subplots(1, 3, figsize=(14, 4))
    stages = ("classifier", "siamese", "finetune")
    for ax, stage, label in zip(axes, stages, ("Class accuracy", "Pair accuracy", "Pair accuracy"), strict=True):
        ax.set_title(stage, color=MUTED_INK, fontsize=10)
        ax.plot(history[stage]["accuracy"], color=CLASS_COLORS[0], label="train")
        ax.plot(history[stage]["val_accuracy"], color=CLASS_COLORS[1], label="validation")
        ax.set_xlabel("epoch")
        ax.set_ylabel(label, color=MUTED_INK)
        style_axes(ax)
    axes[2].legend(frameon=False)
    fig.suptitle("Stage 1: base CNN as classifier, 2: Siamese head, 3: joint fine-tuning", color=INK)
    fig.tight_layout()
    save_figure(fig, "training_curves.png")


@dataclass
class ReferenceScores:
    """Per-class mean and std of embedding distance and Siamese similarity to one reference item."""

    distance: NDArray[np.float64]
    distance_std: NDArray[np.float64]
    similarity: NDArray[np.float64]
    similarity_std: NDArray[np.float64]


def score_reference(model: keras.Model, x_test: Images, y_test: Labels, ref_cls: int) -> ReferenceScores:
    """Compare the first test image of ref_cls with REFERENCE_SAMPLES other test images of every class."""
    base = model.get_layer(BASE_NAME)
    by_class = group_by_class(y_test)
    reference = x_test[by_class[ref_cls][:1]]
    ref_emb = embed(base, reference)
    distances, similarities = [], []
    for indices in by_class:
        samples = x_test[indices[1 : REFERENCE_SAMPLES + 1]]
        distances.append(np.linalg.norm(embed(base, samples) - ref_emb, axis=1))
        pairs = [np.repeat(reference, len(samples), axis=0), samples]
        similarities.append(model.predict(pairs, batch_size=256, verbose=0).ravel())
    return ReferenceScores(
        np.array([d.mean() for d in distances]),
        np.array([d.std() for d in distances]),
        np.array([s.mean() for s in similarities]),
        np.array([s.std() for s in similarities]),
    )


def plot_reference_scores(scores: dict[str, ReferenceScores]) -> None:
    """Embedding distance (top) and Siamese similarity (bottom) from each reference item to every class."""
    x = np.arange(len(CLASS_NAMES))
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(10, 8), sharex=True)
    error = {"ecolor": MUTED_INK, "lw": 0.8, "capsize": 2}
    for idx, (name, score) in enumerate(scores.items()):
        bar = {"width": BAR_WIDTH, "color": CLASS_COLORS[idx], "edgecolor": SURFACE, "label": f"vs {name}"}
        top.bar(x + (idx - 0.5) * BAR_WIDTH, score.distance, yerr=score.distance_std, error_kw=error, **bar)
        bottom.bar(x + (idx - 0.5) * BAR_WIDTH, score.similarity, yerr=score.similarity_std, error_kw=error, **bar)
    top.set_ylabel("Embedding distance (mean ± std)", color=MUTED_INK)
    top.set_ylim(0, top.get_ylim()[1] * 1.25)
    top.legend(frameon=False, ncols=len(scores), loc="upper right")
    bottom.set_ylabel("Siamese similarity (mean ± std)", color=MUTED_INK)
    bottom.set_ylim(0, 1.1)
    bottom.set_xticks(x, CLASS_NAMES, rotation=30)
    style_axes(top)
    style_axes(bottom)
    fig.suptitle(f"Reference items vs {REFERENCE_SAMPLES} test images of each class", color=INK)
    fig.tight_layout()
    save_figure(fig, "reference_distances.png")


def plot_tsne(base: keras.Model, x_test: Images, y_test: Labels) -> None:
    rng = np.random.default_rng(SEED)
    subset = rng.choice(len(x_test), TSNE_POINTS, replace=False)
    points = TSNE(n_components=2, random_state=SEED, init="pca").fit_transform(embed(base, x_test[subset]))
    fig, ax = plt.subplots(figsize=(8, 7))
    for cls, name in enumerate(CLASS_NAMES):
        mask = y_test[subset] == cls
        ax.scatter(points[mask, 0], points[mask, 1], s=8, color=CLASS_COLORS[cls], label=name)
    ax.set_facecolor(SURFACE)
    ax.legend(frameon=False, markerscale=2, fontsize=8, ncols=2)
    fig.suptitle("t-SNE of test-set embeddings", color=INK)
    fig.tight_layout()
    save_figure(fig, "tsne.png")


def stage1_test_accuracy() -> str:
    """Full-test-set accuracy of the stage-1 classifier, as recorded in the training history."""
    if not HISTORY_PATH.exists():
        return "n/a"
    history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    return f"{history['classifier']['test_accuracy'][0]:.4f}"


def write_metrics_md(pair_acc: float, class_acc: float, scores: dict[str, ReferenceScores]) -> None:
    lines = [
        "# Metrics (generated by lab_3.py)",
        "",
        f"- Pair accuracy (Siamese, {EVAL_PAIRS} balanced test pairs): {pair_acc:.4f}",
        f"- Class accuracy, stage-1 classifier (full test set): {stage1_test_accuracy()}",
        f"- Class accuracy, softmax head on final embeddings ({HEAD_TRAIN_SIZE} train images): {class_acc:.4f}",
        "",
        f"## Reference items vs {REFERENCE_SAMPLES} test images per class (mean ± std)",
        "",
        "Distance: Euclidean, between embeddings (0 to 2). Similarity: Siamese sigmoid output (1 = same class).",
        "",
        "| class | " + " | ".join(f"distance vs {n} | similarity vs {n}" for n in scores) + " |",
        "|---|" + "---|---|" * len(scores),
    ]
    for idx, cls in enumerate(CLASS_NAMES):
        cells = " | ".join(
            f"{s.distance[idx]:.2f} ± {s.distance_std[idx]:.2f} | {s.similarity[idx]:.2f} ± {s.similarity_std[idx]:.2f}"
            for s in scores.values()
        )
        lines.append(f"| {cls} | {cells} |")
    (OUTPUT_DIR / "metrics.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_or_train(model_path: Path | None, data: tuple[Images, Labels, Images, Labels]) -> keras.Model:
    if model_path is not None:
        logger.info("loading %s, skipping training", model_path)
        return keras.models.load_model(model_path)
    keras.utils.set_random_seed(SEED)
    base = build_base()
    histories = {"classifier": train_classifier(base, *data)}
    base.trainable = False
    model = build_siamese(base)
    histories["siamese"] = train_siamese(model, *data)
    histories["finetune"] = finetune_siamese(model, *data)
    HISTORY_PATH.write_text(json.dumps(histories), encoding="utf-8")
    model.save(DEFAULT_MODEL)
    return model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, help="saved Siamese model; skips building and training")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    OUTPUT_DIR.mkdir(exist_ok=True)
    data = load_data()
    x_train, y_train, x_test, y_test = data
    model = load_or_train(args.model, data)
    base = model.get_layer(BASE_NAME)
    plot_history()
    scores = {CLASS_NAMES[c]: score_reference(model, x_test, y_test, c) for c in REFERENCE_CLASSES}
    plot_reference_scores(scores)
    plot_tsne(base, x_test, y_test)
    class_acc = classification_accuracy(x_train, y_train, x_test, y_test, base)
    write_metrics_md(pair_accuracy(model, x_test, y_test), class_acc, scores)


if __name__ == "__main__":
    main()
