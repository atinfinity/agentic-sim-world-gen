"""Turn the synthetic data of a scene (<scene>/sdg, written by agentic-sim-world-gen generate_data) into a rosbag2 (MCAP).

One stamp per frame: the frames are separate pictures, not a video, so the time between them (`1 / hz`) means nothing.
Nothing is rendered here and no simulator is needed. Files of an annotator that was off leave their topic out.

/camera/image_raw (rgb8), /camera/camera_info, /camera/depth/image_raw (32FC1, m; inf where nothing was hit),
/camera/depth/camera_info (the same camera; the names are those of a robot with add-robot --camera),
/camera/semantic/image_raw (mono16 class ids, 0 = no label), /camera/label_info (class id -> name),
/camera/detections (2D boxes; class_id is the class name, id the object's prim path), /tf (map -> camera_optical_frame).
"""

from __future__ import annotations

import ast
import json
import math
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from .outputs import OutputsError, resolve_scene

MAP_FRAME = "map"
FRAME = "camera_optical_frame"
START_S = 1.0  # stamp 0 means "the latest" to tf2
STORAGE = "mcap"
# the QoS of /camera/label_info in the format of rosbag2 metadata version 9 (Jazzy)
LATCHED = """- history: keep_last
  depth: 1
  reliability: reliable
  durability: transient_local
  deadline: {sec: 9223372036, nsec: 854775807}
  lifespan: {sec: 9223372036, nsec: 854775807}
  liveliness: automatic
  liveliness_lease_duration: {sec: 9223372036, nsec: 854775807}
  avoid_ros_namespace_conventions: false"""
SDG_HINT = "run agentic-sim-world-gen sdg (generate_data) for this scene first"
UNLABELLED = {"", "BACKGROUND", "UNLABELLED"}
TOPICS = {
    "image": ("/camera/image_raw", "sensor_msgs/msg/Image"),
    "info": ("/camera/camera_info", "sensor_msgs/msg/CameraInfo"),
    "depth": ("/camera/depth/image_raw", "sensor_msgs/msg/Image"),
    "depth_info": ("/camera/depth/camera_info", "sensor_msgs/msg/CameraInfo"),
    "semantic": ("/camera/semantic/image_raw", "sensor_msgs/msg/Image"),
    "labels": ("/camera/label_info", "vision_msgs/msg/LabelInfo"),
    "detections": ("/camera/detections", "vision_msgs/msg/Detection2DArray"),
    "tf": ("/tf", "tf2_msgs/msg/TFMessage"),
}


def camera_k(width: int, height: int, hfov_deg: float) -> tuple[float, float, float, float]:
    """(fx, fy, cx, cy) in pixels: a pinhole camera with square pixels."""
    f = width / 2 / math.tan(math.radians(hfov_deg) / 2)
    return f, f, width / 2, height / 2


def optical_rotation(eye, at) -> np.ndarray | None:
    """Columns: the optical frame's axes (x right, y down, z forward) in the map, for a camera at eye looking at at
    with +Z up (as scripts/isaac/sdg.py sets it). None when it looks straight up or down: the roll, and so the picture,
    is not defined."""
    z = np.asarray(at, float) - np.asarray(eye, float)
    x = np.cross(z, (0.0, 0.0, 1.0))
    if np.linalg.norm(x) < 1e-6:
        return None
    z /= np.linalg.norm(z)
    x /= np.linalg.norm(x)
    return np.column_stack([x, np.cross(z, x), z])


def quaternion(r: np.ndarray) -> tuple[float, float, float, float]:
    """(x, y, z, w) of a rotation matrix."""
    k = np.array([
        [r[0, 0] - r[1, 1] - r[2, 2], 0, 0, 0],
        [r[1, 0] + r[0, 1], r[1, 1] - r[0, 0] - r[2, 2], 0, 0],
        [r[2, 0] + r[0, 2], r[2, 1] + r[1, 2], r[2, 2] - r[0, 0] - r[1, 1], 0],
        [r[2, 1] - r[1, 2], r[0, 2] - r[2, 0], r[1, 0] - r[0, 1], r[0, 0] + r[1, 1] + r[2, 2]]]) / 3
    q = np.linalg.eigh(k)[1][:, 3]
    return tuple(float(v) for v in (q if q[3] >= 0 else -q))


def _find(folder: Path, stem: str, i: int, ext: str) -> Path | None:
    for name in (f"{stem}_{i:04d}.{ext}", f"{stem}_{i}.{ext}"):
        if (folder / name).is_file():
            return folder / name
    return None


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise OutputsError(f"missing file: {path}; {SDG_HINT}") from None
    except (OSError, ValueError) as e:
        raise OutputsError(f"cannot read {path}: {e}") from None


def _name(v: Any) -> str:
    n = str((v.get("class") if isinstance(v, dict) else v) or "")
    return "" if n in UNLABELLED else n


