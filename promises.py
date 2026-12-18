"""小约定：纯本地 0-token 短期承诺捕捉、去重、兑现判断与温和提示。

定位为最多 3 条、默认 14 天自然淡掉的近期情感挂念，不与长期记忆插件冲突，
也不占用念头池槽位与念头冷却。
"""

from __future__ import annotations

import hashlib
import re
import time
from typing import Any

# 分句符（保留句末问号/感叹号附在每句末尾，防"周末看电影吗？今天真热"漏过问句拦截）
_CLAUSE_SPLIT_RE = re.compile(r"([。！？!?\n；;]+)")

# 问句/商量语境（不是承诺）
_QUESTION_RE = re.compile(
    r"(?:[?？]\s*$|(?:吗|嘛|好不好|行不行|可以吗|成不成|是不是|要不要|能不能)[?？\s]*$|你答应|答应我)"
)

# 否定/推脱/反话语境（不捕捉为承诺）
_PROMISE_NEG_RE = re.compile(
    r"(?:不敢答应|先不答应|不答应|没答应|算了|不去了|不去啦|没空|没时间|抽不出|"
    r"别指望|做不到|不买|不陪|不带|才不|不想|忘了吧|开玩笑|骗你的|逗你的)"
)

# 第三方转述语境
_REPORT_RE = re.compile(r"(?:他说|她说|别人说|他们说|朋友说|老师说|老板说)")

# 明确承诺句式（从强到弱）
_PROMISE_EXPLICIT_RE = re.compile(
    r"(?:我)?(?:答应你|向你保证|保证|跟你说好了|说好了|拉钩(?:上吊)?)"
    r"(?:[,，、\s]*(?:我一定会|我肯定会|我一定|我肯定|我会|我要|一定会|肯定会|一定|肯定|绝对|到时候|之后|以后))*"
    r"[,，、\s]*(?P<body>.{2,32})"
)
_PROMISE_WAIT_RE = re.compile(
    r"(?:等我|等这周|等下周|等周末|等明天|等放假|等考完|等下班|等忙完|等回来|等有空)"
    r"(?P<when>[^，。！？!?\n]{0,10}?)"
    r"(?:[,，、\s]*(?:一定|肯定|就|再|好好|一定好好))*"
    r"(?P<act>(?:陪你|带你去?|给你买|给你带|给你做|请你吃|请你喝|请你|送你|跟你一起|帮你).{2,22})"
)
_PROMISE_TIME_RE = re.compile(
    r"(?P<when>这周末|下周末|周末|明天|后天|下周|下次|改天|放假|考完试?)"
    r"(?:[,，、\s]*(?:我|一定|肯定|会|要|一定会))*"
    r"(?P<act>(?:陪你|带你去?|给你买|给你带|给你做|请你吃|请你喝|送你|一起去?).{2,22})"
)

_PROMISE_HABIT_RE = re.compile(r"^(?:我)?(?:从今天起|从现在起|以后|今后)(?:我)?(?:会|要|一定会)?(?P<body>(?:每天|每日|每晚|每周|天天).{2,26})")

# 只剥离明确的多字过渡前缀，绝不剥单个「会/要/就/再/的」（否则会把「会计」「就近」截坏）
_LEAD_TRIM_RE = re.compile(
    r"^(?:[,，、:：\s]+|(?:我一定会|我肯定会|我一定|我肯定|我会|我要|一定会|肯定会|一定|肯定|绝对|到时候))+"
)
_TAIL_TRIM_RE = re.compile(
    r"(?:[，,、~～!！。.\s]+|(?:呀|啊|哦|喔|啦|嘛|吧|呢|哈+|的啦|了哈|了呀|了哦|咯|喔))+?$"
)

# 提取核心实词时剔除的常见虚词/时间词
_STOP_WORDS: tuple[str, ...] = (
    "这周末", "下周末", "周末", "明天", "后天", "下周", "下次", "改天", "放假",
    "到时候", "以后", "之后", "一起", "好好", "一定", "肯定", "绝对",
    "给你", "陪你", "带你", "请你", "送你", "跟你", "帮你", "我们",
    "一下", "一次", "一个", "那个", "这个", "答应", "说好", "保证", "拉钩",
    "考完试", "考完", "下班", "忙完", "有空", "回来",
)
_CJK_OR_WORD_RE = re.compile(r"[\u4e00-\u9fff]+|[a-zA-Z0-9]{2,}")

