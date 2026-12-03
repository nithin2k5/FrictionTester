"""Vision model files: safe file names and an atomic config write."""

import json

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")


def test_model_file_name_is_safe_and_config_is_swapped_in(tmp_path, monkeypatch):
    from vision_engine import vision_controller as vc
    monkeypatch.setattr(vc, "_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setattr(vc, "_VISION_CFG_PATH", str(tmp_path / "vision_config.json"))
    ctrl = vc.VisionController()
    img = np.zeros((60, 60, 3), dtype=np.uint8)
    path = ctrl.build_and_save_model("43790/BM:400", [img], {"x": 5, "y": 5, "width": 20, "height": 20})
    assert path == str(tmp_path / "models" / "43790_BM_400.npz")
    cfg = json.loads((tmp_path / "vision_config.json").read_text())
    assert cfg["part_mapping"] == {"43790/BM:400": "43790_BM_400.npz"}
    assert not (tmp_path / "vision_config.json.tmp").exists()
    assert ctrl.has_model("43790/BM:400")
