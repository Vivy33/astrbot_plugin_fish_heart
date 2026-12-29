"""主动消息的本地取材。只识别有限的场景和阶段，绝不拼接聊天原文。"""
from __future__ import annotations

import hashlib
import math
import re
from typing import NamedTuple


class Scene(NamedTuple):
    name: str = ""
    phase: str = ""
    ts: float = 0.0


# 先匹配具体活动。普通话题可以延续六小时，短时活动最多三小时。
_TOPICS = {
    "游戏": r"(?:打|玩)(?:完|了|着|会儿?|一会儿?)?个?游戏|游戏(?:已经|都|刚|还?没(?:有)?)?(?:打|玩|结束|关了)|开黑|排位",
    "影视": r"追剧|看(?:完|了|会儿)?(?:电影|剧|番|电视|动漫)|电影看完",
    "创作": r"写(?:完|了)?(?:稿|代码|小说|文章)|画画|画完了画|赶稿",
    "学习": r"学习|复习|写(?:完)?作业|看(?:完)?书|背单词|上课",
    "工作": r"工作|上班|加班|开会|开完会|忙工作|赶项目",
    "吃饭": r"吃(?:完|过|了|点)?(?:早|午|晚)?饭|饭吃完|点外卖|做饭|干饭|吃完了",
    "回家": r"回家|到家|下班|回去的路上|回家的路上",
    "出门": r"出门|出去办事|逛街|出去了",
    "洗漱": r"洗(?:完|个)?澡|洗漱|洗头",
    "休息": r"休息|歇会|躺一会|躺会|有点累|好累|累了|累死|很累",
    "心情": r"不开心|心情不好|有点烦|好烦|烦死|心情好|好开心|很开心|好难过|有点难过",
    "点心": r"奶茶|零食|甜点|蛋糕",
    "陪伴": r"回来陪你|回来找你|等(?:下|会儿?)陪你|一会儿?陪你|待会儿?陪你",
    "闲聊": r"难得的?周末|放假|休假|休闲",
}
_PATTERNS = [(key, re.compile(expr)) for key, expr in _TOPICS.items()]
_LONG = {"影视", "创作", "学习", "工作", "心情", "闲聊"}
_IGNORE = re.compile(
    r"^(?:[/!！#>]|转发|引用|回复 |剧本|旁白|角色扮演|假设)|[\n「」『』“”\"<>]|"
    r"\[CQ:|合并转发|聊天记录|https?://|如果|要是|假如|比如|梦见|梦到|"
    r"明天|昨天|前天|上周|下周|以前|曾经|平时|打个比方|说的是|[（(].+[）)]"
)
_OTHER = re.compile(r"朋友|同学|同事|室友|家人|别人|他们|她们|[他她您你]|弟弟|妹妹|哥哥|姐姐|爸|妈|队友|群友")
_STOP = re.compile(r"(?:不要|别|不许|不用|先别|请勿)(?:再|来|给我|主动|发消息)*"
                   r"(?:打扰|找我|联系我|发消息|催我|烦我)|免打扰|勿扰|不要发了|别发了")
_SLEEP = re.compile(r"晚安|先睡|去睡|睡觉了|我睡了|准备睡|睡啦|午睡|睡一会")
_CLOSE = re.compile(r"先这样|回头聊|先不聊|不聊了|下次聊|晚点聊|回头再说|改天聊|拜拜|再见|先走了")
_CANCEL = re.compile(r"不(?:再|想|准备|打算|是|去|在|要|用|会|能|太|怎么)*"
                     r"(?:打|玩|看|去|吃|做|写|洗|开(?:会|黑)|出|回|学|加班|工作|休息|累|忙|放假|陪)|"
                     r"没(?:有)?(?:在|去|打|玩|看|吃|写|开(?:会|黑)|洗|准备|想|要)|取消|算了|改天再|不干了|放弃了")
