import json

import numpy as np
import pytest
from agentic_sim_world_gen_ros import sdg_bag
from agentic_sim_world_gen_ros.outputs import OutputsError

W, H, HFOV = 8, 6, 90.0
RED, BLUE, CLEAR = (255, 0, 0, 255), (0, 0, 255, 255), (0, 0, 0, 0)
CAMS = [((0.0, 0.0, 1.0), (2.0, 0.0, 1.0)), ((1.0, 2.0, 1.5), (3.0, 1.0, 0.4))]


@pytest.fixture
def scene(tmp_path):
    """Two frames as scripts/isaac/sdg.py writes them; the colors of the classes differ per frame."""
    from PIL import Image

    d = tmp_path / "s"
    basic = d / "sdg" / "basic"
    basic.mkdir(parents=True)
    (d / "sdg" / "frames.json").write_text(json.dumps([
        {"frame": i, "camera": {"position": p, "look_at": a, "target": "desk", "hfov_deg": HFOV}}
        for i, (p, a) in enumerate(CAMS)]))
    for i, (desk, chair) in enumerate([(RED, BLUE), (BLUE, RED)]):
        rgb = np.zeros((H, W, 4), np.uint8)
        rgb[..., 0], rgb[..., 1], rgb[..., 3] = i + 1, np.arange(W), 255
        Image.fromarray(rgb).save(basic / f"rgb_{i:04d}.png")
        np.save(basic / f"distance_to_image_plane_{i:04d}.npy", np.full((H, W), 1.5 + i, np.float32))
        seg = np.zeros((H, W, 4), np.uint8)
        seg[:, :3], seg[:, 3:5] = desk, chair
        Image.fromarray(seg).save(basic / f"semantic_segmentation_{i:04d}.png")
        (basic / f"semantic_segmentation_labels_{i:04d}.json").write_text(json.dumps(
            {str(CLEAR): {"class": "BACKGROUND"}, str(desk): {"class": "desk"}, str(chair): {"class": "chair"}}))
        box = np.array([(7, 0, 0, 2, 5, 0.0), (3, 3, 0, 4, 5, 0.0)], dtype=[
            ("semanticId", "<u4"), ("x_min", "<i4"), ("y_min", "<i4"), ("x_max", "<i4"), ("y_max", "<i4"),
            ("occlusionRatio", "<f4")])
        np.save(basic / f"bounding_box_2d_tight_{i:04d}.npy", box)
        (basic / f"bounding_box_2d_tight_labels_{i:04d}.json").write_text(json.dumps(
            {"7": {"class": "desk"}, "3": {"class": "chair"}}))
        (basic / f"bounding_box_2d_tight_prim_paths_{i:04d}.json").write_text(json.dumps(["/World/a", "/World/b"]))
    return d


def read(path):
    pytest.importorskip("rosbag2_py")
    import rosbag2_py
    from rclpy.serialization import deserialize_message
    from rosidl_runtime_py.utilities import get_message

    r = rosbag2_py.SequentialReader()
    r.open(rosbag2_py.StorageOptions(uri=str(path), storage_id="mcap"), rosbag2_py.ConverterOptions("cdr", "cdr"))
    types = {t.name: get_message(t.type) for t in r.get_all_topics_and_types()}
    out = {t: [] for t in types}
    while r.has_next():
        topic, raw, t = r.read_next()
        m = deserialize_message(raw, types[topic])
        s = (m.transforms[0] if topic == "/tf" else m).header.stamp
        assert s.sec * 10**9 + s.nanosec == t
        out[topic].append(m)
    return out