def labels(path: Path | None) -> dict[str, str]:
    """{key: class name} of a *_labels file ("" = no label)."""
    return {k: _name(v) for k, v in _json(path).items()} if path else {}


def class_ids(basic: Path, n: int) -> dict[str, int]:
    """Class name -> id (1..), the same in every frame: sorted names of all label files."""
    names: set[str] = set()
    for i in range(n):
        for stem in ("semantic_segmentation_labels", "bounding_box_2d_tight_labels"):
            names |= set(labels(_find(basic, stem, i, "json")).values())
    return {c: k for k, c in enumerate(sorted(names - {""}), 1)}


def semantic_ids(rgba: np.ndarray, lab: dict[str, str], ids: dict[str, int]) -> np.ndarray:
    """The colored segmentation as class ids. lab: "(r, g, b, a)" -> class name, of this frame."""
    code = np.zeros(rgba.shape[:2], np.uint32)
    for c in range(4):
        code = code << 8 | rgba[..., c].astype(np.uint32)
    out = np.zeros(code.shape, np.uint16)
    known = np.zeros(code.shape, bool)
    for k, name in lab.items():
        r, g, b, a = ast.literal_eval(k)
        at = code == (r << 24 | g << 16 | b << 8 | a)
        known |= at
        out[at] = ids.get(name, 0)
    if not known.all():
        c = rgba[~known][0].tolist()
        raise OutputsError(f"the segmentation has a color with no label: {c}")
    return out


def _rgba(path: Path, mode: str) -> np.ndarray:
    from PIL import Image

    with Image.open(path) as im:
        return np.asarray(im.convert(mode))


def _open_writer(path: Path, keys: list[str]):
    import rosbag2_py

    w = rosbag2_py.SequentialWriter()
    w.open(rosbag2_py.StorageOptions(uri=str(path), storage_id=STORAGE), rosbag2_py.ConverterOptions("cdr", "cdr"))
    for i, k in enumerate(keys):
        topic, typ = TOPICS[k]
        qos = []
        if k == "labels":  # written once: a viewer that joins later still gets it
            qos = rosbag2_py.to_rclcpp_qos_vector(LATCHED, 9)
        w.create_topic(rosbag2_py.TopicMetadata(id=i, name=topic, type=typ, serialization_format="cdr",
                                               offered_qos_profiles=qos))
    return w


def convert(scene: str | Path, hz: float = 1.0, root: str | None = None) -> dict[str, Any]:
    """Write <scene>/sdg/bag from <scene>/sdg. Returns {bag, frames, topics: {topic: messages}, classes}, and
    when there are any: off (topics without data), missing ({topic: frames without a file}), skipped (frames whose
    camera looks straight up or down)."""
    if not hz > 0 or not math.isfinite(hz):
        raise OutputsError(f"hz must be above 0: {hz}")
    d = resolve_scene(str(scene), root) / "sdg"
    basic = d / "basic"
    # frames.json is what was rendered; plan.json may be newer (a dry run rewrites it and leaves the pictures)
    frames = _json(d / "frames.json")
    n = len(frames)
    stems = {"image": ("rgb", "png"), "depth": ("distance_to_image_plane", "npy"),
             "semantic": ("semantic_segmentation", "png"), "detections": ("bounding_box_2d_tight", "npy")}
    on = {k: any(_find(basic, s[0], i, s[1]) for i in range(n)) for k, s in stems.items()}
    if not (on["image"] or on["depth"] or on["semantic"]):
        raise OutputsError(f"no pictures in {basic}; {SDG_HINT}")
    poses = [optical_rotation(f["camera"]["position"], f["camera"]["look_at"]) for f in frames]
    skipped = [i for i, r in enumerate(poses) if r is None]
    if len(skipped) == n:
        raise OutputsError("every camera looks straight up or down: no usable frame")
    on["depth_info"] = on["depth"]
    ids = class_ids(basic, n)
    keys = [k for k in TOPICS if on.get(k, k != "labels" or bool(ids))]
    # write next to the old bag and swap: a failure leaves the last good one
    tmp, bag = d / "bag.tmp", d / "bag"
    shutil.rmtree(tmp, ignore_errors=True)
    counts = dict.fromkeys(keys, 0)
    missing: dict[str, list[int]] = {}
    try:
        tmp.mkdir()
        _write(tmp / "bag", frames, poses, basic, stems, keys, ids, hz, counts, missing)
        shutil.rmtree(bag, ignore_errors=True)
        (tmp / "bag").rename(bag)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"bag": str(bag), "frames": n - len(skipped), "topics": {TOPICS[k][0]: c for k, c in counts.items()}, "classes": ids,
            **({"off": sorted(TOPICS[k][0] for k in TOPICS if k not in keys)} if len(keys) < len(TOPICS) else {}),
            **({"missing": missing} if missing else {}), **({"skipped": skipped} if skipped else {})}


