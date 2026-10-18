# Lab 4, variant 5: MultiPathNet object detection (Oxford-IIIT Pet heads, cat vs dog)

Student number 17 → variant 5 (`17 mod 12`, per `LAB_4_CONTEXT.md`) → MultiPathNet. Everything is in `lab_4.py`. Numbers come from `metrics.md`
and `history.json`. Figures: `training_curves.png`, `detections.png`. The trained model is `multipathnet.keras` (git-ignored, 91 MB);
`uv run Lab_4/lab_4.py --model Lab_4/outputs/multipathnet.keras` skips building and training and rebuilds every output from it.

## Setup
- Data: Oxford-IIIT Pet head boxes, 2 classes (cat, dog). A fixed random subset of 1500 train and 500 test images, resized to 224x224, boxes
  normalised to [0, 1]. Downloaded to `Lab_4/data/` on first run (git-ignored).
- Backbone: frozen ImageNet MobileNetV2. It runs once per image and three feature maps are cached (strides 8, 16, 32), so training only touches
  the small heads. This is what makes CPU-only training fit the budget.
- Proposals: a light RPN on the stride-16/32 maps (3 sizes x 3 ratios = 9 anchors per cell), followed by NMS, 32 proposals per image. This is a
  **deviation from the paper**, which uses DeepMask/SharpMask proposals; those are not practical to reproduce here. Proposal recall at IoU 0.5 is
  0.996 on the test split, so the proposals are not the bottleneck.
- MultiPathNet head (`build_head`, `multipath=True`), the paper's three ingredients:
  1. Skip connections: RoI pooling (`RoIPool`, crop-and-resize) on all three feature levels, concatenated.
  2. Foveal regions: each RoI pooled at four context scales (1x, 1.5x, 2x, 4x), one dense path per scale, concatenated.
  3. Integral loss: one softmax classifier per IoU threshold (0.5 to 0.7 in steps of 0.05), losses summed, plus Smooth-L1 box regression.
  At inference the per-threshold probabilities are averaged, then per-class NMS is applied.
- Baseline (`multipath=False`): last level only, a single 1x region, a single IoU threshold; same proposals, data and training recipe.
- Training on CPU, about 8 minutes in total, each stage far below the 20 minute limit: RPN 20 epochs, MultiPathNet head 12 epochs, baseline 12 epochs.

## Results (500 test images, IoU 0.5)
| metric | MultiPathNet | baseline |
|---|---|---|
| AP cat | 0.979 | 0.773 |
| AP dog | 0.948 | 0.670 |
| mAP | 0.964 | 0.722 |
| top-1 accuracy (best detection has the right class and box) | 0.958 | 0.720 |

The 90%+ target is met (mAP 0.964). The baseline reaches only 0.72 with the same proposals and data, so the multi-level, multi-scale pooling and
integral loss account for the gap. This comparison does not separate the three ingredients; that would need one ablation each.

## Notes
- Overfitting: the validation loss of every head sits well above its training loss (see `training_curves.png`), as expected with 1500 images and a
  large head. The baseline overfits most.
- Proposal recall is 0.996 while top-1 accuracy is 0.958, so the remaining errors come mostly from classification or box refinement, not
  from missing proposals. A per-error breakdown was not measured.
- `detections.png` shows the first 8 test images with predicted boxes (score at least 0.5) and the ground truth.
