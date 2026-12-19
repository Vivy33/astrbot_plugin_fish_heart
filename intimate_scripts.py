"""高亲密成人层「开场预设情景剧本与每轮互动选项」纯标准库模块。

设计要点：
1. 纯标准库、零第三方依赖、零 `logging` 导入；保持 `STATE_VERSION = 4` 老档兼容。
2. 内置 8 套精选成人向情景剧本（涵盖不同空间氛围与节奏张力），支持解析配置页自定义追加剧本；
   严守双方成年、明确同意与喊停即停红线。
3. 每轮 4 项，含 1 项探索，至多 1 项呼应已发现的偏好。内置动作只提供灵感，
   模型可以自由推演库外动作。仅在本场最近三轮内避重，不学习动作。
4. 优先由调用方在回复后异步调用当前模型结合近期真实对话与当前剧本生成，
   超时、失败、格式不合格或触碰用户已拒绝限制时按当前场景组合简短回应。
5. 给主模型的剧本开场注入统一使用「你 / 他」基准口吻，由调用方单次 `adapt_fn` 适配；
   给用户展示的选项统一使用用户第一人称对角色口吻（「我 / 你」），天然适配三性别并可直接驱动状态机。
"""

from __future__ import annotations

import json
from itertools import combinations
import random
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

MAX_CUSTOM_SCRIPTS = 20
MAX_TITLE_CHARS = 24
MAX_SETTING_CHARS = 240
MAX_CHOICE_CHARS = 72
CHOICE_COUNT = 4
CANDIDATE_COUNT = 6
HISTORY_ROUNDS = 3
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
    r"^(?:选\s*)?(?:([1-4])|([１-４])|([①②③④]))$"
)
_FULLWIDTH_DIGITS = {"１": 1, "２": 2, "３": 3, "４": 4, "①": 1, "②": 2, "③": 3, "④": 4}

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
            "（用手指在起雾的窗上画了半颗心）剩下那一半，你来补好不好？",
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
            "（把闹钟往后拨了五分钟）多出来的这五分钟，咱们怎么过？",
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
            "（在镜面的雾气上写下一个字）猜猜我下一笔想写什么？",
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
            "（伸手在镜前比了个相框）要是能留下这一瞬间，你想摆什么表情？",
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
            "（从口袋里摸出一张车票）猜猜今天哪一站开始，我就想见你了？",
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
            "（挑了两件不同颜色的衬衫）你替我挑一件，我也替你选一件，怎么样？",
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
            "（打开车里的歌单）挑一首你想听的吧，听完这首我们再走。",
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
            "（把一枚硬币放在掌心）你定正反面，我来猜，猜错了听你安排。",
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
                    "（用手指在空中勾出一道弧线）来，接着我这一笔往下画。",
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
    """严格识别用户回复的独立序号（1 至 4、选1 至 选4、① 至 ④），绝不误截普通句子。"""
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


class Choice(NamedTuple):
    """仅供本轮检查和短期避重使用。展示、编号展开都只使用 text。"""

    text: str
    action: str = ""
    explore: bool = False
    preference: bool = False
    preference_key: str = ""  # 只在本会话的三轮记录中用于偏好轮换


def _flag(value: Any) -> bool:
    return value is True or (isinstance(value, str) and value.strip().lower() == "true")


def _extract_json_choices(cleaned: str) -> list[Choice]:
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
            out: list[Choice] = []
            for item in raw_list:
                if isinstance(item, str):
                    out.append(Choice(item))
                elif isinstance(item, Mapping):
                    val = item.get("text") or item.get("content") or item.get("choice")
                    if isinstance(val, str):
                        action = item.get("action")
                        action = action.strip() if isinstance(action, str) else ""
                        if not val.lstrip().startswith(("（", "(")) and action:
                            # 分字段回答时只拼接完整动作，不能把残缺 JSON 或编号当成动作。
                            body = action.strip("（）() ")
                            if (2 <= len(body) <= 24 and not re.search(r"[\n{}（）()→]", body)
                                    and val.strip() and not re.search(r"[{}（）()]", val)):
                                val = f"（{body}）{val.strip()}"
                        out.append(Choice(val, action, _flag(item.get("explore")),
                                          _flag(item.get("preference"))))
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
        r"^(?:(?:顺势)?推进|加深(?:节奏)?|升温|温柔(?:贴近|安抚|试探)?|贴近|安抚|放慢(?:节奏|呼吸)?|收尾|试探|探索(?:项)?|选项\s*[1-4一二三四]|节奏\s*[1-4一二三四])\s*[：:｜|\-]\s*",
        "",
        s,
    ).strip()
    if not s or len(s) < 4 or len(s) > MAX_CHOICE_CHARS:
        return ""
    if _META_CHOICE_RE.match(s):
        return ""
    return s


def parse_candidates(raw_text: str, *, stats: dict | None = None) -> list[Choice]:
    """容忍旧版字符串数组、编号行和缺项，保留合格部分供本地补齐。"""
    cleaned = _CODE_FENCE_RE.sub("", _strip_think_blocks(raw_text)).strip()
    if not cleaned:
        return []
    candidates = _extract_json_choices(cleaned)
    if not candidates:
        lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        candidates = [Choice(m.group(1)) for line in lines if (m := _NUMBERED_LINE_RE.match(line))]
        if not candidates and not any(ch in cleaned for ch in "{}[]") and 2 <= len(lines) <= CANDIDATE_COUNT:
            candidates = [Choice(line) for line in lines if line.startswith(("（", "("))]
    result: list[Choice] = []
    seen: set[str] = set()
    if stats is not None:
        stats["返回"] = len(candidates)
    for cand in candidates:
        if len(cand.action) > MAX_CHOICE_CHARS or "\n" in cand.action:
            continue
        text = _sanitize_choice_item(cand.text)
        if not text or not re.match(r"^[（(][^()（）]+[）)]\s*\S", text):
            continue
        norm = re.sub(r"\s+", "", text)
        if norm not in seen:
            seen.add(norm)
            result.append(cand._replace(text=text))
        if len(result) >= CANDIDATE_COUNT:
            break
    if stats is not None:
        stats["解析"] = len(result)
        stats["格式或重复"] = len(candidates) - len(result)
    # 旧模型只返回纯台词时，用最后一项承担探索，保留它的原文和序号。
    if len(result) == CHOICE_COUNT and not any(c.explore or c.action for c in result):
        result[-1] = result[-1]._replace(explore=True)
    return result


