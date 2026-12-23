import io
import zipfile
from types import SimpleNamespace

import pytest
from lxml import etree as ET
from PIL import Image

from app.core.errors import AppError
from app.services.pptx.mutations import write_bound_picture
from app.services.pptx.package import NS, Package, encoded, first, objects


def image_bytes(color):
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, "PNG")
    return buffer.getvalue()


def native_package(shared=None, padding_size=0):
    p, a, r, rel = (NS[key] for key in ("p", "a", "r", "rel"))

    def picture(object_id, rid, name):
        return f'<p:pic><p:nvPicPr><p:cNvPr id="{object_id}" name="{name}"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="914400" cy="914400"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'

    def slide(content, background=""):
        return f'<p:sld xmlns:p="{p}" xmlns:a="{a}" xmlns:r="{r}"><p:cSld>{background}<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>{content}</p:spTree></p:cSld><p:transition><p:fade/></p:transition></p:sld>'

    slide_ids = '<p:sldId id="256" r:id="rIdSlide1"/>'
    slide_rels = f'<Relationship Id="rIdSlide1" Type="{r}/slide" Target="slides/slide1.xml"/>'
    second_picture = picture(3, "rIdOld", "固定_装饰") if shared == "same-slide" else ""
    background = '<p:bg><p:bgPr><a:blipFill><a:blip r:embed="rIdOld"/><a:stretch><a:fillRect/></a:stretch></a:blipFill></p:bgPr></p:bg>' if shared == "background" else ""
    parts = {
        "_rels/.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOffice" Type="{r}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "ppt/slides/slide1.xml": slide(picture(2, "rIdOld", "替换图片_主图") + second_picture, background),
        "ppt/slides/_rels/slide1.xml.rels": f'<Relationships xmlns="{rel}"><Relationship Id="rIdOld" Type="{r}/image" Target="../media/original.png"/></Relationships>',
        "ppt/media/original.png": image_bytes("red"),
    }
    overrides = '<Override PartName="/ppt/slides/slide1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
    if shared == "other-slide":
        slide_ids += '<p:sldId id="257" r:id="rIdSlide2"/>'
        slide_rels += f'<Relationship Id="rIdSlide2" Type="{r}/slide" Target="slides/slide2.xml"/>'
        parts["ppt/slides/slide2.xml"] = slide(picture(2, "rIdShared", "固定_页背景"))
        parts["ppt/slides/_rels/slide2.xml.rels"] = f'<Relationships xmlns="{rel}"><Relationship Id="rIdShared" Type="{r}/image" Target="../media/original.png"/></Relationships>'
        overrides += '<Override PartName="/ppt/slides/slide2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
    parts["ppt/presentation.xml"] = f'<p:presentation xmlns:p="{p}" xmlns:r="{r}"><p:sldIdLst>{slide_ids}</p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>'
    parts["ppt/_rels/presentation.xml.rels"] = f'<Relationships xmlns="{rel}">{slide_rels}</Relationships>'
    parts["[Content_Types].xml"] = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>' + overrides + '</Types>'
    if padding_size:
        parts["padding.bin"] = b"x" * padding_size
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def test_package_ignores_all_former_file_byte_limits():
    payload = native_package(padding_size=4096)
    legacy_settings = SimpleNamespace(template_max_bytes=1, native_pptx_max_bytes=1, pptx_max_unpacked_bytes=1)
    package = Package(payload, legacy_settings)
    assert package.parts["padding.bin"] == b"x" * 4096
    assert Package(package.bytes(), legacy_settings).parts["padding.bin"] == b"x" * 4096


def test_empty_file_is_still_rejected_without_size_settings():
    with pytest.raises(AppError) as caught:
        Package(b"", SimpleNamespace())
    assert caught.value.code == "pptx_empty"


@pytest.mark.parametrize("shared", [None, "same-slide", "background", "other-slide"])
def test_picture_replacement_prunes_only_unreferenced_original_media(shared):
    package = Package(native_package(shared), SimpleNamespace())
    _, _, part, root = package.slides()[0]
    old_transition = ET.tostring(first(root, "./p:transition"), method="c14n")
    fixed = objects(root).get("3")
    fixed_before = ET.tostring(fixed, method="c14n") if fixed is not None else None
    shape = objects(root)["2"]
    replacement = image_bytes("blue")
    record = write_bound_picture(package, part, shape, "replace-image", replacement)
    package.parts[part] = encoded(root)
    result = Package(package.bytes(prune=True), SimpleNamespace())
    assert result.parts[record["mediaPart"]] == replacement
    assert ("ppt/media/original.png" in result.parts) == (shared is not None)
    relationship_ids = {item.get("Id") for item in result.relationships(part)}
    assert ("rIdOld" in relationship_ids) == (shared in {"same-slide", "background"})
    result_root = result.slides()[0][3]
    assert first(objects(result_root)["2"], "./p:nvPicPr/p:cNvPr").get("name") == "替换图片_主图"
    assert ET.tostring(first(result_root, "./p:transition"), method="c14n") == old_transition
    if fixed_before is not None:
        assert ET.tostring(objects(result_root)["3"], method="c14n") == fixed_before
