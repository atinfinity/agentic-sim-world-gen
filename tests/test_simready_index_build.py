"""Pure part of scripts/build_simready_index.py: no network."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FX = Path(__file__).parent / "fixtures" / "simready_index"
_spec = importlib.util.spec_from_file_location("build_simready_index", ROOT / "scripts" / "build_simready_index.py")
b = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(b)

COMMIT = "0573053fa2c9174ca2a4678a462ec4dfd3035d59"
CHAIR_URL = f"https://huggingface.co/datasets/ForgeCAD/simready-assets/resolve/{COMMIT}/dining_chair/com.nvidia.simready.packaging.json"


def _chair():
    pkg = b.parse_package_url(CHAIR_URL)
    files = b.tree_files(json.loads((FX / "forgecad_dining_chair.tree.json").read_text()), pkg["asset"])
    root, why = b.pick_root_usd(files, None, pkg["asset"])
    assert why == ""
    info = b.layer_info_from_usda((FX / "dining_chair.head.usda").read_bytes())
    packaging = json.loads((FX / "forgecad_dining_chair.packaging.json").read_text())
    return pkg, packaging, root, info, files


def test_parse_package_url():
    p = b.parse_package_url(CHAIR_URL)
    assert p["id"] == "simready:ForgeCAD/simready-assets/dining_chair"
    assert (p["repo"], p["commit"], p["asset"]) == ("ForgeCAD/simready-assets", COMMIT, "dining_chair")
    assert p["base"].endswith(f"/resolve/{COMMIT}/dining_chair")
    assert b.parse_package_url("https://example.com/x/com.nvidia.simready.packaging.json") is None
    nested = CHAIR_URL.replace("/dining_chair/", "/Props/dining_chair/")
    assert b.parse_package_url(nested)["asset"] == "Props/dining_chair"


def test_dedupe_keeps_the_later_row():
    rows, bad = b.parse_submissions((FX / "submissions.txt").read_text())
    assert bad == ["not a url"] and len(rows) == 3
    out = b.dedupe(rows)
    assert [r["id"] for r in out] == [
        "simready:ForgeCAD/simready-assets/dining_chair",
        "simready:ForgeCAD/simready-assets/screwdriver",
    ]
    assert out[1]["commit"] == COMMIT  # the second screwdriver line
    assert len({r["id"] for r in out}) == len(out)


def test_pick_root_usd_by_official_rule():
    files = b.tree_files(json.loads((FX / "forgecad_dining_chair.tree.json").read_text()), "dining_chair")
    assert b.pick_root_usd(files, None, "dining_chair") == ("simready_usd/dining_chair.usda", "")
    assert b.pick_root_usd(["dining_chair.usd", "x/dining_chair.usda"], None, "dining_chair")[0] == "dining_chair.usd"


def test_pick_root_usd_prefers_root_usds_entry_and_reports_failures():
    a = "Xray_machine_HVgenerator_a01"
    files = b.tree_files(json.loads((FX / "nvidia_xray.tree.json").read_text()), a)
    entries = json.loads((FX / "nvidia_xray.root_usds.json").read_text())["entries"]
    assert b.pick_root_usd(files, entries, a)[0] == f"simready_usd/sm_{a}_01.usd"
    # without the entry list the name does not match; the only USD of simready_usd/ is the same file
    assert b.pick_root_usd(files, None, a) == (f"simready_usd/sm_{a}_01.usd", "")
    assert b.pick_root_usd(["readme.md"], None, a) == (None, "no USD file")
    assert b.pick_root_usd(["only/one.usd"], None, a)[0] == "only/one.usd"
    assert b.pick_root_usd(files, ["missing.usd"], a)[0] == f"simready_usd/sm_{a}_01.usd"  # a missing entry is ignored


def test_pick_root_usd_single_usd_in_first_folder_with_usd():
    a = "1800A_MSB"
    files = [
        "simready_usd/_1800A_MSB_main.usd",
        "simready_usd/layers/_1800A_MSB.usd",
        "simready_usd/layers/x.usda",
        ".metadata/z.usd",
    ]
    assert b.pick_root_usd(files, None, a) == ("simready_usd/_1800A_MSB_main.usd", "")
    # the top folder is looked at first, and it decides alone
    assert b.pick_root_usd(["top.usd", "top2.usd", "sub/one.usd", "sub/two.usd"], None, "x")[0] is None
    assert b.pick_root_usd(["top.usd", "sub/one.usd", "sub/two.usd"], None, "x")[0] == "top.usd"
    # several USD files in the first folder: not decided, as before
    root, why = b.pick_root_usd(["usd/a.usd", "usd/b.usd", "usd/layers/c.usd"], None, "x")
    assert root is None and "3 USD files" in why
    # the first folder in name order decides; a folder two levels down is not a candidate
    assert b.pick_root_usd(["a/one.usd", "b/x.usd", "b/y.usd"], None, "z")[0] == "a/one.usd"
    assert b.pick_root_usd(["a/x.usd", "a/y.usd", "b/one.usd"], None, "z")[0] is None  # a later folder does not rescue it
    assert b.pick_root_usd(["a/b/one.usd", "a/b/two.usd", "c/d/e.usd"], None, "z")[0] is None


def test_layer_info_from_usda_head():
    info = b.layer_info_from_usda((FX / "dining_chair.head.usda").read_bytes())
    assert info["up_axis"] == "Z" and info["mpu"] == 1.0 and info["default_prim"] == "Model"
    assert info["meta"]["asset_license"] == "CC-BY-4.0" and info["meta"]["qcode"] == "Q15026"
    assert info["meta"]["asset_extents"] == pytest.approx([0.448016, 0.472732, 0.85])
    assert info["meta"]["rigid_body_count"] == 1
    assert info["class_labels"] == ["chair"] and info["extents_hint"] is None
    assert b.layer_info_from_usda(b"PXR-USDC\x00")["meta"] == {}


def test_layer_info_reads_nested_dictionary_and_extents_hint():
    text = """#usda 1.0
