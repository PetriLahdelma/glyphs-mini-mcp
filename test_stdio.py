import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    params = StdioServerParameters(command="./run-mcp.sh", args=[])
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            print(f"CONNECTED. {len(tools)} tools:")
            for t in tools[:6]:
                print("  -", t.name)
            # exercise one round-trip through the protocol
            res = await s.call_tool("glyphs_new_font", {"params": {
                "path": "/tmp/StdioTest.glyphs", "family_name": "Stdio", "upm": 1000,
                "ascender": 750, "descender": -250, "x_height": 500, "cap_height": 700}})
            txt = res.content[0].text
            print("call_tool glyphs_new_font ->", txt.splitlines()[1].strip())
            summ = await s.call_tool("glyphs_font_summary", {})
            print("summary ok:", '"ok": true' in summ.content[0].text)

asyncio.run(main())