# 兑现判断：先拦截否定与将来推迟
_DONE_NEG_RE = re.compile(
    r"(?:还没|没有|没去|没买|没看|没吃|没喝|没做到|没来得及|没买到|没看到|没吃到|"
    r"忘买了|忘了买|差点忘了|不买了|不去了|不看了|还没开始|"
    r"下次再|明天再|改天再|等会再|一会儿再|以后再|过两天再|算了|去不了|买不到|看不了)"
)
# 兑现/完成态信号（去掉「回来了/下班了/到了」等宽泛生活状态词，防「我回来了，听说草莓蛋糕很贵」误判兑现）
_DONE_SIGNAL_RE = re.compile(
    r"(?:兑现|买到了|买回来|买好了|买给你了|买了|送你了|带回来了|做好了|"
    r"看完了|在看|正在看|去看了|吃到了|吃完了|喝上了|"
    r"来陪你|陪你了|陪你聊|做到了|办到了|完成了|搞定了|安排上了|已经.{1,10}了)"
)
_EXPLICIT_DONE_RE = re.compile(
    r"^(?:我)?(?:答应你的|小约定|说好的|约定)(?:事情?|承诺|那件事|小约定|约定)?(?:我)?(?:已经|都)?兑现[了啦咯哦][啊呀呢！!。~～]*$"
)
# 明确推脱 / 忘记 / 取消已记下的小约定（不含“还没买”这种正常进度汇报）
_DEFER_SIGNAL_RE = re.compile(
    r"(?:下次再|明天再|改天再|以后再|过两天再|下周再|往后推|推迟|延后|"
    r"忘买了|忘了买|忘记买|完全忘了|给忘了|忘掉了|"
    r"算了吧|算了不|不买了|不去了|不看了|不吃了|不做了|"
    r"去不了|买不到|看不了|做不到|鸽了|放鸽子|食言)"
)
# 明确表示「不会推脱 / 没忘 / 只是差点忘了」的说法：先抹掉再判推脱，
# 防「绝不放鸽子」「不会食言」「我差点忘了买草莓蛋糕，还好刚买回来」被误判成推脱。
_DEFER_EXEMPT_RE = re.compile(
    r"(?:绝不放鸽子|不会放鸽子|不放鸽子|绝不鸽|不会鸽|不鸽|"
    r"绝不食言|不会食言|不食言|没有忘|没忘|不会忘|"
    r"不会推迟|不推迟|不会延后|不延后|"
    r"差点(?:忘了买|忘记买|忘买了|给忘了|忘掉了|忘了|忘记))"
)
_DENY_DEFER = re.compile(
    r"(?:没(?:有)?|未曾?|不是)(?:说|表示|提过)|"
    r"(?:不会|不想|不打算|没有|没|不)(?:再|要|把.{1,12}){0,2}(?:推迟|往后推|延后|食言|放鸽子|鸽了)"
)


_NUMBER = r"(?:\d+(?:[.．]\d+)?|[零一二两三四五六七八九十百]+|半)"
_WALK_RESULT = (rf"散(?:了|完|过)个?步|散步了|走路了|"
                rf"走了(?:走|{_NUMBER}个?半?(?:步|米|公里|千米|小时|钟头|分钟))")

