#!/usr/bin/env python3
"""
glyphs_mini_mcp — a Glyphs-Mini-compatible MCP server.

Glyphs Mini has no Python API / plugin system, so this server does NOT run inside
the app (unlike thierryc/Glyphs-mcp, which needs full Glyphs 3/4). Instead it edits
the `.glyphs` file on disk with glyphsLib — the same format Glyphs Mini opens and
saves natively — and gives the agent its own rendered-specimen feedback loop via
fontmake + Pillow. Workflow: create/edit the .glyphs through these tools, then
`glyphs_open_in_mini` to view/keep editing it in Glyphs Mini.

Transport: stdio (local). Server name: glyphs_mini_mcp.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
from typing import List, Optional, Literal

from pydantic import BaseModel, Field, ConfigDict
from mcp.server.fastmcp import FastMCP

from glyphsLib import GSFont, GSFontMaster, GSGlyph, GSLayer, GSPath, GSNode, GSComponent
from fontTools.agl import UV2AGL, AGL2UV

mcp = FastMCP("glyphs_mini_mcp")

K = 0.5522847498  # cubic circle constant
NODE_TYPES = ("line", "curve", "offcurve", "qcurve")

# --------------------------------------------------------------------------- #
# Active-document state (one font at a time — a Glyphs-Mini-like single doc)   #
# --------------------------------------------------------------------------- #
_STATE: dict = {"font": None, "path": None}


def _font() -> GSFont:
    f = _STATE["font"]
    if f is None:
        raise RuntimeError(
            "No active font. Call glyphs_new_font (to create) or glyphs_open_font "
            "(to load an existing .glyphs) first."
        )
    return f


def _save(font: GSFont, path: str) -> None:
    """Save a .glyphs file, creating the parent directory if it doesn't exist."""
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    font.save(path)


def _master(font: GSFont) -> GSFontMaster:
    if not font.masters:
        raise RuntimeError("Font has no master. Create the font with glyphs_new_font.")
    return font.masters[0]


def _layer(glyph: GSGlyph, font: GSFont) -> GSLayer:
    mid = _master(font).id
    for lyr in glyph.layers:
        if lyr.layerId == mid:
            return lyr
    lyr = GSLayer()
    lyr.layerId = mid
    lyr.width = 500
    glyph.layers.append(lyr)
    return lyr


def _get_glyph(font: GSFont, name: str) -> GSGlyph:
    g = font.glyphs[name]
    if g is None:
        raise RuntimeError(
            f"Glyph '{name}' not found. Existing: "
            f"{[gg.name for gg in font.glyphs][:40]}. Add it with glyphs_add_glyph."
        )
    return g


def _uni_for(name: str, char: Optional[str], unicode_hex: Optional[str]) -> Optional[str]:
    """Resolve a codepoint (hex string, Glyphs style) from an explicit hex, a
    literal character, or the AGL name (e.g. 'A', 'zero', 'comma')."""
    if unicode_hex:
        return unicode_hex.upper().replace("0X", "").zfill(4)
    if char:
        return f"{ord(char[0]):04X}"
    cp = AGL2UV.get(name)
    if cp is not None:
        return f"{cp:04X}"
    if len(name) == 1:
        return f"{ord(name):04X}"
    return None