(
    customLayerData = {
        dictionary SimReady_Metadata = {
            string asset_name = "a ( b ) {c}"
            dictionary Variants = {
                dictionary Physics = {
                    dictionary PhysX = {
                        string activateOption = "Enabled"
                        string variantSetName = "PhysicsVariant"
                    }
                }
            }
            string category = "prop"
        }
    }
    defaultPrim = "World"
    metersPerUnit = 0.01
    upAxis = "Y"
)

def Xform "World"
{
    float3[] extentsHint = [(-1, 0, -2.5), (1, 3, 2.5)]
    def Mesh "m"
    {
        float3[] extentsHint = [(0, 0, 0), (9, 9, 9)]
    }
}
"""
    info = b.layer_info_from_usda(text)
    assert info["meta"]["asset_name"] == "a ( b ) {c}" and info["meta"]["category"] == "prop"
    assert info["meta"]["Variants"]["Physics"]["PhysX"]["activateOption"] == "Enabled"
    assert (info["up_axis"], info["mpu"]) == ("Y", 0.01)
    assert info["extents_hint"] == [[-1, 0, -2.5], [1, 3, 2.5]]


def test_sparse_usdc_reads_head_and_tail(tmp_path):
    Sdf = pytest.importorskip("pxr.Sdf")
    layer = Sdf.Layer.CreateNew(str(tmp_path / "full.usdc"))
    layer.customLayerData = {"SimReady_Metadata": {"asset_license": "CC0-1.0", "qcode": "Q1", "asset_extents": "(1, 2, 3)"}}
    layer.defaultPrim = "Root"
    layer.pseudoRoot.SetInfo("upAxis", "Z")
    layer.pseudoRoot.SetInfo("metersPerUnit", 1.0)
    prim = Sdf.PrimSpec(layer, "Root", Sdf.SpecifierDef, "Xform")
    Sdf.AttributeSpec(prim, "extentsHint", Sdf.ValueTypeNames.Vector3fArray).default = __import__("pxr").Vt.Vec3fArray(
        [(0, 0, 0), (1, 2, 3)]
    )
    layer.Save()
    data = (tmp_path / "full.usdc").read_bytes()
    n = len(data)
    sparse = tmp_path / "sparse.usdc"
    b.write_sparse(sparse, n, [(0, data[: n // 2]), (n // 2, data[n // 2 :])])
    assert sparse.read_bytes() == data
    info = b.layer_info_from_usdc(sparse)
    assert info["meta"]["asset_license"] == "CC0-1.0" and info["default_prim"] == "Root"
    assert info["extents_hint"] == [[0, 0, 0], [1, 2, 3]]
    # a hole where the file was not fetched: no answer, no exception
    holey = tmp_path / "holey.usdc"
    b.write_sparse(holey, n, [(0, data[:16])])
    assert b.layer_info_from_usdc(holey) is None


def test_write_sparse_is_sparse(tmp_path):
    f = tmp_path / "s.bin"
    b.write_sparse(f, 10_000_000, [(0, b"abc"), (9_999_990, b"0123456789")])
    assert f.stat().st_size == 10_000_000
    assert f.read_bytes()[-10:] == b"0123456789" and f.read_bytes()[:3] == b"abc"
    assert f.stat().st_blocks * 512 < 1_000_000


def test_build_row_for_forgecad_chair():
    pkg, packaging, root, info, files = _chair()
    row = b.build_row(pkg, packaging, root, info, files, {"Q15026": "chair"})
    assert row["id"] == "simready:ForgeCAD/simready-assets/dining_chair" and row["source"] == "simready-central"
    assert row["uri"] == f"https://huggingface.co/datasets/ForgeCAD/simready-assets/resolve/{COMMIT}/dining_chair/simready_usd/dining_chair.usda"
    assert row["thumbnail_url"].endswith("/dining_chair/simready_usd/.thumbs/256x256/dining_chair.usda.png")
    assert row["license"] == "CC-BY-4.0" and row["asset_license"] == "CC-BY-4.0"
    assert row["package_id"].startswith("simready.hf.ForgeCAD")
    assert row["bbox_from"] == "extents"
    assert tuple(row["bbox_min"]) == pytest.approx((-0.224008, -0.236366, 0.0)) and row["bbox_max"][2] == pytest.approx(0.85)
    assert row["semantic_class"] == "chair" and row["qcode"] == "Q15026" and row["qcode_label"] == "chair"
    assert row["category"] == "furniture" and row["author"] == "ForgeCAD"
    assert row["mass_kg"] == pytest.approx(6.512368679) and row["rigid_body_count"] == 1
    assert "dining chair" in row["caption"] and {"dining", "chair", "furniture"} <= set(row["tags"])
    from agentic_sim_world_gen.scene.spec import record_from_dict

    rec = record_from_dict(row)
    assert rec.size_m == pytest.approx((0.448016, 0.472732, 0.85)) and rec.has_physics is True


def test_build_row_extents_hint_and_missing_metadata():
    pkg, packaging, root, _, files = _chair()
    hint = {"meta": {"asset_extents": "(9, 9, 9)"}, "extents_hint": [[-1, -1, 0], [1, 1, 2]], "up_axis": "Z", "mpu": 1.0}
    row = b.build_row(pkg, packaging, root, hint, files)
    assert row["bbox_from"] == "extentsHint" and row["bbox_max"] == (1, 1, 2)
    bare = b.build_row(pkg, packaging, root, {}, files)
    assert bare["bbox_from"] == "none" and bare["bbox_min"] == (0, 0, 0)
    assert bare["name"] == "dining_chair" and bare["license"] == "CC-BY-4.0" and bare["thumbnail_url"]
    yup = b.build_row(pkg, packaging, root, {"meta": {"asset_extents": "(1, 2, 3)"}, "up_axis": "Y"}, files)
    assert yup["bbox_max"] == (0.5, 3, 1.0)  # x width, y height, z depth (2 / 2)


def test_name_words_and_caption():
    assert b.name_words("sm_Xray_machine_HVgenerator_a01_01") == ["xray", "machine", "hvgenerator"]
    assert b.name_words("DiningChair") == ["dining", "chair"]
    assert b.name_words("Props/office_desk_02") == ["office", "desk"]
    cap, tags = b.synthesize_caption_tags("sm_wheel_chair_a01_01", "prop", ["chair"], "wheelchair", None)
    assert cap == "wheel chair, wheelchair"  # "prop" is too coarse to say anything
    assert tags == ["wheel", "chair", "wheelchair"]
    cap, _ = b.synthesize_caption_tags("shelf", "furniture", [], None, "Open shelf with five boards.")
    assert cap == "shelf, furniture. Open shelf with five boards."


def test_scan_ids_dropped_and_synonym_tags():
    assert b.name_words("book_1XEPZDW9R2") == ["book"]
    assert b.name_words("urbanverse_surveillance_camera_a81e0115") == ["surveillance", "camera"]
    assert "sofa" in b.synthesize_caption_tags("furniture_couch_a01", "furniture", ["couch"], None)[1]
    assert "bookshelf" in b.synthesize_caption_tags("storage_shelf_basic_a01", "prop", ["shelf"], None)[1]
    assert "bookshelf" not in b.synthesize_caption_tags("wooden_wall_shelf", "furniture", ["shelf"], None)[1]
    assert "payment terminal" in b.synthesize_caption_tags("computer_terminal_pos_c01", "prop", [], None)[1]


def _tags(name: str) -> list[str]:
    return b.synthesize_caption_tags(name, "prop", [], None)[1]


def test_lunch_box_is_a_bento():
    for name in ("Lunch Box", "metal_lunch_box", "plastic_lunch_box"):
        assert "bento" in _tags(name)
    assert "bento" not in _tags("lunch_bag") and "bento" not in _tags("tool_box")


def test_houseplant_loveseat_and_cone_synonyms():
    assert "houseplant" in _tags("Potted Plant") and "houseplant" in _tags("decor_plant_big_potted_c01")
    assert "loveseat" in _tags("furniture_couch_a01")
    assert {"couch", "sofa"} <= set(_tags("Loveseat"))
    assert {"plant", "potted", "potted plant"} <= set(_tags("Houseplant"))
    for name in ("traffic_cone", "safety_cone"):
        assert {"safety cone", "traffic cone"} <= set(_tags(name)), name
    # a bare "safety" must not reach a traffic cone (kind "fire safety"), nor a safety cone reach other cones
    assert "safety" not in _tags("traffic_cone") and "safety" in _tags("safety_cone")
    for name in ("Scone", "traffic_cones_barriers", "silicone_mold"):
        assert "safety cone" not in _tags(name) and "traffic cone" not in _tags(name), name
    assert "houseplant" not in _tags("plant_pot") and "houseplant" not in _tags("plant_pot_large")
    # not a houseplant: an eggplant (one word), a plant pot, a vase of dried plants
    for name in ("food_produce_eggplant_a01", "plant_pot", "decor_plant_dried_vase_a01", "painted_terracotta_planter"):
        assert "houseplant" not in _tags(name), name


# --- main(): --out / --source-commit / errors (#130) ---------------------------------------------------------------
SUB_COMMIT = "a" * 40


def _setup(monkeypatch, tmp_path, *, status="ok"):
    """A submissions dir with the chair URL and a fake fetch: no network, nothing real is written."""
    sub = tmp_path / "submissions" / "ForgeCAD"
    sub.mkdir(parents=True)
    (sub / "simready-assets").write_text(CHAIR_URL + "\n")
    pkg, _, root, info, files = _chair()
    rec = {"id": pkg["id"], "pkg": pkg, "status": status}
    if status == "ok":
        rec.update(packaging={"license": "cc-by-4.0", "package_id": "p"}, root=root, info=info, files=files)
    else:
        rec["reason"] = "RuntimeError: tree 503"
    monkeypatch.setattr(b, "run_fetch", lambda http, pkgs, ck, workers: {pkg["id"]: rec})
    monkeypatch.setattr(b, "fetch_qcode_labels", lambda *a, **k: {})
    return tmp_path / "submissions"


def _run(sub, out, tmp_path, *extra):
    return b.main(["--submissions", str(sub), "--work", str(tmp_path / "work"), "--out", str(out),
                   "--source-commit", SUB_COMMIT, *extra])


def test_limit_with_the_shipped_out_writes_nothing_and_exits_2(monkeypatch, tmp_path, capsys):
    sub = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(b, "SHIPPED", tmp_path / "shipped.jsonl.gz")
    out = tmp_path / "shipped.jsonl.gz"
    assert _run(sub, out, tmp_path, "--limit-per-dataset", "1") == 2
    assert "shipped" in capsys.readouterr().err
    assert not out.exists() and not (tmp_path / "shipped.meta.json").exists() and not (tmp_path / "work").exists()
    # another --out is fine with a limit, and the shipped one is fine without
    assert _run(sub, tmp_path / "trial" / "trial.jsonl.gz", tmp_path, "--limit-per-dataset", "1") == 0
    assert _run(sub, out, tmp_path) == 0 and out.exists()


def test_limit_with_another_index_name_in_the_shipped_dir_is_refused(monkeypatch, tmp_path, capsys):
    # the meta is written next to --out under a fixed name, so a different index name there would still clobber it
    sub = _setup(monkeypatch, tmp_path)
    monkeypatch.setattr(b, "SHIPPED", tmp_path / "shipped.jsonl.gz")
    trial = tmp_path / "trial.jsonl.gz"
    assert _run(sub, trial, tmp_path, "--limit-per-dataset", "1") == 2
    assert "meta" in capsys.readouterr().err
    assert not trial.exists() and not (tmp_path / "simready_central.meta.json").exists()


def test_rebuilt_row_keeps_the_shipped_id_and_uri():
    import gzip
    pkg, packaging, root, info, files = _chair()
    row = b.build_row(pkg, packaging, root, info, files, {})
    with gzip.open(b.SHIPPED, "rt", encoding="utf-8") as f:
        old = next(r for r in map(json.loads, f) if r["id"] == row["id"])
    assert (row["id"], row["uri"]) == (old["id"], old["uri"])


def test_unfetched_package_writes_nothing_and_exits_1(monkeypatch, tmp_path, capsys):
    sub = _setup(monkeypatch, tmp_path, status="error")
    out = tmp_path / "out" / "idx.jsonl.gz"
    assert _run(sub, out, tmp_path) == 1
    assert "1 package(s)" in capsys.readouterr().err
    assert not out.exists() and not out.with_name("simready_central.meta.json").exists()


def test_allow_errors_writes_and_records_the_count(monkeypatch, tmp_path):
    sub = _setup(monkeypatch, tmp_path, status="error")
    out = tmp_path / "idx.jsonl.gz"
    assert _run(sub, out, tmp_path, "--allow-errors") == 0
    meta = json.loads(out.with_name("simready_central.meta.json").read_text())
    assert meta["errors"] == 1 and meta["rows"] == 0 and meta["packages"] == 1


def test_clean_run_records_zero_errors_and_a_normalized_license(monkeypatch, tmp_path):
    import gzip

    sub = _setup(monkeypatch, tmp_path)
    out = tmp_path / "idx.jsonl.gz"
    assert _run(sub, out, tmp_path) == 0
    meta = json.loads(out.with_name("simready_central.meta.json").read_text())
    assert meta["errors"] == 0 and meta["rows"] == 1 and meta["source_commit"] == SUB_COMMIT
    with gzip.open(out, "rt") as f:
        assert json.loads(f.readline())["license"] == "CC-BY-4.0"


def test_reuse_keeps_the_rows_of_an_unchanged_commit(monkeypatch, tmp_path):
    import gzip

    sub = _setup(monkeypatch, tmp_path)
    full = tmp_path / "full" / "idx.jsonl.gz"
    assert _run(sub, full, tmp_path) == 0
    with gzip.open(full, "rt") as f:
        row = json.loads(f.read())
    asked = []
    fetch = b.run_fetch
    monkeypatch.setattr(b, "run_fetch", lambda h, pkgs, ck, w: asked.append(len(pkgs)) or (fetch(h, pkgs, ck, w) if pkgs else {}))
    for name, commit, lic, reused in (("same", row["commit"], row["license"], 1), ("other", "0" * 40, row["license"], 0),
                                      ("nc", row["commit"], "CC-BY-NC-4.0", 0)):  # judged again from the asset itself
        old, out = tmp_path / f"{name}.jsonl.gz", tmp_path / name / "idx.jsonl.gz"
        gone = {**row, "id": "simready:gone/gone/gone"}  # no longer listed: dropped
        with gzip.open(old, "wt") as f:
            f.write("".join(json.dumps(r) + "\n" for r in ({**row, "commit": commit, "license": lic, "caption": "old"}, gone)))
        assert _run(sub, out, tmp_path, "--reuse", str(old)) == 0
        with gzip.open(out, "rt") as f:
            rows = [json.loads(line) for line in f]
        assert [r["id"] for r in rows] == [row["id"]] and (rows[0]["caption"] == "old") == bool(reused)
        meta = json.loads(out.with_name("simready_central.meta.json").read_text())
        assert (meta["packages"], meta["rows"], meta["reused"]) == (1, 1, reused)
    assert asked == [0, 1, 1]


def test_source_commit_defaults_to_the_submissions_git_head(monkeypatch, tmp_path):
    import subprocess

    sub = _setup(monkeypatch, tmp_path)
    out = tmp_path / "idx.jsonl.gz"
    argv = ["--submissions", str(sub), "--work", str(tmp_path / "work"), "--out", str(out)]
    assert b.main(argv) == 2 and not out.exists()  # not a git checkout, no --source-commit
    git = ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert b.main(argv) == 0
    meta = json.loads(out.with_name("simready_central.meta.json").read_text())
    assert meta["source_commit"] == head and len(head) == 40
    assert b.main([*argv, "--source-commit", "abc"]) == 2  # a short / non-hex value is refused too


def test_notice_commit_equals_the_shipped_meta_source_commit():
    import re
    root = Path(__file__).resolve().parents[1]
    m = re.search(r"simready-central \(commit ([^)]*)\)", (root / "NOTICE").read_text())
    assert m, "NOTICE names no SimReady commit"
    meta = json.loads((root / "src/agentic_sim_world_gen/data/simready_central.meta.json").read_text())
    assert re.fullmatch(r"[0-9a-f]{40}", m.group(1)) and m.group(1) == meta["source_commit"]


def test_forty_non_hex_characters_are_refused(monkeypatch, tmp_path):
    sub = _setup(monkeypatch, tmp_path)
    out = tmp_path / "idx.jsonl.gz"
    argv = ["--submissions", str(sub), "--work", str(tmp_path / "work"), "--out", str(out)]
    assert b.main([*argv, "--source-commit", "g" * 40]) == 2 and not out.exists()


def _shipped_rows():
    import gzip
    with gzip.open(ROOT / "src/agentic_sim_world_gen/data/simready_central.jsonl.gz", "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def test_shipped_meta_counts_add_up():
    meta = json.loads((ROOT / "src/agentic_sim_world_gen/data/simready_central.meta.json").read_text())
    rows = _shipped_rows()
    assert meta["rows"] == len(rows) == 5155
    assert meta["packages"] == meta["rows"] + sum(meta["dropped"].values())
    assert meta["packages"] == 5205 and meta["dropped"] == {"non-commercial license": 50}
    assert meta["errors"] == 0


def test_shipped_licenses_use_one_spelling_each():
    from collections import Counter
    c = Counter(r["license"] for r in _shipped_rows())
    assert c == {"CC-BY-4.0": 5111, "Apache-2.0": 28, "BSD-3-Clause": 14, "BSD-2-Clause": 1, "other": 1}


@pytest.mark.parametrize("license, kept", [
    ("CC-BY-NC-2.0", False), ("cc-by-nc-sa-4.0", False), ("CC BY-NC 4.0", False), ("Attribution-NonCommercial 4.0", False),
    ("cc-by-4.0", True), ("Apache-2.0", True), ("other", True), (None, True)])
def test_non_commercial_packages_are_left_out(license, kept):
    pkg, _, root, info, files = _chair()
    rec = {"status": "ok", "pkg": pkg, "packaging": {"license": license}, "root": root, "info": info, "files": files}
    rows, dropped = b.build_index({pkg["id"]: rec}, [pkg], {}, {})
    assert len(rows) == kept and dropped == ({} if kept else {"non-commercial license": 1})


def test_build_row_carries_usd_bytes():
    pkg, packaging, root, info, files = _chair()
    assert b.build_row(pkg, packaging, root, info, files, usd_bytes=123_456)["usd_bytes"] == 123_456
    assert b.build_row(pkg, packaging, root, info, files)["usd_bytes"] is None


def test_build_index_sums_usd_sizes_and_skips_none():
    pkg, packaging, root, info, files = _chair()
    base = {"status": "ok", "pkg": pkg, "packaging": packaging, "root": root, "info": info, "files": files}
    done = {
        pkg["id"]: {**base, "usd_sizes": {"a.usd": 10, "b.usd": None, "c.usd": 5, "g/geometry.USDA": 7}},
    }
    rows, _ = b.build_index(done, [pkg], {}, {})
    assert rows[0]["usd_bytes"] == 22 and rows[0]["usda_bytes"] == 7
    done[pkg["id"]]["usd_sizes"] = {"a.usd": None}
    assert b.build_index(done, [pkg], {}, {})[0][0]["usd_bytes"] is None
    assert b.build_index(done, [pkg], {}, {})[0][0]["usda_bytes"] is None


def test_write_sparse_keeps_every_chunk(tmp_path):
    f = tmp_path / "s.bin"
    chunks = [(9_999_990, b"0123456789"), (0, b"abc"), (5_000_001, b"mid")]  # unsorted, one not block-aligned
    b.write_sparse(f, 10_000_000, chunks)
    data = f.read_bytes()
    assert len(data) == 10_000_000
    for off, chunk in chunks:
        assert data[off : off + len(chunk)] == chunk
    assert data.count(0) == 10_000_000 - 16
    assert f.stat().st_blocks * 512 < 1_000_000