# 只用本句中的行为和结果作证。每项为「承诺的行为、同类反馈、明确完成」。
# 具体行为排在泛化行为之前，数字目标另行核对，不把「小时」「一点」当作对象。
_RULES = (
    # 购买、赠送先核对具体物品，避免把买早餐当成吃早餐。
    ("购买", r"买", r"买|下单", r"买(?:到了?|回来|好|给你了|了|完|过)|下单了"),
    ("赠送", r"送|寄|给你带", r"送|寄|带回", r"(?:送|寄)(?:给你了|到了?|出|了)|带回来了"),
    # 作息
    ("早睡", r"早睡|早点睡|早早睡", r"早睡|早早.{0,3}睡|睡得早", r"早睡了|早早.{0,3}睡(?:了|着)|睡得早"),
    ("睡眠", r"睡|补觉", r"睡|补觉", r"睡(?:了|够|足|满|饱|醒)|补(?:够|足|了)觉|补了.{1,6}觉"),
    # 饮食、饮水
    ("早餐", r"早饭|早餐", r"早饭|早餐", r"吃(?:了|完|过|好)|(?:早饭|早餐).{0,3}吃了"),
    ("午餐", r"午饭|午餐|中饭", r"午饭|午餐|中饭", r"吃(?:了|完|过|好)"),
    ("晚餐", r"晚饭|晚餐", r"晚饭|晚餐", r"吃(?:了|完|过|好)"),
    ("吃饭", r"吃饭|吃东西", r"饭|早餐|午餐|晚餐|吃东西", r"吃(?:了|完|过|好)"),
    ("喝水", r"喝.{0,6}水|补水", r"喝|补水", r"喝(?:够|满|了|完|足|过)|补过水|补水了"),
    # 健康
    ("吃药", r"吃药|服药|按时用药", r"药(?!店|房|师|局)",
     r"(?:吃|服用?)(?:完了?|过了?|了)[^药吃再买去拿了]{0,5}药(?!店|房|师|局)|(?:吃|服|用)药了|"
     r"药(?:已经|刚刚?|按时|我|都|也|给|全|早就|刚才){0,3}(?:吃|服用?)(?:了|完|过)"),
    ("就医", r"看医生|去医院|看病|就医", r"医生|医院|看病|就医", r"去(?:过|了)|看(?:完|过|了)|就医了"),
    ("休息", r"休息|歇一?会", r"休息|歇", r"(?:休息|歇)(?:够|了|过|好)"),
    # 运动
    ("跑步", r"跑步|跑.{0,6}(?:公里|千米|米)", r"跑", r"跑(?:完|够|满|了|过)|跑步了"),
    ("散步", r"散步|走路", rf"散步|走路|{_WALK_RESULT}", _WALK_RESULT),
    ("锻炼", r"锻炼|健身|运动", r"锻炼|健身|运动", r"(?:锻炼|健身|运动)(?:完|过|了|够)"),
    # 学习
    ("作业", r"作业", r"作业", r"写(?:完|好)|做(?:完|好)|交了|完成了|搞定了"),
    ("复习", r"复习|学习|备考", r"复习|学习|备考", r"(?:复习|学习|备考)(?:完|过|了|好)"),
    ("考试", r"考试|考完", r"考试|考完|考过", r"考完|考过了|通过了.{0,4}考试"),
    # 工作
    ("报告", r"报告", r"报告", r"写(?:完|好)|做好|交了|完成了|搞定了"),
    ("工作", r"工作|任务|忙完", r"工作|任务|忙完", r"做(?:好|完)|完成了|搞定了|忙完"),
    # 陪伴
    ("晚安", r"晚安", r"晚安", r"说(?:了|过|完)|^(?:宝宝|亲爱的)?晚安[啦呀啊哦~～。！!]*$"),
    ("电话", r"电话|通话", r"电话|通话", r"打(?:了|完|过)|通(?:了|过)话|通话了"),
    # 外出
    ("电影", r"电影", r"电影", r"看(?:完|了|过)|电影看完"),
    ("旅行", r"旅行|旅游|出游", r"旅行|旅游|出游", r"去(?:了|过)|回来|结束|玩完"),
    ("逛街", r"逛街", r"逛街|逛了街", r"逛了街|逛完|逛街了"),
    # 娱乐
    ("游戏", r"游戏|打两?局", r"游戏|打.{0,3}局", r"(?:打|玩)(?:了|完|过)|游戏打完"),
    ("追剧", r"追剧|看剧", r"剧", r"(?:追|看)(?:完|过|了)"),
    ("音乐", r"听歌|听音乐", r"歌|音乐", r"听(?:了|完|过)"),
    # 创作与分享
    ("画画", r"画", r"画", r"画(?:完|好|了|出来)"),
    ("写作", r"写.{0,4}(?:文|信|诗|故事)", r"文|信|诗|故事", r"写(?:完|好|了)"),
    ("照片", r"照片|拍照", r"照片|拍照", r"(?:发|拍|分享|传)(?:完|好|了|给你了)"),
    # 习惯
    ("不熬夜", r"不再?熬夜|少熬夜", r"熬夜", r"(?:没再?|没有再?|不再|不)熬夜"),
    ("戒烟", r"戒烟|不抽烟|少抽烟", r"烟", r"戒(?:了烟|烟了|掉了)|没(?:有)?抽烟|少抽了"),
    ("节酒", r"少喝酒|不喝酒|戒酒", r"酒", r"戒(?:了酒|酒了|掉了)|没(?:有)?喝酒|少喝了"),
    ("陪伴", r"陪你|陪我|聊天", r"陪你|陪了你|聊", r"陪(?:了你|你了|过你)|来陪你了|聊(?:了|完|过)"),
)
_ONGOING = re.compile(r"每天|每日|每晚|夜夜|每周|天天|坚持|一直|养成|不再|戒烟|戒酒|不熬夜|不抽烟|少喝酒")
_SUSTAINED = re.compile(r"每天|每日|每晚|天天|每周|一直|连续|坚持了|(?:这些天|这几天|最近|这周|这段时间).{0,4}都")
_CONDITION = re.compile(
    r"^(?:等我?|等到)?(?P<condition>考完试?|考试通过|下班|忙完|放假|回来|有空|毕业|发工资|"
    r"[^，,。]{1,10}?(?:结束|通过))(?:(?:之|以)?后|了)?[，,就再\s]*(?=.{2})"
)
_FREQUENCY = re.compile(r"^(?:我|自己|以后|之后|每天|每日|每晚|每周|天天|一定|会|要|坚持|好好|按时|记得)+")
_VAGUE = re.compile(r"^(?:再|更|多|少|久|好|认真|努力|快|慢|长|晚|早|一|点|些|次|下|会儿|时间|的|做到|这样|那样|可以|尽量)+$")
_GENERIC_ACTION = re.compile(r"(?:给你|带你|陪你|帮你|一起|请你|把|去|做|买|送|交|写|读|还|学|收拾|整理|打扫|修|完成|准备|分享|照顾|打卡|练习|带|看|吃|喝|寄|发|录|种|洗|拍|爬|跑).+")
_GENERIC_RESULT = re.compile(r"完了|完成了|做到了|办到了|搞定了|做好了|好了|兑现了|已经.{1,12}了")
_PROGRESS = re.compile(r"正在|在看|在做|在写|在学|进行中|一半|还差|做了部分|快.{0,4}完了")
_DOUBTFUL = re.compile(r"如果|假如|假设|要是|万一|比如|听说|据说|转述|(?<![陪跟对向和给])你说|你问|是不是|能不能|[吗？?]|"
                       r"^(?:前天|昨天|昨晚|今天|今晚|刚刚|刚才|上周|最近|早上|上午|下午|晚上){0,2}"
                       r"(?:你(?!的)|他|她|别人|(?:我的?)?(?:朋友|同事|妈妈|爸爸)|有人)|[“「『\x22]")
