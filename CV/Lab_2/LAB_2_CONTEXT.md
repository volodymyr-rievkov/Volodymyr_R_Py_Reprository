# Context: Image Processing using AI Methods - Laboratory Work 2
**Topic:** Image Registration Based on Descriptors

## ⚠️ CRITICAL CONSTRAINTS (MANDATORY)
1. **CUSTOM MATCHING FUNCTION:** You must write your own custom feature matching function from scratch. OpenCV's matching methods (like `BFMatcher` or `FlannBasedMatcher`) can only be used to **verify** the results of your custom implementation.
2. **CUSTOM DESCRIPTOR IMPLEMENTATION:** If the assigned descriptor is not fully implemented in OpenCV, you must create your own function to build these descriptors from scratch.
3. **IMAGE MANIPULATION:** You must choose sets of images with varying contrast and lighting fluctuations from the internet, artificially create a distorted/modified version (rotation, translation) for each, and then register the pair to find the transformation parameters (rotation angle, x and y displacement).

## Task Assignment Logic
The specific descriptor to use is assigned based on the student's sequence number. 
* Since there are 11 options, use `Variant = Student_Number mod 11` (If the result is 0, assume variant 11).

## List of Variants (Descriptors to use)
1. SIFT
2. PCA-SIFT
3. GLOH
4. DAISY
5. A-KAZE
6. SURF
7. FAST
8. BRISK
9. LDB
10. BRIEF
11. ORB

## Additional Bonus Task (Optional)
* Implement the **RANSAC** algorithm from scratch for comparing descriptors and finding the best transformation matrix.
* Writing a custom implementation for building the descriptor itself (without using OpenCV) will also yield bonus points.

## Theoretical Background & Algorithmic Steps

### 1. SIFT (Scale-Invariant Feature Transform) Pipeline
1. **Scale-space Extrema Detection:** Extract local extrema using Gaussian pyramids and Difference of Gaussian (DoG).
2. **Keypoint Localization:** Refine local extrema and filter out low-contrast or edge-like points.
3. **Orientation Assignment:** Assign an orientation to each keypoint to achieve rotation invariance.
4. **Keypoint Descriptor:** Build descriptors containing neighborhood information.
5. **Keypoint Matching:** Find matches to register images.

### 2. RANSAC (Random Sample Consensus)
Used to filter out outlier matches and find the correct transformation matrix $H$ mapping points from image 1 to image 2.
* Iteratively select 4 random keypoints $S_i$ from image 1 and their corresponding matches in image 2.
* Calculate homography mapping $S_i \begin{bmatrix} x_i \\ y_i \\ 1 \end{bmatrix} \sim H \begin{bmatrix} x_i' \\ y_i' \\ 1 \end{bmatrix}$.
* The best matrix $H$ minimizes the error over a set number of iterations (e.g., 2000):
  $$\sum_{i} \left[ \left( x_i - \frac{h_{11}x_i' + h_{12}y_i' + h_{13}}{h_{31}x_i' + h_{32}y_i' + h_{33}} \right)^2 + \left( y_i - \frac{h_{21}x_i' + h_{22}y_i' + h_{23}}{h_{31}x_i' + h_{32}y_i' + h_{33}} \right)^2 \right]$$.
* Points are kept if the distance $\vert{}dstPoints - H * srcPoints\vert{} < threshold$.

### 3. Feature Matching Logic
* **L2 Norm (Euclidean Distance):** Recommended for SIFT and SURF descriptors.
* **Hamming Distance:** Required for binary string descriptors like ORB, BRIEF, BRISK.
* **Ratio Test (Lowe's Test):** A match $m$ is considered valid if $m.distance < 0.75 \times n.distance$, where $n$ is the second closest match.

## Agent Instructions for Code Generation
1. Implement a custom matching function calculating Euclidean or Hamming distance (depending on the descriptor type) between keypoints.
2. Apply Lowe's Ratio Test to filter good matches.
3. Calculate the affine or perspective transformation parameters (rotation, translation) based on the matched points.
4. Provide the OpenCV implementation only for the final verification step as required by the manual.