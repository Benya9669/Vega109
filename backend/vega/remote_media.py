"""Bounded artwork from network libraries."""
import io


def thumbnail(raw: bytes, size: int) -> bytes:
    from PIL import Image

    with Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as img:
        if max(img.size) > 4096:
            raise ValueError("Обложка слишком большая")
        img.thumbnail((size, size))
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=90)
        return out.getvalue()