_DONE = re.compile(r"完(?:了|啦|咯|游戏|[早午晚]?饭|澡|作业|会|稿|书|电影|代码)|结束|关了|忙完|下课了|吃过|到家了|回来啦|回来了|搞定|收工")
_PLAN = re.compile(r"准备|打算|我要|想去|想玩|想打|想吃|想看|一会|等下|待会|等会|要去|先去|打算去")
_UNFINISHED = re.compile(r"没(?:有)?(?:(?:打|玩|吃|写|看|洗|开|忙)?完|结束|到家|回来)")
_RESUME = re.compile(
    r"(?:现在|这会儿)?(?:我(?:现在|已经|刚刚|刚)?(?:回来[了啦]|醒了|睡醒了?|起床了|忙完[了啦]|有空了)|"
    r"(?:已经)?(?:睡醒了?|起床了|忙完[了啦])|(?:你|我)?(?:现在|已经)?可以(?:来)?(?:找我|联系我|聊|继续聊)(?:天)?了?|继续聊)"
    r"[啊呀啦哦吧~～]*"
)
_QUESTION = re.compile(r"[?？]|(?:吗|么|不|没)[呀啊啦。！!~～]*$|怎么|能不能|要不要|有没有")
_CLAUSE = re.compile(r"[，,。！!；;]+|(?<=了)(?=准备|打算|我要|我去|先去|去洗)")
_SEQUENCE = re.compile(r"^(.*?(?:完|结束|到家|回来).{0,8}?)(正在|现在|准备|再|之后|以后|然后|就)(.+)$")


def _stamp(row: dict) -> float:
    try:
        ts = float(row.get("ts"))
        return ts if math.isfinite(ts) else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0


def topic(text: str) -> str:
    matches = ((match.start(), name) for name, pattern in _PATTERNS if (match := pattern.search(text)))
    return min(matches, default=(0, ""))[1]


def _scoped(rows, umo, now):
    valid = [r for r in rows if isinstance(r, dict) and umo and r.get("umo") == umo
             and r.get("t") and 0 < _stamp(r) <= now and now - _stamp(r) <= 21600]
    return sorted(valid, key=_stamp)


def group_conversation(rows, umo, now):
    """只接本群近六小时的真人发言。旧档无会话归属的片段不能拿来公开续聊。"""
    return [r for r in _scoped(rows, umo, now)
            if r.get("r") in ("owner", "other") and str(r["t"]).strip()]


def group_scene(rows, umo, now):
    # 在话题判定内平等看待每位发言人，仍按 author 区分谁提出了勿扰或恢复。
    people = [dict(r, r="owner", author=r.get("author") or r.get("who") or r["r"])
              for r in group_conversation(rows, umo, now)]
    return recent_scene(people, umo, now, group=True)


def group_suggestions(scene):
    """只延续有公开话题依据的闲聊。没把握就留白。"""
    return {
        "游戏": ("说到游戏，大家更喜欢组队还是单排？", "最近有什么适合一起玩的游戏吗？"),
        "影视": ("最近有什么值得追的剧或者电影吗？", "大家看剧会攒到完结再看吗？"),
        "创作": ("有点好奇，大家灵感来了会先记在哪儿？",),
        "吃饭": ("说到吃的，大家有什么百吃不腻的菜吗？",),
        "点心": ("点心的话，大家站甜口还是咸口？",),
    }.get(scene.name, ())


def group_personal_appeal(text):
    """仅拦广播中直接向某个人索求亲昵或抱怨冷落的短句，保留普通问候和转述。"""
    body = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"|‘[^’]*’', "…", text)
    return bool(re.search(
        r"(?:^|[，,。.！!？?~～…；;：:\n（）()【】*])\s*(?:"
        r"(?:早安|早上好|晚安)?(?:亲爱的|老公|老婆|宝贝|宝宝)(?:早安|晚安)?|"
        r"(?:亲爱的|老公|老婆|宝贝|宝宝)?(?:我?(?:也|有点|好|很|特别|真的)?想你|"
        r"我?(?:只|最|真的)?(?:爱你|喜欢你)|我?(?:也|好)?想(?:要|和你)?(?:抱抱你?|亲亲你?|贴贴)|"
        r"(?:轻轻|一把)?(?:吻住你|亲了亲你|扑进你怀里|钻进你怀里)|"
        r"你?(?:怎么|为什么)(?:又|都|还|一直)?不(?:理我|回我)|"
        r"(?:来|快来?|能不能)?(?:陪陪我|抱抱我|亲亲我|跟我贴贴|给我(?:一个)?抱抱)))"
        r"(?:[了呀啊嘛啦呢吧吗哦哇呐哟噢]|好不好|一下)*(?:[，,。.！!？?~～…；;（）()【】*❤💕\s]|$)", body.strip()
    ))


