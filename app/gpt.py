"""
Fallback content for profile and compat report generation.

Used when AI generation fails or hits rate limits.
These fallbacks should still match Blink's product voice: sharp, specific, and usable.
"""


FALLBACK_PROFILES = {
    "en": {
        "love_persona": "The Quiet Spiral",
        "love_persona_sub": "You feel first. Admit it last.",
        "one_line": "You want certainty from people who confuse you.",
        "monologue": "If I ask directly... it gets real.",
        "description": (
            "You scan first, feel second. By the time other people notice something is off, you've already built a private case file.\n\n"
            "You want closeness, but only if it feels safe and non-humiliating. So you hold back, overread, and call it intuition."
        ),
        "love_letter": (
            "Hey,\n\n"
            "You call it caution, but it's really memory. You know how long the wrong person can stay in the body.\n\n"
            "You're not hard to love. You're hard to rush. There's a difference.\n\n"
            "— Blink"
        ),
        "soul_match_reason": "They calm your alarm system without boring your heart.",
        "strengths": [
            {"label": "Pattern Radar", "text": "You catch shifts early, but constant vigilance gets expensive."},
            {"label": "Selective Heart", "text": "You don't attach lightly, which makes your loyalty hit harder."},
            {"label": "Quiet Pull", "text": "People feel depth around you before they can explain it."},
        ],
        "blind_spots": [
            {"label": "Premature Exit", "text": "You leave emotionally before reality confirms the danger."},
            {"label": "Proof Addiction", "text": "Reassurance works for ten minutes, then the doubt reloads."},
            {"label": "Silent Tests", "text": "You want to be understood without exposing the full need."},
        ],
    },
    "ru": {
        "love_persona": "Тихая спираль",
        "love_persona_sub": "Ты чувствуешь первым. Признаёшь последним.",
        "one_line": "Ты ищешь ясность у тех, кто тебя путает.",
        "monologue": "Если спрошу прямо... всё станет настоящим.",
        "description": (
            "Ты не просто осторожный человек. Ты сканер. Пока другие только начинают сомневаться, у тебя уже собран внутренний досье-файл.\n\n"
            "Ты хочешь близости, но только если она не унизит. Поэтому перечитываешь сигналы и называешь это интуицией."
        ),
        "love_letter": (
            "Эй,\n\n"
            "Ты называешь это осторожностью, но это память. Ты слишком хорошо знаешь, как долго ошибка в выборе человека живёт в теле.\n\n"
            "Тебя не трудно любить. Тебя трудно торопить.\n\n"
            "— Blink"
        ),
        "soul_match_reason": "Они успокаивают твою тревогу, не гася твою глубину.",
        "strengths": [
            {"label": "Радар паттернов", "text": "Ты рано ловишь сдвиги, но постоянная настороженность истощает."},
            {"label": "Выборочноe сердце", "text": "Ты не привязываешься легко, поэтому твоя верность весит больше."},
            {"label": "Тихое притяжение", "text": "Люди чувствуют твою глубину раньше, чем понимают почему."},
        ],
        "blind_spots": [
            {"label": "Ранний выход", "text": "Ты уходишь внутри ещё до того, как опасность доказана."},
            {"label": "Жажда доказательств", "text": "Успокоение хватает ненадолго, потом тревога загружается снова."},
            {"label": "Молчаливые тесты", "text": "Ты хочешь быть понятым(ой), не показывая весь масштаб нужды."},
        ],
    },
    "zh": {
        "love_persona": "静默漩涡",
        "love_persona_sub": "你先心动，最后承认。",
        "one_line": "你总想从摇摆的人那里要确定感。",
        "monologue": "如果我先问清楚...就真的没退路了。",
        "description": (
            "你不是单纯敏感，你是雷达型选手。别人刚觉得哪里怪，你脑子里已经开完一轮案情分析会。\n\n"
            "你想靠近，但前提是不能显得狼狈。所以你会先收、先猜、先做预演。"
        ),
        "love_letter": (
            "嘿，\n\n"
            "你老爱把谨慎包装成眼光高。其实那是记忆留下来的后劲。你太清楚选错一个人，会在身体里卡多久。\n\n"
            "你不是难爱，你只是很难被敷衍地爱。\n\n"
            "— Blink"
        ),
        "soul_match_reason": "他们能让你放松警报，又不会让你觉得无聊。",
        "strengths": [
            {"label": "模式雷达", "text": "你很早就能察觉变化，但长期警戒也很耗神。"},
            {"label": "选择性认真", "text": "你不轻易投入，所以一旦投入就格外有分量。"},
            {"label": "安静吸力", "text": "别人会先感觉你很深，再慢慢知道为什么。"},
        ],
        "blind_spots": [
            {"label": "提前撤退", "text": "危险还没坐实，你已经先在心里离场了。"},
            {"label": "证明上瘾", "text": "安全感刚续命十分钟，怀疑又自动刷新。"},
            {"label": "无声测试", "text": "你想被懂，却不肯先把需求摊开。"},
        ],
    },
}