_FUTURE = re.compile(r"明天|后天|下周|下次|改天|以后|今后|从今天起|从现在起|回头|打算|准备|计划|将要|等我|等到|"
                     r"想要|想(?:买|睡|送|去|喝|跑|看|吃|做|玩)|希望|喜欢|不想|应该|好像|也许|大概|可能|"
                     r"一定|等会儿?|待会儿?|稍后|(?:我|就)(?:会|要|想)|如果|还要|到时|再去|(?:够|满|完).{0,8}(?:就|再)|"
                     r"真不容易|很难|太难|才行|很重要|的好处")
_REFUSAL = re.compile(r"不打算|不想再|不再(?:买|去|做|陪)|不干了|反悔了|不兑现|取消约定")
_NEGATIVE = re.compile(r"没|未能|差点|并未|不曾|不是|不算|不够|不足|否认|差了|不到|还差")
_AMOUNT = re.compile(rf"({_NUMBER})个?(半?)(小时|钟头|分钟|公里|千米|米|杯|瓶|次|页|局|步|[hｈ])(半?)", re.I)
_UNITS = {"小时": ("分钟", 60), "钟头": ("分钟", 60), "h": ("分钟", 60),
          "公里": ("米", 1000), "千米": ("米", 1000)}


def _number(raw: str) -> float:
    if raw == "半":
        return .5
    if raw[0].isdecimal():
        return float(raw.replace("．", "."))
    total = digit = 0
    for ch in raw.replace("两", "二"):
        if ch in "十百":
            total += (digit or 1) * (10 if ch == "十" else 100)
            digit = 0
        else:
            digit = "零一二三四五六七八九".index(ch)
    return float(total + digit)


