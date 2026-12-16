"""Person detection with a fake YOLO model (no GPU, no weights)."""
from types import SimpleNamespace

import numpy as np

from sari_eyes import detector
from sari_eyes.detector import Detection, PersonDetector, pick_target


class Box:
    def __init__(self, conf, xyxy):
        self.conf = [conf]
        self.xyxy = [SimpleNamespace(tolist=lambda: list(xyxy))]


class FakeModel:
    def __init__(self, boxes):
        self.boxes = boxes
        self.calls = []

    def __call__(self, frame, **kw):
        self.calls.append(kw)
        return [SimpleNamespace(boxes=self.boxes)]


def test_detect_filters_by_threshold_and_requests_person_class_only():
    model = FakeModel([Box(0.9, (0, 0, 10, 10)), Box(0.4, (5, 5, 20, 20))])
    dets = PersonDetector(model, device="cpu").detect(np.zeros((10, 10, 3)), threshold=0.5)
    assert dets == [Detection(0.9, (0, 0, 10, 10))]
    assert model.calls[0]["classes"] == [0] and model.calls[0]["device"] == "cpu"


def test_detect_handles_no_boxes():
    assert PersonDetector(FakeModel(None), device="cpu").detect(np.zeros((2, 2, 3)), 0.5) == []


def test_pick_target_nearest_to_centre():
    a, b = Detection(0.9, (0, 0, 10, 10)), Detection(0.8, (90, 90, 110, 110))
    assert pick_target([a, b], 100, 100) is b
    assert pick_target([], 100, 100) is None
    assert b.center == (100, 100)


def test_load_model_without_ultralytics_returns_none(monkeypatch, tmp_path):
    monkeypatch.setattr(detector, "YOLO", None)
    assert detector.load_model(tmp_path) is None


def test_load_model_prefers_cached_tensorrt_engine(monkeypatch, tmp_path):
    (tmp_path / "yolo26n.engine").write_bytes(b"x")
    loaded = []
    monkeypatch.setattr(detector, "YOLO", lambda path, **kw: loaded.append((path, kw)) or "engine-model")
    assert detector.load_model(tmp_path) == "engine-model"
    assert loaded == [(str(tmp_path / "yolo26n.engine"), {"task": "detect"})]


# --- S2 tracker -----------------------------------------------------------------------------------
class TrackBox(Box):
    def __init__(self, conf, xyxy, track_id):
        super().__init__(conf, xyxy)
        self.id = None if track_id is None else [float(track_id)]


class FakeTrackingModel(FakeModel):
    def __init__(self, boxes):
        super().__init__(boxes)
        self.track_calls = []
        self.resets = 0
        model = self

        class Tracker:
            def reset(self):
                model.resets += 1
        self.predictor = SimpleNamespace(trackers=[Tracker()])

    def track(self, frame, **kw):
        self.track_calls.append(kw)
        return [SimpleNamespace(boxes=self.boxes)]


def test_tracker_mode_calls_track_with_persistent_state_and_returns_ids():
    model = FakeTrackingModel([TrackBox(0.9, (0, 0, 10, 10), 7), TrackBox(0.3, (5, 5, 20, 20), 8)])
    dets = PersonDetector(model, device="cpu", tracker="bytetrack.yaml").detect(np.zeros((10, 10, 3)), threshold=0.5)
    assert dets == [Detection(0.9, (0, 0, 10, 10), track_id=7)]
    kw = model.track_calls[0]
    assert kw["persist"] is True and kw["tracker"] == "bytetrack.yaml" and kw["classes"] == [0]
    # low-score boxes reach the tracker (ByteTrack's second association) but not the caller
    assert kw["conf"] == detector.TRACK_MIN_CONFIDENCE < 0.5
    assert model.calls == []


def test_tracker_mode_tolerates_boxes_without_ids():
    model = FakeTrackingModel([TrackBox(0.9, (0, 0, 10, 10), None)])
    dets = PersonDetector(model, device="cpu", tracker="bytetrack.yaml").detect(np.zeros((2, 2, 3)), 0.5)
    assert dets == [Detection(0.9, (0, 0, 10, 10))] and dets[0].track_id is None


def test_reset_clears_tracker_state_and_is_safe_without_one():
    model = FakeTrackingModel([])
    PersonDetector(model, device="cpu", tracker="bytetrack.yaml").reset()
    assert model.resets == 1
    PersonDetector(FakeModel([]), device="cpu").reset()  # no predictor yet: no error


def test_pick_target_stays_on_the_locked_track():
    locked = Detection(0.9, (0, 0, 10, 10), track_id=3)
    newcomer = Detection(0.8, (90, 90, 110, 110), track_id=4)
    assert pick_target([locked, newcomer], 100, 100, locked_id=3) is locked
    assert pick_target([locked, newcomer], 100, 100, locked_id=99) is newcomer  # lock lost: nearest again
