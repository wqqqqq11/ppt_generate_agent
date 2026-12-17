import hashlib
from functools import lru_cache
from pathlib import Path

from fontTools.ttLib import TTFont

from app.core.errors import AppError
from app.schemas.document import Doc


@lru_cache(maxsize=4)
def coverage(root: str, fingerprint: str) -> frozenset[int]:
    codepoints: set[int] = set()
    # WOFF uses standard zlib; no platform font discovery or proprietary font copies.
    for path in Path(root).glob("assets/noto-sans-sc-*.woff"):
        with TTFont(path) as font:
            codepoints.update(font.getBestCmap() or {})
    return frozenset(codepoints)


def font_manifest(root: Path) -> tuple[list[dict], str]:
    files = [
        {"file": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(root.glob("assets/*.woff*"))
    ]
    digest = hashlib.sha256("".join(f["sha256"] for f in files).encode()).hexdigest()
    return files, digest


def validate_glyphs(doc: Doc, root: Path, digest: str):
    supported = coverage(str(root), digest)
    if not supported:
        raise AppError(503, "font_missing", "构建产物中缺少课件字体")
    for page in doc.pages:
        for element in page.elements:
            text = ""
            if element.type == "text":
                text = "".join(run.text for block in element.blocks for run in block.runs)
            elif element.type == "table":
                text = "".join(element.columns) + "".join(v for row in element.rows for v in row)
            elif element.type == "shape":
                text = element.label
            missing = sorted({c for c in text if not c.isspace() and ord(c) not in supported})
            if missing:
                raise AppError(
                    422,
                    "missing_glyph",
                    "内容包含当前字体不支持的字符",
                    elementId=element.id,
                    characters=missing[:20],
                )