def _amount(text: str) -> tuple[str, float] | None:
    m = _AMOUNT.search(text)
    return _amount_value(m) if m else None


def _amount_value(m: re.Match) -> tuple[str, float]:
    n, before, unit, after = m.groups()
    name, factor = _UNITS.get(unit.lower().replace("ｈ", "h"), (unit, 1))
    return name, (_number(n) + (0.5 if before or after else 0)) * factor


def _quantity_key(text: str) -> str:
    """仅用于去重，保留原文用于展示和反馈匹配。"""
    def normalized(m: re.Match) -> str:
        unit, value = _amount_value(m)
        return f"{value}{unit}"

    return _AMOUNT.sub(normalized, text)


def _feedback_amount(clause: str, rule, item: str) -> tuple[str, float] | None:
    """只取紧挨对应动作或对象的数量，多组数值无法区分时不猜。"""
    matches = list(_AMOUNT.finditer(clause))
    if not rule:
        return _amount_value(matches[0]) if len(matches) == 1 else None
    name, _, signal, result = rule
    values = set()
    for m in matches:
        before = clause[max(0, m.start() - 20):m.start()]
        after = clause[m.end():]
        if item:
            if not after.startswith(item) and item not in before:
                continue
        elif name == "喝水" and after and not re.match(r"[^喝]{0,3}水|[了啦哦呀]+$", after):
            continue
        # 「加班9小时只睡了4小时」只认睡眠时长，不能跨过其他动词借用数字。
        if (re.search(rf"(?:{signal}|{result})(?:了|过|满|够|足|完|有|整整|足足|总共|累计){{0,3}}$", before)
                or (name == "睡眠" and before.endswith("补了"))
                or (name == "散步" and before.endswith("走了"))
                or (item and after.startswith(item))
                or (name == "喝水" and re.match(r"[^喝]{0,3}水(?:已经|都)?喝", after))):
            values.add(_amount_value(m))
    return values.pop() if len(values) == 1 else None


def _action_text(text: str) -> str:
    return _FREQUENCY.sub("", _CONDITION.sub("", text.strip())).strip("，,。！!…~～ ")


def _rule_for(body: str):
    action = _action_text(body)
    for rule in _RULES:
        if re.search(rule[1], action):
            return rule
    return None


def _object(action: str, rule) -> str:
    if rule and rule[0] in ("购买", "赠送"):
        item = re.split(r"买|送|寄|给你带", action, maxsplit=1)[-1]
        item = re.sub(r"^(?:给你|你|一[束份个盒本件支颗张]|些)+", "", item).strip("了啦哦。！! ")
        return _AMOUNT.sub("", item)
    return ""


def _actionable(body: str) -> bool:
    action = _action_text(body)
    if len(action) < 2 or _VAGUE.fullmatch(action) or _VAGUE.fullmatch(_body_key(body)):
        return False
    rule = _rule_for(body)
    if rule and rule[0] in ("购买", "赠送"):
        item = _object(action, rule)
        return bool(item and not _VAGUE.fullmatch(item))
    return bool(rule or _GENERIC_ACTION.search(action))


def _kind(body: str) -> str:
    if _ONGOING.search(body):
        return "ongoing"
    return "conditional" if _CONDITION.match(body) else "once"


def _body_key(body: str) -> str:
    return re.sub(r"^(?:我|给你|帮你|陪你|一起|周末|这周末|下周末|这周|明天|后天|下周|下次|改天|去)+", "", _action_text(body))


def _clean_body(raw: str) -> str:
    s = str(raw or "").strip().replace("　", " ")
    # 去掉尾巴的颜文字/标点/语气词（最多剥 3 轮）
    for _ in range(3):
        ns = _TAIL_TRIM_RE.sub("", s).strip()
        if ns == s:
            break
        s = ns
    s = re.sub(r"\s+", " ", s).strip()
    return s[:28]