# Default fallback (English)
FALLBACK_PROFILE = FALLBACK_PROFILES["en"]


def get_fallback_profile(lang: str = "en") -> dict:
    """Get fallback profile content in the specified language."""
    return FALLBACK_PROFILES.get(lang, FALLBACK_PROFILES["en"]).copy()


FALLBACK_COMPAT = {
    "pairing_name": "Signal Lag",
    "core_energy": (
        "The attraction is real, but the timing is off. One person reaches faster, the other protects harder. "
        "You're triggering different panic buttons."
    ),
    "growth_edges": [
        {
            "title": "Timing",
            "trigger": "One of you wants clarity now. The other still needs space to feel safe.",
            "suggestion": "Name the pace difference before calling it rejection.",
        },
        {
            "title": "Static",
            "trigger": "Mixed signals get analyzed to death until both people feel misunderstood.",
            "suggestion": "Ask once, directly. Stop letting fear write the script.",
        },
        {
            "title": "Retreat",
            "trigger": "One pulls back to regulate. The other experiences it as emotional abandonment.",
            "suggestion": "Translate the pattern early or it becomes the relationship.",
        },
    ],
    "love_languages": {
        "person_a": "Shows love through consistency, restraint, and reading the room.",
        "person_b": "Shows love through intensity, urgency, and wanting emotional proof.",
        "match_note": "This can work, but only if difference stops getting mistaken for danger.",
    },
    "letter": (
        "To both of you:\n"
        "One of you softens through steadiness. The other through intensity. The connection is real, but the translation is bad.\n\n"
        "If you stop reading difference as danger, this can become something rare."
    ),
    "tags": ["push-pull", "intense", "challenging"],
}

FALLBACK_COMPAT_BY_LANG = {
    "en": FALLBACK_COMPAT,
    "zh": {
        "pairing_name": "信号延迟",
        "core_energy": "吸引力是真的，但节奏刚好错开了一点，于是关系很容易失真。一个人靠近得更快，另一个人防御得更早。没人想伤人，只是在互相触发对方最敏感的按钮。",
        "growth_edges": [
            {"title": "节奏", "trigger": "一个人现在就想要确定，另一个人还需要时间确认安全。", "suggestion": "先承认节奏不同，别马上定义成不爱。"},
            {"title": "杂讯", "trigger": "一点模糊信号就被反复脑补，最后两边都觉得自己没被懂。", "suggestion": "直接问一次，别让恐惧代写剧情。"},
            {"title": "后撤", "trigger": "一个人后退是为了自我调节，另一个人却直接感受到被抛下。", "suggestion": "早点翻译这个模式，不然它会接管整段关系。"},
        ],
        "love_languages": {
            "person_a": "表达爱更像稳定出现、克制靠近、先观察再交付。",
            "person_b": "表达爱更像情绪浓度、即时反应、需要被真实确认。",
            "match_note": "能成，但前提是别再把差异自动翻译成危险。",
        },
        "letter": "给你们两个人：\n一个人靠稳定让关系落地，另一个人靠热度让关系升温。连接是真的，只是翻译得不够好。\n\n如果你们别再把差异自动理解成危险，这段关系反而有机会变得很稀有。",
        "tags": ["拉扯型", "高张力", "挑战型"],
    },
    "ru": {
        "pairing_name": "Задержка сигнала",
        "core_energy": "Притяжение настоящее, но ритм между вами чуть-чуть не совпадает — и этого уже хватает для хаоса. Один тянется быстрее, другой раньше уходит в защиту. Никто не врёт. Вы просто нажимаете друг другу на тревожные кнопки.",
        "growth_edges": [
            {"title": "Темп", "trigger": "Один хочет ясности сейчас, другому ещё нужно почувствовать безопасность.", "suggestion": "Сначала признайте разницу темпа, а не называйте это равнодушием."},
            {"title": "Шум", "trigger": "Смешанные сигналы анализируются до смерти, и оба чувствуют себя непонятыми.", "suggestion": "Один прямой вопрос лучше страха, который пишет сценарий."},
            {"title": "Откат", "trigger": "Один отступает, чтобы успокоиться, другой чувствует почти брошенность.", "suggestion": "Переведите этот паттерн заранее, пока он не стал всей связью."},
        ],
        "love_languages": {
            "person_a": "Показывает любовь через стабильность, сдержанность и внимательное считывание атмосферы.",
            "person_b": "Показывает любовь через интенсивность, срочность и потребность в эмоциональном подтверждении.",
            "match_note": "Это может сработать, если перестать путать различия с угрозой.",
        },
        "letter": "Для вас двоих:\nОдин из вас заземляет связь стабильностью, другой разогревает её интенсивностью. Связь настоящая — просто перевод между вами пока плохой.\n\nЕсли перестать читать различия как угрозу, из этого может вырасти что-то редкое.",
        "tags": ["тяни-толкай", "интенсивные", "сложные"],
    },
}


def get_fallback_compat(lang: str = "en"):
    return FALLBACK_COMPAT_BY_LANG.get(lang, FALLBACK_COMPAT_BY_LANG["en"]).copy()
