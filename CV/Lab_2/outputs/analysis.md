# Lab 2, variant 6: SURF registration, analysis

Student number 17 → variant 6 (SURF). Numbers come from `metrics.md`. Figures: `<image>_registration.jpg` (inlier matches, aligned-back image, difference), `rotation_sweep.png`.

## Setup
- SURF is hand-written in `lab_2.py` (numpy only): integral image, box-filter Fast-Hessian over 3 octaves, 3x3x3 non-maximum suppression, Haar-wavelet
  orientation, 64-d descriptor. The installed OpenCV has no SURF (`cv2` has neither `xfeatures2d` nor `SURF_create`; it is a non-free module), so the custom descriptor is required, not optional.
- Matching is a custom L2 nearest-neighbour search with Lowe's ratio test (0.75). `BFMatcher` is used only to verify it.
- The transform is a similarity (rotation, translation, scale) fitted by OpenCV's RANSAC (`estimateAffinePartial2D`, 3 px threshold). The bonus tasks were not done: RANSAC is not hand-written.
- Images (320x320, sources in `../input/SOURCES.md`): `contrast_high`, `contrast_low`, `dark`, `bright`. Each copy gets one known rotation and shift plus a gamma/gain change:

| image | rotation | shift (tx, ty) | gamma / gain |
|---|---|---|---|
| contrast_high | 15° | (12, -8) | 1.2 / 0.9 |
| contrast_low | 35° | (-20, 15) | 1.0 / 1.4 |
| dark | 60° | (25, 20) | 0.7 / 1.3 |
| bright | 90° | (-10, -18) | 1.4 / 0.8 |

- Keypoints are capped at the 400 strongest, so both images of a pair always report 400.

## Accuracy
- All four pairs register correctly. Angle error is at most 0.10° (`dark`), shift error at most 0.14 px (`contrast_low`), and the recovered scale is 0.998–1.001 (true value 1).
- The aligned-back images line up with the originals. What remains in the difference panels is the lighting change (the copy is brighter or darker) and the black corners the rotation introduced, not misalignment.
- The lighting change did not hurt accuracy. Descriptors are L2-normalised, which cancels a gain, and the Haar responses are differences, which cancel an offset.

## Matching and verification
- The custom matcher and `BFMatcher` returned the same matches on every pair (agreement 100 %, 180/158/101/250 matches). OpenCV on the same matches gives identical pose errors.
- Ratio-test matches range from 101 (`dark`) to 250 (`bright`), and RANSAC keeps 81–98 % of them: `bright` 98 %, `contrast_high` 96 %, `contrast_low` 90 %, `dark` 81 %.
- `dark` has the fewest matches and the lowest inlier share. The probable cause is the low-contrast, noisy forest texture, which gives less distinctive descriptors.
  This is not isolated by the test: each image has one rotation and one lighting change, so image content, angle and lighting are mixed together.
- Even the weakest case (82 inliers) is far more than the 3 points needed, so the estimate stays tight.

## Rotation sweep (`contrast_high`, 0°–180°, no shift)
- The rotation is recovered at every step with error at most 0.13°, so the orientation assignment gives rotation invariance.
- Inliers are highest at 0° (400, the identical image) and at 90° and 180° (258 and 196), and lowest around 120° (83). Multiples of 90° rotate exactly on the pixel grid;
  other angles need interpolation, and SURF's box filters are axis-aligned, which likely lowers repeatability at oblique angles. This explanation was not tested separately.

## Limits
- No sub-pixel or scale-space interpolation of keypoints, and the scale is not varied in these tests, so scale invariance is untested.
- Keypoints whose rotated 20s window leaves the image are dropped, which removes most coarse-scale keypoints on 320 px images.
- Rotated copies have black corners, which add a few spurious corner keypoints; the ratio test and RANSAC discard them.
- One case per image and a single run; no repeated trials, so small differences between images (for example 96 % vs 98 % inliers) should not be over-read.
