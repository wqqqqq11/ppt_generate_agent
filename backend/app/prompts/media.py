# 素材生成阶段：将本页素材需求拼成图片、视频或音频服务使用的描述与风格要求。
"""Image, video and audio generation prompt text."""

# 视频声音规则：按明确脚本分配角色台词；未安排说话时不自行生成对白或人声。
VIDEO_SPEECH_RULES = (
    "仅为脚本中明确标为口头对白或旁白的台词生成人声。"
    "每位具名说话人必须按指定语言、顺序和镜头时间，逐字说出分配给自己的台词。"
    "发音清晰，语速适合目标年龄；不同说话人的声线须可区分，并各自保持一致。"
    "说话声须与对应角色的口型和动作同步。"
    "不要读出说话人标记、时间标记或舞台说明。"
    "字幕和对话气泡属于画面文字，只有脚本明确将其列为口头台词时才读出。"
    "不得用字幕、手势、音效或背景音乐替代要求说出的台词。"
    "不得虚构、翻译、改写、遗漏或增加对白，不得生成无意义语言或含糊不清的人声。"
    "如果脚本没有明确安排口头台词，则不生成说话声或其他人声，只使用指定的环境声。"
)


# 图片描述：填入本页内容、合并后的素材风格、构图和教学用途，供图片生成服务使用。
def image_prompt(requirement, style):
    return (
        f"{requirement.content}\nStyle: {style}\nComposition: {requirement.composition}\nTeaching purpose: {requirement.purpose}"
    )


# 视频描述：填入本页内容、风格、构图和教学用途，并附加视频对白规则。
def video_prompt(requirement, style):
    return (
        f"{requirement.content}\nStyle: {style}\nComposition: {requirement.composition}"
        f"\nTeaching purpose: {requirement.purpose}\nSpeech and dialogue rules: {VIDEO_SPEECH_RULES}"
    )


# 自然朗读风格：结合本页声音要求准确朗读原文，控制语速、停顿和录音质量，避免演唱或加词。
def speech_style(requirement):
    return (
        "教学课件中的自然口语示范，按给定文本准确朗读，像教师示范一句话供学生听清，而不是音乐表演。"
        "语速舒缓但连续，按语义短暂停顿，不逐字拖长、不拉长元音、不按固定拍子顿读，不为凑时长添加重复或长空白。"
        f"\n本页声音要求：{requirement.style}"
        "\n按自然朗读执行，不演唱、不说唱、不吟诵，不将节奏或拍手要求转成半说半唱；"
        "只读给定原文，不自行加入串场口令、解释或额外内容。录音清晰干净，无伴奏、无哼唱、无人声铺底。"
    )


# 角色对白风格：结合本页声音要求区分角色声线、按轮次说出台词，不读角色标记或增加旁白。
def dialogue_style(requirement):
    return (
        "教学课件中的自然情境对白，按角色标记依次说出各自的准确台词，角色声音自然、稳定且可区分，角色标记不读出声。"
        "发音清晰，语速舒缓而连贯，轮次间自然停顿，不逐字拖长、不按拍子说话，不用夸张表演腔。"
        f"\n本页声音要求：{requirement.style}"
        "\n按自然对话执行，不演唱、不说唱、不吟诵，不半说半唱；不增加教师旁白、串场口令或脚本外台词。"
        "录音清晰干净，无伴奏、无哼唱、无人声铺底，不为凑时长拖音或重复。"
    )
