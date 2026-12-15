"""一位鱼主在一颗心中的喜好与边界。这里不找人、不读取聊天历史、不保存原话。

调用方核验渠道和身份，只传当轮原文。学习只接收已核实的行动反馈差额。
限制独立于喜好和学习开关，管理命令不能授予同意。
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

if __package__:
    from . import preference_intimacy as ix
elif 'ix' not in globals():
    import preference_intimacy as ix


SCENES = {
    "daily": "日常相处", "comfort": "情绪安慰", "affection": "撒娇亲昵",
    "flirt": "暧昧调情", "adult": "高亲密互动", "bedtime": "睡前陪伴",
    "reconcile": "矛盾后的和好",
}
_CONTEXT = {
    "reconcile": r"和好|和解|闹别扭|吵架后|吵完架|道歉|闹矛盾|消气",
    "comfort": r"安慰|难过|疲惫|委屈|伤心|想哭|沮丧|低落|失落|不开心|压力大|心情不好|[真好很太有点]累|累了|累坏",
    "adult": r"高亲密|亲密互动|亲密时",
    "flirt": r"暧昧|调情|调戏|勾引|撩拨|逗弄|撩[我你]",
    "bedtime": r"睡前|临睡|入睡|睡觉前|要睡|快睡|准备睡|哄睡|哄.{0,2}睡觉|晚安|睡不着",
    "affection": r"撒娇|亲昵|想念|好想[你我]|黏[人你我]|讨抱",
    "daily": r"日常|散步|闲聊|逛街",
}

LABELS = {
    "hand": "牵手", "hug": "拥抱", "back_hug": "从背后拥抱", "front_hug": "从正面拥抱",
    "pat": "轻拍后背", "head": "摸头", "whisper": "耳语", "name": "叫昵称",
    "company": "陪伴", "listen": "听你倾诉", "goodnight": "说晚安", "tease": "逗你",
    "pace": "带领节奏", "kiss": "亲吻", "lean": "靠近", "caress": "轻抚",
    "praise": "夸奖", "lull": "哄睡", "comfort": "哄你", "rhythm": "掌心轻敲",
}

# 排除日常物体、宠物、抽象心态及自身肢体（如「抱着睡衣」「抱抱被子」「抱着猫」「抱着胳膊」「抱着希望」），
# 避免把非对人动作误识别为拥抱。
_NON_PERSON_HUG_OBJ = (
    r"(?:抱)?(?:着|了|起|住|紧|过|来|回|走|出|进|上|下|去|好|稳|牢)*"
    r"(?:"
    r"(?:一[个只把堆摞捧束件条本杯盒箱袋双副套块张颗丝点]|那[个只把堆件条本杯盒箱袋]|这[个只把堆件条本杯盒箱袋]|几[个只件条本盒袋分]|两[个只件条本]|"
    r"自己的?|我家的?|你家的?|他家的?|她家的?|她的|他的|你的|我的|干|湿|脏|新|旧|热|暖|大|小|软|厚|薄|毛绒|换洗的?|满怀){0,2}"
    r"(?:睡衣|衣服|衣物|衣裳|外套|大衣|毛衣|衬衫|衬衣|卫衣|裙子|浴袍|睡袍|睡裙|浴巾|毛巾|被子|棉被|薄被|毯子|毛毯|枕头|抱枕|靠枕|靠垫|坐垫|"
    r"猫|小猫|猫咪|橘猫|布偶猫|狗|小狗|狗狗|小狗子|宠物|兔子|小兔|仓鼠|玩偶|娃娃|公仔|小熊|毛绒|"
    r"书|书本|课本|笔记|手机|电脑|平板|键盘|手柄|杯子|水杯|保温杯|茶杯|咖啡|奶茶|零食|薯片|西瓜|水果|碗|盘子|锅|"
    r"花|花束|鲜花|箱子|纸箱|盒子|礼盒|快递|包裹|行李|袋子|塑料袋|包|包包|书包|背包|吉他|乐器|篮子|脸盆|水桶|木柴|柴火|文件|资料|材料|电脑包|"
    r"希望|期待|幻想|态度|心态|侥幸|怀疑|疑问|目的|想法|念头|试一试|试试|试试看|看热闹|玩一玩)"
    r"|(?:自己的?)?(?:胳膊|手臂|双臂|双肘|膝盖|双膝|双腿|大腿|肚子)"
    r")"
)

# 只做词面识别。谁做的、是否已经发生由互动层单独判断。
_VERBS = {
    "back_hug": r"(?:(?:背后|身后|后面|背面|后边).{0,6}?(?:拥?抱|搂)|背抱)",
    "front_hug": r"(?:正面|面前|前面|面对面|前边).{0,6}?(?:拥?抱|搂)",
    "hug": r"拥抱|抱(?!怨|歉|负|憾|病|团|拳|枕|头|有|紧佛脚|" + _NON_PERSON_HUG_OBJ + r")|搂(?!" + _NON_PERSON_HUG_OBJ + r")|揽.{0,6}?(?:怀|腰|肩|臂)|依偎|偎进|拥.{0,5}?入怀",
    "hand": r"回握|反握|握回|十指(?:交|相)?扣|(?:牵|握|拉).{0,8}?(?:(?<!把|扶|拉)手(?!机|柄|刹|电|套|表|链|镯|帕|纸|巾|续|段|艺|工|术|册|帐|账|稿|写|办|游|绘|枪|雷|榴)|指尖)|牵着(?!狗|小狗|宠物|绳|风筝)|牵住(?!狗|小狗|宠物|绳)|牵起(?!狗|小狗|宠物|绳)|牵[你我]|(?<=[别再要被])牵|手心相贴",
    "pat": r"拍.{0,7}?背|拍一拍[你我](?:的肩)?|拍.{0,6}?肩",
    "head": r"(?:摸|揉|抚|顺)(?!.{0,4}(?:自己|猫|小猫|猫咪|狗|小狗|狗狗|宠物|玩偶|娃娃|公仔)).{0,7}?(?:(?<!枕|床|石|木|砖|骨|罐|箭|念|矛|尽|源|开|带|抬|低|回|点|摇|猫|狗|馒|芋|镜|话|插|龙|蓬)头(?!痛|疼|晕|昏|脑|衔|条|像|等|盔|套|巾|饰|绳|花|灯)|脑袋|发顶|头发|发丝)",
    "whisper": r"耳语|耳畔|耳旁|耳边|耳根|贴耳|咬耳朵|悄悄话|(?:低声|轻声|小声|压低声音).{0,3}?(?=[唤喊叫说念道])",
    "name": r"(?:互相|相互|互)称呼|互叫|昵称|爱称|小名|(?:唤|叫|喊|念).{0,8}?(?:名字|称呼|名儿)|[唤喊叫]回[你我她他]|(?<=声)[唤叫喊][你我她他]|[叫唤喊][你我](?:小(?!气|丑|偷|人|鬼|屁孩|傻|笨|坏|懒|贪|馋|胆|可怜|孩|朋友|家伙)|宝|亲爱|乖|哥哥|姐姐|弟弟|妹妹|老公|老婆)",
    "company": r"陪伴|陪着(?!我?熬夜|我?加班|我?淋雨|我?受冻|我?饿肚子|他们|别人)|陪[你我](?!熬夜|加班|淋雨|受冻|饿肚子|受苦|受罪)|陪在|陪一会儿|陪陪",
    "listen": r"倾听|听(?!.{0,4}(?:胡说|瞎说|乱说|废话|谣言|别人|他们|她们|外人|八卦)).{0,5}?(?:倾诉|说|讲|诉苦)|听完|听一听",
    "goodnight": r"晚安|道安", "tease": r"逗弄|逗[你我](?!笑|乐|开心)|调戏|撩拨|撩[你我]",
    "pace": r"(?:控制|主导|带领|放慢|掌控|带着|加快|调整|慢下).{0,6}?节奏",
    "kiss": r"亲吻|亲亲(?!猫|小猫|猫咪|狗|小狗|狗狗|宠物|玩偶|娃娃|公仔)|(?<![父母双相探近])亲[你我]|亲了(?!.{0,3}(?:猫|小猫|猫咪|狗|小狗|狗狗|宠物|玩偶|娃娃|公仔))|(?<!口)吻(?!合)|亲一[口下](?!.{0,3}(?:猫|小猫|猫咪|狗|小狗|狗狗|宠物|玩偶|娃娃|公仔))|亲上(?!.{0,3}(?:猫|小猫|猫咪|狗|小狗|狗狗|宠物|玩偶|娃娃|公仔))",
    "lean": r"靠近(?!火|火炉|炉|灶|锅|水|河|海|湖|崖|悬崖|边|马路|车道|路边|车|墙|门|窗|空调|风扇|屏幕|电脑|电视|电源|插座|电器|危险|陌生)|靠过来|靠上来|贴近|凑近|贴贴|靠在(?!墙|门|窗|柱|树|桌|椅|沙发|床头|床边|栏杆|柜|车|椅背|墙边|门边|门框|窗边|窗台|走廊|角落|边缘|一边|一旁|旁边)|贴过来",
    "caress": r"轻抚|抚摸|抚过|摩挲|摸摸[你我]",
    "praise": r"夸奖|夸夸|夸(?:了|着)?[你我]|表扬|称赞|赞美",
    "lull": r"哄.{0,6}?睡|哄睡",
    "comfort": r"哄哄|哄[你我]|被哄|哄着|安慰[你我]",
    "rhythm": r"(?:手心|掌心).{0,6}?敲|轻敲.{0,6}?(?:掌心|手心)|敲回",
}

_VERB_RES = {k: re.compile(v) for k, v in _VERBS.items()}
_WORD = re.compile("|".join(f"(?P<{k}>{v})" for k, v in _VERBS.items()))
_CUT = re.compile(r"[。！？!?,，、；;\n]|…+|\.{2,}|—{2,}|不过|但是|(?<!不)而是|然而")
_PAUSE_TTL = 6 * 3600
_PAUSE_DIRECT_BRIDGE = re.compile(
    r"^(?:一下|先|暂时|所有|一切|继续|主动|对我(?:的)?|跟我(?:的)?|和我(?:的)?|这种|那种|这|那|任何){0,3}$"
)
_OTHER_NEG_TARGET = re.compile(
    r"^(?:再|这么|那么|这样|那样|太|老是?|总是?|一直|乱|瞎|胡|偷偷|先|快|就)*"
    r"(?:忘(?:记|了)?|哭|泣|走开|离开|走(?!近)|乱跑|跑|动|逃|躲|闹|吵|生气|气|难过|伤心|委屈|自责|焦虑|担心|忧虑|怕|害怕|慌|紧张|害羞|"
    r"多想|胡思乱想|乱想|想太多|想那么多|想这么|熬夜|睡觉|睡懒觉|说(?:了|话|这话|这些|那些|废话|傻话|胡话)|"
    r"问|管|理|笑|看书|看手机|看剧|看动漫|看视频|玩手机|刷手机|打游戏|玩游戏|加班|工作|学习|"
    r"松手|松开|放手|放开|撒手|客气|见外|装|逞强|勉强|忍|憋|急|忙|吃|喝|买|花钱|出去|出门|回家|挂断|关掉|放弃)"
)
_CLAUSE_SHIFT = re.compile(r"(?<!为)了|过(?!分|度|多|于)|然后|接着|于是|顺便|过来|过去|转身|起身|回身|回头")
_POST_NEG_TAIL = re.compile(r"^(?:了|的|吧|啊|呀|啦|哦|哈|嘛|呢|喔|一下|再说|再聊|再看)*$")
_COMPLETED_MID = re.compile(r"^(?:了|着|住|紧|进|起|一下|一口|一会)")
_DAILY_ERRAND_NEXT = re.compile(
    r"(?:我|先)?(?:去|要|得|来)?(?:拿|取|收|接|倒|买|点|换|开|关|查|看|回|找|放|处理)"
    r"(?:个|一下|杯|点|趟|份)?(?:快递|外卖|电话|水|茶|饭|门|衣服|东西|口味|别的|一个|另一|电脑|手机|事|工作|作业)"
    r"|换个|换一|吃饱了|够吃了|太贵了|太甜了|太辣了|不合胃口"
)
_SOFT_HALT_ONLY = re.compile(
    r"^(?:我|请|先|暂时)?(?:暂停一下|先暂停|暂停|先停一下|停一下|停一停|不要了?)(?:吧|啊|呀|啦|哦|哈)*$"
)
_DAILY_STOP_OBJ = re.compile(
    r"方案|任务|项目|工作|计划|话题|讨论|实验|测试|脚本|代码|程序|下载|更新|播放|视频|动漫|番|游戏|电影|剧|音乐|歌|直播|会议|活动|比赛|课程|训练|加班|熬夜|作业|论文|报告|文档|文件|bug",
    re.I,
)
_EXPLICIT_NO_HALT = re.compile(
    r"(?:碰|触碰?|摸|敲|靠近|拥抱?|亲)(?:着|住|到|一下)?我(?:的(?:手|背|头|肩|腰|脸|唇|身体|身上))?(?:了|吧|啊|呀|啦|$)|"
    r"(?:不要|别|不能|不想|不愿意)再?继续(?:下去|这样|那样)?(?:了|吧|啊|呀|啦)?$|"
    r"我不愿意(?:继续|这样|那样)?(?:了|吧|啊|呀|啦)?$|"
    r"(?:反感|讨厌|不喜欢|厌恶|不接受|不要|别|不准|不许|不能|拒绝)再?(?:这样|那样)(?:对我)?(?:了|吧|啊|呀|啦)?$"
)
_DELETE_SCOPE = re.compile(r"喜好|偏好|喜欢|偏爱|记录")
_EXAMPLE = re.compile(r"比如|例如|举例|假如|假设|要是|如果|转述|(?:他说|她说|别人说|听说|你说过)|"
                      r"历史摘要|梦里|梦中|梦见|档案[：:]|记忆[：:]|[“「『\"]")
# 「别憋着/别急/别躲着我」是亲昵安抚，「舍不得/吻别」不是拒绝，都不能当成对她的限制。
_NO = re.compile(r"(?<![特分区级告吻离道辞])别(?!人|的|致|扭|憋|客气|急|躲|忍|紧张|克制|怕|害羞|闭眼|说话)|不要(?!紧|停)|(?<!可)不可以|不想(?:被|让|要|再|你)|不接受|"
                 r"(?<!能)不能|(?<![舍恨使怪由巴])不得|(?:不(?:会|想|可能|打算)?再?|没(?:有)?|未(?:曾)?)(?:同意|允许|许可|恢复)|"
                 r"(?:未经|未获|未取得|没(?:有)?(?:得到|经过|征得|取得)?).{0,5}(?:同意|允许|许可)|"
                 r"拒绝|禁止|不喜欢|不希望|讨厌|反感|厌恶|不愿意|不准|不许|停止|不需要|暂停|不要再")
_AVERSION = re.compile(r"反感|讨厌|不喜欢|厌恶|不接受")
_PERMANENT = re.compile(r"永远|一直|从来|以后|今后|往后|长期|再也|再都|都不要|每次")
_HALT = re.compile(r"^(?:我|你|请|能不能|先|现在|今天|真的|今晚|快|立刻|马上|给我|就|暂时)*"
                   r"(?:停|停下|停一下|停下来|停止|住手|够了|暂停|打住|算了别继续|别继续|不要继续|"
                   r"不舒服|有点不舒服|不愿意|不想了|不方便|不要了?|别这样|别再这样|不要这样|"
                   r"别碰我|离我远点|别靠近我|想静一静|想一个人静静|让我静静|撤回同意|不同意|没同意)"
                   r"(?:一下|了|吧|啊|啦|呀|哈|嘛|哦)*$")
_LIKE = re.compile(r"喜欢|偏爱|喜好|更希望|一直希望|希望你以后|以后希望你|想让你以后|习惯你|想要你以后")
_ASK_FIRST = re.compile(r"先问(?:一|下|过|问|我|你|句|清|再|好|$)|先征求|先确认|"
                        r"(?:等我|先得到|经过|征得|征求|取得|得到|未经|未获|需要|要有).{0,4}(?:同意|允许|许可)|"
                        r"(?:同意|允许|许可)(?:了|后|之后)?你?才(?:能|可以|行)")
# 恢复要有直接授权。跨分句的前提或反问也能改变“以后可以”的含义。
_UNCERTAIN = re.compile(r"吗|么[?？]?$|是不是|是否|能否|对不对|行不行|好不好|可不可以|能不能|对吧|是吧|"
                        r"确认|只要|只有|除非|否则|假使|前提|条件|等我|才(?:能|行|可以)|"
                        r"没说|没有说|不代表|不等于|不意味着|你说|我说过|我说的|我问|举个例")
_GRANT_PREFIX = (r"(?:我|你|从今|从现在起|现在|以后|今后|往后|长期|一直|每次|永远|在|的?时候|时|都|也|又|"
                 r"重新|正式|明确|已经|真的|是){0,10}")
_GRANT_ACTION = (r"(?:从|像以前一样|像以前那样|随时|继续|再|主动|直接|轻轻|地){0,6}"
                 r"(?:动作)+(?:住|着|起|一下)?(?:我|我的手|我的头|我的背)?")
_RESTORE_GRANT = re.compile(
    _GRANT_PREFIX + r"(?:(?:可以|恢复|能像以前(?:一样|那样)|(?:同意|允许)你?(?:今后|以后|往后)?你?(?:可以|恢复)?)"
    + _GRANT_ACTION + r"|" + _GRANT_ACTION + r"(?:也|都)?可以)(?:了|的|啦|哦)?"
)
_CONSENT = re.compile(r"可以|愿意|想不想|同意|行吗|能不能|能.{0,8}?吗|要不要|好不好|好吗")
_YES = re.compile(r"^(?:我|嗯|对|是的|现在|这次|就这一次|当然|很|只|好|真的)*"
                  r"(?:可以|喜欢|愿意|同意|没问题|好啊|好呀|好|是的|对|没错)(?:的|啊|呀|啦|哦|吧)*$")
_CONFIRM = re.compile(r"^你(?:还)?(?:记得|知道|记住)(?:我|的我).*?(?:喜好|偏好|喜欢|爱好)|"
                      r"^(?:看看|告诉我|说说|查看|列出)(?:你记住的|你记得的)?我的(?:喜好|偏好)")
_DELETE = re.compile(r"^(?:请|帮我|你|麻烦|能不能|可以|我想|把|先|也|能|我希望你)*"
                     r"(?:删掉|删除|忘记|忘了|忘掉|清除|别再?记住)|把.{0,30}(?:删掉|删除|忘掉|清除)")
_WRONG_TARGET = re.compile(
    r"(?:喜欢|偏爱|习惯|讨厌|反感)(?:自己|主动|给|去|来|轻声|低声|温柔地?|轻轻地?|紧紧地?|回|我|从背后|从正面)*"
    r"(?:抱抱?|拥抱|亲亲?|吻|摸摸?|握|牵|哄|陪|夸|叫|搂|唤|喊|在)(?:着|住|起|紧|回|一下)?[你她他]|"
    r"我[家们]的|我[家的](?:猫|狗|朋友|同事|同学|[爸妈哥姐弟妹])|[你他她]家的|[他她]喜欢|我喜欢[他她]"
)


def scenes(text, adult=False):
    """主要目的排在首位，其余只用于合并限制。高亲密必须由调用方核验。"""
    matches = []
    for k, pattern in _CONTEXT.items():
        if (adult if k == "adult" else re.search(pattern, text or "")):
            matches.append(k)
    return matches or ["daily"]


def _contexts(contexts):
    return ([contexts] if isinstance(contexts, str) else list(contexts or [])) or ["daily"]


def _scope(text):
    """明确的适用范围。未指定时为通用，不从本轮发生时的场合猜测。"""
    return next((k for k, v in _CONTEXT.items() if re.search(v, text)), "all")


def starts_with_action(text):
    return _WORD.match(text) is not None


def actions(text):
    result = []
    for match in _WORD.finditer(text or ""):
        key = match.lastgroup
        if key not in result:
            result.append(key)
    return result


_PREF_TOPIC = re.compile(
    r"(?:主动|敏感|亲密|个人|彼此的|[我你她他]的?)(?:喜好|偏好)(?!设置|选项|菜单)|"
    r"(?:喜好|偏好)(?:[：:是有]|记录|列表|线索|进度|详情|管理|学习|养成|揭晓|解锁)|"
    r"^(?:喜好|偏好)[？?。！!]*$"
)
_RETELL = re.compile(r"我(?:还)?记得你(?:说|告诉|希望|喜欢|习惯)|你(?:跟我说过|告诉过我|说过你)")


_PREFERENCE_WORD = re.compile(r"喜[欢好]|偏[爱好]|更想|更希望|习惯")


class _Clause(NamedTuple):
    text: str
    mode: str  # 空串为陈述，other 为另一个问题，不能把它的答复当作许可。
    keys: list[str]
    choice: bool
    scope: str


def _join_options(sentence):
    """仅连接紧邻的动作选项与省略宾语的提问，不能借用前一件事或前一句陈述。"""
    head, comma, tail = sentence.replace(",", "，").rpartition("，")
    if not comma:
        return sentence
    question = tail.strip().rstrip("？?。！!")
    word = _PREFERENCE_WORD.search(question)
    if not word or question[word.end():] not in ("", "吗", "么", "哪个", "哪一个", "哪种", "哪一种"):
        return sentence
    prefix, sep, options = head.rpartition("，")
    options = options.strip()
    if not _WORD.match(options) or _WORD.sub("", options).strip() not in ("", "和", "与", "、", "或", "或者", "还是"):
        return sentence
    return prefix + sep + options.replace("、", "和") + tail


def _clauses(text, adult=False):
    """沿用动作词表，发送检查和待答登记共用同一份分句规则。"""
    # 「我想……，好吗」属于同一提议，不把已经做过的动作拼进下一道询问。
    text = re.sub(r'(我(?:们)?(?:有点)?想[^，,。；;！？!?\n]{1,50})[，,]\s*(可以吗|好吗|行吗|好不好)',
                  r'\1\2', ix.join_phase(text))
    for sentence in re.split(r"(?<=[。！？!?；;\n])", text):
        marked = sentence.endswith(("？", "?"))
        if marked:
            sentence = sentence.replace("，还是", "还是").replace(",还是", "还是")
        parts = [p.strip() for p in _CUT.split(_join_options(sentence)) if p.strip()]
        scope = _scope(sentence)
        for i, part in enumerate(parts):
            # 问号只属于最后一小句。无问号时仍识别「能不能」「牵手还是拥抱」。
            asking = (marked and i == len(parts) - 1) or part.endswith(("吗", "么"))
            left, sep, right = part.partition("还是")
            choice = bool(sep and right.strip() and (
                (_WORD.search(left) and (asking or _WORD.search(right) or _LIKE.search(left)))
                or (_LIKE.search(left) and _WORD.search(right))))
            preference = _PREFERENCE_WORD.search(part)
            like = choice or (preference and (asking or any(
                word in part for word in ("是不是", "对不对", "喜不喜欢", "哪"))))
            allow = _CONSENT.search(part) and (asking or any(
                word in part for word in ("要不要", "能不能", "好不好", "可不可以", "愿不愿意", "想不想")))
            mode = "other" if asking or like or allow else ""
            keys = []
            if (like or allow) and not _EXAMPLE.search(part):
                keys = invitation_keys(part, adult)
                if like and (keys or _PREF_TOPIC.search(part) or "喜欢这样" in part):
                    mode = "like"
                    choice = choice or (len(keys) > 1 and "哪" in part)
                elif allow and keys:
                    mode = "allow"
            choice = choice or "或者" in part or (mode == "allow" and "还是" in part)
            yield _Clause(part, mode, keys, choice, scope)


def _like_questions(text):
    if "还是" in text or _PREFERENCE_WORD.search(text):
        yield from (part for part in _clauses(text) if part.mode == "like")


def is_question(text):
    return any(_like_questions(text))


def question_targets(text):
    """只用于比较两条消息问的是否是同一场合下的同一动作。"""
    return {("daily" if part.scope == "all" else part.scope, key)
            for part in _like_questions(text) for key in part.keys}


def _has_daily_errand(parts, skip_idx):
    return any(_DAILY_ERRAND_NEXT.search(p) for j, p in enumerate(parts) if j != skip_idx)


def _clause_private_action(part):
    keys = actions(part)
    if not keys:
        return False
    if _LIKE.search(part) or _ASK_FIRST.search(part) or _RETELL.search(part):
        return True
    if _refused_keys(part, keys, False):
        return True
    return bool(
        re.search(r"偏好|拒绝过", part)
        or re.search(
            r"想让我|你(?:只想|说过|希望|只要|习惯|想要|允许|不让|之前说|更想)|"
            r"你.{0,8}(?:才想|才肯|才让|只想要)|你说.{0,6}可以|记得.{0,8}时",
            part,
        )
    )


def private(text):
    """对整篇发送内容或召回材料判定。不要按是否由偏好触发来判断。"""
    text = re.sub(r"\s+", "", text or "")
    parts = [p for p in _CUT.split(ix.join_phase(text)) if p]
    if any(ix.private(part) for part in parts):
        return True
    if _PREF_TOPIC.search(text) or re.search(
            r"高亲密|(?<![A-Za-z])[Xx][Pp](?![A-Za-z])|(?:兴趣|进度|反馈|学习|联系意愿).{0,5}\d+点|"
            r"/心(?:我的|删除|更正|修改|主动偏好|她的偏好)|暂停主动|不愿意继续|"
            r"撤回同意|你说过的限制|先问过你|先征求你的同意|只喜欢.{0,10}这样|你喜欢我这样", text):
        return True
    # 转述普通行程不涉及偏好。保护实际约定、喜好与限制，混合消息仍整条处理。
    if _RETELL.search(text) and re.search(r"喜欢|偏爱|习惯|只接受|不能碰|要先问|不愿意|不允许|拒绝过", text):
        return True
    if _CONFIRM.search(text) or is_question(text):
        return True
    for i, part in enumerate(parts):
        if _HALT.fullmatch(part):
            if _SOFT_HALT_ONLY.fullmatch(part) and _has_daily_errand(parts, i):
                continue
            return True
        if _clause_private_action(part):
            return True
    return False


def _ts(now):
    return now.timestamp() if isinstance(now, datetime) else float(now)


def _duration(text, now, tz):
    dt = now if isinstance(now, datetime) else datetime.fromtimestamp(now, timezone.utc).astimezone(tz)
    match = re.search(r"([0-9]{1,4}|半|[一二两三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])(?:个)?(分钟|小时|天|周)", text)
    if match:
        n = match[1].replace("两", "二")
        digits = "零一二三四五六七八九"
        if "十" in n:
            tens, units = n.split("十")
            number = 10 * digits.index(tens or "一") + digits.index(units or "零")
        else:
            number = 0.5 if n == "半" else int(n) if n.isdigit() else digits.index(n)
        return _ts(now) + number * {"分钟": 60, "小时": 3600, "天": 86400, "周": 604800}[match[2]]
    clock = re.search(r"(晚上|下午|明早|上午|明天)?(\d{1,2})(?:点|[:：])(?:(半)|(\d{1,2})分?)?(?:之|以)?前", text)
    if clock:
        hour = int(clock[2])
        if clock[1] in ("晚上", "下午") and hour < 12:
            hour += 12
        minute = 30 if clock[3] else int(clock[4] or "0")
        if hour < 24 and minute < 60:
            until = dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if clock[1] in ("明早", "明天") or until <= dt:
                until += timedelta(days=1)
            return until.timestamp()
    if re.search(r"今晚|今夜|今天晚上|今儿晚上", text):
        # 当夜的陪伴可能跨日，用当地中午作界，不跟随作息浮动。
        return (dt + timedelta(days=int(dt.hour >= 6))).replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    if re.search(r"今天|今日|今儿|明天再|到明天", text):
        return (dt + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return 0


def _applies(rule, contexts, now):
    if rule["until"] and rule["until"] <= _ts(now):
        return False
    if rule["kind"] == "only":
        return rule["scope"] not in contexts
    return rule["scope"] == "all" or rule["scope"] in contexts


def has_limits(person, contexts, now):
    ctx = _contexts(contexts)
    return any(_applies(r, ctx, now) for r in person.get("limits", []))


def blocked(person, key, contexts, now, *, asking=False):
    ctx = _contexts(contexts)
    once = person.get("pref_once", {})
    for rule in person.get("limits", []):
        scope = rule["scope"]
        if not _applies(rule, ctx, now):
            continue
        act = rule["action"]
        if act != key and act != "*" and not (act == "hug" and key in ("front_hug", "back_hug")):
            continue
        if rule["kind"] in ("ask", "pause", "unclear"):
            # 允许先问的要求只跳过这一条，仍要核对重叠的长期、限时和场合限制。
            if asking or (once.get("key") == key and once.get("until", 0) >= _ts(now)
                          and (scope == "all" or once.get("scope") == scope)):
                continue
        return True
    return False


def _boundary_keys(clause, adult, *, limit=False):
    """只对明确说出的地点和方式设限，避免把特定搭配的拒绝扩大到所有场合。"""
    specific = ix.boundary_terms(clause, adult, limit=limit)
    keys = specific + actions(ix.replace_terms(clause, specific))
    high = adult or re.search(r'亲密|床上|事前|事后|前戏', clause)
    if limit and not high and ix.unrelated(clause):
        # 「工作不要加快节奏」「不要在窗边看书」不应给亲密节奏或地点加限制。
        return [k for k in keys if k != "pace"]
    places = ix.settings(clause) if high or limit else []
    if not places:
        return keys
    if not keys:
        return ['x_at_' + p for p in places]
    return [f'at:{p}:{k}' if k in ix.ENTRIES or k in LABELS else k for p in places for k in keys]


def _boundary_label(key):
    place, action = ix.setting_parts(key)
    if place:
        label = LABELS.get(action) or ix.limit_label(action)
        return '在' + place + label if label else ''
    return ix.limit_label(key)


def conflicts(person, text, contexts, now, *, proactive=False):
    if not person.get("limits") and not person.get("pref_quiet"):
        return False
    ctx = _contexts(contexts)
    ctx.extend(s for s in scenes(text) if s != "daily" and s not in ctx)
    for part in _clauses(text, 'adult' in ctx):
        clause = part.text
        if part.mode == "like":
            scope = ctx[0] if part.scope == "all" else part.scope
            if any(_quiet(person, key, scope) for key in part.keys):
                return True
        # 已经发生的动作不能靠后接问号放行。主动私信也不能拿喜好试探暂停中的动作。
        asking = part.mode == "allow" or (part.mode == "like" and not proactive)
        # 单独核对具体方式，不能因普通词表先匹配到「吻」而漏掉「深吻」等限制。
        for key in _boundary_keys(clause, 'adult' in ctx, limit=True):
            if key in LABELS:
                continue
            request = asking and not re.search(r'已经|了|正在', clause)
            if not any(blocked(person, k, ctx, now, asking=request) for k in (key, *ix.parents(key))):
                continue
            if re.search(r'^(?:我|以后|我们|那|暂时)*(?:不会|不再|先不|不要|不打算|没有)', clause):
                continue
            return True
        for match in _WORD.finditer(clause):
            key = match.lastgroup
            request = asking and not re.search(r"已经|[住起了进]|正在", clause)
            if not blocked(person, key, ctx, now, asking=request):
                continue
            # 「能不能牵手」里的「不能」不是承诺不牵手。
            if key in part.keys:
                return True
            head = clause[:match.start()]
            if re.search(r"(?:不会|不再|不敢|没有|不去|不做|(?<!特)别|不想|停下|松开|"
                         r"放开|先不|不能|不可以|不要|不让)(?:再|去|主动|随便|从|突然|轻轻|直接|继续|一把|你|我|着)*$", head):
                continue
            return True
    return False


def clear_pending(person):
    person.pop("pref_once", None)
    person.pop("pref_question", None)


def _limit(person, key, scope, kind, until=0):
    limits = person.setdefault("limits", [])
    for rule in limits:
        if (rule["action"], rule["scope"], rule["kind"]) == (key, scope, kind):
            rule["until"] = max(rule["until"], until)
            return False
    limits.append({"action": key, "scope": scope, "kind": kind, "until": until})
    return True


def _can_restore(clause, scope, keys):
    if not _PERMANENT.search(clause):
        return False
    # “以后睡前可以抱我”和“我同意你以后抱我”都可恢复，仅凭出现“同意”二字不够。
    if scope in _CONTEXT:
        clause = re.sub(_CONTEXT[scope], "", clause, count=1)
    if re.search(r"不|没|未|才|你同意|你允许", clause):
        return False
    return bool(_RESTORE_GRANT.fullmatch(_WORD.sub("动作", ix.replace_terms(clause, keys))))


def _restore(person, key, scope):
    # “以后可以抱”不能扩大到“可以从背后抱”，也不撤销另一场景的限制。
    limits = person.get("limits", [])
    old_len = len(limits)
    limits[:] = [r for r in limits if not (r["action"] == key and r["scope"] == scope
                                           and r["kind"] not in ("time", "only"))]
    return old_len != len(limits)


def _quiet(person, key, scene):
    return person.get("pref_quiet", {}).get(key, {}).get(scene) == "asked"


def _new_clue(person, key, scene):
    if _quiet(person, key, scene):
        person["pref_quiet"][key][scene] = "clue"


def _entry(person, key):
    return person.setdefault("prefs", {}).setdefault(key, {"known": [], "points": {}, "fresh": {}})


def _known(person, key, scope):
    known = _entry(person, key)["known"]
    if scope not in known:
        known.append(scope)


def learn(person, key, scene, delta):
    """只接收当前动作的加分差额。通用用独立计数，删通用不清各场景进度。"""
    if key not in LABELS or scene not in SCENES or delta not in (1, 2):
        return
    if any(r["action"] == key and r["kind"] == "only" and r["scope"] != scene
           for r in person.get("limits", [])):
        return
    mem = _entry(person, key)
    _new_clue(person, key, scene)
    points, fresh = mem["points"], mem["fresh"]
    points[scene] = min(6, points.get(scene, 0) + delta)
    fresh[scene] = min(6, fresh.get(scene, 0) + delta)
    if points[scene] >= 6:
        _known(person, key, scene)
    if sum(fresh.values()) >= 6 and sum(n >= 2 for n in fresh.values()) >= 2:
        _known(person, key, "all")


def likes(person, contexts):
    """按场景优先排序。是否允许做这个动作仍需独立检查。"""
    scene = _contexts(contexts)[0]
    keys = []
    for scope in (scene, "all"):
        for key, mem in person.get("prefs", {}).items():
            if key in LABELS and key not in keys and scope in mem["known"]:
                keys.append(key)
    return keys


def _records(person, include_learning=True):
    records = []
    for scope in ("all", *SCENES):
        for key, mem in person.get("prefs", {}).items():
            if key not in LABELS:
                continue
            if scope in mem["known"]:
                records.append((key, scope, True))
            elif include_learning and mem["points"].get(scope, 0):
                records.append((key, scope, False))
    return sorted(records, key=lambda row: not row[2])


def _label(key, scope):
    return SCENES.get(scope, "通用") + " · " + LABELS[key]


def _delete(person, key, scope):
    mem = person.get("prefs", {}).get(key)
    if not mem:
        return False
    if scope not in mem["known"] and not mem["points"].get(scope, 0):
        return False
    if scope in mem["known"]:
        mem["known"].remove(scope)
    if scope == "all":
        mem["fresh"].clear()
    else:
        mem["points"].pop(scope, None)
        mem["fresh"].pop(scope, None)
    if not mem["known"] and not mem["points"]:
        del person["prefs"][key]
    person.get("pref_quiet", {}).get(key, {}).pop(scope, None)
    clear_pending(person)
    return True


_LIMIT_KIND_LABELS = {
    "pause": "临时暂停",
    "time": "限时暂停",
    "long": "长期拒绝",
    "dislike": "明确反感",
    "ask": "先问再做",
    "only": "仅限此场合",
    "unclear": "待确认暂停",
}


def _active_limits(person, now=None):
    now_ts = _ts(now) if now is not None else time.time()
    result = []
    for idx, rule in enumerate(person.get("limits", [])):
        if not isinstance(rule, dict):
            continue
        until = rule.get("until") or 0
        if until and until <= now_ts:
            continue
        result.append((idx, rule))
    return result


def _limit_line(rule):
    key = rule.get("action", "")
    scope = rule.get("scope", "all")
    kind = rule.get("kind", "pause")
    action_label = LABELS.get(key) or _boundary_label(key) or ("全部互动" if key == "*" else key)
    scope_label = SCENES.get(scope, "通用")
    kind_label = _LIMIT_KIND_LABELS.get(kind, "限制")
    return f"{scope_label} · {action_label}（{kind_label}）"


def command(person, args, enabled=True, now=None):
    """调用方已验证是本人私聊，并负责保存成功后再发送结果。"""
    records = _records(person)
    active_limits = _active_limits(person, now=now)
    title = "你的喜好" + ("" if enabled else "（目前暂停学习和使用）")
    usage = "可用 /心 我的喜好 删除 2 或 /心 我的喜好 修改 2 睡前牵手。"
    limit_usage = "可用 /心 我的喜好 删除限制 1 或 /心 我的喜好 清空限制。"
    args = args.strip()
    if args in ("", "查看", "列表"):
        if not records and not active_limits:
            return title + "\n还没有记录。"
        sections = [title]
        if records:
            sections.extend(
                f"{i}. {_label(key, scope)}" + ("" if known else "（还拿不准）")
                for i, (key, scope, known) in enumerate(records, 1)
            )
            sections.append(usage)
        else:
            sections.append("还没有喜好记录。")
        if active_limits:
            sections.append("")
            sections.append("当前生效的限制")
            sections.extend(
                f"{i}. {_limit_line(rule)}"
                for i, (_, rule) in enumerate(active_limits, 1)
            )
            sections.append(limit_usage)
        return "\n".join(sections)
    if args in ("清空限制", "清除限制", "解除全部限制"):
        if not active_limits:
            return "目前没有生效的限制。"
        person["limits"] = []
        clear_pending(person)
        return "已清空这颗心里你的所有限制记录。"
    if args.startswith(("删除限制", "解除限制", "取消限制")):
        limit_match = re.fullmatch(r"(?:删除|解除|取消)限制\s*([1-9]\d{0,4})", args)
        if not limit_match or int(limit_match[1]) > len(active_limits):
            return "没找到对应的限制记录。" + limit_usage
        orig_idx, removed = active_limits[int(limit_match[1]) - 1]
        person.get("limits", []).pop(orig_idx)
        clear_pending(person)
        return f"已解除这颗心里你的限制「{_limit_line(removed)}」。"
    match = re.fullmatch(r"(删除|修改|更正|纠正)\s*([1-9]\d{0,4})\s*(.*)", args)
    if not match or int(match[2]) > len(records):
        return "没找到对应的喜好记录。" + usage
    key, scope, _ = records[int(match[2]) - 1]
    label = _label(key, scope)
    if match[1] == "删除":
        if match[3]:
            return "删除喜好只需要一个编号。" + usage
        _delete(person, key, scope)
        return f"已删除这颗心里你的喜好「{label}」。你说过的限制仍然有效。"
    body = match[3]
    targets = actions(body)
    new_scope = _scope(body)
    if (len(targets) > 1 or _NO.search(body) or not body
            or (not targets and new_scope == "all" and body not in ("通用", "平时"))):
        return "请写清你想改成哪一项喜好。" + usage
    new_key = targets[0] if targets else key
    if new_scope == "all" and not re.search(r"通用|平时", body):
        new_scope = scope
    if (new_key, new_scope) != (key, scope):
        _delete(person, key, scope)
    _known(person, new_key, new_scope)
    return "已修改这颗心里你的喜好为「" + _label(new_key, new_scope) + "」。你说过的限制仍然有效。"


def _remember_direct(person, key, scope, only):
    if only and scope != "all":
        # 明确纠正适用范围，且“只在……”属于边界，删除喜好也不自动解除。
        person.get("prefs", {}).pop(key, None)
        limits = person.get("limits", [])
        limits[:] = [r for r in limits if not (r["action"] == key and r["kind"] == "only")]
        _limit(person, key, scope, "only")
    _known(person, key, scope)


def _declaration(clause):
    """明确说长期希望她怎样对待自己。排除这一次、对别人的行为和反方向。"""
    if not _LIKE.search(clause) or re.search(
        r"今晚|今天|这次|现在|此刻|刚才|刚刚|一下就好|这一下|这一回|吗|么|你喜欢我|你更喜欢|"
        r"其他人|别人|[你他她]家|不太喜欢|不怎么喜欢|不算喜欢", clause
    ):
        return False
    if re.search(r"(?:喜欢|偏爱)这样", clause) and not re.search(r"平时|一直|每次|以后|只在", clause):
        return False
    return bool(re.search(r"我.{0,10}(?:喜欢|偏爱|习惯|希望)|(?:喜欢|偏爱)(?:你|被)|只喜欢|更喜欢", clause))


def _answer(person, pending, text, enabled, now):
    if not pending or pending["until"] < _ts(now) or _EXAMPLE.search(text) or "?" in text or "？" in text:
        return False
    keys = pending["keys"]
    scope = pending["scope"]
    if pending["mode"] == "allow":
        # 仅当运行层核对了完整的同一项组合，才用这次实际询问的组合键。
        key = pending.get("proposal", {}).get("key") or (keys[0] if len(keys) == 1 else "")
        if key and not pending.get("choice") and _YES.fullmatch(text) and "喜欢" not in text:
            person["pref_once"] = {"key": key, "scope": scope, "until": _ts(now) + 300}
            return True
    elif enabled:
        if re.search(r"平时|从来|一直|只喜欢|以后|每次", text):
            return False
        if pending["choice"]:
            chosen = [key for key in keys if key in actions(text)]
            if len(chosen) != 1 or not re.search(r"喜欢|选|更想|想要", text) and len(text) > 6:
                return False
        elif _YES.fullmatch(text):
            chosen = keys
        else:
            return False
        for key in chosen:
            _known(person, key, scope)
        return True
    return False


def _references(person, pending, now):
    """指代只对应当次互动或尚有效的问题，不从旧喜好、外部摘要或其他人的记录猜测。"""
    if pending and pending["until"] >= _ts(now):
        refs = pending["keys"]
    else:
        refs = [a.get("action") for a in person.get("pending", {}).get("actions", [])
                if not a.get("closed") and 0 <= _ts(now) - a.get("at", 0) <= 1800]
    return list(dict.fromkeys(k for k in refs if k in LABELS or ix.limit_label(k)))


_ACTION_BLOCK = re.compile(r"（[^（）]*）|\([^()]*\)|\*[^*]*\*")


def _merge_action_blocks(text):
    """动作描写里的逗号不能把括号劈成两半，否则后半句的动作词会和台词里的「别」凑成拒绝。

    括号里本身就是独立叫停（如「（不舒服）」）时保持原样，仍由后面的叫停规则处理。"""
    def merge(match):
        block = match[0]
        pieces = [p for p in _CUT.split(block[1:-1]) if p]
        if len(pieces) < 2 or any(_HALT.fullmatch(p) for p in pieces):
            return block
        return block[0] + "".join(pieces) + block[-1]
    return _ACTION_BLOCK.sub(merge, text)


def _key_spans(clause, key):
    if key in _VERB_RES:
        return [m.span() for m in _VERB_RES[key].finditer(clause)]
    place, action = ix.setting_parts(key)
    if place:
        spans = []
        if place in ix._SETTINGS:
            spans.extend(m.span() for m in re.finditer(ix._SETTINGS[place], clause))
        if action:
            spans.extend(_key_spans(clause, action))
        return spans
    if ix.variant_entry(key):
        _, tool, move, site = key.split(":")
        spans = []
        for part in (ix._TOOLS[tool], ix._MOVES[move], ix._SITES[site]):
            spans.extend(m.span() for m in re.finditer(part, clause))
        return spans
    if key.startswith("x_at_") and key[5:] in ix._SETTINGS:
        return [m.span() for m in re.finditer(ix._SETTINGS[key[5:]], clause)]
    if key.startswith("x_tool_") and key[7:] in ix._TOOLS:
        return [m.span() for m in re.finditer(ix._TOOLS[key[7:]], clause)]
    spans = []
    for rules in (ix._ACTIONS, ix._LIMITS):
        pat = rules.get(key)
        if pat is not None:
            spans.extend(m.span() for m in pat.finditer(clause))
    return spans


def _neg_governs_span(clause, m, k_start, k_end):
    """判断否定词是否真正修饰目标动作，避免跨谓语/已完成动作误绑。"""
    neg = m.group(0)
    if m.end() <= k_start:
        between = clause[m.end():k_start]
        if neg in ("暂停", "停止"):
            return bool(_PAUSE_DIRECT_BRIDGE.fullmatch(between))
        if len(between) > 18:
            return False
        if _OTHER_NEG_TARGET.search(between) or _CLAUSE_SHIFT.search(between):
            return False
        return True
    if m.start() >= k_end:
        if neg == "别":
            return False
        mid = clause[k_end:m.start()]
        tail = clause[m.end():]
        if len(mid) > 12 or not _POST_NEG_TAIL.fullmatch(tail):
            return False
        if _COMPLETED_MID.search(mid):
            return False
        return True
    return True


def _refused_keys(clause, keys, ask):
    if not keys:
        return []
    if ask:
        return list(keys)
    negs = list(_NO.finditer(clause))
    if not negs:
        return []
    matched = []
    for key in keys:
        spans = _key_spans(clause, key)
        if not spans:
            matched.append(key)
            continue
        if any(_neg_governs_span(clause, m, s, e) for m in negs for s, e in spans):
            matched.append(key)
    return matched


def _unscoped_halt(clause, refuse, parts, idx, adult):
    """无具体动作词时的叫停判定：保留真实叫停与对人接触拒绝，排除日常物件/事务否定。"""
    if _HALT.fullmatch(clause):
        if not adult and _SOFT_HALT_ONLY.fullmatch(clause) and _has_daily_errand(parts, idx):
            return False
        return True
    if not refuse:
        return False
    if _DAILY_STOP_OBJ.search(clause) and not re.search(r"(?:碰|触碰?|摸|敲|靠近|拥抱?|亲).{0,2}我", clause):
        return False
    return bool(_EXPLICIT_NO_HALT.search(clause))


def is_halt(text):
    """任务材料里仍识别独立叫停，不能从原文里的拒绝措辞推断本人的长期反感。"""
    return bool(_HALT.fullmatch(text))


def receive(person, text, contexts, now, enabled=True, tz=None, *, group=False):
    """限制优先。enabled 只控制本人喜好读写，不影响拒绝与明确恢复。"""
    result = {"stop": False, "refused": [], "disliked": [], "changed": False, "reply": ""}
    text = re.sub(r"[^\S\n]+", "", text or "").strip("。.！!，,~～\n")
    enabled = enabled and not group
    pending = None
    if not group:
        pending = person.pop("pref_question", None)
        person.pop("pref_once", None)
    if not text:
        return result
    ctx = _contexts(contexts)
    joined = _merge_action_blocks(ix.join_phase(text))
    parts = [c for c in _CUT.split(joined) if c]
    positive = []
    example = _EXAMPLE.search(text)
    for i, raw in enumerate(parts):
        # 动作块是鱼主主动做的事，不把它当作对她行为的拒绝对象。
        # 独立的叫停和不适优先，即使同一句还包含其他动作。
        clause = re.sub(r"^(?:（[^（）]*）|\([^()]*\)|\*[^*]*\*)", "", raw)
        if not clause:
            clause = raw.strip("（）()*")
        if _EXAMPLE.search(clause) or _WRONG_TARGET.search(clause):
            continue
        if (clause != raw and clause in ("别这样", "你别这样") and i + 1 < len(parts)
                and re.fullmatch(r"我(?:会)?忍不住了?", parts[i + 1])):
            continue
        limit = bool(_NO.search(clause) or _ASK_FIRST.search(clause) or
                     (_PERMANENT.search(clause) and re.search(r"可以|同意|允许|恢复", clause)))
        keys = _boundary_keys(clause, 'adult' in ctx, limit=limit)
        scope = _scope(clause)
        if (scope == "all" and i > 0 and not actions(parts[i - 1])
                and re.search(r"时|时候|睡前|临睡前|难过|和好后|撒娇", parts[i - 1])):
            scope = _scope(parts[i - 1])
        if not keys and not group and re.search(r"只喜欢.{0,8}这样|只在.{0,8}喜欢这样", clause):
            refs = _references(person, pending, now)
            if len(refs) == 1:
                keys = refs
        if example and not _HALT.fullmatch(clause) and not (
                _NO.search(clause) and re.search(r"(?:但是|但|不过|其实|现在|。|！|!|；|;|\n)" + re.escape(raw), joined)):
            continue
        if _DELETE.search(clause) and (keys or _DELETE_SCOPE.search(clause)):
            if not enabled:
                continue
            found = False
            for key in keys:
                found |= _delete(person, key, scope)
            result["changed"] |= found
            result["reply"] = ("已删除这颗心中对应的喜好。其他喜好和限制保留。" if found
                               else "没有找到对应的喜好。可以用 /心 我的喜好 查看和指定编号删除。")
            continue
        if _CONFIRM.search(clause):
            if not enabled:
                continue
            rows = [_label(k, s) for k, s, _ in _records(person, include_learning=False)]
            result["reply"] = "这颗心记住的喜好有" + "、".join(rows) + "。" if rows else "这颗心还没有记住你明确的喜好。"
            continue
        if not group and keys and re.match(r"^(?:我说的是|我指的是|我的意思是|我刚才说的是)", clause):
            uncertain = [r for r in person.get("limits", []) if r["kind"] == "unclear"]
            if any(r["action"] in keys for r in uncertain):
                person["limits"] = [r for r in person["limits"] if r["kind"] != "unclear"]
                for rule in uncertain:
                    key = rule["action"]
                    if key in keys:
                        _limit(person, key, rule["scope"], "pause", _ts(now) + _PAUSE_TTL)
                        result["refused"].append(key)
                continue
        ask = bool(_ASK_FIRST.search(clause) and keys)
        if re.search(r"要不要|别停|不要停|没有说不|不是不|并不讨厌|不是讨厌|不反感|不拒绝|别误会|别以为|"
                     r"不喜欢吗|(?:别|不要|不准|不许|不能)再?(?:这样|那样)(?:想|说|看|哭|自责|伤心|难过|熬夜|逼自己)|"
                     r"(?:别|不要|不准|不许)再?说(?:这样|那样|这种|那种|这|那)的?话", clause):
            continue
        refuse = _NO.search(clause)
        inferred_refs = False
        if (refuse and not keys and not group and re.search(r"这样|那样|这个|这种|那种|^(?:不要|不愿意)$", clause)):
            refs = _references(person, pending, now)
            # 无法判清时先一起搁置，既不认定长期反感也不引导她换个方式重试。
            if len(refs) > 1:
                for ref in refs:
                    _limit(person, ref, scope, "unclear")
                result["refused"].append("*")
                continue
            elif refs:
                keys = refs
                inferred_refs = True
        if not keys and _unscoped_halt(clause, refuse, parts, i, "adult" in ctx):
            result["refused"].append("*")
            continue
        if keys and (refuse or ask):
            targets = keys if inferred_refs else _refused_keys(clause, keys, ask)
            if targets:
                end = _duration(clause, now, tz)
                dislike = bool(_AVERSION.search(clause) and not end and not re.search(r"这次|现在|暂时|刚才|当下", clause))
                kind = ("ask" if ask else "time" if end else "dislike" if dislike else
                        "long" if _PERMANENT.search(clause) else "pause")
                if kind == "pause" and not end:
                    end = _ts(now) + _PAUSE_TTL
                for key in targets:
                    if _limit(person, key, scope, kind, end) and kind == "dislike":
                        result["disliked"].append(key)
                    result["refused"].append(key)
                continue
        if keys and not refuse:
            positive.append((clause, keys, scope))
    if result["refused"]:
        result["refused"] = list(dict.fromkeys(result["refused"]))
        result["changed"] = result["stop"] = True
        clear_pending(person)
    elif _answer(person, pending, text, enabled, now):
        if pending.get("proposal") and person.get("pref_once"):
            result["proposal"] = pending["proposal"]
        result["changed"] = True
        return result
    if group or re.search(r"[?？]", text):
        return result
    uncertain = _UNCERTAIN.search(text) or _ASK_FIRST.search(text)
    for clause, keys, scope in positive:
        restore = not uncertain and _can_restore(clause, scope, keys)
        for key in keys:
            if key in result["refused"] or "*" in result["refused"]:
                continue
            if restore:
                result["changed"] |= _restore(person, key, scope)
            elif (not uncertain and not result["stop"] and len(keys) == 1 and not _LIKE.search(clause)
                  and re.search(r"^(?:现在|这次|你|来|请|可以|我想让你|我想要)*(?:抱|牵|搂|亲|摸|哄|陪|吻|拍|从背后抱|从正面抱).{0,5}?我", clause)):
                if blocked(person, key, ctx, now):
                    person["pref_once"] = {"key": key, "scope": scope, "until": _ts(now) + 300}
            # 她的具体高亲密方式不进入本人的通用喜好，更不能从中推断许可。
            if key not in LABELS:
                continue
            if enabled and _declaration(clause):
                _remember_direct(person, key, scope, "只" in clause)
                result["changed"] = True
                result["reply"] = "已按你说的范围记住这项喜好。之前说过的限制继续有效。"
            elif enabled and re.search(r"我.{0,5}(?:握住|回握|回抱|牵起|靠近|依偎|抱住)", clause):
                _new_clue(person, key, ctx[0])
    return result


def invitation_keys(part, adult):
    """询问和实际行动分开识别。邀请对方主导时，提出邀请的一方让出主导权。"""
    if adult and re.search(r'你(?:愿不愿意|愿意|想不想|要不要|想|可以|能不能)?来主导|'
                           r'你(?:愿意|想|可以|要不要)主导|(?:由|让)你(?:来)?主导', part):
        return ['x_yield']
    keys = _boundary_keys(part, adult)
    if any(k not in LABELS for k in keys) and re.search(r'哪里|在哪|买|购物|清洗|多少钱|什么牌子|收纳|放哪', part):
        return []
    return keys


def after_reply(person, text, contexts, now, enabled=True):
    """只在已确认有效回复、真正发送的私信上调用。一次性许可只对当前回复有效。"""
    clear_pending(person)
    ctx = _contexts(contexts)
    adult = "adult" in ctx
    questions = [part for part in _clauses(text, adult) if part.mode]
    for part in questions:
        like = part.mode == "like"
        if not part.keys or (like and not enabled):
            continue
        if (like or not adult) and any(k not in LABELS for k in part.keys):
            continue
        scene = ctx[0] if part.scope == "all" else part.scope
        if like:
            for key in part.keys:
                person.setdefault("pref_quiet", {}).setdefault(key, {})[scene] = "asked"
        # 多道问题也要防止重复追问，但一句「好」无法确定在回答哪一道。
        if len(questions) == 1:
            person["pref_question"] = {
                "mode": part.mode, "keys": part.keys, "scope": scene,
                "choice": part.choice, "until": _ts(now) + 1800,
            }


def hints(person, contexts, now, enabled=True, ask=True):
    """私人提示，仅用于当前账号。关闭学习时仍明确边界，不带任何喜好、分数或原话。"""
    ctx = _contexts(contexts)
    scene = ctx[0]
    lines = []
    for rule in person.get("limits", []):
        key = rule["action"]
        label = LABELS.get(key) or (_boundary_label(key) if scene == 'adult' else '')
        if not label or not _applies(rule, ctx, now):
            continue
        if not blocked(person, key, ctx, now):
            lines.append(f"{label}仅获准这一次，不代表今后同意。")
        elif rule["kind"] == "unclear" and ask:
            lines.append(f"先暂停{label}。之前拒绝的具体方式不明，等合适时先问清楚。")
        elif rule["kind"] in ("ask", "pause") and ask:
            lines.append(f"先不要{label}。以后有自然机会可以询问，等对方明确答应才能做。")
        else:
            lines.append(f"不要{label}，也不要追问或劝说。")
    if not enabled:
        return "\n".join(dict.fromkeys(lines))
    preferred = [k for k in likes(person, ctx) if not blocked(person, k, ctx, now)]
    if preferred:
        specific = [LABELS[k] for k in preferred if scene in person["prefs"][k]["known"]]
        other = [LABELS[k] for k in preferred if scene not in person["prefs"][k]["known"]]
        if specific:
            lines.append(f"对方在{SCENES[scene]}时更喜欢" + "、".join(specific) + "。")
        if other:
            lines.append("对方平时喜欢" + "、".join(other) + "。")
        lines.append("按双方情绪自然选择，优先照顾当前场合，不必全做，喜好不代表同意。")
    if ask:
        for key in LABELS:
            mem = person.get("prefs", {}).get(key, {})
            clue = person.get("pref_quiet", {}).get(key, {}).get(scene) == "clue"
            if (not {"all", scene}.intersection(mem.get("known", [])) and (clue or mem.get("points", {}).get(scene, 0))
                    and not _quiet(person, key, scene) and not blocked(person, key, ctx, now)):
                lines.append(f"还拿不准对方在{SCENES[scene]}时是否喜欢{LABELS[key]}。"
                             "有自然机会可顺便确认，不要反复询问或索要回应。")
                break
    return "\n".join(dict.fromkeys(lines))
