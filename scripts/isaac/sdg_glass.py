"""Labels of what stands behind glass, for sdg.py."""

from __future__ import annotations

from pxr import Sdf, Usd, UsdGeom


def _visible(p: Usd.Prim) -> bool:
    return p.IsA(UsdGeom.Imageable) and UsdGeom.Imageable(p).ComputeVisibility() != UsdGeom.Tokens.invisible


def see_through(stage: Usd.Stage) -> list[Usd.Prim]:
    """Let the annotators see through the panes compose makes (agentic_sim_world_gen:scan = "glass").

    To Replicator a transparent pane is a surface like any other: the object behind it is in the image but has no
    tight box, and the segmentation and the depth are the pane's. With primvars:doNotCastShadows the image still
    shows the pane, and boxes, segmentation and depth are those of what is behind it (measured on Isaac Sim 6.1.0).
    Returns those panes.
    """
    panes = []
    for p in stage.Traverse():
        if p.GetAttribute("agentic_sim_world_gen:scan").Get() != "glass":
            continue
        if not _visible(p):  # an automatic door: the mark is on the invisible collider, the pane is beside it
            p = p.GetParent().GetChild("Glass")
        if p and _visible(p):
            UsdGeom.PrimvarsAPI(p).CreatePrimvar("doNotCastShadows", Sdf.ValueTypeNames.Bool).Set(True)
            panes.append(p)
    return panes