def extract_keywords(body: str) -> list[str]:
    """兼容旧档关键词字段。只保留完整词组，实际判定重新读取原文。"""
    s = _action_text(str(body or ""))
    for sw in _STOP_WORDS:
        s = s.replace(sw, " ")
    return list(dict.fromkeys(
        ch.lower() for ch in _CJK_OR_WORD_RE.findall(s)
        if len(ch) >= 2 and not _VAGUE.fullmatch(ch) and ch not in ("小时", "分钟", "每天", "自己")
    ))[:8]


def _split_clauses(raw: str) -> list[str]:
    """按句末标点切分，并把标点留在各自句尾，方便准确识别每句是否为问句。"""
    parts = _CLAUSE_SPLIT_RE.split(str(raw or "").strip())
    clauses: list[str] = []
    buf = ""
    for p in parts:
        if not p:
            continue
        if _CLAUSE_SPLIT_RE.fullmatch(p):
            buf += p
            if buf.strip():
                clauses.append(buf.strip())
            buf = ""
        else:
            buf += p
    if buf.strip():
        clauses.append(buf.strip())
    return clauses


def extract_promise(text: str) -> str:
    """从鱼主私聊一句话里尝试提取明确的小约定短句；无明确承诺返回空串。"""
    raw = str(text or "").strip()
    if not raw or len(raw) < 5:
        return ""
    for clause in _split_clauses(raw):
        if len(clause) < 5 or len(clause) > 60:
            continue
        if _DOUBTFUL.search(clause):
            continue
        if _QUESTION_RE.search(clause):
            continue
        if _PROMISE_NEG_RE.search(clause):
            continue
        if _REPORT_RE.search(clause):
            continue

        body = ""
        m = _PROMISE_EXPLICIT_RE.search(clause)
        if m:
            body = _LEAD_TRIM_RE.sub("", m.group("body")).strip()
        if not body:
            m = _PROMISE_HABIT_RE.search(clause)
            if m:
                body = m.group("body")
        if not body:
            m = _PROMISE_WAIT_RE.search(clause)
            if m:
                body = m.group(0)
        if not body:
            m = _PROMISE_TIME_RE.search(clause)
            if m:
                when = (m.group("when") or "").strip()
                act = (m.group("act") or "").strip()
                body = f"{when}{act}"

        body = _clean_body(body)
        if not _actionable(body):
            continue
        return body
    return ""


def is_similar_promise(a: str, b: str) -> bool:
    """判断两条约定是否说的是同一件事（去重用）。"""
    sa, sb = (str(x or "").strip().lower() for x in (a, b))
    if not sa or not sb:
        return False
    if sa == sb:
        return True
    if _kind(sa) != _kind(sb):
        return False
    ka, kb = _body_key(sa), _body_key(sb)
    if _AMOUNT.search(sa) or _AMOUNT.search(sb):
        # 去掉行为前缀时不能把不同频次、触发条件也当成同一目标。
        if re.findall(r"每天|每日|每晚|每周|天天", sa) != re.findall(r"每天|每日|每晚|每周|天天", sb):
            return False
        if _CONDITION.findall(sa) != _CONDITION.findall(sb):
            return False
        ka, kb = _quantity_key(ka), _quantity_key(kb)
    return bool(ka and ka == kb)


def promise_record(text: str, ts: float, src: str, old: dict | None = None) -> dict:
    """老存档按原文和创建时间得到稳定标识，面板预览不生成随机值、不回写。"""
    old = old or {}
    text = text.strip()[:30]
    pid = old.get("id")
    if not isinstance(pid, str) or not pid.strip():
        pid = hashlib.blake2s(f"{float(ts)}|{text}".encode("utf-8"), digest_size=10).hexdigest()
    row = {"id": pid, "text": text, "ts": ts, "src": src, "kind": _kind(text),
           "kws": extract_keywords(text)}
    if old.get("progress") in ("progress", "met"):
        row["progress"] = old["progress"]
    if old.get("condition_met") is True:
        row["condition_met"] = True
    return row


