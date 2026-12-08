"""鱼主与鱼的性别及代词适配：纯标准库单次扫描替换模块。

设计要点：
1. 源码内部统一沿用基准约定：「她」= 鱼，「他」/「鱼主」= 鱼主。
2. 全部替换采用单次正则扫描（simultaneous replacement），彻底避免
   「男鱼 × 女鱼主」或自定义称呼含「他 / 她」（如「她哥」「吉他手」）时的二次覆盖。
3. 精确保护常见非指代合成词（其他/他们/她们/他人/吉他/利他/排他等），
   且调用方仅对插件文案模板调用，绝不篡改用户聊天原文与自定义人设。
"""

from __future__ import annotations

import re
from typing import Any

VALID_GENDERS: tuple[str, ...] = ("female", "male", "neutral")

GENDER_PRONOUN: dict[str, str] = {
    "female": "她",
    "male": "他",
    "neutral": "TA",
}

GENDER_LABEL: dict[str, str] = {
    "female": "女",
    "male": "男",
    "neutral": "不指定",
}

GENDER_SYMBOL: dict[str, str] = {
    "female": "♀",
    "male": "♂",
    "neutral": "✦",
}

# 单次同时匹配基准文本中的指代词：
# - 跳过「其他/吉他/利他/排他/无他/马耳他/维他命/维他奶」「他们/他人/他妈/他乡/他国/他处/他日/他年/他杀/他山/他俩/他方」
# - 跳过「她们/她俩」
_PRONOUN_RE = re.compile(
    r"(?<!其)(?<!吉)(?<!利)(?<!排)(?<!无)(?<!马耳)他(?!们|人|妈|乡|国|处|日|年|杀|山|俩|方|(?<=维他)(?:命|奶))|她(?!们|俩)"
)

# 同单次扫描里一并匹配基准「鱼主」与「他 / 她」，确保自定义称呼含「他 / 她」也绝不被二次覆盖
_PRONOUN_AND_OWNER_RE = re.compile(
    r"鱼主|(?<!其)(?<!吉)(?<!利)(?<!排)(?<!无)(?<!马耳)他(?!们|人|妈|乡|国|处|日|年|杀|山|俩|方|(?<=维他)(?:命|奶))|她(?!们|俩)"
)

# 称呼清洗：控制字符与零宽/方向控制字符、提示词/Markdown 结构字符、外层引号、有效字符校验
_CTRL_AND_INVIS_RE = re.compile(
    r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]+"
)
_CALL_STRUCT_RE = re.compile(r"[#`<>{}\[\]]+")
_CALL_EDGE_QUOTES: str = " \t\r\n\"'“”‘’「」『』"
_CALL_EFF_RE = re.compile(r"[\s\W_]+")

# 会与提示词视角（你=鱼，我=鱼在时间线中的自称）严重撞车的裸称呼
_OWNER_CALL_FORBIDDEN: frozenset[str] = frozenset({
    "我", "你", "妳", "您", "我们", "你们", "自己",
})


def sanitize_call_name(raw: Any, max_len: int = 12) -> str:
    """清洗自定义称呼：去控制/不可见字符与提示词结构字符、剥离外层引号、折叠空白、拒纯标点、截断至 max_len。"""
    if not isinstance(raw, str):
        return ""
    try:
        cap = int(max_len)
    except (TypeError, ValueError):
        cap = 12
    if cap <= 0:
        return ""
    s = _CTRL_AND_INVIS_RE.sub("", raw)
    s = _CALL_STRUCT_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip(_CALL_EDGE_QUOTES)
    if len(s) > cap:
        s = s[:cap].strip(_CALL_EDGE_QUOTES)
    if not s or not _CALL_EFF_RE.sub("", s):
        return ""
    return s


def normalize_owner_call(raw: Any, max_len: int = 12) -> str:
    """规范化「她对你的称呼」：清洗后排除会与提示词/时间线视角撞车的裸人称（我/你/您/我们/你们/自己）。"""
    clean = sanitize_call_name(raw, max_len=max_len)
    if not clean or clean in _OWNER_CALL_FORBIDDEN:
        return ""
    return clean


def norm_gender(raw: Any, default: str = "female") -> str:
    """规范化性别配置值为 female / male / neutral。"""
    s = str(raw or "").strip().lower()
    if s in ("female", "f", "girl", "woman", "女", "女性", "她"):
        return "female"
    if s in ("male", "m", "boy", "man", "男", "男性", "他"):
        return "male"
    if s in ("neutral", "n", "none", "other", "ta", "中性", "不指定", "保密"):
        return "neutral"
    return default if default in VALID_GENDERS else "female"


