"""Image, video and audio generation prompt text."""

VIDEO_SPEECH_RULES = (
    "Generate speech only for lines explicitly scripted as spoken dialogue or narration. "
    "Each named speaker must say their assigned lines exactly, in the specified language, order and shot timing. "
    "Use clear pronunciation and an age-appropriate pace, with distinct, consistent voices for different speakers. "
    "Synchronize speech with the speaking character's mouth movement and actions. "
    "Do not read speaker labels, timestamps or stage directions. "
    "Captions and speech bubbles are visual text, not instructions to speak, unless explicitly scripted as spoken lines. "
    "Do not replace required speech with captions, gestures, sound effects or background music. "
    "Do not invent, translate, paraphrase, omit or add dialogue, or generate gibberish or indistinct vocalizations. "
    "If no spoken lines are explicitly scripted, generate no speech or vocalizations; use only the specified environmental sounds."
)


def image_prompt(requirement, style):
    return (
        f"{requirement.content}\nStyle: {style}\nComposition: {requirement.composition}\nTeaching purpose: {requirement.purpose}"
    )


def video_prompt(requirement, style):
    return (
        f"{requirement.content}\nStyle: {style}\nComposition: {requirement.composition}"
        f"\nTeaching purpose: {requirement.purpose}\nSpeech and dialogue rules: {VIDEO_SPEECH_RULES}"
    )


def speech_style(requirement):
    return (
        "教学课件中的自然口语示范，按给定文本准确朗读，像教师示范一句话供学生听清，而不是音乐表演。"
        "语速舒缓但连续，按语义短暂停顿，不逐字拖长、不拉长元音、不按固定拍子顿读，不为凑时长添加重复或长空白。"
        f"\n本页声音要求：{requirement.style}"
        "\n按自然朗读执行，不演唱、不说唱、不吟诵，不将节奏或拍手要求转成半说半唱；"
        "只读给定原文，不自行加入串场口令、解释或额外内容。录音清晰干净，无伴奏、无哼唱、无人声铺底。"
    )


def dialogue_style(requirement):
    return (
        "教学课件中的自然情境对白，按角色标记依次说出各自的准确台词，角色声音自然、稳定且可区分，角色标记不读出声。"
        "发音清晰，语速舒缓而连贯，轮次间自然停顿，不逐字拖长、不按拍子说话，不用夸张表演腔。"
        f"\n本页声音要求：{requirement.style}"
        "\n按自然对话执行，不演唱、不说唱、不吟诵，不半说半唱；不增加教师旁白、串场口令或脚本外台词。"
        "录音清晰干净，无伴奏、无哼唱、无人声铺底，不为凑时长拖音或重复。"
    )