def prune_promises_with_expired(
    rows: list[Any] | None,
    *,
    now_ts: float | None = None,
    expire_days: int = 14,
    max_active: int = 3,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """清理过期或坏格式的约定，同时返回 `(有效列表, 本次刚过期的列表)`。"""
    now = float(now_ts if now_ts is not None else time.time())
    ttl = max(1, int(expire_days or 14)) * 86400.0
    cap = max(1, min(10, int(max_active or 3)))
    clean: list[dict[str, Any]] = []
    expired: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "").strip()
        ts = float(row.get("ts", 0.0) or 0.0)
        if not text or ts <= 0:
            continue
        item = promise_record(text, ts, str(row.get("src") or "auto"), row)
        if now - ts > ttl:
            expired.append(item)
            continue
        clean.append(item)
    clean.sort(key=lambda r: float(r["ts"]))
    expired.sort(key=lambda r: float(r["ts"]))
    # 旧档可能已有「八小时」「8小时」两条。仅合并数量写法不同的有效记录，
    # 保留最早的标识和期限，在新建的记录副本上合并已有进度。
    unique = []
    by_quantity = {}
    for item in clean:
        if _AMOUNT.search(item["text"]):
            first = by_quantity.setdefault(_quantity_key(item["text"]), item)
            if first is not item:
                if item.get("progress") == "met" or (item.get("progress") and not first.get("progress")):
                    first["progress"] = item["progress"]
                if item.get("condition_met"):
                    first["condition_met"] = True
                continue
        unique.append(item)
    return unique[-cap:], expired


def prune_promises(
    rows: list[Any] | None,
    *,
    now_ts: float | None = None,
    expire_days: int = 14,
    max_active: int = 3,
) -> list[dict[str, Any]]:
    """清掉已过期或坏格式的约定，并截断到上限（保留最新的）。"""
    active, _ = prune_promises_with_expired(
        rows, now_ts=now_ts, expire_days=expire_days, max_active=max_active
    )
    return active


def _score_feedback(body: str, clause: str, deferred: bool) -> tuple[int, str] | None:
    """先对齐行为和对象，再看结果；低于数量目标只记录进展。"""
    action = _action_text(body)
    rule = _rule_for(body)
    key = _body_key(body)
    item = _object(action, rule)
    score = 1
    if rule:
        name, _, signal, result = rule
        if item and item not in clause:
            return None
        if item:
            score += len(item)
        if not re.search(signal, clause) and not (item and deferred):
            return None
        if name == "喝水" and "水" not in clause and not re.search(r"喝(?:够|满)", clause):
            return None
        if name == "睡眠" and re.search(r"早睡|睡得好|睡得不错|睡得很香", clause):
            return score, "progress"
        if name == "考试" and "通过" in body and not re.search(r"通过|考过了", clause):
            return None
        completed = bool(re.search(result, clause))
        if key and key in clause:
            score += 2
    else:
        # 未收录的行为必须有明确的动作对象或完整短语，不能用任意二字片段。
        if len(key) < 2 or key not in clause:
            return None
        score += len(key)
        completed = bool(_GENERIC_RESULT.search(clause) or key + "了" in clause)
    if deferred:
        return score, "deferred"
    if rule and name in ("戒烟", "节酒") and re.search(r"戒烟|戒酒|不抽烟|不喝酒", action):
        if re.search(r"少(?:抽|喝)了", clause):
            return score, "progress"
    target = _amount(body)
    if target:
        actual = _feedback_amount(clause, rule, item)
        if actual:
            if actual[0] != target[0]:
                return None
            if actual[1] < target[1]:
                return score, "progress"
            score += 2 if actual == target else 1
        elif _AMOUNT.search(clause) or not re.search(r"睡够|睡足|睡满|补够觉|喝够|跑够|跑满|达标", clause):
            return (score, "progress") if completed else None
    if _PROGRESS.search(clause):
        return score, "progress"
    if not completed:
        return None
    if _kind(body) == "ongoing" and not _SUSTAINED.search(clause):
        return score, "met"
    return score, "done"


def _condition_met(condition: str, sentence: str) -> bool:
    """仅接受本人明确汇报条件成立，不按日期推测。"""
    phrase = r"考完(?:了试|试)?" if condition in ("考完", "考完试") else re.escape(condition)
    return any(re.search(phrase, part) and re.search(r"已经|刚|终于|了|啦|之后|完试后", part)
               and not (_NEGATIVE.search(part) or _FUTURE.search(part) or part.startswith("等"))
               for part in re.split(r"[，,]", sentence))


