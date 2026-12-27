from pathlib import Path

from mcp.server.mcpserver import Image, MCPServer

from frond.locations import tool

# shortcut: one fixed picture, to see which Claude apps show images from a connector; replace with stored photos.
STUB = Path(__file__).parent / "stub.jpg"


def register(mcp: MCPServer) -> None:
    @tool(mcp)
    async def get_photo() -> Image:
        """Get a test photo, the same one every time. It is not one of the user's plants: describe only what you see
        in it, and say so if no image arrived."""
        return Image(path=STUB)
