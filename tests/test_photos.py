import base64

from frond.photos import STUB


async def test_get_photo_returns_one_image(mcp):
    result = await mcp.call_tool("get_photo", {})

    assert not result.is_error
    [image] = result.content
    assert (image.type, image.mime_type) == ("image", "image/jpeg")
    assert base64.b64decode(image.data) == STUB.read_bytes()
    assert result.structured_content is None  # a second copy there would reach Claude as text
