import server as S
from server import (NewFontInput, MetricsInput, AddGlyphInput, EllipseInput, RectInput,
                    AddContourInput, Node, ComponentInput, SetWidthInput, GlyphNameInput, RenderInput, KerningInput)

P="/tmp/SmokeTest.glyphs"
print(S.glyphs_new_font(NewFontInput(path=P, family_name="Smoke", upm=1000, ascender=750, descender=-250, x_height=500, cap_height=700))[:120])
# o = modulated ring
S.glyphs_add_glyph(AddGlyphInput(name="o", width=560))
S.glyphs_add_ellipse(EllipseInput(name="o", cx=280, cy=250, rx=240, ry=260, counter_rx=148, counter_ry=186))
# n = two stems + an arch contour
S.glyphs_add_glyph(AddGlyphInput(name="n", width=600))
S.glyphs_add_rectangle(RectInput(name="n", x0=0, y0=0, x1=88, y1=500))
S.glyphs_add_rectangle(RectInput(name="n", x0=388, y0=0, x1=476, y1=300))
S.glyphs_add_contour(AddContourInput(name="n", nodes=[
    Node(x=0,y=300,type="line"),
    Node(x=0,y=430,type="offcurve"),Node(x=110,y=506,type="offcurve"),Node(x=238,y=506,type="curve"),
    Node(x=366,y=506,type="offcurve"),Node(x=476,y=430,type="offcurve"),Node(x=476,y=300,type="curve"),
    Node(x=388,y=300,type="line"),
    Node(x=388,y=396,type="offcurve"),Node(x=326,y=430,type="offcurve"),Node(x=238,y=430,type="curve"),
    Node(x=150,y=430,type="offcurve"),Node(x=88,y=396,type="offcurve"),Node(x=88,y=300,type="curve"),
], closed=True))
# H = rects
S.glyphs_add_glyph(AddGlyphInput(name="H", width=680))
for r in [(0,0,88,700),(410,0,498,700),(88,312,410,388)]:
    S.glyphs_add_rectangle(RectInput(name="H", x0=r[0],y0=r[1],x1=r[2],y1=r[3]))
# component reuse: 'nn' references n twice
S.glyphs_add_glyph(AddGlyphInput(name="nn", width=1200, unicode_hex="E000"))
S.glyphs_add_component(ComponentInput(name="nn", base="n", x=0, y=0))
print("comp:", S.glyphs_add_component(ComponentInput(name="nn", base="n", x=600, y=0))[:80])
# kerning
try: print("kern:", S.glyphs_set_kerning(KerningInput(left="n", right="o", value=-20))[:60])
except Exception as e: print("kern FAILED:", e)
print(S.glyphs_get_glyph(GlyphNameInput(name="o")))
print(S.glyphs_save_font()[:80])
print("RENDER:", S.glyphs_render_specimen(RenderInput(text="Hono nn", size=140)))
# registered tools
import asyncio
tools = asyncio.get_event_loop().run_until_complete(S.mcp.list_tools())
print("TOOLS:", [t.name for t in tools])
