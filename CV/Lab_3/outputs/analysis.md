# Lab 3, variant 6: Siamese network on a ResNet-50 feature extractor (Fashion-MNIST)

Student number 17 → variant 6 (`17 mod 11`, per `LAB_3_CONTEXT.md`) → ResNet-50. Everything is in `lab_3.py`. Numbers come from `metrics.md`
and `history.json`. Figures: `training_curves.png`, `reference_distances.png`, `tsne.png`. The trained model is `siamese.keras` (git-ignored,
285 MB); `uv run Lab_3/lab_3.py --model Lab_3/outputs/siamese.keras` skips building and training and rebuilds every output from it.

## Setup
- Data: Fashion-MNIST from Keras, 60k train / 10k test, scaled to [0, 1].
- Base CNN (`build_base`): `keras.applications.ResNet50` without the top, input resized 28 → 32 and mean-shifted to 3 channels, then global
  average pooling, a 64-d dense layer and L2 normalisation. No softmax. **Initialised from ImageNet weights**, not random: random init was tried
  first and reached only 0.74 pair accuracy in about 5 minutes of CPU training (no GPU).
- Siamese model (`build_siamese`): the same base instance on both inputs (shared weights), merged as `[|a-b|, a*b]`, then a 32-unit dense layer and a
  sigmoid output, `binary_crossentropy`, Adam.
- Batch generator (`PairGenerator`): balanced pairs, half same class (target 1), half different class (target 0), seeded per batch.
- Training, three stages, CPU only (about 30 min in total):
  1. Base CNN + temporary softmax head on single images, 2 epochs, batch 128, Adam 5e-4 with cosine decay (about 24 min).
  2. Base frozen, Siamese head trained on pairs, 4 epochs x 60 steps, batch 128 pairs (about 2.5 min).
  3. Base unfrozen, whole Siamese model fine-tuned on pairs, Adam 1e-4, 3 epochs x 80 steps, batch 32 pairs (about 5.5 min).

## Results
| metric | value |
|---|---|
| Class accuracy, stage-1 classifier, full 10k test set | 0.9245 |
| Class accuracy, softmax head refit on the final embeddings (20k train images, full test set) | 0.9176 |
| Pair accuracy, 3840 balanced test pairs, final model | 0.9333 |
| Pair accuracy, validation (1024 pairs): after stage 2 / stage 3 epochs 1, 2, 3 | 0.929 / 0.950, 0.935, 0.948 |

Both 0.9+ targets are met. The 3840-pair figure is the one to quote; the validation figures use a small pair sample, so the stage-3 swing between
epochs (0.935 to 0.950) is mostly sampling noise. Stage 3 raised training pair accuracy to 0.98 while validation stayed near 0.94 to 0.95, so some of
the gain is overfitting. Fine-tuning did change the embedding: the refit head scores 0.918, slightly below the stage-1 classifier (0.925), because the
embedding is now shaped by the pair loss rather than the class loss.

## Reference items (`reference_distances.png`, `metrics.md`)
Each reference (a T-shirt and an Ankle boot) is compared with 100 test images of every class; the plot shows the mean ± std of the embedding distance
(top) and of the Siamese similarity (bottom).
- Same class is close: distance 0.41 (T-shirt) and 0.16 (Ankle boot), similarity 0.86 for both.
- Different classes sit at about 1.4 to 1.6 on unit-length embeddings (maximum 2), so most of them are nearly orthogonal. This is what a
  classification-style embedding produces: classes are separated but not ordered by visual similarity.
- The clear graded effect is Shirt, at 1.10 from the T-shirt reference and similarity 0.37, far above every other class (similarity 0.01 to 0.10).
  That matches the known Shirt / T-shirt confusion.
- For the Ankle boot reference, Sneaker (1.35) and Bag (1.39) are the nearest other classes, then Sandal (1.46). The Siamese similarity is low for all
  of them (0.04 to 0.05), so the head is much more decisive than the raw distance.
- The spread within the same class is large (std 0.28 and 0.29 for distance), so a single reference image is a noisy anchor.

## t-SNE (`tsne.png`)
All 10 000 test embeddings. Trouser, Bag, Sandal, Sneaker and Ankle boot form separate clusters; Dress is separate with a small tail towards Coat.
T-shirt, Shirt, Pullover and Coat are adjacent and partly interleaved, with Shirt spread between T-shirt and Pullover/Coat. These are the hardest
Fashion-MNIST classes, which agrees with the roughly 0.92 class accuracy. Sandal / Sneaker / Ankle boot are separate groups with a few points
touching. The clusters are curved bands rather than compact blobs, a normal outcome of t-SNE on L2-normalised features.

## Caveats
- ImageNet initialisation is a deviation from training the architecture from scratch. The architecture is the required ResNet-50; only the starting
  weights differ. Random init did not reach the 0.9 target in the CPU time available.
- The embedding is L2-normalised. Without it the first from-scratch attempt did not train, so it is part of the design.
- Stage 1 trains the base as a classifier before any pair training, so the Siamese model starts from class-separable embeddings. Pair loss is used
  for the head (stage 2) and for the shared branches (stage 3).
- The class accuracy in `metrics.md` for the refit head is recomputed on each run from the saved model (seeded). The stage-1 accuracy comes from
  `history.json`, because the temporary softmax head is not saved.
- Single run, single seed (17), no confidence intervals. Differences of about 1 point should not be read as meaningful.

## Verification done
- `uv run Lab_3/lab_3.py` ran end to end on CPU (stage 1 about 24 min at about 2 s/step, stages 2 and 3 about 8 min, evaluation and plots a few minutes).
- `--model Lab_3/outputs/siamese.keras` skipped training and produced a `metrics.md` identical to the trained run (`diff` empty).
- `ruff check`, `ruff format --diff` and `mypy` pass on `lab_3.py`.