def _ellipse_nodes(cx: float, cy: float, rx: float, ry: float, reverse: bool = False):
    """Return the 12-node (4 curve + 8 offcurve) sequence for a modulated bowl,
    on-curve points at the N/S/E/W extrema. reverse=True for a counter (hole)."""
    kx, ky = rx * K, ry * K
    E, N, W, S = (cx + rx, cy), (cx, cy + ry), (cx - rx, cy), (cx, cy - ry)
    if not reverse:  # CCW: E -> N -> W -> S -> E
        seq = [
            (cx + rx, cy + ky, "offcurve"), (cx + kx, cy + ry, "offcurve"), (*N, "curve"),
            (cx - kx, cy + ry, "offcurve"), (cx - rx, cy + ky, "offcurve"), (*W, "curve"),
            (cx - rx, cy - ky, "offcurve"), (cx - kx, cy - ry, "offcurve"), (*S, "curve"),
            (cx + kx, cy - ry, "offcurve"), (cx + rx, cy - ky, "offcurve"), (*E, "curve"),
        ]
    else:  # CW: E -> S -> W -> N -> E
        seq = [
            (cx + rx, cy - ky, "offcurve"), (cx + kx, cy - ry, "offcurve"), (*S, "curve"),
            (cx - kx, cy - ry, "offcurve"), (cx - rx, cy - ky, "offcurve"), (*W, "curve"),
            (cx - rx, cy + ky, "offcurve"), (cx - kx, cy + ry, "offcurve"), (*N, "curve"),
            (cx + kx, cy + ry, "offcurve"), (cx + rx, cy + ky, "offcurve"), (*E, "curve"),
        ]
    return seq


def _add_path(layer: GSLayer, nodes, closed: bool = True) -> int:
    p = GSPath()
    for n in nodes:
        x, y, t = n[0], n[1], n[2]
        if t not in NODE_TYPES:
            raise ValueError(f"bad node type '{t}'; use one of {NODE_TYPES}")
        p.nodes.append(GSNode((float(x), float(y)), t))
    p.closed = bool(closed)
    layer.paths.append(p)
    return len(p.nodes)


def _summary(font: GSFont) -> dict:
    m = _master(font)
    return {
        "path": _STATE["path"],
        "familyName": font.familyName,
        "upm": font.upm,
        "masters": [{"name": mm.name, "ascender": mm.ascender, "descender": mm.descender,
                     "xHeight": mm.xHeight, "capHeight": mm.capHeight} for mm in font.masters],
        "glyphCount": len(font.glyphs),
        "glyphs": [g.name for g in font.glyphs],
    }


def _ok(msg: str, **extra) -> str:
    return json.dumps({"ok": True, "message": msg, **extra}, indent=2)


# --------------------------------------------------------------------------- #
# Input models                                                                #
# --------------------------------------------------------------------------- #
class NewFontInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    path: str = Field(..., description="Absolute path to write the .glyphs file (e.g. '/Users/me/MyFont.glyphs').")
    family_name: str = Field("Untitled", description="Font family name.")
    style_name: str = Field("Regular", description="Master/instance style name.")
    upm: int = Field(1000, ge=16, le=16384, description="Units per em.")
    ascender: int = Field(800, description="Ascender in font units.")
    descender: int = Field(-200, description="Descender (negative) in font units.")
    x_height: int = Field(500, description="x-height in font units.")
    cap_height: int = Field(700, description="Cap height in font units.")


class OpenFontInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    path: str = Field(..., description="Absolute path to an existing .glyphs file to load.")


class MetricsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upm: Optional[int] = Field(None, ge=16, le=16384, description="New units per em.")
    ascender: Optional[int] = Field(None, description="Ascender.")
    descender: Optional[int] = Field(None, description="Descender (negative).")
    x_height: Optional[int] = Field(None, description="x-height.")
    cap_height: Optional[int] = Field(None, description="Cap height.")


class AddGlyphInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph name, AGL-conformant (e.g. 'A', 'a', 'zero', 'comma', 'space').", min_length=1)
    char: Optional[str] = Field(None, description="Optional literal character to derive the Unicode from (e.g. 'A').")
    unicode_hex: Optional[str] = Field(None, description="Optional explicit codepoint hex (e.g. '0041').")
    width: int = Field(500, ge=0, description="Advance width in font units.")
    overwrite: bool = Field(False, description="If true, replace an existing glyph of the same name.")


class GlyphNameInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph name.", min_length=1)


class SetWidthInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph name.", min_length=1)
    width: int = Field(..., ge=0, description="Advance width in font units.")