def pronoun_of(gender: Any, default: str = "female") -> str:
    """性别 → 中文人称代词（她 / 他 / TA）。"""
    g = norm_gender(gender, default=default)
    return GENDER_PRONOUN[g]


def identity_info(
    fish_gender: Any = "female",
    owner_gender: Any = "male",
    *,
    fish_call: Any = "",
    owner_call: Any = "",
) -> dict[str, str]:
    """生成给 WebUI 与日志使用的标准化性别与称呼身份快照。"""
    fg = norm_gender(fish_gender, default="female")
    og = norm_gender(owner_gender, default="male")
    return {
        "fish_gender": fg,
        "owner_gender": og,
        "fish_pronoun": GENDER_PRONOUN[fg],
        "owner_pronoun": GENDER_PRONOUN[og],
        "fish_label": GENDER_LABEL[fg],
        "owner_label": GENDER_LABEL[og],
        "fish_symbol": GENDER_SYMBOL[fg],
        "owner_symbol": GENDER_SYMBOL[og],
        "fish_call": sanitize_call_name(fish_call),
        "owner_call": normalize_owner_call(owner_call),
    }


def _swap_pronouns(
    text: str,
    *,
    he_to: str,
    she_to: str,
    owner_word_to: str | None = None,
) -> str:
    s = str(text or "")
    if not s:
        return s
    replace_owner = owner_word_to is not None and owner_word_to != "鱼主"
    if he_to == "他" and she_to == "她" and not replace_owner:
        return s

    if owner_word_to is not None:
        def _repl_with_owner(m: re.Match) -> str:
            tok = m.group(0)
            if tok == "鱼主":
                return owner_word_to
            return he_to if tok == "他" else she_to

        return _PRONOUN_AND_OWNER_RE.sub(_repl_with_owner, s)

    def _repl(m: re.Match) -> str:
        tok = m.group(0)
        return he_to if tok == "他" else she_to

    return _PRONOUN_RE.sub(_repl, s)


def adapt_prompt(
    text: str,
    *,
    fish_gender: Any = "female",
    owner_gender: Any = "male",
    owner_call: Any = "",
    replace_owner_word: bool = True,
) -> str:
    """适配面向 LLM 提示词的文本（单次扫描：她=鱼，他/鱼主=自定义称呼或鱼主代词）。"""
    fish_p = pronoun_of(fish_gender, default="female")
    owner_p = pronoun_of(owner_gender, default="male")
    call = normalize_owner_call(owner_call)
    owner_ref = call or owner_p
    return _swap_pronouns(
        text,
        he_to=owner_ref,
        she_to=fish_p,
        owner_word_to=owner_ref if replace_owner_word else None,
    )


def adapt_user_text(
    text: str,
    *,
    fish_gender: Any = "female",
    owner_gender: Any = "male",
    owner_call: Any = "",
    replace_owner_word: bool = False,
) -> str:
    """适配面向用户的命令与帮助文案：默认保留「鱼主」字段名（如 鱼主生日），只替换代词。"""
    return adapt_prompt(
        text,
        fish_gender=fish_gender,
        owner_gender=owner_gender,
        owner_call=owner_call,
        replace_owner_word=replace_owner_word,
    )


def adapt_ui_text(
    text: str,
    *,
    fish_gender: Any = "female",
) -> str:
    """适配面向 WebUI 面板的展示文本（单次同时将基准「他→你」「她→鱼代词」）。

    这样即便设置为男鱼（她→他），「夸她一句」会变成「夸他一句」而不会
    再被二次替换成「夸你一句」，「想让他夸一句」则变成「想让你夸一句」。
    """
    fish_p = pronoun_of(fish_gender, default="female")
    return _swap_pronouns(text, he_to="你", she_to=fish_p)


def adapt_partner_text(
    text: str,
    *,
    fish_gender: Any = "female",
    partner: str = "对方",
    owner_word_to: str = "眼前这个人",
) -> str:
    """适配群聊非鱼主对象文本：单次同时把「鱼主→眼前这个人」「他→对方」「她→鱼代词」，保护合成词且绝不二次替换。"""
    fish_p = pronoun_of(fish_gender, default="female")
    return _swap_pronouns(
        text,
        he_to=str(partner or "对方"),
        she_to=fish_p,
        owner_word_to=str(owner_word_to or "眼前这个人"),
    )
