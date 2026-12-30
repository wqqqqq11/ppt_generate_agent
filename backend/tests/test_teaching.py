import pytest
from pydantic import ValidationError

from app.schemas.generation import LearningVisual, PageTeachingPlan, PlannedMedia


def test_visual_cannot_mix_retrieved_and_material_sources():
    with pytest.raises(ValidationError):
        LearningVisual(subject="cat", assetKey="retrieved-cat", imageBlockId="classroom-cat")


def media_requirement(kind="image", **changes):
    data = {"kind": kind, "slotId": "slot_2", "objectId": "2", "sourceIndex": 0, "purpose": "观察教学场景", "content": "小猫在花园里追逐蝴蝶", "style": "低饱和度儿童绘本插画"}
    if kind == "video":
        data["targetDurationSeconds"] = 8
    elif kind == "audio":
        data.update(audioMode="music", targetDurationSeconds=30, content="课堂活动的轻快背景音乐", style="轻快木琴，90 BPM，无人声")
    return PlannedMedia.model_validate({**data, **changes})


@pytest.mark.parametrize("kind,changes", [("image", {"targetDurationSeconds": 5}), ("video", {"targetDurationSeconds": 20}), ("audio", {"audioMode": "speech"}), ("audio", {"audioMode": "dialogue"}), ("audio", {"audioMode": "song"})])
def test_media_requirements_reject_wrong_duration_or_missing_vocal_text(kind, changes):
    with pytest.raises(ValidationError):
        media_requirement(kind, **changes)


def test_music_song_and_video_requirements_have_distinct_content():
    assert media_requirement().targetDurationSeconds is None
    assert media_requirement("video", soundscape="鸟鸣和微风").targetDurationSeconds == 8
    song = media_requirement("audio", audioMode="song", lyrics="[Verse]\nHello, my friend!", style="儿童歌曲，钢琴伴奏，清晰女声")
    assert song.lyrics and song.audioMode == "song"


@pytest.mark.parametrize("mode,text", [("speech", "This is my family."), ("dialogue", "[Girl] Who is she?\n[Boy] She is my sister.")])
def test_spoken_audio_keeps_exact_text_and_accepts_reading_purpose(mode, text):
    audio = media_requirement("audio", audioMode=mode, lyrics=text, purpose="TTS 朗读录音或对白录音", content="按文本自然说话", style="适合三年级，慢速清晰英语，无演唱")
    assert audio.audioMode == mode
    assert audio.lyrics == text


def test_empty_media_field_preserves_legacy_teaching_serialization():
    legacy = {"mainTask": "观察课堂场景", "taskType": "observe", "firstDisplay": {"prompt": "Look.", "content": [], "support": ""}, "answerReveal": False, "answerPlan": [], "contentKind": "text", "materials": [], "labelVisibility": "initial"}
    assert PageTeachingPlan.model_validate(legacy).model_dump(mode="json") == legacy