class Node(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: float = Field(..., description="X coordinate in font units.")
    y: float = Field(..., description="Y coordinate in font units.")
    type: Literal["line", "curve", "offcurve", "qcurve"] = Field(
        ..., description="Node type. A cubic segment is two 'offcurve' nodes followed by a 'curve' node; straight segments end in a 'line' node.")


class AddContourInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph to add the contour to.", min_length=1)
    nodes: List[Node] = Field(..., description="Ordered node list. For an all-curve loop (e.g. a bowl) repeat [offcurve, offcurve, curve]. Put on-curve points at the N/S/E/W extrema.", min_length=2)
    closed: bool = Field(True, description="Whether the contour is closed.")


class RectInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph to add the rectangle to (a stem/bar is a legitimate rectangle).", min_length=1)
    x0: float = Field(..., description="Left.")
    y0: float = Field(..., description="Bottom.")
    x1: float = Field(..., description="Right.")
    y1: float = Field(..., description="Top.")


class EllipseInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph to add the bowl to.", min_length=1)
    cx: float = Field(..., description="Center x.")
    cy: float = Field(..., description="Center y.")
    rx: float = Field(..., gt=0, description="Horizontal radius (outer).")
    ry: float = Field(..., gt=0, description="Vertical radius (outer).")
    counter_rx: Optional[float] = Field(None, description="If set with counter_ry, also punches an inner counter (reversed) so the result is a modulated ring, not a disk.")
    counter_ry: Optional[float] = Field(None, description="Inner vertical radius for the counter.")


class ComponentInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(..., description="Glyph that will contain the component.", min_length=1)
    base: str = Field(..., description="Name of the base glyph to reference (e.g. 'n' reused in 'm').", min_length=1)
    x: float = Field(0, description="X offset of the component.")
    y: float = Field(0, description="Y offset of the component.")


class KerningInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    left: str = Field(..., description="Left glyph name.", min_length=1)
    right: str = Field(..., description="Right glyph name.", min_length=1)
    value: float = Field(..., description="Kerning value in font units (negative pulls closer).")


class RenderInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    text: str = Field("Hamburgevons 0123", description="Text to render.", min_length=1, max_length=200)
    size: int = Field(96, ge=8, le=400, description="Pixel size to render at.")
    out_path: Optional[str] = Field(None, description="Optional PNG output path. Defaults next to the .glyphs file.")


# --------------------------------------------------------------------------- #
# Tools                                                                        #
# --------------------------------------------------------------------------- #
@mcp.tool(name="glyphs_new_font", annotations={"title": "Create a new .glyphs font", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False})
def glyphs_new_font(params: NewFontInput) -> str:
    """Create a new single-master .glyphs font (with .notdef + space), set it as the
    active document, and save it to `path`. Overwrites any file already there.

    Returns: JSON {ok, message, summary} where summary has familyName, upm, masters, glyphs.
    """
    f = GSFont()
    f.familyName = params.family_name
    f.upm = params.upm
    m = GSFontMaster()
    m.name = params.style_name
    m.ascender, m.descender = params.ascender, params.descender
    m.xHeight, m.capHeight = params.x_height, params.cap_height
    f.masters.append(m)
    # .notdef (a real box) + space
    nd = GSGlyph(".notdef"); f.glyphs.append(nd)
    lyr = GSLayer(); lyr.layerId = m.id; lyr.width = 500; nd.layers.append(lyr)
    _add_path(lyr, [(60, 0, "line"), (440, 0, "line"), (440, params.cap_height, "line"), (60, params.cap_height, "line")], True)
    sp = GSGlyph("space"); sp.unicode = "0020"; f.glyphs.append(sp)
    ls = GSLayer(); ls.layerId = m.id; ls.width = 250; sp.layers.append(ls)
    _STATE["font"], _STATE["path"] = f, params.path
    _save(f, params.path)
    return _ok(f"Created and saved '{params.family_name}' to {params.path}", summary=_summary(f))


@mcp.tool(name="glyphs_open_font", annotations={"title": "Open an existing .glyphs font", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_open_font(params: OpenFontInput) -> str:
    """Load an existing .glyphs file and set it as the active document.

    Returns: JSON {ok, message, summary}.
    """
    if not os.path.exists(params.path):
        return json.dumps({"ok": False, "error": f"No such file: {params.path}"})
    f = GSFont(params.path)
    _STATE["font"], _STATE["path"] = f, params.path
    return _ok(f"Opened {params.path}", summary=_summary(f))


@mcp.tool(name="glyphs_save_font", annotations={"title": "Save the active .glyphs font", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_save_font() -> str:
    """Write the active font back to its .glyphs path. Call this before viewing in
    Glyphs Mini or rendering, since edits live in memory until saved.

    Returns: JSON {ok, message, path}.
    """
    f = _font()
    _save(f, _STATE["path"])
    return _ok(f"Saved {_STATE['path']}", path=_STATE["path"])


@mcp.tool(name="glyphs_font_summary", annotations={"title": "Summarize the active font", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_font_summary() -> str:
    """Return the active font's family name, UPM, master metrics, glyph count and
    glyph names. Returns JSON {ok, summary}.
    """
    return json.dumps({"ok": True, "summary": _summary(_font())}, indent=2)


@mcp.tool(name="glyphs_set_metrics", annotations={"title": "Set font/master metrics", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_set_metrics(params: MetricsInput) -> str:
    """Update UPM and/or the first master's ascender, descender, x-height, cap height.
    Only the provided fields change. Returns JSON {ok, message, summary}.
    """
    f = _font(); m = _master(f)
    if params.upm is not None: f.upm = params.upm
    if params.ascender is not None: m.ascender = params.ascender
    if params.descender is not None: m.descender = params.descender
    if params.x_height is not None: m.xHeight = params.x_height
    if params.cap_height is not None: m.capHeight = params.cap_height
    return _ok("Metrics updated.", summary=_summary(f))


@mcp.tool(name="glyphs_add_glyph", annotations={"title": "Add an (empty) glyph", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def glyphs_add_glyph(params: AddGlyphInput) -> str:
    """Add a new glyph with a master layer and advance width, assigning its Unicode
    from `unicode_hex`, `char`, or the AGL name. Draw into it with glyphs_add_contour
    / glyphs_add_rectangle / glyphs_add_ellipse / glyphs_add_component.

    Returns JSON {ok, message, name, unicode, width}.
    """
    f = _font()
    if f.glyphs[params.name] is not None:
        if not params.overwrite:
            return json.dumps({"ok": False, "error": f"Glyph '{params.name}' already exists. Pass overwrite=true to replace."})
        del f.glyphs[params.name]
    g = GSGlyph(params.name)
    uni = _uni_for(params.name, params.char, params.unicode_hex)
    if uni:
        g.unicode = uni
    f.glyphs.append(g)
    lyr = _layer(g, f)
    lyr.width = params.width
    return _ok(f"Added glyph '{params.name}'.", name=params.name, unicode=uni, width=params.width)


@mcp.tool(name="glyphs_set_width", annotations={"title": "Set a glyph's advance width", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_set_width(params: SetWidthInput) -> str:
    """Set the advance width (spacing) of a glyph on the active master. Returns JSON {ok}."""
    f = _font(); g = _get_glyph(f, params.name)
    _layer(g, f).width = params.width
    return _ok(f"Set width of '{params.name}' to {params.width}.")


@mcp.tool(name="glyphs_add_contour", annotations={"title": "Add a Bezier contour", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def glyphs_add_contour(params: AddContourInput) -> str:
    """Add one Bezier contour to a glyph from an explicit node list. A cubic segment
    is two 'offcurve' nodes then a 'curve' node; straight segments end in 'line'.
    Put on-curve points at the N/S/E/W extrema of curves. Returns JSON {ok, nodes}.
    """
    f = _font(); g = _get_glyph(f, params.name)
    n = _add_path(_layer(g, f), [(nd.x, nd.y, nd.type) for nd in params.nodes], params.closed)
    return _ok(f"Added {n}-node contour to '{params.name}'.", nodes=n)


@mcp.tool(name="glyphs_add_rectangle", annotations={"title": "Add a rectangle (stem/bar)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def glyphs_add_rectangle(params: RectInput) -> str:
    """Add an axis-aligned rectangle — the correct primitive for a stem or bar. (Do
    NOT build round letters from rectangles; use glyphs_add_ellipse for bowls.)
    Returns JSON {ok}.
    """
    f = _font(); g = _get_glyph(f, params.name)
    x0, y0, x1, y1 = sorted([params.x0, params.x1])[0], sorted([params.y0, params.y1])[0], sorted([params.x0, params.x1])[1], sorted([params.y0, params.y1])[1]
    _add_path(_layer(g, f), [(x0, y0, "line"), (x1, y0, "line"), (x1, y1, "line"), (x0, y1, "line")], True)
    return _ok(f"Added rectangle to '{params.name}'.")


@mcp.tool(name="glyphs_add_ellipse", annotations={"title": "Add a bowl (modulated ellipse/ring)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def glyphs_add_ellipse(params: EllipseInput) -> str:
    """Add a real Bezier bowl with on-curve points at N/S/E/W and correct handles.
    With counter_rx/counter_ry it also punches a reversed inner counter so you get a
    modulated ring (a real 'o'), not a solid disk. Make the side radius heavier than
    the counter's horizontal inset to keep the bowl thickest at the sides.
    Returns JSON {ok}.
    """
    f = _font(); g = _get_glyph(f, params.name); lyr = _layer(g, f)
    _add_path(lyr, _ellipse_nodes(params.cx, params.cy, params.rx, params.ry, reverse=False), True)
    if params.counter_rx and params.counter_ry:
        _add_path(lyr, _ellipse_nodes(params.cx, params.cy, params.counter_rx, params.counter_ry, reverse=True), True)
    return _ok(f"Added {'ring' if params.counter_rx else 'bowl'} to '{params.name}'.")


@mcp.tool(name="glyphs_add_component", annotations={"title": "Add a component reference (reuse)", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def glyphs_add_component(params: ComponentInput) -> str:
    """Add a component that references another glyph (the reuse mechanism: the 'n'
    arch reused in 'm'/'h', the 'o' bowl reused in 'b d p q', accents on bases).
    Returns JSON {ok}.
    """
    f = _font(); g = _get_glyph(f, params.name)
    if f.glyphs[params.base] is None:
        return json.dumps({"ok": False, "error": f"Base glyph '{params.base}' does not exist yet."})
    comp = GSComponent(params.base)
    try:
        comp.position = (params.x, params.y)
    except Exception:
        comp.transform = (1, 0, 0, 1, params.x, params.y)
    _layer(g, f).components.append(comp)
    return _ok(f"Added component '{params.base}' to '{params.name}'.")


@mcp.tool(name="glyphs_get_glyph", annotations={"title": "Inspect a glyph", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_get_glyph(params: GlyphNameInput) -> str:
    """Return a glyph's unicode, width, contour/component counts and per-contour node
    counts on the active master. Returns JSON.
    """
    f = _font(); g = _get_glyph(f, params.name); lyr = _layer(g, f)
    return json.dumps({"ok": True, "name": g.name, "unicode": g.unicode, "width": lyr.width,
                       "contours": [len(p.nodes) for p in lyr.paths],
                       "components": [c.componentName for c in lyr.components]}, indent=2)


@mcp.tool(name="glyphs_delete_glyph", annotations={"title": "Delete a glyph", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False})
def glyphs_delete_glyph(params: GlyphNameInput) -> str:
    """Remove a glyph from the active font. Returns JSON {ok}."""
    f = _font(); _get_glyph(f, params.name)
    del f.glyphs[params.name]
    return _ok(f"Deleted glyph '{params.name}'.")


@mcp.tool(name="glyphs_clear_glyph", annotations={"title": "Clear a glyph's outlines", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False})
def glyphs_clear_glyph(params: GlyphNameInput) -> str:
    """Remove all contours and components from a glyph's active-master layer (keeps
    the glyph and its width). Useful before redrawing. Returns JSON {ok}.
    """
    f = _font(); g = _get_glyph(f, params.name); lyr = _layer(g, f)
    lyr.paths = []
    lyr.components = []
    return _ok(f"Cleared outlines of '{params.name}'.")


@mcp.tool(name="glyphs_set_kerning", annotations={"title": "Set a kerning pair", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False})
def glyphs_set_kerning(params: KerningInput) -> str:
    """Set a kerning value (font units) between two glyphs on the active master.
    Returns JSON {ok}.
    """
    f = _font(); m = _master(f)
    _get_glyph(f, params.left); _get_glyph(f, params.right)
    f.setKerningForPair(m.id, params.left, params.right, params.value)
    return _ok(f"Kerned {params.left}/{params.right} = {params.value}.")


@mcp.tool(name="glyphs_render_specimen", annotations={"title": "Compile + render a specimen PNG", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False})
def glyphs_render_specimen(params: RenderInput) -> str:
    """Save the font, compile it to a temp .ttf with fontmake, and render `text` to a
    PNG so you can SEE the shapes (the type-design feedback loop). Returns JSON with
    the PNG path — read it back to judge the result. Requires fontmake + Pillow.
    """
    from PIL import Image, ImageDraw, ImageFont
    f = _font()
    _save(f, _STATE["path"])
    base = os.path.splitext(_STATE["path"])[0]
    out = params.out_path or (base + "-specimen.png")
    with tempfile.TemporaryDirectory() as td:
        ttf = os.path.join(td, "tmp.ttf")
        proc = subprocess.run([sys.executable, "-m", "fontmake", "-g", _STATE["path"], "-o", "ttf",
                               "--output-path", ttf], capture_output=True, text=True)
        if proc.returncode != 0 or not os.path.exists(ttf):
            return json.dumps({"ok": False, "error": "fontmake failed", "stderr": proc.stderr[-1500:]})
        try:
            pil = ImageFont.truetype(ttf, params.size)
        except Exception as e:
            return json.dumps({"ok": False, "error": f"font load failed: {e}"})
        pad = int(params.size * 0.3)
        w = max(200, int(pil.getlength(params.text)) + 2 * pad)
        h = int(params.size * 1.6)
        img = Image.new("RGB", (w, h), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text((pad, int(params.size * 0.15)), params.text, font=pil, fill=(20, 20, 20))
        img.save(out)
    return json.dumps({"ok": True, "message": "Rendered specimen. Read the PNG to inspect the shapes.",
                       "png": out, "text": params.text, "size": params.size}, indent=2)


@mcp.tool(name="glyphs_open_in_mini", annotations={"title": "Open/refresh the font in Glyphs Mini", "readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True})
def glyphs_open_in_mini() -> str:
    """Save the font and open the .glyphs file in Glyphs Mini so you can view/edit it
    in the app. If it is already open, Mini needs a manual File > Revert to reload
    from disk (Mini has no scripting to force it). Returns JSON {ok, path}.
    """
    f = _font()
    _save(f, _STATE["path"])
    proc = subprocess.run(["open", "-a", "Glyphs Mini", _STATE["path"]], capture_output=True, text=True)
    if proc.returncode != 0:
        return json.dumps({"ok": False, "error": proc.stderr or "could not open Glyphs Mini",
                           "hint": "Open Glyphs Mini manually, or check it is installed."})
    return _ok(f"Opened {_STATE['path']} in Glyphs Mini. If it was already open, use File > Revert to reload.",
               path=_STATE["path"])


if __name__ == "__main__":
    mcp.run()
