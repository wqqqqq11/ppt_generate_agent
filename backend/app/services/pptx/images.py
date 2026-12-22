"""Prepare derived teaching images without changing managed source assets."""

import io
import math

from PIL import Image, ImageChops, ImageOps

from app.core.errors import AppError

EMU_PER_INCH = 914400
IMAGE_POLICY = "content-fit-canvas/1"


def image_canvas(payload, frame, fit, *, trim=True, inset_ratio=.025):
    if not frame or frame["w"] <= 0 or frame["h"] <= 0:
        raise AppError(422, "native_picture_geometry", "教材图片区域尺寸无效")
    try:
        with Image.open(io.BytesIO(payload)) as source:
            if source.width * source.height > 24_000_000:
                raise AppError(422, "native_asset_size", "教材图片像素超过上限")
            image = ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise AppError(422, "native_asset_invalid", "教材图片无法解码", errorType=type(error).__name__) from error
    original_size = image.size
    # Only remove near-white/transparent OUTER margins. Interior whitespace,
    # captions and every non-background mark remain within the bounding box.
    bounds = (0, 0, image.width, image.height)
    if trim:
        red, green, blue, alpha = image.split()
        darkest = ImageChops.darker(ImageChops.darker(red, green), blue)
        ink = darkest.point(lambda value: 255 if value < 248 else 0)
        ink = ImageChops.multiply(ink, alpha.point(lambda value: 255 if value > 16 else 0))
        content = ink.getbbox()
        if content is None:
            raise AppError(422, "native_image_empty", "检索到的教材图片没有可识别的有效内容，请重新选择图片")
        left, top, right, bottom = content
        padding_x, padding_y = max(2, math.ceil((right - left) * .02)), max(2, math.ceil((bottom - top) * .02))
        candidate = (max(0, left - padding_x), max(0, top - padding_y), min(image.width, right + padding_x), min(image.height, bottom + padding_y))
        if (candidate[2] - candidate[0]) * (candidate[3] - candidate[1]) < image.width * image.height * .92:
            bounds = candidate
    image = image.crop(bounds)
    longest = min(2400, max(1200, math.ceil(max(frame["w"], frame["h"]) / EMU_PER_INCH * 180)))
    width = max(1, round(longest * frame["w"] / max(frame["w"], frame["h"])))
    height = max(1, round(longest * frame["h"] / max(frame["w"], frame["h"])))
    # The PNG and native object have the same aspect ratio. Both office and
    # preview renderers only need a plain stretch, with no fillRect insets.
    canvas = Image.new("RGBA", (width, height), (255, 255, 255, 0))
    if fit == "cover":
        fitted = ImageOps.fit(image, (width, height), method=Image.Resampling.LANCZOS)
        display = (0, 0, width, height)
    else:
        inset = max(1, round(min(width, height) * inset_ratio)) if inset_ratio > 0 else 0
        available = (max(1, width - 2 * inset), max(1, height - 2 * inset))
        scale = min(available[0] / image.width, available[1] / image.height)
        fitted = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.Resampling.LANCZOS)
        x, y = (width - fitted.width) // 2, (height - fitted.height) // 2
        display = (x, y, x + fitted.width, y + fitted.height)
    canvas.alpha_composite(fitted, (display[0], display[1]))
    buffer = io.BytesIO()
    canvas.save(buffer, "PNG")
    displayed_width_inches = frame["w"] / EMU_PER_INCH * fitted.width / width
    effective_dpi = round(image.width / max(displayed_width_inches, .001), 1)
    return buffer.getvalue(), {
        "policy": IMAGE_POLICY, "sourcePixelSize": list(original_size), "contentBoundsPx": list(bounds),
        "canvasPixelSize": [width, height], "displayBoundsPx": list(display), "imageFit": fit,
        "effectiveDpi": effective_dpi, "resolution": "low" if effective_dpi < 90 else "adequate",
    }
