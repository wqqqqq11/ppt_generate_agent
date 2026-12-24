import io
import json
import zipfile
from copy import deepcopy
from types import SimpleNamespace

import pytest
from lxml import etree as ET

from app.core.errors import AppError
from app.core.identifiers import digest
from app.core.storage import LocalStorage
from app.services.courseware import views
from app.services.pptx.package import NS
from app.services.pptx.transitions import browser_transition


def slide(transition=""):
    return ET.fromstring(f'<p:sld xmlns:p="{NS["p"]}" xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main"><p:cSld><p:spTree/></p:cSld>{transition}</p:sld>')


def presentation():
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{NS["ct"]}"><Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{NS["rel"]}"><Relationship Id="rIdOffice" Type="{NS["r"]}/officeDocument" Target="ppt/presentation.xml"/></Relationships>',
        "ppt/presentation.xml": f'<p:presentation xmlns:p="{NS["p"]}" xmlns:r="{NS["r"]}"><p:sldIdLst><p:sldId id="256" r:id="rIdSlide"/></p:sldIdLst><p:sldSz cx="12192000" cy="6858000"/></p:presentation>',
        "ppt/_rels/presentation.xml.rels": f'<Relationships xmlns="{NS["rel"]}"><Relationship Id="rIdSlide" Type="{NS["r"]}/slide" Target="slides/slide1.xml"/></Relationships>',
        "ppt/slides/slide1.xml": ET.tostring(slide('<p:transition p14:dur="1200"><p:push dir="r"/></p:transition>')),
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    return output.getvalue()


def test_native_duration_direction_and_slide_advance_are_read_without_mutation():
    root = slide('<p:transition p14:dur="1800" spd="slow" advClick="0" advTm="4000"><p:push dir="r"/></p:transition>')
    original = ET.tostring(root)
    result = browser_transition(root)
    assert (result.effect, result.direction, result.durationMs) == ("push", "right", 1800)
    assert result.advanceOnClick is False
    assert result.advanceAfterMs == 4000
    assert ET.tostring(root) == original


@pytest.mark.parametrize("effect,direction", [("push", "u"), ("wipe", "d"), ("cover", "l"), ("uncover", "r")])
def test_common_directional_effects_are_preserved(effect, direction):
    result = browser_transition(slide(f'<p:transition><p:{effect} dir="{direction}"/></p:transition>'))
    assert result.effect == effect
    assert result.approximated is False


def test_split_and_fade_parameters_remain_available_to_the_player():
    split = browser_transition(slide('<p:transition><p:split orient="vert" dir="out"/></p:transition>'))
    assert split.orientation == "vertical" and split.outward
    fade = browser_transition(slide('<p:transition><p:fade thruBlk="1"/></p:transition>'))
    assert fade.throughBlack
    assert browser_transition(slide()).effect == "none"


def test_modern_alternate_transition_uses_a_recorded_fallback():
    root = slide('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="p14"><p:transition p14:dur="900"><p14:morph/></p:transition></mc:Choice><mc:Fallback><p:transition><p:fade/></p:transition></mc:Fallback></mc:AlternateContent>')
    result = browser_transition(root)
    assert result.effect == "fade" and result.sourceEffect == "morph"
    assert result.approximated and result.durationMs == 900


def test_diagonal_effect_and_invalid_duration_have_safe_playback_defaults():
    result = browser_transition(slide('<p:transition p14:dur="bad" advTm="bad"><p:cover dir="rd"/></p:transition>'))
    assert result.effect == "fade" and result.approximated
    assert result.durationMs == 500 and result.advanceAfterMs is None


def test_existing_canvas_cache_is_upgraded_without_rendering_or_overwriting(monkeypatch, tmp_path):
    payload = presentation()
    sha = digest(payload)
    settings = SimpleNamespace(data_root=tmp_path)
    row = SimpleNamespace(pptx_sha256=sha)
    storage = LocalStorage(tmp_path)
    old = {"policy": views.PREVIOUS_POLICY, "sourceSha256": sha, "aspect": 16 / 9, "pages": [{"id": "256", "title": "原课件", "objects": [], "warnings": [], "backgroundKey": "data/native-previews/existing/page-1.png"}]}
    old_payload = json.dumps(old).encode()
    old_key = f"data/native-web/{sha}/{views.PREVIOUS_POLICY.replace('/', '-')}/view.json"
    storage.publish(old_key, old_payload)
    monkeypatch.setattr(views, "revision_bytes", lambda row, settings: payload)

    def no_render(*args, **kwargs):
        pytest.fail("An existing canvas must reuse its rendered background")

    monkeypatch.setattr(views, "render_native", no_render)
    result = views.web_view(row, settings)
    assert result["policy"] == views.POLICY
    assert result["pages"][0]["backgroundKey"] == old["pages"][0]["backgroundKey"]
    assert result["pages"][0]["transition"]["effect"] == "push"
    assert result["pages"][0]["transition"]["durationMs"] == 1200
    assert storage.path(old_key).read_bytes() == old_payload
    monkeypatch.setattr(views, "revision_bytes", no_render)
    assert views.web_view(row, settings) == result


