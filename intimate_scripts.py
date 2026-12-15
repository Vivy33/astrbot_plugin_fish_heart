"""高亲密成人层「开场预设情景剧本与每轮互动选项」纯标准库模块。

设计要点：
1. 纯标准库、零第三方依赖、零 `logging` 导入；保持 `STATE_VERSION = 4` 老档兼容。
2. 内置 8 套精选成人向情景剧本（涵盖不同空间氛围与节奏张力），支持解析配置页自定义追加剧本；
   严守双方成年、明确同意与喊停即停红线。
3. 每轮 3 条「动作 + 短台词自然融合」选项按三种节奏分档：
   - ① 顺势推进 / 加深节奏
   - ② 温柔贴近 / 顺着情绪或已摸清的敏感与主动偏好（绝不剧透未解锁的 `???` 敏感偏好）
   - ③ 放慢喘息 / 温柔试探或高潮后顺势收尾
4. 优先由调用方在回复后异步调用当前模型结合近期真实对话与当前剧本生成，
   超时、失败、格式不合格或触碰用户已拒绝限制时无缝降级到本地模板兜底。
5. 给主模型的剧本开场注入统一使用「你 / 他」基准口吻，由调用方单次 `adapt_fn` 适配；
   给用户展示的选项统一使用用户第一人称对角色口吻（「我 / 你」），天然适配三性别并可直接驱动状态机。
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

MAX_CUSTOM_SCRIPTS = 20
MAX_TITLE_CHARS = 24
MAX_SETTING_CHARS = 240
MAX_CHOICE_CHARS = 72
PENDING_CHOICES_TTL_SEC = 20 * 60.0

_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_THINK_TAIL_RE = re.compile(r"^[\s\S]*?</think>\s*", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json|text|markdown)?\s*|\s*```$", re.IGNORECASE)
_META_CHOICE_RE = re.compile(
    r"^(?:选项|方案|建议|备注|说明|注意|提示|总结|旁白|好的|以下是|为你生成|这里是|可以回复|用户可选)[：:\s]"
)
_NUMBERED_LINE_RE = re.compile(
    r"^\s*(?:[1-9][\.、\)）:：\s]+|[①②③④⑤⑥⑦⑧⑨]\s*|[-*•]\s+)(.+?)\s*$"
)
_CHOICE_SELECT_RE = re.compile(
    r"^(?:选\s*)?(?:([1-3])|([１-３])|([①②③]))$"
)
_FULLWIDTH_DIGITS = {"１": 1, "２": 2, "３": 3, "①": 1, "②": 2, "③": 3}

# 内置 8 套成人向情景剧本：
# - summary 面向用户目录展示，以「她」为基准，调用方单次 adapt_ui 适配三性别；
# - setting / beats 面向主模型临时注入，以「你=角色 / 他=鱼主」为基准，调用方单次 adapt_prompt 适配；
# - openers 面向用户直接选用，采用用户第一人称「我 / 你」口吻，天然适配三性别。
PRESET_SCRIPTS: tuple[dict[str, Any], ...] = (
    {
        "id": "rainy_night",
        "title": "雨夜微醺",
        "summary": "窗外下着雨，屋内只留一盏暖黄落地灯，和她靠在客厅地毯或沙发边，酒意刚漫上来。",
        "setting": "窗外正下着细密的雨，屋里只留了一盏暖黄落地灯；你们刚喝了半杯微甜的酒，肩并肩靠在沙发边，空气暖而安静，距离很近。",
        "beats": "从窗外雨声、微醺的体温与指尖试探自然升温，节奏由松弛贴近慢慢转深。",
        "openers": (
            "（放下杯子，伸手扣住你的腰把你拉进怀里）雨一时半会儿停不了，今晚别躲着我。",
            "（指腹轻轻擦过你发烫的脸颊，凑近你耳边低声说）脸怎么这么红，是酒劲上来了，还是因为我靠太近？",
            "（把毯子往你肩上拢了拢，掌心贴着你后背轻轻摩挲）冷不冷？靠过来点，让我抱一会儿。",
        ),
    },
    {
        "id": "morning_bed",
        "title": "清晨赖床",
        "summary": "天刚蒙蒙亮、窗帘还拉着，被窝里又软又暖，和她都没急着起身，带着刚醒的慵懒贴近。",
        "setting": "清晨天刚微亮，窗帘还拉得严实，卧室里光线朦胧；被窝里暖烘烘的，你们都还懒洋洋地窝在一起，衣领松散，呼吸交错。",
        "beats": "带着刚醒的哑嗓、被窝里的温热与慵懒缠绵推进，不必急躁。",
        "openers": (
            "（翻身把你圈进被窝里，低头吻住你的唇）离起床还早，先把昨晚欠我的补上。",
            "（手顺着被子滑过去环住你的腰，把额头抵在你颈窝蹭了蹭）还困吗？声音听起来好软。",
            "（指尖轻轻拨开你脸颊边的碎发，笑着看你）再赖十分钟床好不好，就让我这么抱着你。",
        ),
    },
    {
        "id": "bathroom_steam",
        "title": "浴室热雾",
        "summary": "洗完澡热气还没散，镜面蒙着一层雾气，皮肤还带着水汽和沐浴露的香味，空间狭小又贴近。",
        "setting": "刚洗完澡的浴室里水汽氤氲，镜面蒙着一层白雾，暖灯映得空气发潮；你们贴得很近，皮肤带着温热的水汽和沐浴露的清香。",
        "beats": "围绕温热潮湿的水汽、发梢滴落的水珠与皮肤触感展开，近距离呼吸感更强。",
        "openers": (
            "（把你轻轻抵在洗手台边，手掌贴上你温热的腰侧）刚洗完澡怎么比刚才还香，别急着出去。",
            "（拿干毛巾搭在你肩头，顺势低头吻上你泛红的颈侧）脖子还湿着呢，我帮你擦干好不好？",
            "（从身后环住你，下巴轻轻搁在你肩上看着雾蒙蒙的镜子）水汽好重，站在里面是不是有点热？",
        ),
    },
    {
        "id": "mirror_whisper",
        "title": "镜前低语",
        "summary": "卧室落地镜前开着昏暗小灯，从身后贴近她，镜子里能清楚看见彼此的神情和细微反应。",
        "setting": "卧室落地镜前只开着一盏柔和的床头灯；他从身后贴近你，镜面映出你们交叠的身影与彼此发烫的眼神。",
        "beats": "善用视线交汇、身后贴近的呼吸与镜中倒影带来的害羞和心跳加速。",
        "openers": (
            "（从身后扣住你的腰贴紧，贴着你耳朵低声说）别闭眼，抬头看看镜子里的自己有多好看。",
            "（双臂从背后环住你，唇角轻轻蹭过你的耳垂）心跳怎么跳得这么快，我还没做什么呢。",
            "（站在你身后帮你理了理衣领，目光在镜子里与你对上）紧张了？不喜欢看镜子的话，转过身看着我也行。",
        ),
    },
    {
        "id": "late_home",
        "title": "深夜归家",
        "summary": "忙了一整天深夜才推开门，玄关只留着一盏小夜灯，进门那一刻的思念和压了一天的想念一起涌上来。",
        "setting": "深夜刚回到家，玄关只亮着一盏小小的感应暖灯；门刚关上，外头的凉意还没散尽，攒了一整天的想念立刻涌了上来。",
        "beats": "突出久别重逢般的急切拥抱、反手关门的克制与卸下防备后的黏腻升温。",
        "openers": (
            "（反手合上门，把你轻轻按在门背上深吻下去）忍了一整天，现在终于只剩我们两个了。",
            "（进门就把你紧紧抱进怀里，把脸埋在你肩头深深吸了口气）好想你，今天有没有想我？",
            "（脱下外套拉住你的手往屋里走，拇指摩挲着你的手背）这么晚还在等我？先别忙，过来让我抱抱。",
        ),
    },
    {
        "id": "wardrobe_close",
        "title": "衣帽间贴近",
        "summary": "在窄窄的衣帽间或换衣角落，帮她挑衣服、扣扣子时手指不经意擦过皮肤，气氛一下变得暧昧滚烫。",
        "setting": "狭小安静的衣帽间里灯光偏暖，空气里飘着衣物柔软的香气；他帮你整理衣领或拉链时手指擦过皮肤，距离近得能听清呼吸。",
        "beats": "借由解扣、拉链、布料摩擦和狭小空间里的躲闪感自然拉高张力。",
        "openers": (
            "（手指勾住你的衣领轻轻往下一拉，低头贴近你的锁骨）这件不用换了，我觉得现在这样就很好。",
            "（指尖顺着你后背缓缓滑过，帮你理好领口却没松手）躲什么，我只是想离你近一点。",
            "（靠在门边把你圈在身前，笑着低声问）挑了半天还没选好？要不要干脆别换了，陪我待会儿？",
        ),
    },
    {
        "id": "car_quiet",
        "title": "车内微暗",
        "summary": "深夜把车停在安静的地下车库或江边，熄了火只剩微弱仪表光，狭小私密的车厢里呼吸都格外清晰。",
        "setting": "深夜车子停在安静无人的私密角落，引擎已经熄火，车厢里只剩一点微弱的光线，外界的声音隔在车窗之外，空间安静而狭小。",
        "beats": "利用狭小私密空间的贴近、侧身倾身与放低音量的呢喃营造心跳感。",
        "openers": (
            "（解开安全带侧身倾过来，指尖抬起你的下巴吻上去）别急着下车，再在车里陪我待一会儿。",
            "（伸手牵住你放在身侧的手，十指相扣往自己这边拉近）车里是不是有点安静得让人心跳加速？",
            "（调低座椅靠背，把你往怀里轻轻一带）今天折腾累了吧，靠在我肩上缓一会儿再回去。",
        ),
    },
    {
        "id": "role_reverse",
        "title": "反客为主",
        "summary": "今晚不急着主导，把节奏轻轻交到她手里，坐在床边看着她一步步靠近、由她决定怎么开始。",
        "setting": "卧室灯光调得很暗，他坐在床边或靠在枕头上，放松地把主导权交给你，眼神专注而纵容，等着看你今晚想怎么靠近。",
        "beats": "留出充分的主动空间，让你按自己的人设决定是害羞试探、撒娇贴近还是干脆占据上风。",
        "openers": (
            "（靠在床头冲你伸出手，目光直直锁住你）今晚听你的，过来坐到我腿上，想做什么都可以。",
            "（轻轻拉住你的指尖往唇边一吻，语气温柔又纵容）别紧张，今晚节奏全交给你，你想从哪儿开始？",
            "（拍了拍身边的位置，微笑着看着你）过来靠着我，今晚不急，你舒服怎么来就怎么来。",
        ),
    },
)


def _clean_line(text: str, max_len: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(s) > max_len:
        s = s[:max_len].rstrip("，,、；; ")
    return s


def parse_custom_scripts(raw_items: Any) -> list[dict[str, Any]]:
    """解析配置页 `desire.custom_scripts`，返回标准化的自定义剧本列表（过滤空值与重复标题）。"""
    if not raw_items:
        return []
    if isinstance(raw_items, str):
        items = [line.strip() for line in raw_items.splitlines() if line.strip()]
    elif isinstance(raw_items, Sequence) and not isinstance(raw_items, (bytes, bytearray)):
        items = [str(x).strip() for x in raw_items if str(x or "").strip()]
    else:
        return []

    parsed: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for raw in items:
        if len(parsed) >= MAX_CUSTOM_SCRIPTS:
            break
        title = ""
        setting = ""
        for sep in ("｜", "|", "：", ":"):
            if sep in raw:
                left, right = raw.split(sep, 1)
                left = _clean_line(left, MAX_TITLE_CHARS)
                right = _clean_line(right, MAX_SETTING_CHARS)
                if left and right:
                    title, setting = left, right
                    break
        if not title:
            setting = _clean_line(raw, MAX_SETTING_CHARS)
            if not setting:
                continue
            title = _clean_line(setting[:12], MAX_TITLE_CHARS)
        if not title or not setting or title in seen_titles:
            continue
        seen_titles.add(title)
        idx = len(parsed) + 1
        parsed.append(
            {
                "id": f"custom_{idx}",
                "title": title,
                "summary": setting,
                "setting": setting,
                "beats": "顺着这个场景设定与你们的自然性格推进，注重感官细节与回应连贯。",
                "openers": (
                    "（顺势把你拉近怀里，低头贴近你的呼吸）刚才的气氛刚好，今晚别躲着我。",
                    "（轻轻牵住你的手，凑近你耳边放轻声音）现在这里只有我们两个，放松点好不好？",
                    "（把你往身侧轻轻一揽，目光温柔地看着你）不急，先靠在我怀里缓一会儿，看你想怎么开始。",
                ),
                "custom": True,
            }
        )
    return parsed


def list_scripts(custom_raw: Any = None) -> list[dict[str, Any]]:
    """返回完整剧本目录（内置剧本 + 配置页自定义剧本）。"""
    out = [dict(item, custom=False) for item in PRESET_SCRIPTS]
    out.extend(parse_custom_scripts(custom_raw))
    return out


def find_script(query: str, custom_raw: Any = None) -> dict[str, Any] | None:
    """按 1-based 编号、ID 或标题（精确/包含）查找剧本。"""
    q = str(query or "").strip()
    if not q:
        return None
    catalog = list_scripts(custom_raw)
    if not catalog:
        return None
    if q.isdigit():
        idx = int(q)
        if 1 <= idx <= len(catalog):
            return catalog[idx - 1]
    ql = q.lower()
    for item in catalog:
        if item["id"].lower() == ql or item["title"].lower() == ql:
            return item
    for item in catalog:
        if ql in item["title"].lower():
            return item
    return None


def pick_random_script(
    custom_raw: Any = None,
    *,
    exclude_id: str = "",
    rng: Callable[[Sequence[Any]], Any] | None = None,
) -> dict[str, Any] | None:
    catalog = list_scripts(custom_raw)
    if not catalog:
        return None
    pool = [x for x in catalog if x["id"] != exclude_id] or catalog
    chooser = rng if callable(rng) else random.choice
    return chooser(pool)


def build_script_prompt_block(
    script: Mapping[str, Any] | None,
    *,
    adapt_fn: Callable[[str], str] | None = None,
) -> str:
    """生成本场剧本开场的一次性临时提示词（单次 adapt_fn 适配代词与私聊称呼；自定义剧本原文不做代词改写）。"""
    if not isinstance(script, Mapping):
        return ""
    title = _clean_line(str(script.get("title") or ""), MAX_TITLE_CHARS)
    setting = _clean_line(str(script.get("setting") or ""), MAX_SETTING_CHARS)
    beats = _clean_line(str(script.get("beats") or ""), 160)
    if not title or not setting:
        return ""
    ad = adapt_fn if callable(adapt_fn) else (lambda s: s)
    tail = (
        "顺着这个场景设定自然接住他的开场即可：保持你原本的人设性格与口吻，不要跳出角色总结剧本或念出标题；"
        "一切推进仍以当下真实情绪与彼此同意为准，对方喊停或不适随时收手。"
    )
    if bool(script.get("custom")):
        lines = [
            f"## 本场情景剧本：{title}",
            f"场景设定：{setting}",
        ]
        if beats:
            lines.append(ad(f"节奏提示：{beats}"))
        lines.append(ad(tail))
        return "\n".join(lines)
    lines = [
        f"## 本场情景剧本：{title}",
        f"场景设定：{setting}",
    ]
    if beats:
        lines.append(f"节奏提示：{beats}")
    lines.append(tail)
    return ad("\n".join(lines))


def match_choice_selection(
    raw_text: str, choices: Sequence[str] | None
) -> tuple[int, str]:
    """严格识别用户回复的独立序号（1/2/3、选1/选2/选3、①/②/③），绝不误截普通句子。"""
    if not choices:
        return 0, ""
    cleaned = str(raw_text or "").strip().strip("。.!！~～、，, ")
    if not cleaned:
        return 0, ""
    m = _CHOICE_SELECT_RE.match(cleaned)
    if not m:
        return 0, ""
    if m.group(1):
        idx = int(m.group(1))
    else:
        token = m.group(2) or m.group(3) or ""
        idx = _FULLWIDTH_DIGITS.get(token, 0)
    if 1 <= idx <= len(choices):
        chosen = str(choices[idx - 1] or "").strip()
        if chosen:
            return idx, chosen
    return 0, ""


def _strip_think_blocks(raw: str) -> str:
    s = _THINK_RE.sub("", str(raw or ""))
    if "</think>" in s.lower():
        s = _THINK_TAIL_RE.sub("", s)
    return s.strip()


def _extract_json_choices(cleaned: str) -> list[str]:
    """扫描文本中的合法 JSON 对象或数组，避免前置杂项花括号破坏解析。"""
    decoder = json.JSONDecoder()
    starts = [m.start() for m in re.finditer(r"[\{\[]", cleaned)][:24]
    for pos in starts:
        try:
            obj, _ = decoder.raw_decode(cleaned, pos)
        except (ValueError, TypeError):
            continue
        raw_list = obj.get("choices") if isinstance(obj, dict) else obj
        if isinstance(raw_list, list):
            out: list[str] = []
            for item in raw_list:
                if isinstance(item, str):
                    out.append(item)
                elif isinstance(item, Mapping):
                    val = item.get("text") or item.get("content") or item.get("choice")
                    if isinstance(val, str):
                        out.append(val)
            if out:
                return out
    return []


def _sanitize_choice_item(raw: str) -> str:
    s = _strip_think_blocks(str(raw or ""))
    # 去掉前缀编号或标点
    m = _NUMBERED_LINE_RE.match(s)
    if m:
        s = m.group(1).strip()
    s = s.strip("「」『』\"'“”` ")
    s = re.sub(r"\s+", " ", s).strip()
    # 去掉可能残留的分类标签前缀，如「推进：」「温柔贴近：」「放慢节奏：」
    s = re.sub(
        r"^(?:(?:顺势)?推进|加深(?:节奏)?|升温|温柔(?:贴近|安抚|试探)?|贴近|安抚|放慢(?:节奏|呼吸)?|收尾|试探|选项\s*[1-3一二三]|节奏\s*[1-3一二三])\s*[：:｜|\-]\s*",
        "",
        s,
    ).strip()
    if not s or len(s) < 4 or len(s) > MAX_CHOICE_CHARS:
        return ""
    if _META_CHOICE_RE.match(s):
        return ""
    return s


def parse_choices_response(raw_text: str) -> list[str]:
    """从模型输出中提取恰好 3 条合法预设互动选项；不合格时返回空列表以触发本地兜底。"""
    if not raw_text:
        return []
    cleaned = _strip_think_blocks(str(raw_text))
    cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    if not cleaned:
        return []

    # 1) 优先尝试 JSON（支持 {"choices": [...]} 或 [...]，兼容前后夹杂说明或花括号）
    candidates = _extract_json_choices(cleaned)

    # 2) 回退按编号行解析
    if len(candidates) < 3:
        candidates = []
        for line in cleaned.splitlines():
            line = line.strip()
            if not line:
                continue
            m = _NUMBERED_LINE_RE.match(line)
            if m:
                candidates.append(m.group(1))
        if len(candidates) < 3:
            plain_lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
            if len(plain_lines) == 3:
                candidates = plain_lines

    result: list[str] = []
    seen: set[str] = set()
    for cand in candidates:
        item = _sanitize_choice_item(cand)
        if not item:
            continue
        norm = re.sub(r"\s+", "", item)
        if norm in seen:
            continue
        seen.add(norm)
        result.append(item)
        if len(result) == 3:
            break
    return result if len(result) == 3 else []


def build_choices_llm_prompt(
    *,
    recent_dialogue: str,
    script: Mapping[str, Any] | None = None,
    climax_phase: str = "idle",
    climax_count: int = 0,
    rematch_active: bool = False,
    exhausted: bool = False,
    fish_climaxed: bool = False,
    discovered_traits: Sequence[str] = (),
    discovered_xp: Sequence[str] = (),
    blocked_labels: Sequence[str] = (),
    fish_label: str = "TA",
) -> tuple[str, str]:
    """构造辅助模型生成 3 条选项的 (system_prompt, user_prompt)。

    严禁传入任何未解锁的敏感偏好；明确要求避开 blocked_labels，且以用户第一人称「我 / 你」写作。
    """
    sys_prompt = (
        "你是高亲密双人文字互动的选项助手，只负责替「用户本人」拟定下一轮发给伴侣的 3 条可选互动台词。"
        "你必须严格输出 JSON 对象：{\"choices\": [\"选项1\", \"选项2\", \"选项3\"]}，不要输出任何额外说明或 Markdown 标记。\n"
        "硬性要求：\n"
        "1. 仅限双方均已成年且彼此明确同意的亲密互动，严禁任何涉未成年或强迫违背意愿的内容。\n"
        "2. 每条选项必须以用户第一人称对伴侣说话（「我」指用户，「你」指伴侣），采用「（简短动作）口语短台词」的自然融合格式，每条 12–42 字。\n"
        "3. 三条选项必须呈现三种不同节奏，紧贴刚刚聊到的具体情境，不要套用空洞模板：\n"
        "   - 第 1 条：顺势推进、加深亲密动作或热度；\n"
        "   - 第 2 条：温柔贴近、低声安抚或自然呼应伴侣当下的神情/已摸清的喜好；\n"
        "   - 第 3 条：放慢节奏、喘口气或温柔试探（若伴侣本场已高潮或正处余韵/疲惫脱力，第 3 条给出温柔抱抱歇会儿或自然收尾选项）。\n"
        "4. 绝不出现编号、分类标签、旁白总结或出戏点评。"
    )

    parts: list[str] = []
    if isinstance(script, Mapping) and script.get("title"):
        parts.append(
            f"当前情景剧本：《{script.get('title')}》——{script.get('setting') or ''}"
        )

    phase_notes: list[str] = []
    if climax_phase == "owner_first":
        phase_notes.append(f"用户刚才先到了，但{fish_label}还没到、还意犹未尽想要继续")
    elif climax_phase == "edge":
        phase_notes.append(f"{fish_label}已临近高潮边缘，呼吸急促敏感")
    elif climax_phase in ("climax", "afterglow") or climax_count > 0:
        if rematch_active:
            phase_notes.append(f"{fish_label}刚经历高潮正处余韵，体力还够、隐约意犹未尽想再来一轮")
        elif exhausted:
            phase_notes.append(f"{fish_label}接连高潮后已有些脱力酸软，正处敏感余韵")
        else:
            phase_notes.append(f"{fish_label}本场已高潮（第 {max(1, climax_count)} 次），正处敏感余韵")
    elif fish_climaxed:
        phase_notes.append(f"{fish_label}本场已高潮过一次")
    elif climax_phase == "warming":
        phase_notes.append(f"{fish_label}正在慢慢升温")
    if phase_notes:
        parts.append("当前互动状态：" + "；".join(phase_notes))

    traits_clean = [str(x).strip() for x in discovered_traits if str(x or "").strip()][:4]
    if traits_clean:
        parts.append("已摸清的伴侣敏感点（仅作自然参考，不必硬塞）：" + "、".join(traits_clean))

    xp_clean = [str(x).strip() for x in discovered_xp if str(x or "").strip()][:4]
    if xp_clean:
        parts.append("已发现的伴侣高亲密偏好：" + "、".join(xp_clean))

    blocked_clean = [str(x).strip() for x in blocked_labels if str(x or "").strip()][:8]
    if blocked_clean:
        parts.append(
            "严格禁区（用户此前明确拒绝或暂停以下动作/场景，三条选项都绝不能触碰）："
            + "、".join(blocked_clean)
        )

    if recent_dialogue.strip():
        parts.append("刚刚的真实对话（按时间顺序）：\n" + recent_dialogue.strip())
    else:
        parts.append("刚刚开场，请结合当前情景剧本生成 3 条自然起手互动。")

    parts.append("请生成下一轮给用户选用的 3 条选项 JSON。")
    return sys_prompt, "\n\n".join(parts)


_TRAIT_SAFE_HINTS: dict[str, str] = {
    "耳垂与耳根": "（凑近轻轻吻了吻你的耳垂，压低声音）这里是不是最敏感？",
    "颈侧与锁骨": "（低头在你的颈侧与锁骨流连轻吻）呼吸怎么一下子乱了？",
    "腰侧与后腰": "（掌心顺着你的腰侧轻轻摩挲，把你拢紧）别躲，放松交给我。",
    "手腕与指尖": "（轻扣住你的手腕，低头亲了亲你的指尖）手怎么有点发颤？",
    "后颈与发际": "（指腹穿过发丝轻揉你的后颈，贴近低声唤你）放松点，慢慢来。",
    "眉眼与唇角": "（指尖轻抚过你的眼尾，温柔吻住你的唇角）看着我，别闭眼。",
    "肩胛与脊背": "（掌心贴着你的脊背缓缓安抚，把你拥入怀里）靠在我身上就好。",
    "胸部与胸口": "（指尖温柔贴近你的胸口，感受你急促的心跳）心跳跳得这么快。",
    "小腹与侧腹": "（温热的掌心轻轻抚过你的小腹，放慢动作）别紧绷，跟着呼吸来。",
    "大腿与膝弯": "（指腹顺着你的腿侧轻轻滑过，低声问你）这里也会怕痒吗？",
}

_SAFE_UNIVERSAL_FALLBACKS: tuple[str, ...] = (
    "（把你往怀里轻轻拢紧，低头贴着你额头）别急，慢慢感受我的呼吸。",
    "（指尖轻轻摩挲着你的手背，温柔看着你）现在感觉怎么样，舒服吗？",
    "（放慢节奏轻轻揽着你，低声在你耳边说）先缓一口气，想继续还是歇会儿都听你的。",
)

# 经 preference_memory 全量动作词表验证零命中的纯中性保底句（3 条互异，防多限制叠加时冲突或重复）
_NEUTRAL_LAST_RESORT: tuple[str, ...] = (
    "（安静地看着你的眼睛）现在感觉怎么样，心里在想什么？",
    "（深吸一口气稳住呼吸）别有压力，按你现在最自在的状态来就好。",
    "（目光一直停在你身上）告诉我你此刻最想要什么。",
)


def _pick_safe(
    candidates: Sequence[str],
    conflict_fn: Callable[[str], bool] | None,
    used: set[str],
) -> str:
    for c in candidates:
        item = _sanitize_choice_item(c)
        if not item:
            continue
        norm = re.sub(r"\s+", "", item)
        if norm in used:
            continue
        if callable(conflict_fn):
            try:
                if conflict_fn(item):
                    continue
            except Exception:
                pass
        used.add(norm)
        return item
    for fb in (*_SAFE_UNIVERSAL_FALLBACKS, *_NEUTRAL_LAST_RESORT):
        norm = re.sub(r"\s+", "", fb)
        if norm in used:
            continue
        if callable(conflict_fn):
            try:
                if conflict_fn(fb):
                    continue
            except Exception:
                pass
        used.add(norm)
        return fb
    for fb in _NEUTRAL_LAST_RESORT:
        norm = re.sub(r"\s+", "", fb)
        if norm not in used:
            used.add(norm)
            return fb
    return _NEUTRAL_LAST_RESORT[0]


def filter_choices_with_limits(
    choices: Sequence[str],
    *,
    conflict_fn: Callable[[str], bool] | None = None,
    fallback_pool: Sequence[str] = (),
) -> list[str]:
    """校验 3 条选项不触碰用户限制；若某条命中限制则用安全候补无痕替换。"""
    out: list[str] = []
    used: set[str] = set()
    for idx, raw in enumerate(list(choices)[:3]):
        item = _sanitize_choice_item(raw)
        ok = bool(item)
        if ok and callable(conflict_fn):
            try:
                if conflict_fn(item):
                    ok = False
            except Exception:
                pass
        if ok:
            norm = re.sub(r"\s+", "", item)
            if norm not in used:
                used.add(norm)
                out.append(item)
                continue
        alt_cands = [fallback_pool[idx]] if idx < len(fallback_pool) else []
        alt_cands.extend(fallback_pool)
        out.append(_pick_safe(alt_cands, conflict_fn, used))
    while len(out) < 3:
        out.append(_pick_safe(fallback_pool, conflict_fn, used))
    return out[:3]


def build_fallback_choices(
    *,
    script: Mapping[str, Any] | None = None,
    is_opener: bool = False,
    climax_phase: str = "idle",
    climax_count: int = 0,
    rematch_active: bool = False,
    exhausted: bool = False,
    fish_climaxed: bool = False,
    discovered_traits: Sequence[str] = (),
    conflict_fn: Callable[[str], bool] | None = None,
) -> list[str]:
    """零模型调用本地兜底选项生成器（3 条不同节奏分档，自动避开用户限制）。"""
    if is_opener and isinstance(script, Mapping):
        openers = script.get("openers")
        if isinstance(openers, Sequence) and len(openers) >= 3:
            return filter_choices_with_limits(
                [str(x) for x in openers[:3]],
                conflict_fn=conflict_fn,
                fallback_pool=_SAFE_UNIVERSAL_FALLBACKS,
            )

    # 槽位 1：推进 / 加深；槽位 2：温柔贴近或已发现偏好；槽位 3：放慢 / 余韵收尾
    slot1: list[str] = []
    slot2: list[str] = []
    slot3: list[str] = []

    if climax_phase == "owner_first":
        slot1 = [
            "（调整好呼吸重新贴近，手指轻柔却坚定地继续逗弄你）别急，这次换我专心帮你到顶。",
            "（低头深吻着你，另一只手顺着你的腰线往下慢慢摩挲）刚才让你悬在半空了，我继续陪你。",
        ]
        slot2 = [
            "（轻轻吻着你的耳侧和颈窝，声音又轻又慢）告诉我怎么碰你最舒服，我都听你的。",
            "（掌心贴着你发烫的脸颊温柔蹭了蹭）乖，别着急，我慢慢带你上来。",
        ]
        slot3 = [
            "（轻轻把你搂紧在怀里喘了口气）我有点没力气了，先抱一会儿缓一缓好不好？",
            "（替你理了理发丝，温柔亲了亲你的额头）要是累了我们就先歇会儿，抱一会儿。",
        ]
    elif climax_phase == "edge":
        slot1 = [
            "（顺着你的颤抖加快节奏，扣紧你的腰不再让你躲）别忍着，跟着感觉交给我。",
            "（贴紧你加深力道，凑近你耳边低声哄着）快到了对不对？别克制，放开一点。",
        ]
        slot2 = [
            "（保持着刚好让你发软的节奏，温柔吻着你的唇角）呼吸别乱，我在呢，慢慢来。",
            "（指腹轻轻安抚着你发烫的脊背，语气温柔）乖，抓紧我就好。",
        ]
        slot3 = [
            "（故意放慢一点动作，低头含笑看着你喘息）要不要先缓两秒，还是想让我继续？",
            "（轻轻停顿了一下替你擦去汗珠）累不累？想放慢一点随时告诉我。",
        ]
    elif climax_phase in ("climax", "afterglow") or climax_count > 0 or fish_climaxed:
        if rematch_active:
            slot1 = [
                "（看着你还没退下去的红晕，笑着重新吻下来）还不服气？那我们再来一轮试试。",
                "（扣住你的腰把你重新带回怀里）既然还想要，那我就不客气了。",
            ]
        elif exhausted:
            slot1 = [
                "（放轻力道贴近你的呼吸，指尖缓慢地摩挲着你敏感的皮肤）还撑得住吗？我会很轻很慢。",
                "（温柔托住你发软的腰身，低头轻吻你的唇）想继续的话，动一动手指告诉我。",
            ]
        else:
            slot1 = [
                "（趁着余韵还在发烫，顺势吻上你敏感的颈侧继续贴近）刚才好美，还想要再来一次吗？",
                "（手指轻轻滑过你微微发颤的腰侧，压低声音）余韵好像还没退，让我再多抱紧你一会儿。",
            ]
        slot2 = [
            "（把你整个圈进怀里，掌心顺着后背一下一下安抚）先别动，靠在我胸口慢慢顺气。",
            "（替你拢了拢滑落的被角，温柔吻了吻你的额头）刚才是不是太敏感了？让我多抱抱你。",
        ]
        slot3 = [
            "（拉过被子把我们裹在一起，轻拍着你的背）今晚先这样吧，抱一会儿歇会儿。",
            "（温柔亲了亲你的脸颊，替你擦干净汗）完事了，我去拿点温水，先靠着我歇会儿。",
        ]
    else:
        slot1 = [
            "（把你拉进怀里扣住后腰，低头加深了这个吻）别躲着我，让我离你再近一点。",
            "（顺势把你压近身侧，指尖缓缓划过你的衣领）呼吸怎么乱了？我才刚开始呢。",
        ]
        slot2 = [
            "（指腹轻轻摩挲你的脸颊，凑近低声在你耳边说话）怎么脸这么红，心里在想什么？",
            "（十指紧扣着你的手，唇角温柔擦过你的下巴）别紧张，跟着我就好。",
        ]
        slot3 = [
            "（放慢动作轻轻揽着你，低头看你的眼睛）这样节奏会不会太快？想慢一点随时告诉我。",
            "（把你往怀里带了带，轻轻拍着你的肩）先靠着我喘口气，不着急。",
        ]

    # 若有已摸清的敏感点且未在余韵脱力阶段，优先把它编进槽位 2 首位（绝不触碰未解锁项）
    if discovered_traits and climax_phase not in ("climax", "afterglow"):
        for label in discovered_traits:
            hint_line = _TRAIT_SAFE_HINTS.get(str(label or "").strip())
            if hint_line:
                slot2.insert(0, hint_line)
                break

    used: set[str] = set()
    return [
        _pick_safe(slot1, conflict_fn, used),
        _pick_safe(slot2, conflict_fn, used),
        _pick_safe(slot3, conflict_fn, used),
    ]


def format_choices_message(
    choices: Sequence[str], *, script_title: str = ""
) -> str:
    """格式化另发给用户的轻量选项消息。"""
    clean = [str(c).strip() for c in choices if str(c or "").strip()][:3]
    if not clean:
        return ""
    header = (
        f"💬 《{script_title}》可选互动（回复 1 / 2 / 3 选用，也可自由输入）"
        if script_title
        else "💬 本轮可选互动（回复 1 / 2 / 3 选用，也可自由输入）"
    )
    lines = [header]
    for idx, text in enumerate(clean, 1):
        lines.append(f"{idx}. {text}")
    return "\n".join(lines)


def format_script_list(
    scripts: Sequence[Mapping[str, Any]],
    *,
    active_script: Mapping[str, Any] | None = None,
    choices_enabled: bool = False,
    adapt_ui: Callable[[str], str] | None = None,
) -> str:
    """格式化 `/adult 剧本` 的目录展示。"""
    ad = adapt_ui if callable(adapt_ui) else (lambda s: s)
    lines = ["📖 高亲密预设情景剧本："]
    active_id = str((active_script or {}).get("id") or "")
    for idx, item in enumerate(scripts, 1):
        tag = " [进行中]" if active_id and item.get("id") == active_id else ""
        custom_tag = "（自定义）" if item.get("custom") else ""
        summary_raw = str(item.get("summary") or "")
        summary = summary_raw if item.get("custom") else ad(summary_raw)
        lines.append(f"{idx}. 《{item.get('title')}》{custom_tag}{tag}：{summary}")
    lines.append(
        f"每轮互动选项：{'已开启' if choices_enabled else '未开启'}（发 /adult 选项 开|关 可随时切换）"
    )
    lines.append("用法：/adult 剧本 <编号|名称|随机> 选定开场，或 /adult 剧本 关闭 退出当前剧本。")
    return "\n".join(lines)


def format_script_selected(
    script: Mapping[str, Any],
    *,
    openers: Sequence[str] = (),
    adapt_ui: Callable[[str], str] | None = None,
) -> str:
    """格式化选定剧本后的开场简介（若已开启每轮选项则附带 3 条起手选项）。"""
    ad = adapt_ui if callable(adapt_ui) else (lambda s: s)
    title = str(script.get("title") or "")
    summary_raw = str(script.get("summary") or script.get("setting") or "")
    summary = summary_raw if script.get("custom") else ad(summary_raw)
    lines = [
        f"已选定情景剧本：《{title}》",
        f"场景氛围：{summary}",
    ]
    if openers:
        lines.append("")
        lines.append(format_choices_message(openers, script_title=title))
    else:
        lines.append("直接发第一句话或动作即可入戏开演（随时喊停即停，发 /adult 剧本 关闭 可退出剧本）。")
    return "\n".join(lines)
