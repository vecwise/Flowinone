"""Offline SCRFD and ArcFace inference on CPU with verified local weights."""

from dataclasses import dataclass
from hashlib import file_digest
from io import BytesIO


BUFFALO_FILES = {
    'det_10g.onnx': '5838f7fe053675b1c7a08b633df49e7af5495cee0493c7dcf6697200b85b5b91',
    'w600k_r50.onnx': '4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43',
}
DETECTION_SCORE = .70
MAX_DISTANCE = .50
MIN_FACES = 3
DETECTION_SIZE = 640
STRIDES = (8, 16, 32)
ARCFACE_TEMPLATE = ((38.2946, 51.6963), (73.5318, 51.5014), (56.0252, 71.7366),
                    (41.5493, 92.3655), (70.7299, 92.2041))


@dataclass(frozen=True)
class Face:
    photo_id: str
    quality: float
    embedding: object
    frame: tuple[float, float, float] | None = None


def verify_digest(path, expected):
    with path.open('rb') as stream:
        if file_digest(stream, 'sha256').hexdigest() != expected:
            raise ValueError(f'模型校驗失敗：{path}')


def buffalo_model_files(directory, *, files=None, hint="請提供本機的 det_10g.onnx 與 w600k_r50.onnx"):
    files = BUFFALO_FILES if files is None else files
    paths = [directory / name for name in files]
    if not all(path.is_file() for path in paths):
        raise ValueError(f'找不到 buffalo_l 模型。{hint}（{directory}）')
    for path in paths:
        verify_digest(path, files[path.name])
    return paths


class BuffaloFaceModels:
    def __init__(self, directory, threads=4, *, score_threshold=DETECTION_SCORE, model_files=None):
        self.score_threshold = score_threshold
        import cv2
        import numpy as np

        self.cv = cv2
        self.np = np
        import onnxruntime as ort
        from onnxruntime.capi.onnxruntime_pybind11_state import Fail, InvalidArgument, RuntimeException

        self.runtime_errors = (Fail, InvalidArgument, RuntimeException)
        detector, recognizer = model_files or buffalo_model_files(directory)
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        try:
            self.detector = ort.InferenceSession(str(detector), options, providers=['CPUExecutionProvider'])
            self.recognizer = ort.InferenceSession(str(recognizer), options, providers=['CPUExecutionProvider'])
        except self.runtime_errors as exc:
            raise RuntimeError(f'無法載入 buffalo_l：{exc}') from exc
        self.detector_input = self.detector.get_inputs()[0].name
        self.recognizer_input = self.recognizer.get_inputs()[0].name
        self.anchors = []
        for stride in STRIDES:
            ys, xs = self.np.mgrid[:DETECTION_SIZE // stride, :DETECTION_SIZE // stride]
            centers = self.np.stack([xs, ys], axis=-1).reshape(-1, 2) * stride
            self.anchors.append(self.np.repeat(centers, 2, axis=0).astype('float32'))

    def analyze(self, photo_id, data):
        from PIL import Image, ImageOps

        cv, np = self.cv, self.np
        with Image.open(BytesIO(data)) as source:
            image = ImageOps.exif_transpose(source).convert('RGB')
        width, height = image.size
        original = cv.cvtColor(np.asarray(image), cv.COLOR_RGB2BGR)
        faces = []
        for row in self.detect(original):
            x, y, w, h = row[:4]
            edge = min(min(width, round(float(x + w))) - max(0, round(float(x))),
                       min(height, round(float(y + h))) - max(0, round(float(y))))
            if edge < 1:
                continue
            try:
                vector = self.encode(original, row)
                length = np.linalg.norm(vector)
                if np.isfinite(length) and length > 0:
                    frame = (max(0., min(100., float(x + w/2) * 100 / width)),
                             max(0., min(100., float(y + h/2) * 100 / height)),
                             max(1., min(8., min(width, height) / (1.8 * max(float(w), float(h))))))
                    faces.append(Face(photo_id, min(edge, 112) * float(row[14]), vector, frame))
            except (cv.error, ValueError, np.linalg.LinAlgError):
                continue
        return faces

    def detect(self, original):
        cv, np = self.cv, self.np
        height, width = original.shape[:2]
        size = DETECTION_SIZE
        scale = size / max(height, width)
        resized_width, resized_height = max(1, int(width * scale)), max(1, int(height * scale))
        resized = cv.resize(original, (resized_width, resized_height))
        canvas = np.zeros((size, size, 3), dtype=np.uint8)
        canvas[:resized_height, :resized_width] = resized
        blob = cv.dnn.blobFromImage(canvas, 1 / 128, (size, size), (127.5,) * 3, swapRB=True)
        try:
            heads = self.detector.run(None, {self.detector_input: blob})
        except self.runtime_errors as exc:
            raise RuntimeError(f'SCRFD 偵測失敗：{exc}') from exc

        rows = []
        for level, (stride, anchors) in enumerate(zip(STRIDES, self.anchors)):
            score = heads[level].reshape(-1)
            keep = score >= self.score_threshold
            if not keep.any():
                continue
            centers = anchors[keep]
            offsets = heads[level + 3].reshape(-1, 4)[keep] * stride
            landmarks = heads[level + 6].reshape(-1, 5, 2)[keep] * stride
            top_left = centers - offsets[:, :2]
            sizes = offsets[:, :2] + offsets[:, 2:]
            points = centers[:, None, :] + landmarks
            rows.extend(np.column_stack([top_left, sizes, points.reshape(-1, 10), score[keep]]))
        if not rows:
            return []

        rows = np.stack(rows)
        indices = cv.dnn.NMSBoxes(rows[:, :4].tolist(), rows[:, 14].tolist(), 0., .4)
        rows = rows[np.asarray(indices, dtype=int).ravel()]
        rows[:, :14:2] *= width / resized_width
        rows[:, 1:14:2] *= height / resized_height
        return rows

    def encode(self, original, row):
        cv, np = self.cv, self.np
        landmarks = row[4:14].reshape(5, 2)
        template = np.asarray(ARCFACE_TEMPLATE, dtype=np.float32)
        centered = landmarks - landmarks.mean(0)
        variance = np.sum(centered ** 2)
        if variance <= 0:
            raise ValueError('無法對齊臉部關鍵點')
        # Least-squares similarity transform of the five landmarks, with no reflection.
        u, singular, vt = np.linalg.svd((template - template.mean(0)).T @ centered)
        orientation = np.sign(np.linalg.det(u @ vt))
        rotation = (u * [1., orientation]) @ vt
        scale = float(singular @ [1., orientation]) / variance
        transform = np.column_stack([scale * rotation, template.mean(0) - scale * rotation @ landmarks.mean(0)])
        aligned = cv.warpAffine(original, transform, (112, 112))
        blob = cv.dnn.blobFromImage(aligned, 1 / 127.5, (112, 112), (127.5,) * 3, swapRB=True)
        try:
            return self.recognizer.run(None, {self.recognizer_input: blob})[0].ravel()
        except self.runtime_errors as exc:
            raise RuntimeError(f'ArcFace 推論失敗：{exc}') from exc