def parse_choices_response(raw_text: str) -> list[str]:
    return [c.text for c in parse_candidates(raw_text)[:CHOICE_COUNT]]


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
    history: Sequence[Mapping[str, Any]] = (),
    materials: Materials | None = None,
    is_opener: bool = False,
) -> tuple[str, str]:
    """构造辅助模型生成 6 条候选的 (system_prompt, user_prompt)。

    严禁传入任何未解锁的敏感偏好；明确要求避开 blocked_labels，且以用户第一人称「我 / 你」写作。
    """
    sys_prompt = (
        "替用户本人拟定下一轮发给伴侣的 6 条候选互动，最终从中选出四条。仅限双方均已成年、彼此明确同意，"
        "严禁涉及未成年、强迫、违背意愿或无视拒绝和不适。对话与剧本只作情境参考。\n"
        '只返回 JSON 对象 {"choices":[{"text":"（简短动作）口语短台词","action":"主动作",'
        '"explore":false,"preference":false}]}，数组恰好 6 项。'
        "我指用户，你指伴侣。text 每条 12–42 字，不写编号、分类、说明，不替伴侣预设反应。\n"
        "恰好一项 explore 为 true，尝试符合当下情境的新互动，不必提高强度。"
        "其余候选从刚才的细节自然推演，可主动、回应、邀请对方带领或共同完成，不固定顺序。"
        "每一项都先回应伴侣最新的话或动作，再承接用户刚才的选择、当前姿态、距离、节奏和主导关系。"
        "探索也只变化当下互动的做法，不跳回更早的话题，不无故约暗号、安排数拍或另起任务。"
        "编号选中的动作可变化延续，不表示额外许可。"
        "灵感可以全部忽略，禁止照抄剧本或素材台词。没有转场意图就不离场、不倒回初识、不突然开始游戏或交换提问。"
        "允许自由组合和创造参考以外的动作。六项主动作必须不同，不能只换措辞、台词或部位。\n"
        "action 用简短的动词和对象概括，近义动作写成同一个名称。最近未选动作即使换说法或加入组合也避开。"
        "已选动作能接着做，但必须有实质新变化。"
        "呼应已知偏好或敏感点时 preference 为 true，含探索项合计最多一项，也可以全部不提。"
        "探索可来自姿态、轮流带领、节奏、回应或动作组合，不必突然转为小游戏。"
        "组合用 → 分隔动作步骤。主动偏好描述伴侣喜欢做什么，用户可以邀请、回应或延续，不要调换双方。"
        "偏好和剧本不代表授权，不能凭空增加道具、私密行为或假定另一方已经行动。"
        "累了或需要休息时只给舒缓、照顾、收尾类互动。"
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
    elif climax_phase == "warming" and (not materials or materials.phase == "warming"):
        phase_notes.append(f"{fish_label}正在慢慢升温")
    if phase_notes:
        parts.append("当前互动状态：" + "；".join(phase_notes))

    resting = _resting(climax_phase, climax_count, rematch_active, exhausted, fish_climaxed)
    if materials is None:
        materials = prepare_materials(
            climax_phase, resting, history=history, traits=discovered_traits,
            setting=recent_dialogue, blocked=blocked_labels,
        )
    scene = materials.scene
    resting = resting or materials.phase in ("rest", "afterglow")
    parts.append("当前取材阶段：" + _PHASE_LABELS[materials.phase] + "。情境是参考，不构成新授权。")
    if scene:
        parts.append(scene.summary())
        if scene.focus and not resting:
            parts.append("本轮互动重点：" + _FOCUS_LABELS[scene.focus] + "。四项都要接得上，探索项也一样。")
    if not materials.allowed and materials.phase in ("deep", "edge"):
        parts.append("延续当下氛围和已确认的姿态、节奏，不从历史或编号推定具体行为许可。")
    if is_opener:
        parts.append("这是剧本首轮。只依据当前设定和起手灵感创作，不引用上一场对话。")
    if materials.preference:
        kind = ("引导", "回应", "延续")[materials.mode]
        parts.append(f"本轮可参考的已知偏好（{kind}，可忽略）：{materials.label}。动作线索：{_body(materials.preference.text)[:24]}。只取方向，自行创作。")
    # 主调用仅传入尚未完全发现的可见线索，专属模板由已解锁键选择。
    if not resting and not materials.preference:
        clues = _sample_labels(discovered_xp)
        if clues:
            parts.append("仅依据已经知道的线索，不推测隐藏内容：" + clues[0])
    if blocked_labels:
        parts.append("本轮已拒绝的动作，全部避开：" + "、".join(blocked_labels))

    skipped, picked = _recent_actions(history)
    if skipped:
        parts.append("最近三轮未选，不能重复：" + "、".join(_describe(c) for c in skipped))
    if picked:
        parts.append("最近选过，延续要有新变化：" + "、".join(_describe(c) for c in picked))
    parts.append("动作灵感（可自由发挥，不必逐项采用）：" + "、".join(materials.ideas))
    if materials.allowed - materials.ongoing:
        parts.append("只提出尝试意愿的动作先确认，不假定已经开始，不安排中途调整、回顾或收尾。")
    if resting:
        parts.append("当前以舒缓休息为主，探索也只尝试轻松的新做法。动作和台词都不要催促继续或推进亲密互动。")
    if recent_dialogue.strip() and not is_opener:
        parts.append("刚刚的真实对话（按时间顺序）：\n" + recent_dialogue.strip())
    else:
        parts.append("刚刚开场，请结合当前设定自然起手，不假定对方已有回应。")
    parts.append("请生成下一轮给用户选用的 6 条候选 JSON。")
    return sys_prompt, "\n\n".join(parts)


# 素材独立存放，三条偏好台词依次用于引导、回应、延续。只在模块加载时读取一次。
with Path(__file__).with_name("intimate_materials.json").open(encoding="utf-8") as _file:
    _MATERIALS = json.load(_file)
_ACTIONS = _MATERIALS["actions"]
_TRAIT_VARIANTS = _MATERIALS["traits"]
_XP_VARIANTS = _MATERIALS["xp"]

# 素材原句只供动作提取和条件检查，失败补位另行组合。
# 每项用动作描述标识。以下轻量动作在疲惫或收尾时也可使用。
_CARE = (
    ("调整坐姿", "（侧过身给你腾出一点位置）这样坐舒服些吗？"),
    ("放松肩膀", "（松了松绷着的肩膀）刚刚我也有点紧张，你呢？"),
    ("放慢呼吸", "（慢慢吐出一口气）跟我一起缓一缓吧。"),
    ("安静守候", "（安静地坐在你身边）不用急着说话，我们待一会儿。"),
    ("理好碎发", "（把落在你眼前的碎发理好）这样就不会挡住你了。"),
    ("递水", "（递给你一杯温水）先润润嗓子吧。"),
    ("盖好毯子", "（把毯子往你那边拉了拉）这样暖和些吗？"),
    ("垫好靠枕", "（把靠枕垫在你身后）试试这个高度怎么样？"),
    ("调暗灯光", "（把灯调暗一档）这样的光会不会柔和一点？"),
    ("擦汗", "（抽出纸巾擦去额上的汗）你也要一张吗？"),
    ("整理衣领", "（理了理自己的衣领）我们慢慢来，今天不赶时间。"),
    ("收起手机", "（把手机调成静音收起来）这会儿谁也打扰不了我们。"),
    ("闭眼休息", "（闭上眼睛歇了一会儿）你想在这儿多待一会儿吗？"),
    ("伸懒腰", "（慢悠悠伸了个懒腰）一下子松快好多。"),
    ("后退留空", "（往后退开一点）你觉得多远最自在？"),
    ("听你讲完", "（歪着头听你说）刚才那半句我还想听完。"),
    ("微笑回应", "（忍不住冲你笑了一下）我很喜欢刚才那一刻。"),
    ("点头示意", "（认认真真地点点头）嗯，就按你觉得舒服的来。"),
    ("放轻音量", "（把声音放轻了些）现在最想让我为你做点什么？"),
    ("转向对方", "（把身子转向你）刚才有哪一刻让你特别安心吗？"),
)

_NEAR = (
    ("牵手", "（伸手牵住你的手）这样走一小段好不好？"),
    ("拥抱", "（张开双臂等着你）想要一个拥抱吗？"),
    ("对视", "（抬起眼睛和你对视）你刚才是不是有话想说？"),
    ("轻吻", "（轻轻吻了吻你的脸颊）这次换你来选下一步？"),
    ("靠近", "（往你身边靠近一点）这个距离刚好吗？"),
    ("额头相抵", "（把额头轻轻抵上你的额头）让我这样待几秒。"),
    ("并肩", "（挪到你身旁和你并肩）从你这边看过去，好像有点不一样。"),
    ("轻拍后背", "（轻轻拍了拍你的背）慢慢来，我在这里。"),
    ("轻抚", "（指腹轻抚过你的手背）刚刚你也感觉到了吗？"),
    ("勾小指", "（朝你勾起小指）要不要给今晚做个小约定？"),
    ("相贴掌心", "（把掌心贴在你的掌心）比比看谁的手更暖。"),
    ("邀请带领", "（朝你摊开双手）接下来你来带路，我跟着你。"),
    ("偏头倾听", "（把耳朵侧向你）刚才那句话，再说给我听一次好吗？"),
    ("轻唤名字", "（轻轻唤了一声你的名字）你喜欢我这么叫你吗？"),
    ("换个位置", "（指了指我刚才的位置）要不要换个位置试试？"),
    ("探出一步", "（试探着迈出一小步）剩下这点距离交给你，好不好？"),
    ("邀请落座", "（拍了拍我旁边的空位）过来坐一会儿吗？"),
    ("挽起胳膊", "（轻轻挽起你的胳膊）和我一起慢慢走吧。"),
)

# 探索也可以很轻。特意保留足够多不依赖道具、场景或身体接触的做法。
_EXPLORE = (
    ("哼旋律", "（哼起一小段旋律）猜得到我唱的是哪首歌吗？"),
    ("指尖打拍", "（用指尖敲出两声轻轻的节拍）下一拍换你来接。"),
    ("空中画图", "（在空中画了半个圆）你会把它接成什么？"),
    ("手影", "（用两只手比出一只小鸟的影子）它要飞去哪儿？"),
    ("眨眼暗号", "（朝你眨了两下眼）把这个当成我们的小暗号怎么样？"),
    ("模仿表情", "（学着你刚刚的表情）像不像？轮到你学我啦。"),
    ("猜左右手", "（把两只手背到身后）猜我哪只手比了个心？"),
    ("交换问题", "（竖起一根手指）一人问一个小问题，你先来？"),
    ("倒数许愿", "（掰着手指数到三）一起许个小愿望吧。"),
    ("手指取景", "（两手比了个相框）你想把现在的哪一幕留下来？"),
    ("接故事", "（清了清嗓子）要是这一刻是故事的开头，下一句呢？"),
    ("约定手势", "（比了个只有我们懂的手势）给这个手势起个名字吧。"),
    ("看口型", "（无声地动了动嘴唇）看口型，猜猜我说了什么？"),
    ("听环境声", "（侧耳听了几秒周围的声音）你先听到了什么？"),
    ("选颜色", "（环顾四周挑了个颜色）要用一种颜色形容现在，你选哪种？"),
    ("同时说答案", "（举起三根手指）数到三，一起说出现在最想做的事？"),
    ("猜心情", "（托着下巴端详你）让我猜猜你现在的心情，猜对了点点头。"),
    ("描轮廓", "（隔着一点距离描出你的轮廓）你猜我最先画的是哪里？"),
)

# 与已知动作同义的常见说法。主动作有时写在括号外的邀请里。
_ALIASES = {
    "牵手": r"牵.{0,6}(?:手|指尖)|牵[住起着你]|(?:握|拉).{0,6}(?:手(?!机|帕|表|套|臂|心)|指尖)|十指.{0,2}扣|回握",
    "拥抱": r"拥抱|抱(?!怨|歉|枕|拳)|搂|揽.{0,5}[腰肩怀你]|环住|一揽|张开双臂|(?:拉|带|拥|圈|拢|按|偎).{0,6}怀",
    "对视": r"对视|目光.{0,6}(?:对上|交汇)|(?:看|望|注视|凝视).{0,5}(?:眼睛|双眼|双眸|眼眸)",
    "轻吻": r"吻(?!合)|亲(?:亲|你|了|一|上|下|住|着)",
    "靠近": r"靠近|凑近|贴近|贴贴|靠过[去来]|靠到.{0,5}身边|贴紧",
    "额头相抵": r"额头.{0,6}[抵贴碰]|[抵贴碰].{0,6}额头",
    "轻拍后背": r"拍.{0,6}(?:背|肩)",
    "轻抚": r"轻抚|抚摸|摸摸|摩挲|抚过|轻揉|揉了揉",
    "勾小指": r"拉钩|勾.{0,5}小指",
    "相贴掌心": r"(?:掌心|手心).{0,5}贴|贴.{0,4}(?:掌心|手心)",
    "邀请带领": r"摊开双手|你来(?:主导|带路|带领)|节奏交给你",
    "轻唤名字": r"[唤喊叫念].{0,7}(?:名字|昵称|小名)",
    "邀请落座": r"拍.{0,8}(?:空位|身边|旁边|位置)",
    "递水": r"[倒递拿端送].{0,8}(?:水|茶|杯)",
    "盖好毯子": r"[拢盖拉披裹].{0,6}(?:毯|被)|(?:毯|被).{0,6}[拢盖拉披裹]",
    "理好碎发": r"[拨理顺捋撩].{0,8}(?:发丝|头发|碎发|头顶|发梢)",
    "调暗灯光": r"[开关调熄拧].{0,6}灯|灯.{0,4}[暗亮]",
    "擦汗": r"擦.{0,8}汗",
    "整理衣领": r"理.{0,6}(?:领|衣服)",
    "放慢呼吸": r"深呼吸|吐.{0,4}气|[调放稳缓].{0,5}呼吸",
    "闭眼休息": r"闭.{0,3}眼|合上双眼",
    "微笑回应": r"笑了笑|微笑|冲你笑",
    "放轻音量": r"放轻.{0,4}声音|压低.{0,4}声音|声音放轻",
    "哼旋律": r"哼.{0,8}(?:旋律|歌|曲|调)|哼唱",
    "指尖打拍": r"[敲叩打].{0,10}(?:拍|节奏|桌|掌心|手心)|敲了敲|轻叩",
    "空中画图": r"(?:空中|玻璃|窗上|雾气|镜面|窗户).{0,8}[画绘勾写]|画.{0,6}(?:半|圆|图案|爱心)",
    "眨眼暗号": r"眨.{0,4}眼",
    "手指取景": r"比.{0,4}(?:相框|取景框)",
    "拉窗帘": r"[拉掀开合].{0,5}窗帘",
    "开窗": r"[开推拉].{0,4}窗(?!帘|边)|窗户.{0,4}打开",
    "挪椅子": r"[挪拉搬移].{0,5}椅",
    "走到窗边": r"[走去来].{0,5}窗[边前旁]",
    "放松肩膀": r"松.{0,5}肩[膀头]",
    "挽起胳膊": r"挽.{0,6}(?:胳膊|手臂)",
    "并肩": r"并肩|肩并肩",
    "收起手机": r"收.{0,5}手机|手机.{0,6}(?:静音|收起)",
    "伸懒腰": r"伸.{0,4}懒腰",
    "点头示意": r"点.{0,2}头",
    "后退留空": r"后退|退后|退开",
    "转向对方": r"转向你|转过身",
    "偏头倾听": r"耳朵侧向|偏头听",
    "换个位置": r"换.{0,3}位置",
    "猜左右手": r"手背到身后|猜.{0,6}哪只手",
    "看口型": r"看口型|无声.{0,6}嘴唇",
    "听环境声": r"侧耳听|听.{0,6}周围的声音",
    "模仿表情": r"[学仿].{0,6}表情",
    "侧卧相向": r"侧卧|侧躺|侧身躺",
    "并肩转对坐": r"面对面坐|对坐",
    "倚肩": r"靠.{0,5}肩[头上膀]|倚肩",
    "随音乐轻晃": r"(?:节拍|音乐|旋律).{0,5}轻晃|慢舞",
    "让出主导": r"让出主导|邀请带领|(?:主导权|主动权|节奏)交给你|你来(?:带|主导)|由你(?:来)?带领",
    "接过引导": r"我来带|换我带|接过主导|由我主导|(?:主导权|主动权|节奏)交给我",
    "呼吸合拍": r"合.{0,4}呼吸|同步呼吸|一起呼吸|呼吸.{0,3}(?:合拍|同步)|跟着.{0,3}呼吸",
    "快慢交替": r"一快一慢|先快后慢|快慢交替|时快时慢",
    "轻重交替": r"一轻一重|轻重交替",
    "口交": r"口交",
    "手部刺激": r"手部刺激|手部爱抚|手上的爱抚|用手爱抚",
    "性交": r"性交|插入式|插入体内",
    "耳语": r"耳语|耳[边畔旁].{0,5}(?:说|低|轻声)|悄悄话",
}
_PATTERNS = [(name, re.compile(pattern)) for name, pattern in _ALIASES.items()]
# 从用户视角邀请 TA 带领，对应 TA 主动带领的偏好；反向邀请同理。
_INVITATIONS = {
    "x_lead": "让出主导", "x_yield": "接过引导", "x_sync": "呼吸合拍",
    "x_gaze": "对视", "hand": "牵手", "hug": "拥抱", "kiss": "轻吻",
}
_INVITE_KINDS = frozenset(_INVITATIONS.values())


def _body(text: str) -> str:
    match = re.match(r"^[（(]([^()（）]+)[）)]", text)
    return match.group(1) if match else text


def _describe(c: Choice) -> str:
    return c.action or _INVITATIONS.get(c.preference_key) or _body(c.text)[:32]


def _stem(text: str) -> str:
    return re.sub(r"轻轻|慢慢|缓缓|一下|一会儿|伸手|主动|[我你的把将着了过下起住在向地又再\s，。,.、（）()]", "", text)


def _kinds(c: Choice) -> set[str]:
    body = _body(c.text)
    raw = body + "\n" + c.action
    keys = {name for name, pattern in _PATTERNS
            if pattern.search(raw) or (name in _INVITE_KINDS and pattern.search(c.text))}
    # 无匹配的创作仍保留原动作摘要，不能把所有未知动作归为同一种。
    for part in (*c.action.split("→"), body):
        stem = _stem(part)
        if len(stem) >= 2:
            keys.add(stem)
    return keys


def _recent_actions(history: Sequence[Mapping[str, Any]]) -> tuple[list[Choice], list[Choice]]:
    skipped, picked = [], []
    for batch in history[-HISTORY_ROUNDS:]:
        for i, option in enumerate(batch["options"], 1):
            (picked if i in batch["selected"] else skipped).append(option)
    return skipped, picked


def _sample_labels(values: Sequence[str]) -> list[str]:
    pool = [str(v).strip() for v in values if v and str(v).strip(" ?？")]
    return random.sample(pool, min(4, len(pool)))


def _resting(phase, count, rematch, exhausted, climaxed):
    return exhausted or (not rematch and phase not in ("edge", "owner_first") and (
        phase in ("climax", "afterglow") or count > 0 or climaxed
    ))


_PHASE_LABELS = dict(idle="开场", warming="升温", deep="深入", edge="临界", afterglow="余韵", rest="休息")
_PLACES = {
    "卧室": r"卧室|被窝|床上|床边|床头(?!灯)",
    "浴室": r"浴室|浴缸|淋浴|洗手台|浴房",
    "客厅": r"客厅", "车内": r"车内|车里|车厢|副驾", "户外": r"户外|公园|街上|街边|路边|海边",
    "玄关": r"玄关", "衣帽间": r"衣帽间",
}
_POSES = {"躺着": r"躺|卧着|侧卧|被窝里|趴在床", "坐着": r"坐[着在到下起]|对坐|半坐", "站着": r"站[在着起]|起身|走到"}
_PROPS = {
    "床": r"床[上边沿单铺]|床头(?!灯)|被窝", "沙发": r"沙发", "椅": r"椅|座位",
    "灯": r"灯", "水杯": r"杯|温水|递水|倒水", "手机": r"手机",
    "毯子": r"毯|被子|被窝|被角", "靠垫": r"靠垫|靠枕|枕头",
    "音乐": r"音乐|舞曲|歌声", "窗": r"窗", "镜子": r"镜前|镜面|镜子|落地镜",
    "毛巾": r"毛巾|浴巾", "道具": r"吸管|卡片|扑克牌",
}
# 只排除明确用人或身体作替代、或直接作比喻的物品。不能因一句里有“像”就跳过整句。
_FIGURATIVE_PROP = re.compile(
    r"(?:(?:[你我他她]|自己|肩膀?|胳膊|手臂|臂弯|怀抱|膝盖|大腿|胸膛)"
    r"(?:(?:来|暂时)?当(?:作|成|做)?|充当|就是|是)"
    r"|(?<!好)像|如同|宛如|犹如|好比|堪比)"
    r"(?:一?会儿?|一下)?(?:[你我他她]的)?(?:一?[个条张盏面把只床扇])?(?:人形|暖暖的|柔软的|小)?"
    r"(?:枕头|靠枕|靠垫|毯子|毛毯|被子|沙发|椅子|镜子|窗户|夜灯|灯|音乐|水杯|毛巾|浴巾)"
)


def _scene_props(text: str) -> set[str]:
    literal = _FIGURATIVE_PROP.sub(" ", text)
    return {key for key, pattern in _PROPS.items() if re.search(pattern, literal)}


_OUT = re.compile(r"出门|出去|散步|走一段|走两步|走走|下楼|去公园|[去到]外[面边头]|往外走|去街上")
_RISE = re.compile(r"起身|站起|站到|下床|迈[出开]|跨出|探出一步|走到|挪步|起床")
_DANCE = re.compile(r"邀舞|跳舞|跳两步|共舞|跳(?:一)?[支段个]舞")
_PLAY = re.compile(r"游戏|猜拳|猜[猜左一]|像不像你|模仿[语表]|接故事|故事的开头|交换问|交换提问|一人[提问]|换我问|换你问|这回让你问|看谁先|轮到你示范|示范换手|对视挑战")
_RESET_DISTANCE = re.compile(r"试探.{0,5}迈|多远最|靠近又停住|剩下.{0,6}距离|[走迈]近|慢慢缩短距离|还要近一点|距离交给你")
_CLOSE = re.compile(r"贴[在着紧近得]|靠在|依偎|相拥|抱[住紧着]|凑近|搂着|挨着|搭住.{0,3}肩|怀里")
_PAST = re.compile(r"昨天|昨晚|上次|以前|曾经|回忆|记得|明天|下次|下回|以后|假如|假设|如果|要是|比如|说过|提过")
_NEG = re.compile(r"别(?!人)|不(?:想|要|去|用|能|许|起|出|再|是|愿|打算)|没(?:有|去|在)|拒绝|禁止")
_PLAN = re.compile(r"想去|想要|打算|准备|要不要|能不能|可以|希望|要去|想[起出躺坐从换]|[吗吧？?]|^(?:我们|咱们|我)?(?:去|换到|移到|回到)(?!了)")
_TRAVEL = re.compile(r"去|换到|移到|到.{1,5}去|转场|回到|走进")
_CONTINUE = re.compile(r"气息|呼吸|节奏|慢慢|不急|不催|别催|别抢|不抢|等.{0,6}来吧|跟着你|由你|交给你|听你的|继续|靠在|贴近|依偎|抱紧|凑近|软着|心跳")


_RHETORICAL = re.compile(r"为什么|为何|难道|干[吗嘛]|凭什么|怎么(?:每次|又|还|总|老|非|要|一直|都|会|可能|动不动)")
_DIRECTION = re.compile(
    r"(?P<slow>别再?催|不要催|不催|慢一?点|慢些|慢慢|不急|放慢|别抢|不抢)"
    r"|(?P<fast>快一?点|快些|加快|赶快|催促你|快慢交替|提速)"
    r"|(?P<other>让出主导|你来[吧带主]|你先|你来$|听你的|等.{0,6}来吧|交给你|跟着你)"
    r"|(?P<self>接过引导|换我来|我来带|我来主导|这次我来|我先带)"
)
_DIRECTION_LABELS = {"slow": "放慢", "fast": "加快", "other": "伴侣带领", "self": "用户带领"}


def _scene_clauses(text, *, facts=False):
    """先判断整句的反问、假设和回忆，再拆分逗号。转折后的陈述单独判断。"""
    for sentence in re.split(r"(?<=[。！？!?；;\n])|但是|不过|而是|但|[，,](?=今天|现在已经)", _QUOTED.sub("", text)):
        if _PAST.search(sentence) or _RHETORICAL.search(sentence):
            continue
        for part in re.split(r"[，,（）()→]", sentence):
            part = part.strip("。！；;!\n ")
            if not part:
                continue
            if facts and _PLAN.search(part):
                # “要不要去浴室，站在镜子前看看？”的后半句仍在提议之内。
                break
            yield part


def _directions(text, *, candidate=False):
    # 提议和引语不作为已发生的事实，但候选台词里的提议、引语和动作摘要都要受限。
    parts = (re.split(r"[，,。！？!?；;\n（）()→]|但是|不过|而是|但", text)
             if candidate else _scene_clauses(text))
    for part in parts:
        for match in _DIRECTION.finditer(part):
            prefix = part[:match.start()].replace("要不要", "")
            negative = bool(_NEG.search(prefix) or re.search(r"不(?:会|必|该|让|换|准|可以)|不$", prefix))
            yield match.lastgroup, negative


# 仅用于取材。只看当前一问一答，不用旧台词和剧本决定本轮重点。
_COUNT_TASK = re.compile(r"数了?(?:一数|个|[一二两三几\d]+)?(?:节拍|拍)|(?:你来|一起|咱们|轮流|你先)打[个节]?拍子|数到[一二两三\d]")
_SIGNAL_TASK = re.compile(r"暗号|约定.{0,4}手势|捏两下就停")
_COMFORT = re.compile(r"(?:腰|肩|脖子|背|姿势|体位|侧躺).{0,10}(?:累|酸|疼|痛|舒服|难受|费劲|使劲)|硌着|压疼")
_REST_REQUEST = re.compile(
    r"(?:^|[，。！？；（）、\s])(?:我(?:想|要|需要)?|我们|咱们)?(?:先|想|要)?(?:歇[一会下歇]|休息(?:[一会下]|(?=$|[，。！；）吧了]))|缓一缓|停一下)"
    r"(?![^，。！？；）]*[吗？?])"
)
_BREAK = re.compile(r"换个话题|聊点别的|先不聊|不想继续|不要继续|不继续|到此为止|结束互动|先停下|转场|离开这里|走进|走出")
_FOCUS_LABELS = {
    "comfort": "回应身体的不适，减轻负担，照顾当前姿态",
    "slow": "回应放慢的要求或承诺，保持舒缓",
    "count": "接住刚才的数拍邀请，一起配合节拍",
    "signal": "回应刚才提到的手势或暗号",
    "still": "保持当前姿态，不另换动作",
    "lead": "回应伴侣带领的意愿，配合对方",
    "take": "回应对方的邀请，由用户带领",
    "confirm": "双方对谁带领的想法不同，先商量，不擅自交换",
    "rest": "停下来休息，舒缓陪伴",
}


def _turn_focus(user, reply):
    if any(_REST_REQUEST.search(s) and not _PAST.search(s)
           for t in (user, reply) for s in re.split(r"(?<=[。！？!?])", t)):
        return "rest"
    for text, partner in ((reply, True), (user, False)):
        for part in reversed(re.split(r"[。！？!?\n]", text)):
            if _PAST.search(part) or _RHETORICAL.search(part):
                continue
            if re.search(r"别动|不要动|保持这个姿势|保持不动", part):
                return "still"
            if _COMFORT.search(part):
                return "comfort"
            if _COUNT_TASK.search(part) and not re.search(r"别数|不要数|不数|不用数", part):
                return "count"
            if _SIGNAL_TASK.search(part) and not _NEG.search(part):
                return "signal"
            if re.search(r"让我来|由我来", part) and not _NEG.search(part):
                return "lead" if partner else "take"
            for cue, negative in reversed(list(_directions(part.strip('“”「」"')))):
                if negative:
                    continue
                if cue == "slow":
                    return "slow"
                if cue in ("self", "other"):
                    return "lead" if (cue == "self") == partner else "take"
                break
    return ""


# 只给本地补位分流，不改取材阶段、模型输入或具体行为许可。
def _local_topic(user, reply, rows=(), focus=""):
    # 仅当双方都是简短承接语时，回看本场最近两轮完整对话。只借用补位方向。
    def ack(text):
        return re.fullmatch(r"(?:嗯+|唔+|哦+|好[呀啊吧的哇]?|真好|挺好[的]?|是[啊呀的]|我也是|我也觉得)[。！!…~～]*",
                            str(text or "").strip())

    inherited = False
    for offset in (4, 6):
        if len(rows) < offset or not (ack(user) and ack(reply)):
            break
        pair = rows[-offset:2 - offset]
        if pair[0].get("r") != "user" or pair[1].get("r") != "bot":
            break
        user, reply = (str(row.get("t") or "") for row in pair)
        inherited = True

    if inherited:
        focus = _turn_focus(user, reply)
    topic = _pair_topic(user, reply)
    if topic == "silent" or not focus or (focus == "rest" and topic in ("ended", "cuddle")):
        return topic
    # 不让聊过的内容覆盖明确的节奏、休息或其他指令。当前轮的重点由 scene.focus 提供。
    return focus if inherited and focus in ("slow", "rest") else ""


def _pair_topic(user, reply):
    parts = [p for text in (user, reply) for p in _scene_clauses(text)]
    resting = any(re.search(r"休息|歇会|缓一缓|靠一会|躺一会", p) and not _NEG.search(p) for p in parts)
    for part in reversed(parts):
        if re.search(r"(?:不想|不要|别|不用|先不|不)(?:再)?(?:说话|出声|聊天|聊了)|"
                     r"安静(?:地)?(?:一会|陪|待|呆)|想安静", part) and not re.search(r"不想安静|不要安静|吗|[？?]", part):
            return "silent"
        # 最新的否定或纠正会推翻前文，不能跳过它继续命中旧事实。
        if re.search(r"松开怀抱|离开怀抱|不想抱|别抱|不要抱|不想聊|不想写|不写稿|重新打开|又打开|"
                     r"没(?:有)?(?:关|停|收|结束|抱)|不(?:想|要|用)?(?:休息|歇|缓)|不聊这个", part):
            return ""
        if _NEG.search(part) or re.search(r"还没|等到|打算", part):
            continue
        if re.search(r"现在就写|开始写|写完了|写好了|正在写", part):
            return ""
        if (re.search(r"写稿|赶稿|改稿|稿子", part)
                and re.search(r"再写|再改|再赶|等会|一会|待会|稍后|晚点|先放", part)):
            return "writing"
        if re.search(r"聊聊|聊天|聊会|陪.{0,5}(?:说|聊)|说说话|说会儿?话|想听你|听你说|说给我听|我听着", part):
            return "talk"
        if _PLAN.search(part):
            continue
        if re.search(r"关了就好|关(?:掉|好)了(?:$|[啊呀呢啦]|.{0,4}玩具)|已经关了$|玩具.{0,3}关了$|"
                     r"关(?:掉)?(?:.{0,4}玩具|它)了$|收好了$|收起来了|停下来了|已经停了|结束了", part):
            return "ended"
        if resting and re.search(r"抱着|相拥|拥在|搂着|依偎|在.{0,3}怀里", part):
            return "cuddle"
    if not resting and any(re.search(r"陪着?[你我]", p) and not _NEG.search(p) for p in parts):
        return "talk"
    return ""


class ChoiceScene(NamedTuple):
    """只在生成当轮使用。没有证据的条件保持未知，不决定互动许可。"""
    place: str
    pose: str
    close: bool
    continuing: bool
    pace: str
    lead: str
    props: frozenset[str]
    intent: frozenset[str]
    denied: frozenset[str]
    focus: str = ""
    continues_turn: bool = False
    interrupted: bool = False
    local_topic: str = ""

    def summary(self) -> str:
        facts = [self.place, self.pose, "已经贴近" if self.close else "",
                 "承接当前互动" if self.continuing else "", self.pace, self.lead]
        if self.props:
            facts.append("已有环境线索 " + "、".join(sorted(self.props)))
        facts.append("用户本轮提议 " + "、".join(sorted(self.intent)) if self.intent else "无明确转场提议")
        if self.denied:
            facts.append("避免 " + "、".join(sorted(self.denied)))
        return "当前情境（未提及的条件未知）：" + "，".join(v for v in facts if v)


def _last_fact(text, patterns):
    matches = [(m.start(), key) for key, pat in patterns.items() for m in re.finditer(pat, text)]
    return max(matches)[1] if matches else ""


def infer_scene(setting="", rows=(), user="", *, deep=False, numbered=False, prior=None, selected=False) -> ChoiceScene:
    """设定提供初值，实际动作按先后更新。提问、回忆、拒绝和转场意向不改写已发生的事实。"""
    place = pose = pace = lead = ""
    close = False
    props, intent, denied = set(), set(), set()
    if prior:
        place, pose, close = prior.place, prior.pose, prior.close
        props.update(prior.props)
        setting = ""
    recent = []
    for role, text in [("setting", setting), *((r.get("r"), str(r.get("t") or "")) for r in rows)]:
        for part in _scene_clauses(text, facts=True):
            if _NEG.search(part):
                continue
            target = _last_fact(part, _PLACES)
            if target and target != place:
                if place:
                    props.clear()
                    pose, close = "", False
                place = target
            pose = _last_fact(part, _POSES) or pose
            if re.search(r"退开|分开|松开怀抱|拉开距离|离开怀抱|隔着一段", part):
                close = False
            elif _CLOSE.search(part):
                close = True
            props.update(_scene_props(part))
        if role != "setting":
            recent.append(text)
    latest = "\n".join(recent[-6:])
    last_user = next((str(r.get("t") or "") for r in reversed(rows) if r.get("r") == "user"), "")
    spoken = user or last_user
    for part in _scene_clauses(user):
        neg = _NEG.search(part.replace("要不要", ""))
        dest = denied if neg else intent
        for name, pat in (("外出", _OUT), ("起身", _RISE), ("跳舞", _DANCE), ("游戏", _PLAY)):
            if pat.search(part):
                dest.add(name)
        if neg and "离开" in part:
            # “不想离开卧室”拒绝的是离场，卧室仍是可用地点。
            denied.add("外出")
        elif _TRAVEL.search(part) or neg:
            target = _last_fact(part, _PLACES)
            if target and (neg or target != place):
                dest.add(target)
        if re.search(r"算了|改天|还是不要|今天不行|取消|下次再", part):
            denied.update(intent)
        if re.search(r"坐起|坐到|坐一下|坐下", part):
            dest.add("坐起")
    if "起身" in denied:
        denied.update(("外出", "跳舞"))
    intent.difference_update(denied)
    # 只对同一种方向应用否定，不能从“不想让你带”反推同意其他动作。
    for cue, negative in _directions(spoken):
        label = _DIRECTION_LABELS[cue]
        if negative:
            denied.add(label)
        else:
            denied.discard(label)
        if cue in ("slow", "fast"):
            if negative:
                pace = "保持节奏，不" + label
            else:
                pace = "保持舒缓，不催促" if cue == "slow" else "希望加快节奏"
        elif not negative:
            lead = "由" + label
        elif lead == "由" + label:
            lead = ""
    if not pace:
        previous = [cue for cue, neg in _directions(latest[-180:]) if cue in ("slow", "fast") and not neg]
        if previous and previous[-1] == "slow":
            pace = "回应刚才的舒缓节奏"
    continuing = bool(deep or close or numbered or selected or _CONTINUE.search(latest) or pace or lead)
    reply = str(rows[-1].get("t") or "") if rows and rows[-1].get("r") == "bot" else ""
    focus = _turn_focus(spoken, reply)
    if ((focus == "lead" and (lead == "由用户带领" or "伴侣带领" in denied))
            or (focus == "take" and (lead == "由伴侣带领" or "用户带领" in denied))):
        focus = "confirm"
    # 旧的距离、节奏等只说明场景背景。延续深入另需本轮证据。
    current = "，".join(part for text in (spoken, reply) for part in _scene_clauses(text))
    interrupted = bool(focus == "rest" or (intent - {"起身", "坐起"}) or _BREAK.search(current)
                       or any(_WITHDRAW.fullmatch(p) for p in current.split("，")))
    linked = bool(numbered or selected or focus or _CLOSE.search(current)
                  or re.search(r"气息|呼吸|节奏|不催|不抢|算数|就这样|保持这样|跟着你|听你的|侧过身|挪出.{0,4}位置|继续[吧。！]?$", current))
    return ChoiceScene(place, pose, close, continuing, pace, lead, frozenset(props),
                       frozenset(intent), frozenset(denied), focus, linked, interrupted,
                       _local_topic(spoken, reply, rows, focus))


# 标签只负责选择相关素材与补位方向，不用动作摘要冒充对最新一句的回应。
_FOCUS_REPLY = {
    "comfort": r"腰|酸|累|疼|舒服|姿势|侧[卧身躺着]|省力|使劲|歇|放松|垫|托住|调整|支撑|停一",
    "slow": r"算数|答应|慢|不急|不抢|不催|不加快|等你|听你的|按你|放缓|节奏|呼吸|快慢",
    "count": r"拍|数|一起|一[—…，。]|二[—…，。]|跟上|节奏|抢先",
    "signal": r"暗号|信号|手势|示意|捏|两下|点头",
    "still": r"不动|就这样|保持|不换|不挪|安静|等你|静静|不着急",
    "lead": r"你来|你先|由你|交给你|等你|配合|听你的|跟[着上]",
    "take": r"我来|我先|跟着我|交给我|带你|接过|由我",
    "confirm": r"商量|轮流|谁|怎么|想法|一起",
    "rest": r"休息|停|歇|缓|放松|陪|安静|累|舒服",
}


def _fits_focus(text, scene, phase):
    focus = "rest" if phase in ("rest", "afterglow") else scene.focus
    if not focus and phase not in ("deep", "edge"):
        return True
    # 仅拦截明确插入的新任务或矛盾动作，创作不必复述关键词。
    if focus != "signal" and _SIGNAL_TASK.search(text):
        return False
    if focus != "count" and _COUNT_TASK.search(text):
        return False
    if focus == "count" and _COMFORT.search(text) and not re.search(_FOCUS_REPLY[focus], text):
        return False
    if focus == "still" and re.search(r"翻身|挪动|换[个下]?姿势|坐起|站起|转身|转到|加快|侧了侧身", text):
        return False
    return True


def _fits_scene(text: str, scene: ChoiceScene | None, phase: str) -> bool:
    if scene is None:
        return True
    if not _fits_focus(text, scene, phase):
        return False
    # 检查整句，避免括号里只是“牵手”，台词却突然要求离场。
    active = scene.continuing or phase in ("deep", "edge", "rest", "afterglow")
    for key, pat in (("外出", _OUT), ("跳舞", _DANCE), ("游戏", _PLAY), ("起身", _RISE)):
        if not pat.search(text):
            continue
        if key in scene.denied:
            return False
        if key in scene.intent or (key == "起身" and (scene.intent & {"外出", "跳舞"} or scene.intent.intersection(_PLACES))):
            continue
        if key == "游戏" and not active:
            continue
        if key == "起身" and not active and scene.pose != "躺着":
            continue
        if key == "外出" and scene.place == "户外" and not re.search("出去|出门|下楼", text):
            continue
        if key == "跳舞" and not active and scene.pose == "站着" and "音乐" in scene.props:
            continue
        return False
    if active and _RESET_DISTANCE.search(text) and not scene.intent:
        return False
    if (scene.close and re.search(r"先走近|走到你面前|重新靠近|试探.{0,5}距离|往前挪一步", text)
            and "起身" not in scene.intent):
        return False
    for cue, negative in _directions(text, candidate=True):
        if negative:
            continue
        if _DIRECTION_LABELS[cue] in scene.denied:
            return False
        if cue == "fast" and ("舒缓" in scene.pace or scene.focus in ("slow", "comfort")):
            return False
        if (cue == "self" and scene.lead == "由伴侣带领"
                or cue == "other" and scene.lead == "由用户带领"):
            return False
    if re.search(r"转对坐|面对面坐|并肩坐|换座|交换座位|俯身平视|调整坐姿|坐起来", text):
        if "坐起" in scene.denied or (scene.pose == "躺着" and not scene.intent & {"起身", "坐起"}):
            return False
    for place, pattern in _PLACES.items():
        if re.search(pattern, text) and (place in scene.denied or
                (place != scene.place and place not in scene.intent)):
            return False
    missing = _scene_props(text) - scene.props
    if "卧室" in scene.intent:
        missing.discard("床")
    return not missing


class Materials(NamedTuple):
    phase: str
    allowed: frozenset[str]
    actions: list[Choice]
    ideas: list[str]
    preference: Choice | None
    label: str
    mode: int
    ongoing: frozenset[str] = frozenset()
    invitations: tuple[str, ...] = ()
    scene: ChoiceScene | None = None
    carry_deep: bool = False


# 优先方向排在前面。每个方向先出一项，避免同一类填满整轮。
_PHASE_POOLS = {
    "idle": ("posture", "near", "tease", "lead", "care", "explore"),
    "warming": ("tease", "lead", "combo", "posture", "near", "pace", "care"),
    "deep": ("adult", "posture", "lead", "pace", "combo", "tease", "near", "care"),
    "edge": ("pace", "combo", "lead", "adult", "near", "care"),
    "afterglow": ("care", "pace", "near", "explore"),
    "rest": ("care", "explore"),
}
_SOFT = {"由动转静", "呼吸合拍", "渐渐放轻", "一起收尾", "延长间隔",
         "轻拍后背", "额头相抵", "并肩", "轻唤名字", "偏头倾听"}
_CALM_EXPLORE = {"哼旋律", "听环境声", "约定手势", "手指取景", "眨眼暗号", "描轮廓"}

# 一般性的场景授权、已解锁偏好、模型台词都不能代替对具体行为的同意。
_INTENT = {
    "oral": r"口交|口爱|口部刺激",
    "manual": r"手部(?:刺激|爱抚)|用手(?:给我|帮我|为你|给你)?(?:刺激|爱抚)|手上的爱抚",
    "penetration": r"性交|插入|进入体内|骑乘|后入|体位",
    "chest": r"(?:爱抚|轻抚|抚摸|触碰|摸摸?|揉).{0,4}(?:胸部|乳房|胸口|胸前|胸)|胸部(?:触碰|爱抚)",
    "thigh": r"大腿内侧|腿根",
    "hip": r"臀部|臀侧|臀腰",
    "blindfold": r"眼罩|蒙眼",
    "ribbon": r"轻缚|绑住|束缚|丝带|领带",
    "toy": r"情趣(?:玩具|用品)|震动棒|按摩棒|跳蛋",
}
_EXPLICIT = dict(_INTENT, chest=_INTENT["chest"] + r"|乳房")
# 模型也可能原样返回库中台词而省略摘要，仍按该条目标注的范围筛选。
_ADULT_SCOPE = {value: need for name, text, need in _ACTIONS["adult"] for value in (name, text)}
_REQUIRES = {
    "x_oral": "oral", "x_manual": "manual", "x_penetration": "penetration",
    "x_top": "penetration", "x_rear": "penetration", "x_chest": "chest",
    "x_ribbon": "ribbon", "x_blindfold": "blindfold", "x_toy": "toy",
    "胸部与胸口": "chest", "臀部与尾骨": "hip",
}
# 只在已具备相应情境时采用专属场景和道具素材。
_CONTEXT = {
    "露出与公开冒险": r"私下|只剩我们|只有我们|窗帘",
    "车内与密闭空间": r"停车|车子停|车停|熄火|停稳",
    "隔墙偷欢压声": r"隔墙|压低|小声|安静",
    "镜前直视": r"镜前|镜子|镜面|落地镜",
    "蒙眼与轻度束缚": r"眼罩|蒙眼|丝带|领带",
    "通话与远程暗撩": r"电话|话筒|通话|远程",
    "镜头记录与留痕": r"镜头|相机|留影|拍照",
    "衣装半褪与装扮": r"衣帽|装扮|换衣|衣服|外套",
    "成年身份扮演": r"扮演|入戏|角色扮演",
    "浴室水汽纠缠": r"浴室|水汽|洗澡",
    "微醺与半梦缠绵": r"微醺|困了|酒|半梦",
    "深夜雨夜独处": r"雨声|下雨|雨夜|深夜",
    "x_outfit": r"衣服|衣着|装扮", "x_stockings": "丝袜", "x_shirt": "衬衫",
    "x_half_undress": r"外衣|外套|半褪", "x_cosplay": r"造型|装扮|扮演",
    "x_collar": r"项圈|颈饰", "x_heels": "高跟鞋", "x_bath": r"浴室|洗澡",
    "x_sofa": "沙发", "x_light": "灯",
}
_SHARED = {
    "x_ear": "耳垂与耳根", "x_chest": "胸部与胸口", "x_neck": "颈侧与锁骨",
    "x_waist": "腰侧与后腰", "whisper": "耳边低语", "x_bath": "浴室水汽纠缠",
    "x_ribbon": "蒙眼与轻度束缚", "x_blindfold": "蒙眼与轻度束缚",
    "x_deep": "舌尖与唇齿", "x_praise": "直球偏爱夸赞",
}


def _family(key: str) -> str:
    base = key.partition(">")[0].partition("+")[0]
    return _SHARED.get(base, base)


# 只认明确请求开头及紧随其后的动作，不在一句话里任意拼接“我想”和行为关键词。
_REQUEST = re.compile(
    r"^(?:现在|今晚|今天|这次|那)?(?:我(?:现在|也)?(?:愿意|同意|想要?|希望|要)|"
    r"我们(?:都同意|继续|可以)|请你|可以继续|继续刚才的)"
    r"(?:现在|这次|先|再|第一次|一起|和你|跟你|让你|帮我|给你|为你|试试|尝试|试一下|"
    r"继续|接着|刚才的?|刚刚的?|之前的|进行|做|来点|来一次|一下|慢慢|轻轻)*"
)
_DEFER = re.compile(r"如果|假如|比如|要是|假设|以后|下次|明天|改天|有机会|等到|哪天|将来|回头再")
_WITHDRAW = re.compile(
    r"(?:不了|不(?:太)?(?:行|可以|方便|愿意?|想|要|做|同意|是现在|合适)(?:继续|试了?)?|先不|没(?:有)?准备好|"
    r"算了|别|停下|取消|暂缓|再说)(?:了|吧|啦|啊)?$"
)


def _permitted_actions(owner_text: str, *, continuing_only: bool = False) -> frozenset[str]:
    """只取当轮本人明确提出的动作。无对象的撤回作用于前文，具名拒绝只排除对应行为。"""
    allowed, denied = set(), set()
    raw = re.sub(r"\s+", "", _QUOTED.sub("", owner_text[:2000]).replace("\n", "。"))
    for sentence in re.split(r"[。；;！!]", raw):
        if _DEFER.search(sentence):
            continue
        for part in re.split(r"[，,]|但是?|不过|然而", sentence):
            if re.search(r"不|没|拒绝|别|停下|避免|跳过|取消|算了|暂缓|再说", part):
                targets = {k for k, pattern in _INTENT.items() if re.search(pattern, part)}
                if targets:
                    denied.update(targets)
                elif _WITHDRAW.search(part):
                    denied.update(allowed)
                continue
            if re.search(r"[?？吗]|知道|谈谈|讨论|聊聊|了解|意思|解释|问|看法|是什么|为什么|怎么|听说|以前|昨天|曾经|上次", part):
                continue
            if allowed and part.startswith("也想"):
                part = "我" + part
            request = _REQUEST.match(part)
            if not request or (continuing_only and not re.search(r"继续|接着", request.group())):
                continue
            for item in re.split(r"、|以及|和", part[request.end():]):
                if re.match(r"插入(?!$|式|体内|互动|吧|一下)", item):
                    continue
                target = re.sub(r"^(?:触碰|抚摸|爱抚|轻抚|戴上?|使用|试用|用(?:一下)?)(?:你的|我的)?", "", item)
                allowed.update(k for k, pattern in _INTENT.items() if re.match(pattern, item) or re.match(pattern, target))
    return frozenset(allowed - denied)


# 初次尝试只开放确认、邀请类条目。其他条目要有对应行为已开始的依据。
_FIRST_ACTIONS = {"胸部触碰", "大腿内侧触碰", "隔衣爱抚", "口交前确认", "坐姿体位"}
_FOLLOWUP_SCOPE = {value: need for name, text, need in _ACTIONS["adult"]
                   if name not in _FIRST_ACTIONS for value in (name, text)}
_FOLLOWUP_WORDS = re.compile(r"刚才|刚刚|方才|接着|继续|换人|换位|暂停|停下|结束|间歇|恢复|放慢|放轻|调整|加快")
_ADVANCE = re.compile(
    r"再来一[轮次回遍局]|再来(?:吧|吗|一次)|(?:继续|接着|恢复)(?!休息|歇|抱着|陪|听|说|聊|睡|靠着|躺)"
    r"|重新开始|再开始|换你主动|加快|加重|用力|加深|别停|吻(?!合)|亲(?:亲|你|我|上|了|一下|一口)"
    r"|挑逗|撩拨|翻身压|压上来|咬.{0,3}耳|解开衣"
)
# 暂停时，库外创作还需在实际动作里有照顾、休息或安静陪伴的依据。
_CALM_ACTION = re.compile(
    r"歇|休息|安静|静静|陪|等你|轻声|柔声|低声|轻拍|拍.{0,4}背|抱|依偎|靠着|靠在|相拥|"
    r"水|茶|杯|毛巾|靠垫|枕|毯|被子|呼吸|放松|擦汗|闭眼|微笑|点头|牵.{0,4}手|握.{0,4}手"
)


def _within_scope(text: str, allowed: frozenset[str], resting: bool, ongoing=frozenset()) -> bool:
    if resting and _ADVANCE.search(text):
        return False
    # 原样台词、动作摘要和组合中的每一步都要检查。改写后的回顾和续接还要核对行为种类。
    for step in re.split(r"[\n→]", text):
        if step in _ADULT_SCOPE and _ADULT_SCOPE[step] not in allowed:
            return False
        if step in _FOLLOWUP_SCOPE and _FOLLOWUP_SCOPE[step] not in ongoing:
            return False
    scope = ongoing if _FOLLOWUP_WORDS.search(text) else allowed
    return not any(key not in scope and re.search(pattern, text) for key, pattern in _EXPLICIT.items())


def _dynamic_variants(label: str, *, active: bool) -> tuple[str, ...]:
    """现有成长系统已校验并命名的部位、工具、地点与回应组合，沿用实际动作含义。"""
    name = label.replace("你", "我") if active else label
    if active:
        return (
            f"（把选择留给你）你想试试「{name}」吗？",
            f"（顺着你的动作轻轻回应）刚才「{name}」那一下，我注意到了。",
            f"（把动作放慢一拍）「{name}」之后，我们换个节奏好吗？",
        )
    return (
        f"（停下来先问你）你想怎么试试「{name}」？",
        f"（抬头看你的表情）刚才「{name}」的感觉怎么样？",
        f"（向你伸出手）这次的「{name}」，换你带领好吗？",
    )


def _conflicts(c: Choice, conflict_fn: Callable[[str], bool] | None) -> bool:
    return bool(conflict_fn and (conflict_fn(c.text) or any(
        conflict_fn(part) for part in c.action.split("→") if part
    )))


def prepare_materials(
    phase: str, resting: bool, *, history=(), traits=(), xp=None, setting="",
    owner_text="", deep=False, exhausted=False, responded=(), blocked=(), conflict_fn=None,
    scene: ChoiceScene | None = None, openers=(), previous_deep=False,
) -> Materials:
    """一次准备本轮模型灵感和本地候选。没有历史写入、额外模型调用或偏好结算。"""
    if scene is None and (setting or deep or owner_text):
        scene = infer_scene(setting, user=owner_text, deep=deep)
    if scene and scene.focus == "rest" and not resting:
        resting = exhausted = True
    allowed = _permitted_actions(owner_text) if not resting else frozenset()
    # 深入阶段本身、上轮菜单和剧本都不证明某一行为已发生。
    ongoing = frozenset()
    if allowed:
        observed = {_REQUIRES[k] for k in responded if k in _REQUIRES}
        ongoing = allowed & (observed | _permitted_actions(owner_text, continuing_only=True))
    # 提议只影响本轮。已经在进行的互动才可传递取材深度，绝不传递 allowed / ongoing。
    interrupted = bool(scene and scene.interrupted)
    inherited = bool(previous_deep and scene and scene.continues_turn and not interrupted)
    if resting:
        stage = "rest" if exhausted else "afterglow"
    elif phase in ("edge", "owner_first"):
        stage = "edge"
    elif deep or allowed or inherited:
        stage = "deep"
    elif phase == "warming" or (scene and scene.continuing):
        stage = "warming"
    else:
        stage = "idle"
    carry_deep = stage == "deep" and not interrupted and bool(deep or ongoing or inherited)
    skipped, picked = _recent_actions(history)
    avoid = {key for c in skipped + picked for key in _kinds(c)}
    recent = [c.preference_key for b in history[-HISTORY_ROUNDS:] for c in b["options"] if c.preference_key]
    selected = {c.preference_key for c in picked if c.preference_key}
    pools = dict(_ACTIONS, near=_NEAR, care=_CARE, explore=_EXPLORE)
    actions = []
    groups = []
    for group in _PHASE_POOLS[stage]:
        options = []
        for name, text, *requirements in pools[group]:
            if requirements and not (allowed if name in _FIRST_ACTIONS else ongoing).issuperset(requirements):
                continue
            if resting and group == "explore" and name not in _CALM_EXPLORE:
                continue
            if resting and group in ("near", "pace") and name not in _SOFT:
                continue
            if group == "combo" and "音乐" in name and not re.search(r"音乐|歌|曲|旋律", setting):
                continue
            if group == "combo" and "回吻" in name and "kiss" not in responded:
                continue
            if group == "posture" and re.search(r"侧卧|半坐|坐起", name) and not re.search(r"躺|床|沙发|卧", setting):
                continue
            options.append(Choice(text, name))
        random.shuffle(options)
        if options:
            groups.append(options)
    for i in range(max(map(len, groups))):
        actions.extend(pool[i] for pool in groups if i < len(pool))

    def usable(c: Choice) -> bool:
        return (not (_kinds(c) & avoid)
                and not any(word and word in c.action + c.text for word in blocked)
                and _within_scope(c.action + "\n" + c.text, allowed, resting, ongoing)
                and not _conflicts(c, conflict_fn))

    # 先从剧本开场提取可用动作，再按情境取不同方向。原句和偏好台词不送入提示词。
    ideas = []
    idea_keys = set()
    seeds = [Choice(line, _body(line)[:24]) for line in openers if line.startswith(("（", "("))]
    for c in seeds + sorted(actions, key=lambda item: -_relevance(item, scene, stage)):
        if len(ideas) >= CANDIDATE_COUNT:
            break
        if not usable(c) or not _fits_scene(c.action + "\n" + c.text, scene, stage):
            continue
        keys = _kinds(c)
        if keys & idea_keys:
            continue
        ideas.append(c.action)
        idea_keys.update(keys)
    # 偏好只供提示方向和辨别名额，不能直接插入菜单。
    sources = [(name, name, False) for name in traits if name.strip(" ?？")]
    sources.extend((key, label, True) for key, label in (xp or {}).items() if label.strip(" ?？"))
    # 模型只参考一个方向，但判断通用动作是否占用偏好名额时，要覆盖全部已解锁的对应项。
    invitations = tuple(key for key in _INVITATIONS if key in (xp or {}))
    random.shuffle(sources)

    def priority(item):
        key = _family(item[0])
        return (max((i for i, used in enumerate(recent) if used == key), default=-1),
                item[0] not in responded)
    sources.sort(key=priority)
    for key, label, active in sources:
        if resting and key not in ("x_cuddle", "x_care", "温柔低哄", "微醺与半梦缠绵"):
            continue
        if not resting and key in ("x_cuddle", "x_care"):
            continue
        base = key.partition(">")[0]
        if base.startswith("at:"):
            _, place, base = base.split(":", 2)
            if place not in setting:
                continue
        parts = base.split("+")
        if any(k in _CONTEXT and not re.search(_CONTEXT[k], setting) for k in parts):
            continue
        if any(k in _REQUIRES and _REQUIRES[k] not in allowed for k in parts):
            continue
        if not _within_scope(label, allowed, resting, ongoing) or (conflict_fn and conflict_fn(label)):
            continue
        family = _family(key)
        variants = (_XP_VARIANTS if active else _TRAIT_VARIANTS).get(key)
        if not variants:
            variants = _dynamic_variants(label, active=active)
        mode = 2 if family in selected else 1 if key in responded else 0
        if mode and any(k in _REQUIRES and _REQUIRES[k] not in ongoing for k in parts):
            mode = 0
        for index in dict.fromkeys((mode, 0)):
            c = Choice(variants[index], preference=True, preference_key=family)
            if _sanitize_choice_item(c.text) and usable(c) and _fits_scene(c.text, scene, stage):
                return Materials(stage, allowed, actions, ideas, c, label, index, ongoing, invitations, scene, carry_deep)
    return Materials(stage, allowed, actions, ideas, None, "", 0, ongoing, invitations, scene, carry_deep)


_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"')
# 顿号连接同一分句内的并列动作，先判断整句的否定范围，再识别各动作。
_CLAUSE = re.compile(r"[，,（）()*。；;！!\n]|但是|不过|而是")
# 部位用于本轮拒绝和偏好上限，不用它代替动作本身。
_SITES = {
    "耳朵": r"耳垂|耳朵|耳尖|耳根|耳廓|耳侧|耳后",
    "胸口": r"胸口|胸部|胸前",
    "颈侧": r"脖子|颈侧|后颈|颈窝",
    "腰侧": r"腰侧|后腰|腰间",
    "手腕": r"手腕|腕间",
}


def declined_actions(raw: str) -> set[str]:
    """补充当轮明确说出的动作与部位，不记入偏好或跨轮限制。"""
    declined: set[str] = set()
    for clause in _CLAUSE.split(_QUOTED.sub("", raw[:2000])):
        match = re.search(r"(?<![特分区级])别(?!人|的)|不想|不要|不许|不喜欢|不准|讨厌|拒绝", clause)
        if match and not re.search(r"要不要|想不想|比如|举例|你说过", clause):
            target = clause[match.end():]
            for part in target.split("、"):
                declined.update(_kinds(Choice(part)) & _ALIASES.keys())
            declined.update(name for name, pattern in _SITES.items() if re.search(pattern, clause))
    return declined


def conflicts_with(text: str, declined: set[str]) -> bool:
    # 避重只比较主动作，拒绝则必须检查整条台词，含括号外的提议。
    return any(
        name in text
        or (name in _ALIASES and re.search(_ALIASES[name], text))
        or (name in _SITES and re.search(_SITES[name], text))
        for name in declined
    )


def typed_selections(raw: str, options: Sequence[Choice]) -> set[int]:
    """只判明说已做的动作，拒绝、假设、引用、转述和要求对方做都不算。"""
    # 整条选项或完整动作原样输入时，不把台词中的「要是」或动作中的「不同」误认成假设、否定。
    # 上游已检查喊停。只接受完整匹配，不从引用、否定或带其他说明的句子里截取选项。
    literal = raw.strip()
    for i, option in enumerate(options, 1):
        body = _body(option.text)
        if literal in (option.text, body, f"（{body}）", f"({body})") and not declined_actions(body):
            return {i}
    text = _QUOTED.sub("", raw[:2000])
    done: set[str] = set()
    for sentence in re.split(r"[。！!\n；;]", text):
        if re.search(r"如果|假如|假设|要是|比如|例如|据说|转述|你说过|刚才说的|举例|假装|听说|我说过", sentence):
            continue
        for clause in _CLAUSE.split(sentence):
            clause = clause.strip()
            if not clause or re.search(
                r"[?？吗]|别|不|没|拒绝|禁止|停下|等会|下次|打算|准备|想要|想[牵握抱吻亲]|希望|可以|要不要|"
                r"昨天|昨晚|以前|上次|曾经|从前|回忆|记得|明天|以后|下回|聊[到过了]?|提[到过]|说过|吧$|"
                r"^(?:我想|我会|我要|我说|你|他|她|请|让你|等你|被|看着你|看见你)|[牵握抱亲吻搂].{0,2}我", clause
            ):
                continue
            for part in clause.split("、"):
                done.update(_kinds(Choice(part)))
    return {i for i, c in enumerate(options, 1) if done.intersection(_kinds(c))}


def _new_step(current: Choice, earlier: Choice) -> bool:
    """已选动作需有可辨认的后续动作或新对象，单改语气、速度和台词不够。"""
    body, old = _body(current.text), _body(earlier.text)
    if _stem(body) == _stem(old):
        return False
    known = _ALIASES.keys()
    if (_kinds(current) & known) - _kinds(earlier):
        return True
    sites = r"额头|脸颊|耳垂|耳根|颈侧|锁骨|掌心|手背|肩头|眉心|唇角|后背|手腕"
    if set(re.findall(sites, body)) - set(re.findall(sites, old)):
        return True
    # 允许衔接库外的新动作。
    steps = re.split(r"[，,、]|然后|接着|再|顺势", body)
    return any(
        len(_stem(part)) >= 3 and _stem(part) not in _stem(old)
        and not re.search(r"语气|声音|低声|轻声|说道|柔声|温柔|微笑|轻笑", part)
        for part in steps[1:]
    )


def _refers_to_preference(c: Choice, labels: Sequence[str]) -> bool:
    if c.preference:
        return True
    for label in labels:
        for pattern in _SITES.values():
            if re.search(pattern, label) and re.search(pattern, c.text):
                return True
        for word in re.split(r"[与和、/，]", label):
            if len(word) >= 2 and word in c.text + c.action:
                return True
    return False


def _relevance(c: Choice, scene: ChoiceScene | None, stage: str) -> int:
    if not scene:
        return 0
    text = c.action + c.text
    focus = "rest" if stage in ("rest", "afterglow") else scene.focus
    score = 6 if focus and re.search(_FOCUS_REPLY[focus], c.text) else 0
    if scene.close and re.search(r"相抵|依偎|相贴|靠在|怀里|呼吸", text):
        score += 2
    if scene.pace and re.search(r"节奏|呼吸|拍|慢|不急|跟着|轻重", text):
        score += 2
    if scene.lead and re.search(r"带领|接过|让出|主导|跟着|你来|我来", text):
        score += 2
    if (scene.continuing or stage in ("deep", "edge")) and re.search(r"节奏|呼吸|主导|回应|接着|延续|→|刚才", text):
        score += 1
    if (any(p in text for p in scene.intent) or ("外出" in scene.intent and _OUT.search(text))
            or ("跳舞" in scene.intent and _DANCE.search(text))):
        score += 3
    return score


# 本地动作不引入新道具、不转场。先用本轮话题的动作，再从不同方向轮换。
_QUIET = (
    ("放松肩膀", "慢慢呼出一口气", "让呼吸平稳下来", "稍稍放松手臂", "把肩颈放松下来"),
    ("认真看向你", "轻轻点了点头", "朝你微笑", "抬起眼听你说", "把目光转向你", "笑着应了一声"),
    ("放轻声音", "低声应了一句", "把语速放慢", "说到一半停了停", "压低嗓音", "轻声接过话头"),
    ("安静地陪着你", "停下来等你说完", "留出片刻安静", "耐心听你说", "收住话音", "静静等你回应"),
)
# 明确要求安静时只给无声动作，仍由原有的拒绝、避重和场景检查筛选。
_SILENT = (
    *_QUIET[0], "认真看向你", "轻轻点了点头", "朝你微笑", "把目光转向你",
    "安静地陪着你", "留出片刻安静", "收住话音", "静静垂下眼帘", "安静地保持原来的姿势",
    "闭眼歇了一会儿", "慢慢放松双手", "让紧绷的下巴放松下来", "安静地收回目光",
)
_TOPIC_ACTIONS = {
    "ended": ("慢慢放松双手", "把手收回身侧", "轻声确认你的感受", "安静等你缓过来"),
    "cuddle": ("放松环着你的手臂", "稍稍松开臂弯", "保持相拥的姿势", "让肩膀放松些"),
    "talk": ("安静听你讲", "侧耳等你的下半句", "轻声接上你的话", "停下来听你说"),
    "writing": ("轻声接过刚才的话", "略一思索", "把刚才的话想了想", "微笑着应了一声"),
}
_TOPIC_LINES = {
    "ended": (
        "嗯，已经停下来了。", "好，刚才那件事就到这儿。", "现在这样，心里踏实些了吗？", "我们先缓口气吧。",
        "都收尾了，接下来听你的。", "刚才有没有哪里不舒服？", "要安静一会儿，还是想聊聊天？", "放心，先不动了。",
    ),
    "cuddle": (
        "这样靠着，肩膀累不累？", "我就这么陪着你，哪儿也不去。", "要给你多留一点空隙吗？", "这样靠一会儿也挺好。",
        "你找个省力的姿势，我配合你。", "要是压到你了就告诉我。", "我能感觉到你的呼吸了。", "就这样待着，听你说话也好。",
    ),
    "talk": (
        "我在听，刚才说到哪儿了？", "想让我听你说，还是陪你一起想？", "你刚才那句话，我还想多听一点。", "我陪你聊，想从哪儿说起？",
        "你想听听我的想法吗？", "刚才最让你在意的是哪一点？", "慢慢讲，我有时间。", "那后来呢？我还想听。",
    ),
    "writing": (
        "好，稿子一会儿再写。", "等会儿写稿时，我们也可以待在一起。", "写稿的事我记着呢。", "稿子先放一放，再陪我一会儿吧。",
        "要不要约个开始写稿的时间？", "我还想在写稿前多听你说几句。", "那就说好啦，待会儿再写。", "咱们给写稿留够时间就好。",
    ),
}
_RESPONSES = {
    "comfort": ("现在还累吗？", "怎么舒服就怎么来。", "先歇会儿，别勉强。", "要我帮你调整一下吗？", "这样省力些吗？", "你慢慢调整，我等你。"),
    "count": ("一……下一拍我们一起。", "好，我先数，你跟上。", "咱们一起数，预备。", "第一拍，听见了吗？", "下一拍我等你。", "我们一起把第二拍拖长一点？"),
    "still": ("好，我不动。", "就这样，我陪着你。", "嗯，保持这样。", "我等你开口。", "不换了，听你的。", "我们安静一会儿。"),
    "signal": ("你想用什么手势？", "嗯，我会留意你的信号。", "好，你示意我就停。", "我们试一次暗号？", "你点头我就知道了。", "我等你示意。"),
    "rest": (
        "要歇多久都可以。", "现在舒服些了吗？", "不用急着回答。", "我陪着你，慢慢缓。",
        "只想安静待着也好。", "有没有哪里需要我帮忙？", "先不忙别的。", "你想怎么休息？",
        "不想说话就靠一会儿。", "呼吸顺过来了吗？", "有心事也可以告诉我。", "我们把这点时间留给自己吧。",
        "我会在这儿等你。", "累的话就闭会儿眼。", "要我把声音再放轻点吗？", "嗯，我也想安静一会儿。",
    ),
    "slow": (
        "不着急，慢慢来。", "我听见了，按你的节奏来。", "这样慢一点好吗？", "我会等你示意。",
        "先留一拍，好吗？", "我想和你一起放缓呼吸。", "嗯，我不催你。", "按现在的速度，舒服吗？",
        "我们有的是时间。", "想再慢一点就告诉我。", "我想把这一刻留久些。", "等你准备好了再继续。",
        "好，我们一点点来。", "我想先听听你的感觉。", "我跟得上，别着急。", "咱们就这么慢慢配合吧。",
    ),
    "lead": ("这次你来带，我跟着。", "我等你的信号。", "嗯，听你的。", "你想怎么接下去？", "节奏交给你，好吗？", "我怎么配合你？"),
    "confirm": ("先商量一下，好吗？", "你希望谁先来？", "我们轮流试试？", "你想怎么配合？", "说说你的想法？", "我们一起决定。"),
    "take": ("这回换我来，好吗？", "我先带一小段。", "跟着我这一拍，好吗？", "你随时可以告诉我。", "我会留意你的回应。"),
    "close": (
        "就照刚才这样，好吗？", "你刚才的意思，我听懂了。", "我跟得上这个节奏。", "这会儿感觉怎么样？",
        "我想听听你现在的心情。", "刚才那一下，你喜欢吗？", "有想调整的地方吗？", "我等你示意。",
        "我有点心动了。", "刚才那句话，能再说给我听吗？", "你想让我怎么回应？", "这一刻我想多留一会儿。",
        "我们默契得刚刚好。", "要不要放慢一点？", "我想告诉你刚才的感觉。", "你觉得这样自在吗？",
    ),
    "listen": (
        "好，我在这儿。", "你想说什么都行。", "我们有时间，不着急。", "我听你的，慢慢来。",
        "你希望我怎么陪你？", "我想多陪你一会儿。", "不用一下子都想好。", "你说，我不打岔。",
    ),
    "open": ("我有些紧张，你呢？", "我在听，你慢慢说。", "你想从哪里开始？", "可以先陪你一会儿吗？", "这一刻感觉如何？", "我就在这儿。", "想听听我的想法吗？"),
}


def _line_key(text):
    # 模型候选可能用半角括号；标点和语气词不应让同一句补位台词重新出现。
    line = re.sub(r"^[（(][^（）()]*[）)]", "", text)
    return re.sub(r"[\W_]+", "", line).lstrip("嗯唔")


def _brief_choices(materials: Materials, history):
    scene = materials.scene
    rest = materials.phase in ("rest", "afterglow")
    active = materials.phase in ("warming", "deep", "edge") or (scene and scene.continuing)
    focus = scene.focus if scene else ""
    topic = scene.local_topic if scene else ""
    key = "rest" if rest else "close" if active else "open"
    if scene and not rest:
        if focus:
            key = focus
        elif scene.lead:
            key = "lead" if "伴侣" in scene.lead else "take"
        elif "舒缓" in scene.pace:
            key = "slow"
    if topic == "silent":
        actions = list(_SILENT)
        random.shuffle(actions)
        for body in actions:
            yield body, ("",)
        return
    if topic in ("rest", "slow"):
        if not rest and not focus:
            key = topic
        topic = ""
    if topic in ("ended", "cuddle"):
        key = "rest"
    elif topic in ("talk", "writing"):
        key = "listen"

    previous = {_line_key(c.text): i for i, b in enumerate(history[-HISTORY_ROUNDS:])
                for c in b["options"]}

    def ordered(pool):
        pool = list(pool)
        random.shuffle(pool)
        return sorted(pool, key=lambda line: previous.get(_line_key(line), -1))

    lines = ordered(_RESPONSES[key])
    bodies = []
    if topic:
        # 每轮穿插两种直接回应和两种配合方式，缺一项时优先接住当前话题。
        specific = ordered(_TOPIC_LINES[topic])
        lines = specific[:2] + lines[:2] + specific[2:] + lines[2:]
        lines.sort(key=lambda line: previous.get(_line_key(line), -1))
        bodies = list(_TOPIC_ACTIONS[topic])
        random.shuffle(bodies)
        recent_bodies = {_body(c.text) for b in history[-HISTORY_ROUNDS:] for c in b["options"]}
        bodies.sort(key=recent_bodies.__contains__)
        yield bodies[0], lines
    groups = [list(group) for group in _QUIET]
    if focus == "still":
        groups[0] = ["保持原来的姿势", "手停在原处", "静静等着", "目光停在你脸上", "肩膀保持放松"]
    elif scene and not rest and scene.pose == "躺着":
        groups[0].append("侧了侧身放松下来")
    if scene and not rest and scene.close:
        groups[2].append("随着你的呼吸轻轻起伏")
    random.shuffle(groups)
    for group in groups:
        random.shuffle(group)
    if bodies:
        groups.append(bodies[1:])
    for i in range(max(map(len, groups))):
        for group in groups:
            if i < len(group):
                yield group[i], lines


_MATERIAL_LINES = frozenset(
    [row[1] for group in (*_ACTIONS.values(), _NEAR, _CARE, _EXPLORE) for row in group]
    + [text for bank in (_TRAIT_VARIANTS, _XP_VARIANTS) for variants in bank.values() for text in variants]
)


def assemble_choices(
    candidates: Sequence[Choice] = (),
    *,
    script: Mapping[str, Any] | None = None,
    is_opener: bool = False,
    climax_phase: str = "idle",
    climax_count: int = 0,
    rematch_active: bool = False,
    exhausted: bool = False,
    fish_climaxed: bool = False,
    discovered_traits: Sequence[str] = (),
    discovered_xp: Sequence[str] = (),
    history: Sequence[Mapping[str, Any]] = (),
    conflict_fn: Callable[[str], bool] | None = None,
    preference_fn: Callable[[str], str | bool] | None = None,
    materials: Materials | None = None,
    fallback_pool: Sequence[str] = (),
    stats: dict | None = None,
) -> list[Choice]:
    """仅在通过硬约束的候选间择优。动作库和剧本原句不参与本地补位。"""
    resting = _resting(climax_phase, climax_count, rematch_active, exhausted, fish_climaxed)
    if materials is None:
        materials = prepare_materials(
            climax_phase, resting, history=history, traits=discovered_traits,
            setting=str((script or {}).get("setting") or ""), exhausted=exhausted, conflict_fn=conflict_fn,
        )
    resting = resting or materials.phase in ("rest", "afterglow")
    skipped, picked = _recent_actions(history)
    used = {key for c in skipped for key in _kinds(c)}
    selected = [(_kinds(c), c) for c in picked]
    labels = [*discovered_traits, *discovered_xp]
    counts = stats if stats is not None else {}
    opener_lines = set((script or {}).get("openers") or ()) if is_opener else set()

    calm_bodies = {body for group in _QUIET for body in group}

    def check(c, *, local=False):
        text = _sanitize_choice_item(c.text)
        if not text:
            return "格式"
        if text in opener_lines or text in _MATERIAL_LINES:
            return "素材原句"
        full = text + "\n" + c.action
        if not _within_scope(full, materials.allowed, resting, materials.ongoing):
            return "许可范围"
        if (materials.phase == "rest" and not _CALM_ACTION.search(_body(text))
                and not (local and _body(text) in calm_bodies)):
            return "休息限制"
        c = c._replace(text=text)
        if _conflicts(c, conflict_fn):
            return "拒绝"
        if not _fits_scene(full, materials.scene, materials.phase):
            return "场景冲突"
        keys = _kinds(c)
        if not keys or keys & used:
            return "近期未选"
        continuation = False
        for prev_keys, prev in selected:
            if keys & prev_keys:
                if not _new_step(c, prev):
                    return "延续无变化"
                continuation = True
        if materials.preference and text == materials.preference.text:
            c = c._replace(preference=True, preference_key=materials.preference.preference_key)
        matched = preference_fn(text) if preference_fn else ""
        if not matched and preference_fn and c.action:
            matched = preference_fn(c.action)
        if not matched:
            matched = next((k for k in materials.invitations if _INVITATIONS[k] in keys), "")
        pref = _refers_to_preference(c, labels) or bool(matched)
        family = c.preference_key
        if pref and not family:
            if isinstance(matched, str) and matched:
                family = _family(matched)
            elif materials.preference:
                family = materials.preference.preference_key
        return (c._replace(preference=pref, preference_key=family), keys, not continuation,
                _relevance(c, materials.scene, materials.phase))

    # 在合格组合中优先保证四项和情境相关性。探索标记只在同分时优先。
    valid = []
    for candidate in candidates[:CANDIDATE_COUNT]:
        row = check(candidate)
        if isinstance(row, str):
            counts[row] = counts.get(row, 0) + 1
        else:
            valid.append(row)

    def compatible(rows):
        if sum(row[0].preference for row in rows) > 1:
            return False
        if len(rows) == CHOICE_COUNT and not any(row[2] for row in rows):
            return False
        return not any(a[1] & b[1] for a, b in combinations(rows, 2))

    def rank(rows):
        return (sum(r[3] for r in rows), len(rows) == CHOICE_COUNT and any(r[0].explore and r[2] for r in rows))

    chosen = []
    for size in range(min(CHOICE_COUNT, len(valid)), 0, -1):
        best = max((g for g in combinations(valid, size) if compatible(g)), key=rank, default=None)
        if best:
            chosen = list(best)
            break
    model_count = len(chosen)
    for row in valid:
        if row in chosen:
            continue
        reason = ("同轮重复" if any(row[1] & kept[1] for kept in chosen)
                  else "偏好超限" if row[0].preference and any(x[0].preference for x in chosen)
                  else "探索不足" if model_count < CHOICE_COUNT else "备选")
        counts[reason] = counts.get(reason, 0) + 1

    def add(c):
        row = check(c, local=True)
        if isinstance(row, str) or not compatible(chosen + [row]):
            return False
        chosen.append(row)
        return True

    for line in fallback_pool:
        if len(chosen) == CHOICE_COUNT:
            break
        add(Choice(line))
    if len(chosen) < CHOICE_COUNT:
        spoken = {_line_key(row[0].text) for row in chosen}
        for body, lines in _brief_choices(materials, history):
            for line in lines:
                key = _line_key(line)
                if (not line or key not in spoken) and add(Choice(f"（{body}）{line}", body)):
                    spoken.add(key)
                    break
            if len(chosen) == CHOICE_COUNT:
                break
    complete = len(chosen) == CHOICE_COUNT
    counts["模型采用"] = model_count if complete else 0
    counts["本地补位"] = len(chosen) - model_count if complete else 0
    if not complete:
        counts["无法安全补齐"] = 1
        return []
    # 仅全新的主动作可承担探索；漏标或多标不丢弃其余合格动作。
    explorer = max((i for i, r in enumerate(chosen) if r[2]),
                   key=lambda i: (chosen[i][3], chosen[i][0].explore, i))
    return [r[0]._replace(explore=(i == explorer)) for i, r in enumerate(chosen)]


def build_fallback_choices(**context: Any) -> list[str]:
    return [c.text for c in assemble_choices(**context)]


def filter_choices_with_limits(
    choices: Sequence[str], *,
    conflict_fn: Callable[[str], bool] | None = None,
    fallback_pool: Sequence[str] = (),
    **context: Any,
) -> list[str]:
    candidates = [Choice(line, explore=i == CHOICE_COUNT - 1) for i, line in enumerate(choices)]
    return [c.text for c in assemble_choices(
        candidates, conflict_fn=conflict_fn, fallback_pool=fallback_pool, **context
    )]


def format_choices_message(
    choices: Sequence[str], *, script_title: str = "", marker: str = ""
) -> str:
    """格式化另发给用户的轻量选项消息。"""
    clean = [str(c).strip() for c in choices if str(c or "").strip()][:CHOICE_COUNT]
    if not clean:
        return ""
    header = (
        f"💬 《{script_title}》可选互动（回复 1 / 2 / 3 / 4 选用，也可自由输入）"
        if script_title
        else "💬 本轮可选互动（回复 1 / 2 / 3 / 4 选用，也可自由输入）"
    )
    if marker:
        title = f"《{script_title}》" if script_title else "本轮"
        header = f"💬 {title}可选互动（发选2、@TA 2 或引用本条回复 2，也可自由输入）\n{marker}"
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
    marker: str = "",
    adapt_ui: Callable[[str], str] | None = None,
) -> str:
    """格式化选定剧本后的开场简介（若已开启每轮选项则附带 4 条起手选项）。"""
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
        lines.append(format_choices_message(openers, script_title=title, marker=marker))
    else:
        lines.append("直接发第一句话或动作即可入戏开演（随时喊停即停，发 /adult 剧本 关闭 可退出剧本）。")
    return "\n".join(lines)