def _quiet_senders(rows, group, paused):
    # 联系意愿独立于话题。TA 的收尾、旁人插话和“等我忙完了”都不代表本人已恢复。
    for row in rows:
        if row.get("r") != ("owner" if group else "user"):
            continue
        author = str(row.get("author") or row.get("who") or "") if group else ""
        raw = str(row["t"]).strip()
        if _IGNORE.search(raw):
            continue
        for part in _CLAUSE.split(raw):
            text = re.sub(r"\s+", "", part)
            if not text or _QUESTION.search(text):
                continue
            if _RESUME.fullmatch(text):
                paused.pop(author, None)
            elif _STOP.search(text) and not _OTHER.search(text.removeprefix("你")):
                paused[author] = _stamp(row)
    return paused


def _quiet_since(rows, group):
    return max(_quiet_senders(rows, group, {}).values(), default=0.0)


def group_quiet_requests(records, now, row=None):
    """保留仍在六小时内的勿扰请求。消息被其他聊天挤出短流水后，仍由本人解除。"""
    live = [item for item in records if isinstance(item, dict)
            and isinstance(item.get("author"), str) and isinstance(item.get("umo"), str)
            and 0 < _stamp(item) <= now and now - _stamp(item) <= 21600] if isinstance(records, list) else []
    if row and row.get("author"):
        author = row["author"]
        target = row["umo"]
        same = {author: _stamp(item) for item in live
                if item["umo"] == target and item["author"] == author}
        current = _quiet_senders([dict(row, r="owner")], True, dict(same))
        if current != same:
            live = [item for item in live if item["umo"] != target or item["author"] != author]
            if current:
                live.append(dict(umo=target, author=author, ts=current[author]))
    return live[-64:]


def quiet_requested(rows, umo, now, *, group=False) -> bool:
    return bool(_quiet_since(_scoped(rows, umo, now), group))


def _activity_clause(text: str) -> tuple[str, bool]:
    """区分“打完游戏就回来”的前提和“刚吃完饭正在写稿”的实际进展。"""
    pending = text.startswith(("等我", "等到", "等这", "等把"))
    sequence = _SEQUENCE.match(text)
    if not sequence:
        return text, pending
    first, join, following = sequence.groups()
    if not pending and topic(following) and (
        join in ("正在", "现在", "准备")
        or (re.search("刚|已经", first) and following.endswith(("了", "啦")))
    ):
        return join + following, False
    return first, True