def test_cache_page_mismatch_is_rejected_without_modifying_evidence():
    previous = {"pages": [{"id": "999"}]}
    before = deepcopy(previous)
    with pytest.raises(AppError) as failure:
        views._upgrade_view(previous, presentation(), None)
    assert failure.value.code == "web_view_changed"
    assert previous == before


def test_native_media_cues_keep_click_groups_delays_volume_and_stop():
    from app.services.pptx.browser_media import browser_media_playback

    root = slide('''<p:timing><p:tnLst><p:par><p:cTn id="1" nodeType="tmRoot"><p:childTnLst><p:seq><p:cTn id="2" nodeType="mainSeq"><p:childTnLst>
      <p:par><p:cTn id="3"><p:childTnLst><p:video><p:cMediaNode vol="80000"><p:cTn id="4" dur="5000"><p:stCondLst><p:cond delay="120"/></p:stCondLst></p:cTn><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cMediaNode></p:video></p:childTnLst></p:cTn></p:par>
      <p:par><p:cTn id="5"><p:childTnLst><p:cmd type="call" cmd="stop"><p:cBhvr><p:cTn id="6"/><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cBhvr></p:cmd></p:childTnLst></p:cTn></p:par>
    </p:childTnLst></p:cTn></p:seq></p:childTnLst></p:cTn></p:par></p:tnLst></p:timing>''')
    before = ET.tostring(root)
    plan = browser_media_playback(root, {"objectId": "2", "resources": []})
    assert [(cue.action, cue.step, cue.delayMs) for cue in plan.cues] == [("play", 1, 120), ("stop", 2, 0)]
    assert plan.volume == 0.8 and plan.endSeconds == 5
    assert ET.tostring(root) == before


def test_native_media_object_trigger_does_not_become_automatic_play():
    from app.services.pptx.browser_media import browser_media_playback

    root = slide('''<p:timing><p:tnLst><p:seq><p:cTn id="1" nodeType="interactiveSeq"><p:stCondLst><p:cond evt="onClick" delay="0"><p:tgtEl><p:spTgt spid="7"/></p:tgtEl></p:cond></p:stCondLst><p:childTnLst><p:cmd cmd="playFrom(1.5)"><p:cBhvr><p:cTn id="2"/><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cBhvr></p:cmd></p:childTnLst></p:cTn></p:seq></p:tnLst></p:timing>''')
    cue = browser_media_playback(root, {"objectId": "2", "resources": []}).cues[0]
    assert cue.triggerObjectId == "7" and cue.step is None and cue.fromSeconds == 1.5


def test_indefinite_media_placeholder_waits_for_native_command():
    from app.services.pptx.browser_media import browser_media_playback

    root = slide('''<p:timing><p:tnLst><p:video><p:cMediaNode><p:cTn id="1" dur="indefinite"><p:stCondLst><p:cond delay="indefinite"/></p:stCondLst></p:cTn><p:tgtEl><p:spTgt spid="2"/></p:tgtEl></p:cMediaNode></p:video></p:tnLst></p:timing>''')
    plan = browser_media_playback(root, {"objectId": "2", "resources": []})
    assert plan.cues == [] and plan.warnings


def test_native_media_trim_end_is_amount_removed_not_absolute_endpoint():
    from app.services.pptx.browser_media import browser_media_playback

    root = slide()
    tree = root.find(f"{{{NS['p']}}}cSld/{{{NS['p']}}}spTree")
    picture = ET.fromstring(f'<p:pic xmlns:p="{NS["p"]}" xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main"><p:nvPicPr><p:cNvPr id="2"/><p:cNvPicPr/><p:nvPr><p:extLst><p:ext uri="media"><p14:media><p14:trim st="1250.5" end="2500.25"/></p14:media></p:ext></p:extLst></p:nvPr></p:nvPicPr></p:pic>')
    tree.append(picture)
    plan = browser_media_playback(root, {"objectId": "2", "resources": []})
    assert plan.startSeconds == 1.2505 and plan.endTrimSeconds == 2.50025
    assert plan.endSeconds is None


def test_playable_media_is_scoped_to_revision_and_supports_byte_ranges(client, environment, monkeypatch):
    import app.native_api as api

    _, settings = environment
    payload = b"0123456789abcdefghijklmnopqrstuvwxyz"
    sha = digest(payload)
    key = f"data/native-web-media/{sha}.mp4"
    LocalStorage(settings.data_root).publish(key, payload)
    monkeypatch.setattr(api, "native_revision", lambda *args: (None, object(), object()))
    monkeypatch.setattr(api, "web_view", lambda *args: {"pages": [{"objects": [{"kind": "video", "mediaFileSha256": sha, "mediaFileKey": key, "mediaType": "video/mp4"}]}]})
    response = client.get(f"/api/native/decks/deck/revisions/1/playable/{sha}", headers={"Range": "bytes=4-11"})
    assert response.status_code == 206 and response.content == payload[4:12]
    assert response.headers["content-range"] == f"bytes 4-11/{len(payload)}"
    assert response.headers["content-type"] == "video/mp4"
    assert client.get("/api/native/decks/deck/revisions/1/playable/foreign-media").status_code == 404