def _size(basic: Path, stems: dict, n: int) -> tuple[int, int]:
    """(width, height) of the first picture."""
    for k in ("image", "semantic", "depth"):
        for i in range(n):
            if p := _find(basic, stems[k][0], i, stems[k][1]):
                h, w = (np.load(p) if k == "depth" else _rgba(p, "RGBA")).shape[:2]
                return w, h
    raise OutputsError(f"no pictures in {basic}; {SDG_HINT}")


def _write(path, frames, poses, basic, stems, keys, ids, hz, counts, missing) -> None:
    from builtin_interfaces.msg import Time
    from geometry_msgs.msg import TransformStamped
    from rclpy.serialization import serialize_message
    from sensor_msgs.msg import CameraInfo, Image
    from std_msgs.msg import Header
    from tf2_msgs.msg import TFMessage
    from vision_msgs.msg import Detection2D, Detection2DArray, LabelInfo, ObjectHypothesisWithPose, VisionClass

    w, h = _size(basic, stems, len(frames))
    out = _open_writer(path, keys)

    def put(key: str, msg, t: int) -> None:
        out.write(TOPICS[key][0], serialize_message(msg), t)
        counts[key] += 1

    def image(head, a: np.ndarray, encoding: str) -> Image:
        if a.shape[:2] != (h, w):
            raise OutputsError(f"a picture is {a.shape[1]}x{a.shape[0]}, the first one is {w}x{h}")
        m = Image(header=head, height=h, width=w, encoding=encoding, is_bigendian=0, step=a.strides[0])
        m.data = a.tobytes()
        return m

    for i, f in enumerate(frames):
        if poses[i] is None:
            continue
        t = round((START_S + i / hz) * 1e9)
        stamp = Time(sec=t // 10**9, nanosec=t % 10**9)
        head = Header(stamp=stamp, frame_id=FRAME)
        files = {k: _find(basic, s[0], i, s[1]) for k, s in stems.items() if k in keys}
        if files.get("semantic") and not _find(basic, "semantic_segmentation_labels", i, "json"):
            files["semantic"] = None
        for k, p in files.items():
            if p is None:
                missing.setdefault(TOPICS[k][0], []).append(i)
        if "labels" in keys and not counts["labels"]:
            put("labels", LabelInfo(header=head, threshold=0.0, class_map=[
                VisionClass(class_id=v, class_name=k) for k, v in ids.items()]), t)

        cam = f["camera"]
        q = quaternion(poses[i])
        tr = TransformStamped(header=Header(stamp=stamp, frame_id=MAP_FRAME), child_frame_id=FRAME)
        v, r = tr.transform.translation, tr.transform.rotation
        v.x, v.y, v.z = (float(c) for c in cam["position"])
        r.x, r.y, r.z, r.w = q
        put("tf", TFMessage(transforms=[tr]), t)
        fx, fy, cx, cy = camera_k(w, h, cam["hfov_deg"])
        info = CameraInfo(header=head, height=h, width=w, distortion_model="plumb_bob", d=[0.0] * 5,
                          k=[fx, 0.0, cx, 0.0, fy, cy, 0.0, 0.0, 1.0],
                          r=[1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                          p=[fx, 0.0, cx, 0.0, 0.0, fy, cy, 0.0, 0.0, 0.0, 1.0, 0.0])
        put("info", info, t)
        if files.get("image"):
            put("image", image(head, _rgba(files["image"], "RGB"), "rgb8"), t)
        if files.get("depth"):
            put("depth", image(head, np.load(files["depth"]).astype("<f4"), "32FC1"), t)
            put("depth_info", info, t)
        if files.get("semantic"):
            lab = labels(_find(basic, "semantic_segmentation_labels", i, "json"))
            put("semantic", image(head, semantic_ids(_rgba(files["semantic"], "RGBA"), lab, ids).astype("<u2"),
                                  "mono16"), t)
        if files.get("detections"):
            lab = labels(_find(basic, "bounding_box_2d_tight_labels", i, "json"))
            pp = _find(basic, "bounding_box_2d_tight_prim_paths", i, "json")
            prims = _json(pp) if pp else []
            boxes = np.load(files["detections"])
            arr = Detection2DArray(header=head)
            for j, b in enumerate(boxes):
                det = Detection2D(header=head, id=str(prims[j]) if len(prims) == len(boxes) else str(j))
                x0, y0, x1, y1 = (float(b[c]) for c in ("x_min", "y_min", "x_max", "y_max"))
                # x_max and y_max are the last pixels of the object, not its far edge
                det.bbox.center.position.x, det.bbox.center.position.y = (x0 + x1 + 1) / 2, (y0 + y1 + 1) / 2
                det.bbox.size_x, det.bbox.size_y = x1 + 1 - x0, y1 + 1 - y0
                hyp = ObjectHypothesisWithPose()
                hyp.hypothesis.class_id, hyp.hypothesis.score = lab.get(str(int(b["semanticId"])), ""), 1.0
                det.results.append(hyp)
                arr.detections.append(det)
            put("detections", arr, t)
    out.close()  # writes metadata.yaml