def recent_scene(rows: list[dict], umo: str, now: float, *, group: bool = False,
                 checkin: bool = False) -> Scene:
    """以本人发言为准。连续短句沿用前一活动，已取消、改口或收尾时清除。"""
    if not umo:
        return Scene()
    valid = _scoped(rows, umo, now)
    paused = _quiet_since(valid, group)
    if paused:
        return Scene("", "quiet", paused)
    scene = Scene()
    author = ""
    for row in valid[-12:]:
        if row.get("r") != ("owner" if group else "user"):
            if checkin and row.get("r") == "bot" and re.search(
                r"晚安|好梦|回头聊|下次聊|不打扰你|你先忙|快去休息", str(row["t"])
            ):
                scene = Scene("", "closed", _stamp(row))
            continue
        ts = _stamp(row)
        if group:
            who = str(row.get("author") or row.get("who") or "")
            if who != author:
                scene = Scene()
            author = who
        raw = str(row["t"]).strip()
        if _IGNORE.search(raw):
            continue
        if scene.phase == "closed":
            scene = Scene()
        for part in _CLAUSE.split(raw):
            t = re.sub(r"\s+", "", part)
            if not t or _QUESTION.search(t):
                continue
            if _RESUME.fullmatch(t):
                scene = Scene()
                continue
            if _OTHER.search(t.replace("陪你", "").replace("找你", "")):
                continue
            if _SLEEP.search(t) or _CLOSE.search(t) or (checkin and re.search(
                r"我先忙|先去忙|去忙了|忙完再说|暂离|先离开|等下再聊|晚点再聊", t
            )):
                scene = Scene("", "closed", ts)
                break
            t, conditional = _activity_clause(t)
            name = topic(t)
            if _CANCEL.search(t) and not _UNFINISHED.search(t):
                scene = Scene()
                continue
            if not name:
                # “准备打游戏 / 打完了”可合并；不把“饭吃完了”接到游戏上。
                if conditional:
                    continue
                if scene.name and re.fullmatch(r"(?:我|已经|都)?(?:打|玩|写|吃|看|洗|忙)?完了[呀啦啊]?", t):
                    verbs = {"打": "游戏", "玩": "游戏", "写": "创作", "吃": "吃饭", "看": "影视", "洗": "洗漱"}
                    verb = next((v for v in verbs if v in t), "")
                    scene = Scene(scene.name, "done", ts) if not verb or verbs[verb] == scene.name else Scene()
                elif re.search(r"换个话题|改主意|临时有事|改去|我先去|我去|我在忙|忙别的|好了很多|不烦了", t):
                    scene = Scene()
                continue
            if name in ("闲聊", "陪伴") and scene.name and scene.name not in ("闲聊", "陪伴"):
                continue
            phase = "active"
            if _PLAN.search(t) and not re.search("正在|还在|我在|进行中", t):
                phase = "plan"
            elif conditional:
                if scene.name == name and scene.phase in {"plan", "active"}:
                    continue
            elif _DONE.search(t) and not _UNFINISHED.search(t):
                phase = "done"
            if name == "心情":
                phase = "happy" if re.search("好开心|很开心|心情好", t) else "low"
            if name == "闲聊" and "周末" in t:
                phase = "weekend"
            scene = Scene(name, phase, ts)
    # 普通道别属于临时状态。超过三小时不再延长原有作息门控，旧话题也不复活。
    if now - scene.ts > (21600 if scene.name in _LONG else 10800):
        return Scene()
    return scene


# 每项按计划、进行、结束排列。文案保持开放，不替对方确认结果。
_LINES = {
    "游戏": ("你刚才说要打游戏，后来玩上了吗？", "游戏要是还没打完就慢慢玩，不用急着回我。", "游戏玩得尽兴吗？"),
    "影视": ("想看的那部，后来有时间看了吗？", "看到有意思的情节，记得给我讲讲呀。", "看完之后，最喜欢哪一段呀？"),
    "工作": ("之前说要忙的事，后来还顺利吗？", "手头的事情还顺利吗？忙完再回就好。", "忙完了，给自己留点放松的时间吧。"),
    "学习": ("今天想学的东西，有时间看了吗？", "学习的时候也记得让眼睛歇一歇呀。", "学完这阵，有没有什么想讲给我听的？"),
    "创作": ("要动笔的那件事，后来有头绪了吗？", "手上的作品进展还顺利吗？", "收工了，最满意的是哪一处呀？"),
    "吃饭": ("刚才说要吃饭，后来吃上了吗？", "好好吃饭，慢慢来呀。", "刚才那顿饭合胃口吗？"),
    "回家": ("后来出发回家了吗？", "路上慢慢来，到家再聊就好。", "到家了就好好放松一下吧。"),
    "出门": ("刚才说要出门，后来去了吗？", "在外面的话，照顾好自己呀。", "这一趟出去还顺利吗？"),
    "洗漱": ("洗漱的事忙好了再聊呀。", "洗漱完了再来找我吧。", "洗漱完是不是舒服多了？"),
    "休息": ("想歇一会儿的话，就安心歇着呀。", "要是还累就再歇会儿，我不催你。", "歇过一阵，感觉好些了吗？"),
    "心情": ("现在心情怎么样呀？", "要是还不开心，我陪你说说话。", "那份好心情也分我一点好不好？"),
    "陪伴": ("等你回来，再慢慢聊呀。", "你先忙你的，等你回来再聊。", "想跟你多待一会儿。"),
    "点心": ("刚才提到的那一口，后来尝到了吗？", "刚才提到的那个，你最喜欢什么口味呀？", "味道怎么样，值得下次再来一份吗？"),
    "闲聊": ("有空的时候想怎么放松呀？", "难得能放松，今天过得自在吗？", "这段闲下来的时间，最喜欢哪一刻呀？"),
}