def test_optical_rotation_and_quaternion():
    r = sdg_bag.optical_rotation((0, 0, 1), (2, 0, 1))  # looking along map +x
    assert np.allclose(r, [[0, 0, 1], [-1, 0, 0], [0, -1, 0]])  # right = -y, down = -z, forward = +x
    assert np.allclose(sdg_bag.quaternion(r), (-0.5, 0.5, -0.5, 0.5))
    r = sdg_bag.optical_rotation(*CAMS[1])
    x, y, z, w = sdg_bag.quaternion(r)
    back = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                     [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                     [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    assert np.allclose(back, r) and np.isclose(np.linalg.det(r), 1)
    assert sdg_bag.optical_rotation((0, 0, 2), (0, 0, 0)) is None


def test_semantic_ids_unknown_color_is_an_error():
    a = np.zeros((1, 2, 4), np.uint8)
    with pytest.raises(OutputsError, match="no label"):
        sdg_bag.semantic_ids(a, {str(RED): "desk"}, {"desk": 1})


def test_convert(scene):
    pytest.importorskip("rosbag2_py")
    out = sdg_bag.convert(scene, hz=2.0)
    assert out["classes"] == {"chair": 1, "desk": 2} and out["frames"] == 2
    assert "off" not in out and "missing" not in out
    m = read(out["bag"])
    assert {t: len(v) for t, v in m.items()} == out["topics"]
    assert all(len(v) == (1 if t == "/camera/label_info" else 2) for t, v in m.items())
    img, sem, depth = m["/camera/image_raw"][1], m["/camera/semantic/image_raw"], m["/camera/depth/image_raw"][1]
    assert (img.width, img.height, img.step, img.encoding) == (W, H, 3 * W, "rgb8")
    assert np.frombuffer(img.data, np.uint8).reshape(H, W, 3)[0, 5].tolist() == [2, 5, 0]
    assert depth.encoding == "32FC1" and set(np.frombuffer(depth.data, "<f4")) == {2.5}
    for s in sem:  # the same ids although the colors changed
        assert np.frombuffer(s.data, "<u2").reshape(H, W)[0].tolist() == [2, 2, 2, 1, 1, 0, 0, 0]
    assert {c.class_id: c.class_name for c in m["/camera/label_info"][0].class_map} == {1: "chair", 2: "desk"}
    k = m["/camera/camera_info"][0].k
    assert np.allclose([k[0], k[2], k[4], k[5]], [4, 4, 4, 3])
    d = m["/camera/detections"][0].detections
    # the box's last pixel is x_max: pixels 0..2 are 3 wide
    assert [(x.results[0].hypothesis.class_id, x.id, x.bbox.center.position.x, x.bbox.size_x) for x in d] == [
        ("desk", "/World/a", 1.5, 3.0), ("chair", "/World/b", 4.0, 2.0)]
    tf = m["/tf"][0].transforms[0]
    assert (tf.header.frame_id, tf.child_frame_id) == ("map", "camera_optical_frame")
    assert tf.transform.translation.z == 1.0 and tf.header.stamp.sec == 1
    assert m["/tf"][1].transforms[0].header.stamp.nanosec == 500_000_000


def test_annotators_that_were_off_and_missing_frames(scene):
    pytest.importorskip("rosbag2_py")
    basic = scene / "sdg" / "basic"
    for p in basic.glob("semantic_segmentation*"):
        p.unlink()
    (basic / "distance_to_image_plane_0001.npy").unlink()
    out = sdg_bag.convert(scene)
    assert out["off"] == ["/camera/semantic/image_raw"]
    assert out["missing"] == {"/camera/depth/image_raw": [1]}
    assert "/camera/semantic/image_raw" not in read(out["bag"])
    assert out["classes"] == {"chair": 1, "desk": 2}  # from the boxes


def test_later_dry_run_does_not_change_the_poses(scene):
    """generate_data(dry_run=True) rewrites plan.json and leaves the pictures of the last run."""
    pytest.importorskip("rosbag2_py")
    (scene / "sdg" / "plan.json").write_text(json.dumps({"resolution": [1, 1], "frames": [
        {"camera": {"position": [9, 9, 9], "look_at": [0, 0, 0], "target": "x", "hfov_deg": 30}}]}))
    m = read(sdg_bag.convert(scene)["bag"])
    assert [t.transforms[0].transform.translation.x for t in m["/tf"]] == [0.0, 1.0]


def test_straight_down_frame_is_skipped(scene):
    pytest.importorskip("rosbag2_py")
    f = scene / "sdg" / "frames.json"
    frames = json.loads(f.read_text())
    frames[0]["camera"]["look_at"] = [0.0, 0.0, 0.0]
    f.write_text(json.dumps(frames))
    out = sdg_bag.convert(scene)
    assert out["skipped"] == [0] and out["frames"] == 1 and set(out["topics"].values()) == {1}
    assert read(out["bag"])["/tf"][0].transforms[0].transform.translation.x == 1.0
    frames[1]["camera"]["look_at"] = [1.0, 2.0, 0.0]
    f.write_text(json.dumps(frames))
    with pytest.raises(OutputsError, match="no usable frame"):
        sdg_bag.convert(scene)


def test_first_picture_or_label_file_missing(scene):
    pytest.importorskip("rosbag2_py")
    (scene / "sdg" / "basic" / "rgb_0000.png").unlink()
    (scene / "sdg" / "basic" / "semantic_segmentation_labels_0001.json").unlink()
    out = sdg_bag.convert(scene)
    assert out["missing"] == {"/camera/image_raw": [0], "/camera/semantic/image_raw": [1]}


def test_failure_keeps_the_last_bag(scene):
    pytest.importorskip("rosbag2_py")
    first = sdg_bag.convert(scene)
    np.save(scene / "sdg" / "basic" / "distance_to_image_plane_0001.npy", np.zeros((3, 3), np.float32))
    with pytest.raises(OutputsError, match="3x3"):
        sdg_bag.convert(scene)
    assert len(read(first["bag"])["/tf"]) == 2 and not (scene / "sdg" / "bag.tmp").exists()


def test_no_data_and_bad_rate(tmp_path, scene):
    (tmp_path / "empty").mkdir()
    with pytest.raises(OutputsError, match="generate_data"):
        sdg_bag.convert(tmp_path / "empty")
    for hz in (0, -1, float("nan"), float("inf")):
        with pytest.raises(OutputsError, match="hz"):
            sdg_bag.convert(scene, hz=hz)
