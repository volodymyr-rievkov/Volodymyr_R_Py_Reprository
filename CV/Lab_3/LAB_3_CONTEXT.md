# Context: Image Processing using AI Methods - Laboratory Work 3
**Topic:** Image Classification and Similar Image Search (Siamese Networks)

## ⚠️ GENERAL REQUIREMENTS
1. **Dataset:** Fashion-MNIST (Keras datasets or CSV).
2. **Core Task:** 
   * Configure the assigned Convolutional Neural Network (CNN) architecture to achieve high classification accuracy.
   * Build a **Siamese Network** on top of this CNN feature extractor to search for similar images.
   * Visualize the generated feature embeddings using **t-SNE** (2D projection).

## Task Assignment Logic
The specific base CNN architecture is assigned based on the student's sequence number. 
* *Note:* The manual mentions a `mod 15` rule, but only lists 11 variants. Assume `Variant = Student_Number mod 11` (If the result is 0, assume variant 11).

## List of Variants (Base CNN Architectures)
1. LeNet-5
2. AlexNet
3. VGG-16
4. Inception-v1
5. Inception-v3
6. ResNet-50
7. Xception
8. Inception-v4
9. Inception-ResNets
10. ResNeXt-50
11. DenseNet

## Algorithmic Pipeline & Theoretical Background
### 1. Data Preparation & Batch Generation
* Data must be reorganized into categories.
* A custom batch generator is needed to feed the Siamese network. It should output pairs of images (`Image A`, `Image B`) and a binary `similarity score` (1 if they belong to the same class, 0 otherwise).

### 2. Feature Generation Model (Base CNN)
* Implement the CNN architecture assigned in the variant list. 
* The network acts as a feature extractor (embeddings generator) and shouldn't end with a classification softmax, but rather a dense layer outputting a feature vector.

### 3. Siamese Model Architecture
* Use two identical input branches sharing the same weights from the Feature Generation Model.
* Merge the outputs (e.g., using `concatenate` or `Euclidean distance`).
* Add Fully Connected (Dense) layers ending with a `sigmoid` activation (outputting 0 to 1).
* **Loss function:** `binary_crossentropy`.

### 4. Evaluation & Visualization
* Generate distance metrics between specific reference items (e.g., a T-shirt and an Ankle Boot) and plot them.
* Extract features for the test dataset using the trained Feature Generation Model.
* Use `sklearn.manifold.TSNE` to project the high-dimensional feature vectors into a 2D scatter plot, color-coded by their actual classes.

## Agent Instructions for Code Generation
1. Use `Keras` / `TensorFlow` for model building as implied by the manual's code snippets.
2. Structure the code into clear blocks: Data Loading, Batch Generator, Base CNN Construction, Siamese Network Construction, Training Loop, and t-SNE Visualization.