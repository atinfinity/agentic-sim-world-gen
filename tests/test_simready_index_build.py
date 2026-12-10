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
    # without the entry list the name does not match and two USD files exist: not decided
    root, why = b.pick_root_usd(files, None, a)
    assert root is None and "3 USD files" in why
    assert b.pick_root_usd(["readme.md"], None, a) == (None, "no USD file")
    assert b.pick_root_usd(["only/one.usd"], None, a)[0] == "only/one.usd"
    assert b.pick_root_usd(files, ["missing.usd"], a)[0] is None  # an entry that is not in the tree is ignored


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
    assert row["license"] == "cc-by-4.0" and row["asset_license"] == "CC-BY-4.0"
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
    assert bare["name"] == "dining_chair" and bare["license"] == "cc-by-4.0" and bare["thumbnail_url"]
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
