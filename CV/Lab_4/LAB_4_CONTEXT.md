# Context: Image Processing using AI Methods - Laboratory Work 4
**Topic:** Object Detection

## ⚠️ CRITICAL CONSTRAINTS & GRADING
Tasks are divided into 3 difficulty levels. By default, the student is assigned a Level 3 task (based on roster number), but can opt for Level 1 or 2 instead.
* **Level 1 (5 points):** Implement Faster R-CNN on the Open Images Dataset.
* **Level 2 (7 points):** Implement R-CNN or Fast R-CNN on the Open Images Dataset.
* **Level 3 (13 points):** Implement a specific advanced architecture (assigned by variant). The dataset can be chosen freely (e.g., ImageNet, Open Images).
* **Penalty:** Changing the assigned network architecture in Level 3 results in a -2 point penalty.
* **BONUS (+3 points):** Writing the neural network for Level 2 or Level 3 entirely **from scratch** (custom implementation) yields bonus points. Maximum possible score is 16 points.

## Task Assignment Logic (Level 3)
* Assume `Variant = Student_Number mod 12` (If the result is 0, assume variant 12).

## List of Variants (Level 3 Architectures)
1. OverFeat
2. DeepID-Net
3. R-FCN
4. ION
5. MultiPathNet
6. NoC
7. G-RMI
8. TDM
9. SSD
10. DSSD
11. YOLOv1
12. YOLOv2/YOLO9000

## Theoretical Background for R-CNN Family
If generating code or explaining the R-CNN family (Levels 1 & 2), adhere to these principles:

### 1. R-CNN
* **Pipeline:** Selective Search (~2000 regions) -> Warp/Crop to 227x227 -> CNN (AlexNet/VGG) -> SVM (Classification) -> Linear Regression (Bounding Box refinement).
* **Drawback:** Highly computationally expensive because the CNN processes every region proposal independently.

### 2. Fast R-CNN
* **Pipeline:** Entire Image -> CNN -> Feature Map -> RoI Pooling Layer -> Fully Connected Layers -> Branched into Softmax (Class) and BBox Regressor.
* **Key Innovation:** *RoI Pooling* converts arbitrary-sized region proposals (projected onto the feature map) into fixed-size feature vectors. Drastically speeds up training and inference.
* **Loss:** Multi-task loss combining classification (`log loss`) and localization (`Smooth L1 / Huber loss`).

### 3. Faster R-CNN
* **Pipeline:** Entire Image -> CNN -> Feature Map -> **Region Proposal Network (RPN)** -> RoI Pooling -> Softmax + BBox Regressor.
* **Key Innovation:** Replaces external algorithms like Selective Search with a fully convolutional RPN. 
* **Anchors:** The RPN slides over the feature map and predicts objectness and bbox offsets for $k$ predefined reference boxes (anchors) of varying scales and aspect ratios (usually $k=9$).

## Agent Instructions for Code Generation
1. Identify the chosen level and architecture before writing code.
2. If the user targets the **BONUS**, avoid high-level object detection wrappers/APIs (like `torchvision.models.detection`) and manually define the network layers, loss functions (e.g., Smooth L1, classification loss), and anchor generation logic (if applicable).
3. Ensure proper data parsing for bounding boxes (handling `x_min, y_min, x_max, y_max` or `center_x, center_y, width, height`).