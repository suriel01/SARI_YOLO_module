"""CAMERA_ASPECT (camera-sources S8): undo anamorphic DVR streams (e.g. 960x1080 for a 16:9 scene)."""
import numpy as np
import pytest

from conftest import base_env
from sari_eyes import app
from sari_eyes.capture import restore_aspect
from sari_eyes.config import ConfigError, load_settings


def frame(w, h):
    return np.zeros((h, w, 3), dtype=np.uint8)


@pytest.mark.parametrize("value", [None, "", "native", "NATIVE"])
def test_aspect_is_off_by_default(value):
    env = base_env() if value is None else base_env(CAMERA_ASPECT=value)
    assert load_settings(env).camera_aspect is None


@pytest.mark.parametrize("value,ratio", [("16:9", 16 / 9), ("4:3", 4 / 3), (" 21:9 ", 21 / 9), ("9:16", 9 / 16)])
def test_aspect_is_parsed_as_a_ratio(value, ratio):
    assert load_settings(base_env(CAMERA_ASPECT=value)).camera_aspect == pytest.approx(ratio)


@pytest.mark.parametrize("value", ["16/9", "abc", "16:", ":9", "16:0", "0:9", "-16:9", "1.5:1", "100:1", "1:100"])
def test_invalid_aspect_fails_closed(value):
    with pytest.raises(ConfigError) as exc:
        load_settings(base_env(CAMERA_ASPECT=value))
    assert "CAMERA_ASPECT" in str(exc.value)


def test_anamorphic_frame_gets_the_real_proportions_with_the_same_pixel_count():
    out = restore_aspect(frame(960, 1080), 16 / 9)
    assert out.shape == (764, 1358, 3)  # 16:9, about 960*1080 pixels: no extra work per frame
    assert abs(out.shape[0] * out.shape[1] - 960 * 1080) / (960 * 1080) < 0.01


def test_portrait_aspect_keeps_the_pixel_count():
    assert restore_aspect(frame(1920, 1080), 9 / 16).shape == (1920, 1080, 3)


@pytest.mark.parametrize("w,h,aspect", [(1920, 1080, 16 / 9), (1280, 720, 16 / 9), (1281, 720, 16 / 9), (960, 1080, None)])
def test_frames_already_right_or_aspect_off_are_untouched(w, h, aspect):
    original = frame(w, h)
    assert restore_aspect(original, aspect) is original


def test_node_prepares_every_frame_with_the_configured_aspect(monkeypatch, tmp_path):
    monkeypatch.setenv("ALERT_QUEUE_DIR", str(tmp_path / "q"))
    node = app.EyesNode(load_settings(base_env(CAMERA_ASPECT="16:9")))
    assert node.prepare_frame(frame(960, 1080)).shape == (764, 1358, 3)
    plain = app.EyesNode(load_settings(base_env()))
    original = frame(960, 1080)
    assert plain.prepare_frame(original) is original
