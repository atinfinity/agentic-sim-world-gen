"""Write konbini_bim.ifc: a 9 x 7 m convenience store (mm units) with BIM furniture.

Furniture are box bodies spanning local x 0..L, y 0..D, z 0..H; the front is local -Y (BIM convention),
so angle 0 faces south, 90 east, 180 north, 270 west. Run: python make_konbini_ifc.py [out.ifc]
"""

import math
import sys
from pathlib import Path

import ifcopenshell
import numpy as np
from ifcopenshell import api

m = ifcopenshell.file(schema="IFC4")
proj = api.run("root.create_entity", m, ifc_class="IfcProject", name="Convenience store")
api.run("unit.assign_unit", m)  # millimeters
ctx = api.run("context.add_context", m, context_type="Model")
body = api.run("context.add_context", m, context_type="Model", context_identifier="Body",
               target_view="MODEL_VIEW", parent=ctx)
site = api.run("root.create_entity", m, ifc_class="IfcSite", name="Site")
bld = api.run("root.create_entity", m, ifc_class="IfcBuilding", name="Store building")
st = api.run("root.create_entity", m, ifc_class="IfcBuildingStorey", name="1F")
api.run("aggregate.assign_object", m, relating_object=proj, products=[site])
api.run("aggregate.assign_object", m, relating_object=site, products=[bld])
api.run("aggregate.assign_object", m, relating_object=bld, products=[st])


def place(e, x, y, z=0.0, ang=0.0, aggregate=False):
    c, s = math.cos(math.radians(ang)), math.sin(math.radians(ang))
    M = np.eye(4)
    M[:3, :3] = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    M[:3, 3] = [x, y, z]
    api.run("geometry.edit_object_placement", m, product=e, matrix=M)
    if aggregate:
        api.run("aggregate.assign_object", m, relating_object=st, products=[e])
    else:
        api.run("spatial.assign_container", m, relating_structure=st, products=[e])


def box(cls, name, L, D, H, x, y, ang=0.0, z=0.0, **attrs):
    e = api.run("root.create_entity", m, ifc_class=cls, name=name, **attrs)
    rep = api.run("geometry.add_wall_representation", m, context=body, length=L, height=H, thickness=D)
    api.run("geometry.assign_representation", m, product=e, representation=rep)
    place(e, x, y, z, ang)
    return e


# outer walls 0.2 m (outer faces 0..9.2 x 0..7.2), height 3.0
for x, y, ang, L in ((0, 0, 0, 9.2), (9.2, 0, 90, 7.2), (9.2, 7.2, 180, 9.2), (0, 7.2, 270, 7.2)):
    box("IfcWall", "Exterior wall", L, 0.2, 3.0, x, y, ang)
box("IfcDoor", "Automatic door", 1.6, 0.05, 2.1, 5.2, 0.075, predefined_type="DOOR")  # south wall x 5.2..6.8
box("IfcWindow", "Show window", 2.0, 0.05, 1.8, 7.0, 0.075, z=0.6)  # x 7.0..9.0

for name, poly in (("Eat-in", [(0.2, 0.2), (3.3, 0.2), (3.3, 1.9), (0.2, 1.9)]),
                   ("Sales floor", [(3.3, 0.2), (9.0, 0.2), (9.0, 7.0), (0.2, 7.0), (0.2, 1.9), (3.3, 1.9)])):
    sp = api.run("root.create_entity", m, ifc_class="IfcSpace", name=name)
    sp.LongName = name
    rep = api.run("geometry.add_slab_representation", m, context=body, depth=3.0, polyline=poly)
    api.run("geometry.assign_representation", m, product=sp, representation=rep)
    place(sp, 0, 0, aggregate=True)

F = "IfcFurniture"
gondola = api.run("root.create_entity", m, ifc_class="IfcFurnitureType", name="Gondola fixture single-sided W900",
                  predefined_type="SHELF")
items = [
    # (name, L, D, H, origin x, y, angle, attrs)
    ("Reach-in refrigerated case 3 doors", 1.85, 0.85, 2.0, 0.6, 6.15, 0, {"predefined_type": "USERDEFINED", "object_type": "Refrigerated showcase"}),
    ("Reach-in refrigerated case 3 doors", 1.85, 0.85, 2.0, 2.5, 6.15, 0, {"predefined_type": "USERDEFINED", "object_type": "Refrigerated showcase"}),
    ("Multi-deck open case W1200", 1.2, 0.8, 1.9, 1.0, 3.0, 90, {}),
    ("Gondola", 0.9, 0.46, 1.65, 3.0, 3.6, 0, {"predefined_type": "SHELF"}),
    ("Gondola", 0.9, 0.46, 1.65, 3.9, 3.6, 0, {"predefined_type": "SHELF"}),
    ("Gondola", 0.9, 0.46, 1.65, 3.9, 4.52, 180, {"predefined_type": "SHELF"}),
    ("Gondola", 0.9, 0.46, 1.65, 4.8, 4.52, 180, {"predefined_type": "SHELF"}),
    ("Checkout counter W1500", 1.5, 0.65, 1.0, 7.3, 3.6, 270, {"predefined_type": "USERDEFINED", "object_type": "Counter"}),
    ("Tobacco shelf", 1.8, 0.3, 1.1, 8.7, 3.9, 270, {"predefined_type": "SHELF"}),
    ("Eat-in counter W1800", 1.8, 0.45, 1.1, 3.0, 0.65, 180, {"predefined_type": "TABLE"}),
    ("Stool", 0.42, 0.42, 0.7, 1.3, 0.75, 0, {"predefined_type": "CHAIR"}),
    ("Stool", 0.42, 0.42, 0.7, 1.9, 0.75, 0, {"predefined_type": "CHAIR"}),
    ("Stool", 0.42, 0.42, 0.7, 2.5, 0.75, 0, {"predefined_type": "CHAIR"}),
    ("Multi-copy machine", 1.1, 0.8, 1.27, 8.2, 6.6, 270, {"predefined_type": "USERDEFINED", "object_type": "Office equipment"}),
    ("Magazine rack W900", 0.95, 0.42, 1.4, 4.4, 0.62, 180, {"predefined_type": "SHELF"}),
]
for name, L, D, H, x, y, ang, attrs in items:
    e = box(F, name, L, D, H, x, y, ang, **{k: v for k, v in attrs.items() if k == "predefined_type"})
    if "object_type" in attrs:
        e.ObjectType = attrs["object_type"]
    if name == "Gondola":
        api.run("type.assign_type", m, related_objects=[e], relating_type=gondola)

out = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name("konbini_bim.ifc"))
m.write(str(out))
print(out)