_CARE = {
    "工作": "要是还在忙，记得给自己留点喘口气的时间呀。",
    "学习": "学一阵就站起来活动一下，别一直坐着呀。",
    "创作": "忙着创作的时候，也记得让眼睛歇一歇。",
    "影视": "看得入迷也别忘了让眼睛休息一下呀。",
    "休息": "还累的话就安心歇着，等你缓过来再聊。",
    "回家": "路上注意安全，不用急着回消息。",
}


def suggestions(scene: Scene, kind: str, lane: str, group: bool) -> list[str]:
    if scene.name not in _LINES:
        return []
    if group and scene.name in {"洗漱", "陪伴", "心情"}:
        return []
    idx = {"plan": 0, "done": 2, "happy": 2}.get(scene.phase, 1)
    line = _LINES[scene.name][idx]
    if scene.name == "游戏":
        if idx == 2:
            return ["游戏打完啦，有没有特别精彩的一局？", line]
        if lane == "care":
            return ["要是还在玩游戏，记得让眼睛歇一会儿呀。", line]
        if lane == "tease":
            return ["要是开了游戏，记得留个精彩瞬间讲给我听呀。", line]
        if not group and (lane == "miss" or kind == "company"):
            return ["游戏要是还没打完就慢慢玩，我就是有点想你了。", line]
        return [line, "说起游戏，你最近最喜欢玩哪一款呀？"]
    if scene.name == "闲聊" and scene.phase == "weekend":
        return ["难得的周末，有没有好好放松一下呀？", line]
    if scene.phase == "active" and scene.name in _CARE:
        care = _CARE[scene.name]
        return [care, line] if lane == "care" else [line, care]
    return [line]


def normalize(text: str) -> str:
    plain = re.sub(r"[\W_]+", "", text.lower())
    return re.sub(r"[呀啊哦嘛啦呢呐哇噢哟]+$", "", plain)


def fingerprint(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()[:24]


def intent(text: str, current: str = "") -> str:
    """具体活动优先于通用问候。省略主语的进度追问只关联当前可信活动。"""
    explicit = topic(text)
    if explicit:
        return explicit
    if re.search("游戏|排位|开黑|玩得尽兴|玩得开心|玩上了吗", text):
        return "游戏"
    if current in {"工作", "创作", "学习"} and re.search("进展|进度|手头的事|手上的作品|有头绪", text):
        return current
    if current == "吃饭" and re.search("那顿|合胃口|吃上了吗|吃得怎么样", text):
        return current
    if re.search("好玩的事|今天.*怎么样|过得怎样|你那边还好吗|今天.*过得", text):
        return "近况"
    if re.search("在干嘛|忙不忙|在不在|有空|还在吗|在做什么", text):
        return "问在"
    if re.search("说句?话|说说话|说会儿?话|聊一会|陪我聊", text):
        return "邀聊"
    if re.search("想你|想到你|惦记你|想见你", text):
        return "想念"
    return ""


def unique(lines):
    seen = set()
    for line in lines:
        key = normalize(line)
        if key and key not in seen:
            seen.add(key)
            yield line