def match_feedback(text: str, rows: list[dict[str, Any]] | None) -> tuple[str, dict | None]:
    """同一分句只取唯一最可信结果；整条消息最多结算一件事。"""
    active = [r for r in rows or [] if isinstance(r, dict) and r.get("text")]
    if not active or not text:
        return "", None
    best = {}
    ready = set()
    for sentence in _split_clauses(text):
        if _QUESTION_RE.search(sentence) or _REPORT_RE.search(sentence) or _DOUBTFUL.search(sentence):
            continue
        for i, row in enumerate(active):
            condition = _CONDITION.match(str(row["text"]))
            if condition and _condition_met(condition["condition"], sentence):
                ready.add(i)
        for clause in re.split(r"[，,]", sentence):
            clause = re.sub(r"\s+", "", clause)
            if not clause or _DOUBTFUL.search(clause) or _DENY_DEFER.search(clause):
                continue
            probe = _DEFER_EXEMPT_RE.sub("", clause)
            deferred = bool(_DEFER_SIGNAL_RE.search(probe) or _REFUSAL.search(probe))
            if deferred and _DONE_SIGNAL_RE.search(_REFUSAL.sub("", _DEFER_SIGNAL_RE.sub("", probe))):
                continue
            if not deferred:
                positive = re.sub(r"(?:没有|没再?|不再?)(熬夜|抽烟|喝酒)", r"\1", clause)
                if (_DONE_NEG_RE.search(positive) or _NEGATIVE.search(positive)
                        or _FUTURE.search(clause)
                        or (_PROMISE_EXPLICIT_RE.search(clause) and not _EXPLICIT_DONE_RE.search(clause))):
                    continue
            for i, row in enumerate(active):
                body = str(row["text"])
                if not _actionable(body):
                    continue
                hit = _score_feedback(body, clause, deferred)
                if (hit and hit[1] == "done" and _CONDITION.match(body)
                        and not row.get("condition_met") and i not in ready):
                    hit = None
                if not hit and not deferred and len(active) == 1 and _EXPLICIT_DONE_RE.search(clause):
                    hit = (1, "done")
                if hit and (i not in best or hit[0] >= best[i][0]):
                    best[i] = hit
    if best:
        top = max(score for score, _ in best.values())
        winners = [i for i, (score, _) in best.items() if score == top]
        if len(winners) == 1:
            i = winners[0]
            if i in ready and best[i][1] in ("progress", "met"):
                return "ready", active[i]
            return best[i][1], active[i]
    elif len(ready) == 1:
        return "ready", active[ready.pop()]
    return "", None


def match_deferred_promise(text: str, rows: list[dict[str, Any]] | None) -> dict | None:
    status, row = match_feedback(text, rows)
    return row if status == "deferred" else None


def match_completed_promise(text: str, rows: list[dict[str, Any]] | None) -> dict | None:
    status, row = match_feedback(text, rows)
    return row if status == "done" else None


def build_promise_injection(
    rows: list[dict[str, Any]] | None,
    *,
    now_ts: float | None = None,
    mode: str = "calm",
    has_today_special: bool = False,
    min_age_hours: float = 18.0,
    owner_pronoun: str = "他",
) -> tuple[str, str]:
    """生成温和的单行小约定提醒（仅在日常档、无当天特别日、且约定记下满 18 小时后）。"""
    if str(mode or "calm") != "calm" or has_today_special:
        return "", ""
    now = float(now_ts if now_ts is not None else time.time())
    need = max(0.0, float(min_age_hours)) * 3600.0
    due = [
        r for r in (rows or [])
        if isinstance(r, dict)
        and str(r.get("text") or "").strip()
        and r.get("progress") != "met"
        and (now - float(r.get("ts", 0.0) or 0.0)) >= need
    ]
    if not due:
        return "", ""
    # 挑最早记下的那一条轻轻提一下，绝不同时塞多条啰嗦
    due.sort(key=lambda r: float(r.get("ts", 0.0) or 0.0))
    picked = due[0]
    age_days = max(1, int((now - float(picked["ts"])) // 86400))
    age_str = "昨天" if age_days == 1 else f"{age_days} 天前"
    txt = str(picked["text"]).strip()
    op = str(owner_pronoun or "他")
    sig = f"{txt[:12]}:{age_days}"
    line = (
        f"心里记着一个小约定：「{txt}」（{age_str}记下的）；"
        f"聊到附近可以顺嘴轻轻提一句，如果{op}已经做完或正在做就顺势开心接住，别反复催。"
    )
    return sig, line
