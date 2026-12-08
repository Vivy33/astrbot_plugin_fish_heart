"""高亲密阶段「敏感偏好 / 弱点」纯标准库模块。

设计要点：
1. 双类商店中性、男女中性人设通用的预置敏感偏好池（共 22 项，2,970 种组合）：
   - 触碰敏感点（12 项 `TACTILE_POOL`）：严格要求亲密触碰/吻/抚/蹭/轻咬/吹气语境，
     排除耳机、落枕、腰痛、肩酸、胸闷、腹痛、拍大腿、崴脚、戴手表、洗头、揉眼睛等日常非亲密表达；
   - 语气心理软肋（10 项 `VERBAL_POOL`）：覆盖纯聊天无动作块场景，并按各小类提供差异化反应侧重，
     同样接入调用方的 `match_filter(text, match)` 回调继承否定、问句、第三方与虚构转述过滤。
2. 状态懒初始化兼容 `STATE_VERSION = 4` 旧档，支持「人格自定义 > 全局自定义 >
   持久化自动抽定（2 触碰 + 2 语气）」三级优先级与 `read_only=True` 纯读隔离。
3. 场内动摇度 1→2→3 递进、15 分钟静默衰减与连 3 轮未命中回落、前端 Payload
   未摸清严格脱敏（固定 `"???"` 绝不泄露真实标签）。
4. 提示词统一用「你 / 他」基准口吻（由调用方单次 `_adapt_desire_partner` 适配，
   绝不预调代词替换，绝不塞固定台词或口癖）。
"""

from __future__ import annotations

import copy
import hashlib
import random
import re
from collections.abc import Mapping
from typing import Any, Callable

STATE_KEY = "desire_traits"

CATEGORY_TACTILE = "tactile"
CATEGORY_VERBAL = "verbal"
CATEGORY_BOTH = "both"

CATEGORY_CN: dict[str, str] = {
    CATEGORY_TACTILE: "触碰",
    CATEGORY_VERBAL: "语气",
}

AUTO_TACTILE_COUNT = 2
AUTO_VERBAL_COUNT = 2
MAX_CUSTOM_TRAITS = 4
SCENE_MAX_LEVEL = 3
SCENE_DECAY_SEC = 15 * 60.0
SCENE_MISS_DECAY_STREAK = 3

# 与 main.py 对齐的「亲」非亲密合成词排除（避免 亲戚/亲人/亲眼/亲手/亲自 等误触）
_KISS_QIN = r"亲(?![戚人眼手测自友密近妈爹爸哥姐弟妹口生故爱身切])"
_KISS_WEN = r"(?<!口)吻(?!合)"
_VERB_PART = r"(?:了一下|了一口|了亲|了吻|了摸|了揉|了捏|了抓|了搓|了|着|住|上|过|在|到|进|一下|一口)?"

# ---------------- 一、预置双类池 ----------------

TACTILE_POOL: tuple[dict[str, Any], ...] = (
    {
        "id": "t_ear",
        "label": "耳垂与耳根",
        "category": CATEGORY_TACTILE,
        "mild_cue": "耳根一下泛热、呼吸轻顿半拍",
        "scene_cue": "耳尖发烫、连声音都忍不住放轻，下意识偏头却又不愿真的躲开",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|深吻|"
            r"轻咬|咬住|咬了咬|轻啃|轻含|含住|轻舔|舔了舔|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉捏|轻捏|捏了捏|"
            r"轻蹭|蹭了蹭|蹭着|贴着|凑着|凑近|贴近|撩过|拂过|划过|滑过|擦过|掠过)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:耳垂|耳根|耳廓|耳尖|耳骨|耳朵(?!机|麦|光|环|钉|塞|屎|鸣|膜|洞|勺|背|熟|闻))|"
            r"(?:对着|朝|在|贴着|凑着|凑到|俯身到).{0,4}"
            r"(?:耳垂|耳根|耳边|耳畔|耳廓|耳朵)(?:旁|边|上)?(?:轻轻|轻|低声|缓缓|故意)?"
            r"(?:吹(?:了口|一口)?气|呵(?:了口|一口)?气|哈(?:了口|一口)?气|吐气|呼气)|"
            r"(?:呼吸|气息|热气|指尖|手指|唇|嘴唇).{0,4}"
            r"(?:洒|喷|落|拂|打|缠|滑|划|擦|停|贴|印)在.{0,3}"
            r"(?:耳垂|耳根|耳廓|耳尖|耳边|耳畔|耳朵(?!机|麦|光|环|钉|塞|屎|鸣|膜|洞|勺|背|熟|闻))|"
            r"(?:把|将).{0,3}(?:耳垂|耳根|耳尖|耳廓).{0,4}"
            r"(?:含住|轻咬|咬住|轻捏|捏住|揉红|轻揉|吻|亲|蹭)"
        ),
    },
    {
        "id": "t_neck",
        "label": "颈侧与锁骨",
        "category": CATEGORY_TACTILE,
        "mild_cue": "颈侧泛起细微热意、说话略微卡了半拍",
        "scene_cue": "气息明显一滞、浑身微微发软，连呼吸节奏都被他贴近的热度带乱",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|深吻|"
            r"轻咬|咬住|咬了咬|轻啃|轻含|轻舔|舔了舔|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|描摹|轻蹭|蹭了蹭|蹭着|"
            r"埋进|埋在|钻进|抵着|贴着|凑着|划过|滑过|擦过|拂过|掠过|停在|落在|游走在|流连在)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:(?<!后)颈侧|颈窝|脖颈|锁骨窝|锁骨|喉结|(?<!后)脖子(?!疼|痛|酸|僵|梗))|"
            r"(?:对着|朝|在|贴着|埋在).{0,4}(?:(?<!后)颈侧|颈窝|脖颈|锁骨|喉结|(?<!后)脖子).{0,4}"
            r"(?:吹(?:了口|一口)?气|呵(?:了口|一口)?气|哈气|吐气|呼气)|"
            r"(?:呼吸|气息|热气|嘴唇|唇瓣|唇|指尖|手指|掌心).{0,4}"
            r"(?:洒|喷|落|拂|游走|滑|划|擦|停|埋|印|贴)在.{0,3}"
            r"(?:(?<!后)颈侧|颈窝|脖颈|锁骨窝|锁骨|喉结|(?<!后)脖子(?!疼|痛|酸|僵|梗))|"
            r"(?:把|将)(?:脸|头|下巴|唇|嘴唇).{0,3}(?:埋进|埋在|贴在|抵在|搁在|靠在).{0,3}"
            r"(?:(?<!后)颈侧|颈窝|脖颈|锁骨|(?<!后)脖子)"
        ),
    },
    {
        "id": "t_waist",
        "label": "腰侧与后腰",
        "category": CATEGORY_TACTILE,
        "mild_cue": "腰侧一紧、整个人轻僵半拍",
        "scene_cue": "腰际一阵发软、力气泄了大半，只能不自觉往他怀里倾靠或抓紧他衣角",
        "pattern": re.compile(
            rf"(?:搂(?:着|住|紧|过)?|揽(?:着|住|紧|过)?|环(?:着|住|紧|过)?|圈(?:着|住|紧)?|"
            r"扣(?:着|住|紧)|按(?:着|住|在)|托(?:着|住)|贴(?:着|在|住)|覆(?:着|在)|"
            r"搭(?:着|在)|落(?:在|到)|滑(?:过|到|在|进)|划过|擦过|拂过|掠过|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉捏|轻捏|捏了捏|轻蹭|"
            rf"轻吻|{_KISS_WEN}|{_KISS_QIN}|轻咬|轻挠|挠了挠)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:腰侧|后腰|腰窝|细腰|腰际|腰间|腰肢|腰线|小蛮腰|"
            r"(?<![伸弯叉闪扭护瘦裤裙皮])腰(?![疼痛酸椎肌带围包斩板杆果子花]))|"
            r"(?:掐(?:着|住)|扶(?:着|住)|放(?:着|在))(?:你(?:的)?)"
            r"(?:腰侧|后腰|腰窝|细腰|腰际|腰间|腰(?![疼痛酸椎肌带围包斩板杆果子花]))|"
            r"(?:手|手掌|掌心|手指|指尖|手臂).{0,4}"
            r"(?:搭|放|落|贴|覆|按|滑|划|停|扣|绕|环|游走)(?:在|到|过|着|住)?.{0,3}"
            r"(?:腰侧|后腰|腰窝|细腰|腰际|腰间|(?<![伸弯叉闪扭护瘦裤裙皮])腰(?![疼痛酸椎肌带围包斩板杆果子花]))|"
            r"(?:把|将).{0,3}(?:腰侧|后腰|腰窝|细腰|(?<![伸弯叉闪扭护瘦裤裙皮])腰(?![疼痛酸椎肌带围包斩板杆果子花])).{0,4}"
            r"(?:搂紧|搂住|揽紧|揽住|环住|圈住|扣紧|扣住|掐住|按住|贴紧|轻揉|轻捏|轻抚)"
        ),
    },
    {
        "id": "t_wrist",
        "label": "手腕与指尖",
        "category": CATEGORY_TACTILE,
        "mild_cue": "指尖微蜷、心口轻跳了一下",
        "scene_cue": "被他牵制住脉搏与指尖的感觉让你格外在意，想挣又舍不得松手，心神很容易被他牵着走",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|"
            r"轻咬|咬住|咬了咬|轻含|含住|轻舔|舔了舔|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉捏|轻捏|捏了捏|"
            r"轻蹭|蹭了蹭|轻挠|挠了挠|勾(?:着|住|了勾)|缠(?:着|住)|"
            r"扣(?:着|住|紧)|攥(?:着|住|紧)|按(?:着|住)|握紧|握住|牵紧|"
            r"划过|滑过|擦过|拂过|掠过|描摹)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:手腕(?:内侧)?|腕间|腕骨|腕内侧|指尖|指节|指缝|指腹|"
            r"(?<![切伤划剪洗擦敲打掰])手指(?!甲|疼|痛|酸)|手背|掌心)|"
            r"(?:把|将).{0,3}(?:手腕(?:内侧)?|腕间|指尖|手指(?!甲)|手背|掌心).{0,5}"
            r"(?:扣住|扣紧|按住|按在|攥住|拉过来|贴在|含住|轻咬|轻吻|吻|亲|摩挲|轻蹭)|"
            r"(?:拇指|大拇指|指腹|指尖|唇|嘴唇).{0,4}"
            r"(?:摩挲|轻蹭|轻揉|轻按|轻刮|轻挠|擦过|滑过|划过|印在|落在|贴在).{0,3}"
            r"(?:手腕(?:内侧)?|腕间|腕骨|腕内侧|指尖|指节|掌心|手背)|"
            r"十指(?:相扣|紧扣|交缠)|指缝相扣|指尖(?:相触|轻触|相抵|交缠|勾着|缠着)"
        ),
    },
    {
        "id": "t_nape",
        "label": "后颈与发际",
        "category": CATEGORY_TACTILE,
        "mild_cue": "后颈泛起一阵细麻、语尾轻了一点",
        "scene_cue": "后颈发麻、整个人像被顺了毛般松懈下来，防备卸得极快，只剩乖顺贴近",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|"
            r"轻咬|咬住|咬了咬|轻舔|舔了舔|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉捏|轻捏|捏了捏|"
            r"轻蹭|蹭了蹭|贴着|抵着|扣(?:着|住|紧)|托(?:着|住)|按(?:着|住)|捧(?:着|住)|"
            r"滑过|划过|擦过|拂过|掠过|撩开|拨开|顺着)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:后颈|颈后|颈背|发际线|发际|耳后|颈项)|"
            r"(?:对着|朝|在|贴着).{0,4}(?:后颈|颈后|颈背|耳后|发际(?:线)?).{0,4}"
            r"(?:吹(?:了口|一口)?气|呵(?:了口|一口)?气|哈气|吐气|呼气)|"
            r"(?:呼吸|气息|热气|指尖|手指|手掌|掌心|唇|嘴唇).{0,4}"
            r"(?:洒|喷|落|拂|停|滑|划|擦|覆|贴|印|扣|按)在.{0,3}"
            r"(?:后颈|颈后|颈背|耳后|发际(?:线)?)|"
            r"(?:拨开|撩开|拂开).{0,5}(?:碎发|长发|头发|发丝).{0,6}"
            r"(?:吻|亲|轻咬|咬|轻抚|摩挲|吹气|呵气|贴|蹭)|"
            r"(?:手指|指尖)(?:穿过|插进|埋进|顺着).{0,3}(?:你(?:的)?|后颈(?:的)?)?(?:发丝|发间|发根|后颈)|"
            r"(?:把|将).{0,3}(?:后颈|颈后|发际(?:线)?|耳后).{0,4}"
            r"(?:扣住|按住|托住|轻揉|轻捏|吻|亲|轻抚)"
        ),
    },
    {
        "id": "t_face",
        "label": "眉眼与唇角",
        "category": CATEGORY_TACTILE,
        "mild_cue": "睫毛轻颤、耳根微热、眼神略微闪躲",
        "scene_cue": "太近的距离让你眼神发晃、唇齿微滞，想说话却很容易被他贴近的动作打断",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|深吻|轻啄|封住|堵住|"
            r"轻咬|咬住|咬了咬|轻含|轻舔|舔了舔|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|描摹|轻蹭|蹭了蹭|"
            r"轻拂|拂过|划过|滑过|擦过|掠过|抵着|贴着|印在|落在)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:眉眼|眉心|眉骨|眉梢|眼角|眼尾|眼睑|睫毛|鼻尖|"
            r"唇角|嘴角(?!起泡|上火|溃|裂|干)|唇瓣|唇边|下唇|上唇|双唇|嘴唇|"
            r"(?<![涂擦补抹润])唇(?![膏釉彩泥炎裂亡枪]))|"
            r"(?:指尖|指腹|拇指|手指|唇|嘴唇).{0,4}"
            r"(?:轻擦|轻蹭|摩挲|拂过|滑过|划过|轻触|轻点|描摹|轻按|轻揉|停在|落在|贴在|印在).{0,3}"
            r"(?:眉眼|眉心|眉骨|眉梢|眼角|眼尾|眼睑|睫毛|鼻尖|"
            r"唇角|嘴角(?!起泡|上火|溃|裂|干)|唇瓣|唇边|下唇|双唇|嘴唇|"
            r"(?<![涂擦补抹润])唇(?![膏釉彩泥炎裂亡枪]))|"
            r"(?:把|将).{0,3}(?:嘴唇|双唇|唇瓣|下唇|唇角|眉心|眼角).{0,4}"
            r"(?:吻住|封住|含住|轻咬|咬住|蹭|摩挲)"
        ),
    },
    {
        "id": "t_shoulder",
        "label": "肩胛与脊背",
        "category": CATEGORY_TACTILE,
        "mild_cue": "肩背轻颤半拍、话音微微收紧",
        "scene_cue": "顺着肩胛与脊背落下的触感让你后背发酥发软，忍不住轻轻弓起身子往他那边靠",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|深吻|"
            r"轻咬|咬住|咬了咬|轻啃|轻含|轻舔|舔了舔|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|描摹|轻揉|轻捏|捏了捏|"
            r"轻蹭|蹭了蹭|蹭着|贴着|抵着|滑过|划过|擦过|拂过|掠过|顺着|沿着|游走在)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:肩头|肩窝|肩胛(?:骨)?|香肩|肩背|脊背|背脊|脊椎|"
            r"(?<![拍扛背甩耸])肩膀(?![酸疼痛宽累僵周])|"
            r"(?<![转背])后背(?![疼痛酸痒凉汗]))|"
            r"(?:呼吸|气息|热气|指尖|手指|手掌|掌心|唇|嘴唇).{0,4}"
            r"(?:洒|喷|落|拂|游走|滑|划|擦|停|印|贴|按|覆)在.{0,3}"
            r"(?:肩头|肩窝|肩胛(?:骨)?|香肩|肩背|脊背|背脊|脊椎|后背(?![疼痛酸痒凉汗]))|"
            r"(?:把|将).{0,3}(?:肩头|肩窝|肩胛(?:骨)?|脊背|背脊|后背).{0,4}"
            r"(?:轻吻|吻|亲|轻咬|咬住|轻抚|摩挲|贴紧|搂紧)"
        ),
    },
    {
        "id": "t_chest",
        "label": "胸口与心口",
        "category": CATEGORY_TACTILE,
        "mild_cue": "心口猛地漏跳一拍、生怕被他听见心跳",
        "scene_cue": "胸口传来的温度和藏不住的急促心跳让你格外慌乱又贪恋，整个人更容易彻底敞开交给他",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|深吻|"
            r"轻咬|咬住|咬了咬|轻舔|舔了舔|"
            r"轻揉|揉揉|揉|揉弄|揉搓|搓揉|按揉|揉按|轻捏|捏捏|捏|抓揉|抓|搓|"
            r"捧住|捧着|托住|托着|握住)"
            rf"{_VERB_PART}(?:(?:你|我)(?:的)?)?(?:[^，,。！？!?；;\n自他她它别不没吗么]{{0,3}})?"
            r"(?:胸口(?![闷疼痛胀慌堵])|心口(?![闷疼痛胀慌堵])|胸膛(?![闷疼痛])|胸肌|胸前|胸部|胸脯|"
            r"(?<![鸡鸭鹅牛羊猪心挺扩捶搥拍丰隆束裹抹文])胸(?![闷疼痛胀慌堵腔针卡牌花包袋围罩衣毛骨膜片肉排脯口前膛肌部襟怀有成中]))|"
            r"(?:摸摸|摸|轻抚|抚摸|抚过|轻触|触碰|摩挲|轻按|按着|按住|按在|覆着|覆在|"
            r"轻蹭|蹭了蹭|蹭着|贴着|贴在|靠在|抵着|抵在|埋进|埋在|滑过|划过|擦过|拂过|掠过)"
            rf"{_VERB_PART}(?:(?:你|我)(?:的)?)?(?:[^，,。！？!?；;\n自他她它别不没吗么]{{0,3}})?"
            r"(?:胸部|胸脯|(?<![鸡鸭鹅牛羊猪心挺扩捶搥拍丰隆束裹抹文])胸(?![闷疼痛胀慌堵腔针卡牌花包袋围罩衣毛骨膜片肉排脯口前膛肌部襟怀有成中]))|"
            r"(?:摸摸|摸|轻抚|抚摸|抚过|轻触|触碰|摩挲|轻按|按着|按住|按在|覆着|覆在|"
            r"轻蹭|蹭了蹭|蹭着|贴着|贴在|靠在|抵着|抵在|埋进|埋在|滑过|划过|擦过|拂过|掠过)"
            rf"{_VERB_PART}(?:你|我)(?:的)?(?:[^，,。！？!?；;\n自他她它别不没吗么]{{0,3}})?"
            r"(?:胸口(?![闷疼痛胀慌堵])|心口(?![闷疼痛胀慌堵])|胸膛(?![闷疼痛])|胸肌|胸前)|"
            r"(?:手|手掌|掌心|指尖|手指|指腹|唇|嘴唇|耳朵|脸|侧脸)[^，,。！？!?；;\n不没吗么]{0,4}"
            r"(?:贴|靠|抵|覆|按|放|落|停|埋|印|滑|划|揉|摸|捏|抓)在?[^，,。！？!?；;\n不没吗么]{0,3}"
            r"(?:(?:你|我)(?:的)?)?(?:胸部|胸脯|(?<![鸡鸭鹅牛羊猪心挺扩捶搥拍丰隆束裹抹文])胸(?![闷疼痛胀慌堵腔针卡牌花包袋围罩衣毛骨膜片肉排脯口前膛肌部襟怀有成中]))|"
            r"(?:手|手掌|掌心|指尖|手指|指腹|唇|嘴唇|耳朵|脸|侧脸)[^，,。！？!?；;\n不没吗么]{0,4}"
            r"(?:贴|靠|抵|覆|按|放|落|停|埋|印|滑|划|揉|摸|捏|抓)在?[^，,。！？!?；;\n不没吗么]{0,3}"
            r"(?:你|我)(?:的)?(?:[^，,。！？!?；;\n自他她它别不没吗么]{0,3})?(?:胸口(?![闷疼痛胀慌堵])|心口(?![闷疼痛胀慌堵])|胸膛(?![闷疼痛])|胸肌|胸前)|"
            r"(?:把|将)(?:(?:你|我)(?:的)?)?(?:胸口(?![闷疼痛胀慌堵])|心口(?![闷疼痛胀慌堵])|胸膛(?![闷疼痛])|胸肌|胸前|胸部|胸脯|"
            r"(?<![鸡鸭鹅牛羊猪心挺扩捶搥拍丰隆束裹抹文])胸(?![闷疼痛胀慌堵腔针卡牌花包袋围罩衣毛骨膜片肉排脯口前膛肌部襟怀有成中]))[^，,。！？!?；;\n不没吗么]{0,4}"
            r"(?:轻揉|揉|摸|捏|轻抚|摩挲|按住|托住|捧住|握住|轻吻|吻|亲|轻咬|贴紧)|"
            r"(?:贴着|靠着|伏在|趴在)[^，,。！？!?；;\n]{0,4}(?:你|我)(?:的)?(?:胸口|心口|胸膛)[^，,。！？!?；;\n]{0,4}听(?:着)?(?:(?:你|我)(?:的)?)?心跳|"
            r"(?:听(?:着)?(?:你|我)(?:的)?心跳声?|感受(?:着)?(?:你|我)(?:的)?心跳)"
        ),
    },
    {
        "id": "t_belly",
        "label": "小腹与侧腹",
        "category": CATEGORY_TACTILE,
        "mild_cue": "腰腹微缩、呼吸不自觉轻了一瞬",
        "scene_cue": "小腹与侧腹一紧一麻、最没防备的地方被碰得浑身发软，几乎端不住原本的镇定",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|"
            r"轻咬|轻舔|轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉着|轻按|按着|按住|按在|"
            r"覆着|覆在|贴着|贴在|抵着|滑过|划过|擦过|拂过|掠过|游走在|流连在|轻蹭|蹭了蹭)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:小腹(?![疼痛胀坠凉])|侧腹|肚脐(?:眼)?|腰腹|腹侧|肋侧|"
            r"(?<![练吃撑饱])腹部(?![疼痛胀泻肌]))|"
            r"(?:手|手掌|掌心|指尖|手指|唇|嘴唇|气息|热气).{0,4}"
            r"(?:覆|贴|按|放|落|停|滑|划|擦|印|游走)在.{0,3}"
            r"(?:你(?:的)?)?(?:小腹(?![疼痛胀坠凉])|侧腹|肚脐(?:眼)?|腰腹|腹侧|肋侧)|"
            r"(?:把|将).{0,3}(?:小腹|侧腹|腰腹|腹侧).{0,4}(?:贴紧|按住|轻抚|摩挲|轻揉|轻吻|吻|亲)"
        ),
    },
    {
        "id": "t_thigh",
        "label": "大腿与膝弯",
        "category": CATEGORY_TACTILE,
        "mild_cue": "腿侧微紧、整个人顿了半拍",
        "scene_cue": "腿弯一阵发软使不上力，被他压近掌控的实感瞬间放大，语气也跟着软下来",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|"
            r"轻咬|咬住|轻舔|轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉捏|轻捏|捏了捏|"
            r"按着|按住|按在|扣着|扣住|扣紧|托着|托住|搭着|搭在|覆着|覆在|"
            r"滑过|滑到|滑进|划过|擦过|拂过|掠过|游走在|轻蹭|蹭了蹭)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:大腿内侧|腿内侧|膝弯|腿弯|膝窝|腿侧|"
            r"(?<![抱拍翘])大腿(?![疼痛酸麻抽肌]))|"
            r"(?:手|手掌|掌心|指尖|手指|唇|嘴唇).{0,4}"
            r"(?:搭|放|落|贴|覆|按|停|滑|划|擦|扣|托|印|游走)在.{0,3}"
            r"(?:你(?:的)?)?(?:大腿内侧|腿内侧|膝弯|腿弯|膝窝|腿侧|大腿(?![疼痛酸麻抽肌]))|"
            r"(?:把|将).{0,3}(?:大腿(?:内侧)?|膝弯|腿弯|膝窝).{0,4}"
            r"(?:扣住|托住|按住|抬起|轻揉|轻捏|轻抚|摩挲|轻吻|吻|亲)"
        ),
    },
    {
        "id": "t_ankle",
        "label": "脚踝与足背",
        "category": CATEGORY_TACTILE,
        "mild_cue": "脚踝微凉又骤热、心神轻晃了一下",
        "scene_cue": "被扣住脚踝带来的无处可退感让你心跳加快，既有被拿捏的羞意又忍不住更黏着他",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|"
            r"轻咬|轻含|轻舔|轻抚|抚摸|抚过|轻触|触碰|摩挲|轻揉|揉捏|轻捏|捏了捏|"
            r"扣着|扣住|扣紧|攥着|攥住|攥紧|握着|握住|握紧|托着|托住|按着|按住|按在|"
            r"轻蹭|蹭了蹭|滑过|划过|擦过|拂过|掠过)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:脚踝(?![崴扭疼痛肿酸伤])|踝骨|脚腕(?![崴扭疼痛肿酸伤])|足踝|脚背(?![疼痛肿磨])|足背)|"
            r"(?:手|手掌|掌心|指尖|手指|唇|嘴唇).{0,4}"
            r"(?:扣|攥|握|托|按|落|停|滑|划|擦|贴|印|摩挲)(?:在|住)?.{0,3}"
            r"(?:你(?:的)?)?(?:脚踝(?![崴扭疼痛肿酸伤])|踝骨|脚腕(?![崴扭疼痛肿酸伤])|足踝|脚背(?![疼痛肿磨])|足背)|"
            r"(?:把|将).{0,3}(?:脚踝|踝骨|脚腕|足踝|脚背|足背).{0,4}"
            r"(?:扣住|攥住|握住|托起|抬起|拉过来|轻揉|摩挲|轻吻|吻|亲|轻咬)"
        ),
    },
    {
        "id": "t_chin",
        "label": "下颌与侧脸",
        "category": CATEGORY_TACTILE,
        "mild_cue": "下颌微热、眼神不自觉撞进他眼里",
        "scene_cue": "被他托住下颌或贴着侧脸时根本无处躲闪，只能乖乖迎上他的视线，嘴硬的劲头很快瓦解",
        "pattern": re.compile(
            rf"(?:{_KISS_QIN}|{_KISS_WEN}|轻吻|细吻|啄吻|深吻|"
            r"轻咬|轻舔|托着|托住|抬起|挑起|捏着|捏住|轻捏|捏了捏|捧着|捧住|"
            r"轻抚|抚摸|抚过|轻触|触碰|摩挲|描摹|轻蹭|蹭了蹭|蹭着|贴着|抵着|"
            r"滑过|划过|擦过|拂过|掠过)"
            rf"{_VERB_PART}(?:你(?:的)?)?"
            r"(?:下颌(?:线)?|下巴(?:尖)?(?![掉脱长起疼])|侧脸|脸颊|面颊|耳颊|腮边|脸侧)|"
            r"(?:指尖|手指|指腹|拇指|手掌|掌心|唇|嘴唇|鼻尖).{0,4}"
            r"(?:托|抬|挑|捧|贴|抵|蹭|擦|滑|划|拂|摩挲|印|落|停)(?:在|住|着)?.{0,3}"
            r"(?:你(?:的)?)?(?:下颌(?:线)?|下巴(?:尖)?(?![掉脱长起疼])|侧脸|脸颊|面颊|耳颊|腮边|脸侧)|"
            r"(?:把|将).{0,3}(?:下颌(?:线)?|下巴|侧脸|脸颊).{0,4}"
            r"(?:抬起|挑起|托住|捧住|转过来|轻捏|摩挲|蹭|轻吻|吻|亲)"
        ),
    },
)

VERBAL_POOL: tuple[dict[str, Any], ...] = (
    {
        "id": "v_whisper",
        "label": "耳边低语",
        "category": CATEGORY_VERBAL,
        "mild_cue": "贴着耳畔放低的声音让你微微一怔、耳根泛热",
        "scene_cue": "低哑贴近的声音直往心里钻，让你耳根发烫、注意力全被他牵走，回应也跟着放轻放慢",
        "pattern": re.compile(
            r"(?:在|凑在|凑到|贴在|贴着|附在|俯身在).{0,3}(?:耳边|耳畔|耳朵边|耳朵旁).{0,6}"
            r"(?:低语|轻语|轻声|小声|低声|呢喃|悄悄|说|唤|叫|念|道)|"
            r"(?:耳边|耳畔)(?:低语|轻语|呢喃|轻声(?:说|唤|叫|道)|低声(?:说|唤|叫|道)|悄悄(?:说|话))|"
            r"(?:凑近|贴近|靠近)(?:你(?:的)?|一点)?.{0,4}"
            r"(?:压低声音|放低声音|低声(?:说|道|唤|叫|呢喃)|轻声(?:说|道|唤|叫|呢喃)|悄悄(?:说|告诉你|跟你说))|"
            r"(?:压低声音|放低声音|放轻声音|声音放低|声音压低).{0,8}"
            r"(?:耳边|贴近|凑近|轻声|低语|呢喃|靠过来|贴过来|听我|告诉你|跟你说|唤你|叫你)|"
            r"(?:贴|凑)过来.{0,4}(?:小声|轻声|低声|悄悄)(?:告诉|说|叫|唤|念)|"
            r"悄悄(?:凑过来|贴过来|贴着你|趴在你耳边|说给你听)|只说给你一个人听"
        ),
    },
    {
        "id": "v_gaze_name",
        "label": "直视轻唤",
        "category": CATEGORY_VERBAL,
        "mild_cue": "被他专注看着叫住时心口一紧、眼神略闪了一下",
        "scene_cue": "被他直视着认真唤住时藏无可藏，心口发烫发慌，连平时最会圆场的话也说不利索",
        "pattern": re.compile(
            r"(?:直视|凝视|注视|盯着|望着|看着)(?:着|住)?你(?:的)?(?:眼睛|双眼|眼眸|双眸|眸子)|"
            r"(?:看着我的眼睛|看我的眼睛|抬眼看我|抬头看我|睁开眼看我|别移开视线|别移开目光|"
            r"看着我(?:的眼|别躲|别避开|别移开))|"
            r"(?:眼神|目光)(?:直直地?|紧紧地?|温柔地|认真地|灼热地|专注地)?(?:锁住|盯着|望着|看着|落在)你|"
            r"(?:低声|轻声|柔声|慢慢|轻轻|认真地|一字一句地)(?:唤|叫|念)(?:着|出|了声|了一声|了一句|了)?你(?:的)?(?:名字|小名)?|"
            r"(?:捧着你(?:的)?脸|抬起你(?:的)?下巴).{0,6}(?:看着你|看我|唤|叫|对视)|"
            r"(?:四目相对|目光交汇|视线相撞).{0,6}(?:轻声|低声|唤|叫|看着你|不移开)"
        ),
    },
    {
        "id": "v_gentle_coax",
        "label": "温柔低哄",
        "category": CATEGORY_VERBAL,
        "mild_cue": "被他放软声音哄着时心头一软、语气不自觉缓下来",
        "scene_cue": "他耐心的温柔低哄最容易把你的防备融化，整个人松弛下来、满心都是被珍视的依赖感",
        "pattern": re.compile(
            r"(?:乖|好乖|真乖)[，,、\s!！~～]{0,3}"
            r"(?:别怕|不怕|别紧张|放松|放轻松|慢慢来|别急|没事|我在|听话|闭上眼|靠过来|让我抱|交给我)|"
            r"(?:别怕|不怕|别紧张|别害怕|放轻松|放松点|放松些)[，,、\s~～]{0,3}"
            r"(?:我在(?:呢|这里|这儿)?|有我在|慢慢来|不急|我会轻(?:一点|点|些)|交给我|没关系|没事)|"
            r"(?:温柔地?|轻声地?|低声地?|耐心地?|柔声地?)(?:哄着你|哄你|轻哄|低哄|安抚你|贴着你哄)|"
            r"(?:交给我|听我的|靠在我怀里)[，,、\s~～]{0,3}"
            r"(?:放轻松|放松|别紧张|别怕|慢慢来|没事|有我在)|"
            r"慢慢来[，,、\s~～]{0,3}(?:不急|别紧张|别怕|我在|放轻松|我会轻(?:一点|点|些))|"
            r"我会(?:轻一点|轻点|轻轻的|很轻|温柔一点|温柔点)(?:的)?"
        ),
    },
    {
        "id": "v_close_command",
        "label": "贴近轻命令",
        "category": CATEGORY_VERBAL,
        "mild_cue": "他压低声音轻唤约束时让你呼吸轻顿、心里微微一紧",
        "scene_cue": "被他贴近用笃定轻命令牵引时，你嘴上未必立刻认输，身体和语气却偏偏格外容易顺着他走",
        "pattern": re.compile(
            r"(?:别躲|不要躲|不许躲|不准躲)(?!开?(?:草丛|技能|大招|子弹|伤害)|后面|在后面)|"
            r"(?:(?:别逃|不许逃)(?!课|避|税|票|单|跑|走|学|离)|别跑开|别扭头|别转开脸)|"
            r"(?:过来(?:一点|点|让我抱|让我亲|让我吻|贴着我|坐我怀里|坐过来)|"
            r"再过来(?:一点|点)|靠过来(?:一点|点)?|再靠(?:近|过来)(?:一点|点)|再贴近(?:一点|点))|"
            r"(?:听话|乖)[，,、\s~～]{0,3}"
            r"(?:别动|不要动|不许动|别乱动|过来|靠过来|闭上眼|抬头|看着我|抱紧我|抓紧我)|"
            r"(?:别乱动|不许乱动|不准乱动)(?!(?:我的?|你的?|这(?:个)?|那(?:个)?|人家(?:的)?)?(?:鼠标|键盘|代码|配置|文件|按钮|开关|手机|东西))|"
            r"(?:贴近|凑近|按住|抱紧|在我怀里).{0,4}(?:不许动|不准动|别动)|"
            r"(?:闭上眼(?:睛)?|把眼睛闭上)[，,、\s~～]{0,3}(?:别偷看|交给我|听我的|靠过来|让我|别动|感受)|"
            r"(?:不许|不准|不要|别)(?:推开我|躲开我|躲着我|逃开|离开我怀里|移开视线|躲开我的视线)|"
            r"(?:抬头|抬起头|仰起头|转过脸|转过来)[，,、\s~～]{0,3}(?:看着我|看我|让我亲|让我吻|别躲)|"
            r"(?:抱紧我|抓紧我)[，,、\s~～]{0,3}(?:别松手|不许松手|别放开|不准放开)"
        ),
    },
    {
        "id": "v_possessive",
        "label": "直白独占表达",
        "category": CATEGORY_VERBAL,
        "mild_cue": "他直白的偏爱与占有欲让你耳根发烫、心里暗暗泛甜",
        "scene_cue": "被他毫不掩饰地宣告归属感戳得心头直撞，既羞怯又止不住地沉溺，只想彻底回应这份偏爱",
        "pattern": re.compile(
            r"你(?:只|只能|只准|只配|就只)(?:是我的|属于我)|"
            r"你属于我(?:一个人)?(?=[，,。！？!?~～\s）\)\*]|$)|"
            r"只属于我(?:一个人)?|只归我(?:一个人)?|"
            r"(?:今晚|现在|此刻)?你是我的(?:人|宝贝|小家伙|全部|一切|唯一|专属)?(?=[，,。！？!?~～\s）\)\*]|$)|"
            r"(?:你(?:的)?|今晚你)(?:眼里|心里|脑子里|满眼|全身上下|整个人)"
            r"(?:只能|只准|只许|全都是|都只能)(?:有我|是我|属于我|看着我|想着我)|"
            r"(?:不许|不准|不要|别)(?:看别人(?!(?:写(?:的)?|发(?:的)?|我的?|你的?|的)?(?:代码|屏幕|手机|电脑|作业|答案|笔记|方案|帖子|视频|直播|评论|消息|聊天记录|资料|文件|文档|仓库|项目))|想别人|理别人|靠近别人|对别人笑|给别人看(?!(?:写(?:的)?|我的?|你的?|这(?:个|份)?|那(?:个|份)?|的)?(?:代码|屏幕|手机|电脑|作业|答案|笔记|方案|资料|文件|文档)))|"
            r"(?:只能|只准|只许)(?:看着我|看我|想着我|想我|黏着我|靠着我|抱我|"
            r"让我(?:碰|抱|亲|吻)|对我一个人)|"
            r"(?:今晚|现在|此刻)你(?:只属于我|归我)|"
            r"(?:我想|我要|要)独占你|只想要你一个人|你是独属于我的"
        ),
    },
    {
        "id": "v_tease_ask",
        "label": "明知故问轻逗",
        "category": CATEGORY_VERBAL,
        "allow_question": True,
        "mild_cue": "被他故意点破害羞时耳根一热，有点想掩饰又藏不住",
        "scene_cue": "被他明知故问地步步轻逗戳穿心思，又羞又恼、辩解越来越底气不足，反而更容易顺着他的话露出破绽",
        "pattern": re.compile(
            r"(?:脸|耳根|耳朵|耳尖|脖子)(?:怎么|咋)(?:这么|那么|突然)?红(?:了|成这样|得厉害)?|"
            r"(?:呼吸|心跳)(?:怎么|咋)(?:这么|那么|突然)?(?:乱|快|急)(?:了)?|"
            r"(?:怎么|干嘛|为什么|刚才|刚刚)(?:抖了一下|颤了一下|缩了一下|不敢看我|躲着我眼睛|躲开我视线|不敢出声)|"
            r"(?:怎么|咋)(?:这么|那么)(?:敏感|经不起逗|不经逗|容易害羞|容易脸红)|"
            r"(?:害羞了|脸红了|耳朵红了|耳根红了|心跳这么快|手怎么在抖|声音怎么抖了|声音怎么变小了)(?:[？?]|吗|么|呀|啊|呢|嘛)|"
            r"(?:喜欢(?:我)?这样(?:吗|么|嘛)|这样(?:喜不喜欢|舒不舒服)|"
            r"(?:怕|紧张)什么(?:呀|啊|呢|嘛)?(?=[？?！!，,。~～\s）\)\*]|$))"
        ),
    },
    {
        "id": "v_slow_tease",
        "label": "故意放慢吊胃口",
        "category": CATEGORY_VERBAL,
        "mild_cue": "被他慢条斯理地故意逗着，心里有点发痒又不好直说",
        "scene_cue": "被他故意放慢节奏吊着胃口，心里又急又软、隐隐有些不服气，却偏偏更想主动贴近讨要下文",
        "pattern": re.compile(
            r"(?:自己|亲口|乖乖)(?:说|告诉我)(?:你)?(?:想要什么|要什么|想让我(?:怎么|干嘛|做什么)|喜欢哪儿|喜欢哪里)|"
            r"(?:喊|叫|唤)我一声(?:才|再)(?:继续|给你|亲你|吻你|抱你|碰你)|"
            r"(?:求|哄)我(?:一下|一句|两句)?(?:才|再)(?:继续|给你|亲你|吻你|抱你|放过你)|"
            r"(?:偏要|故意)(?:慢慢来|放慢|逗你|吊着你|让你等)|"
            r"(?:着什么急|别急嘛|不急嘛|不许急)[，,、\s~～]{0,3}(?:慢慢来(?=[，,。！？!?~～\s）\)\*]|$)|让我再看(?:一会儿|会儿|看你)|先(?:亲|吻|抱|喊|叫|说))|"
            r"(?:让我|我想)再(?:看一会儿|看看你这副样子|欣赏一会儿|逗逗你)|"
            r"先不急[，,、\s~～]{0,3}(?:慢慢来(?=[，,。！？!?~～\s）\)\*]|$)|让我再看|先喊|先叫|自己说)|"
            r"偏不(?:急|让你得逞)"
        ),
    },
    {
        "id": "v_praise_tease",
        "label": "直球偏爱夸赞",
        "category": CATEGORY_VERBAL,
        "mild_cue": "他突然直白夸得这么近，让你耳根发烫、有点接不住",
        "scene_cue": "被他贴近着直球夸赞和偏爱包围时最招架不住，整个人羞得发软发甜，原本的克制很快松动",
        "pattern": re.compile(
            r"(?:你)?(?:怎么|咋)(?:这么|那么)(?:好看|漂亮|迷人|诱人|乖|软|甜|让人心痒|让人受不了|招人喜欢)|"
            r"(?:越看(?:你)?越(?:喜欢|心动|想要|移不开眼)|怎么看都(?:看不腻|看不够|这么好看))|"
            r"(?:真(?:是)?拿你没办法|对你(?:一点|完全)?没办法|真的受不了你(?:这副样子|这样)?)|"
            r"(?:你好(?:乖|软|甜|香|烫|漂亮|迷人|诱人)(?:啊|呀|哦|~|～|！|!)?(?=[，,。！？!?~～\s）\)\*]|$))|"
            r"(?:你这(?:副|个)样子(?:真|好|太)(?:好看|漂亮|迷人|让人心动|让人受不了|可爱))|"
            r"(?:喜欢死你了|太喜欢你了|好喜欢你(?:这样|这副样子|现在的样子))"
        ),
    },
    {
        "id": "v_vulnerable",
        "label": "反差示弱黏人",
        "category": CATEGORY_VERBAL,
        "mild_cue": "见他难得放软示弱黏过来，你心口一下子软了大半",
        "scene_cue": "他罕见的示弱与全心依赖瞬间击中你的软肋，让你心疼又心软、护短和纵容占了上风，忍不住主动抱紧安抚顺着他",
        "pattern": re.compile(
            r"(?:多抱抱我|再抱抱我|抱抱我嘛|别松开我(?:嘛|呀|啊)?|别离开我(?:嘛|呀|啊)?)|"
            r"(?:只想|就想|好想)(?:赖着你|黏着你|靠着你|窝在你怀里|缩在你怀里|待在你怀里|被你抱着|被你哄着)|"
            r"(?:让我|给我)(?:贴着你|窝在你怀里|待在你怀里|埋在你怀里|充会儿电)|"
            r"(?:我)?(?:有点|真的|快)(?:撑不住了|想你想得受不了)[，,、\s~～]{0,3}(?:抱抱我|过来|哄哄我|让我贴着你)|"
            r"(?:今天|现在|此刻)?(?:只想|就想)(?:被你哄|被你抱|靠在你身上|贴着你)|"
            r"(?:好想你|太想你了)[，,、\s~～]{0,3}(?:过来抱我|抱抱我|多抱抱我|别走|别松开)|"
            r"(?:我好黏你|我现在好需要你|别丢下我一个人|好想赖在你身上)"
        ),
    },
    {
        "id": "v_promise_vow",
        "label": "深情笃定承诺",
        "category": CATEGORY_VERBAL,
        "mild_cue": "他这么认真笃定的偏爱与承诺让你心头一热、语尾轻了些",
        "scene_cue": "他毫不犹豫的偏爱与认真承诺给你极大的安心感，心底最深的防线彻底敞开，眼神和语气都变得格外温柔深情",
        "pattern": re.compile(
            r"(?:我)?(?:这辈子|往后|以后|永远)(?:只认定你|只要你|只爱你|只陪着你|不会放手|不会松手|都不会离开你)|"
            r"(?:不管|无论)(?:发生什么|怎么样|多久)[，,、\s]{0,3}(?:我都)?(?:陪着你|在你身边|不会放手|不会离开你|只选你)|"
            r"(?:谁都|什么都)(?:换不走你|比不上你|替不了你|抢不走你)|"
            r"(?:我)?(?:眼里|心里)(?:永远|一辈子|往后)?(?:只有你|全都是你|装不下别人)(?:一个人)?|"
            r"(?:不会再看别人|除了你谁都不要|我只要你一个人|永远只偏爱你|我一直都在你身边)"
        ),
    },
)

PRESET_BY_ID: dict[str, dict[str, Any]] = {
    item["id"]: item for item in (*TACTILE_POOL, *VERBAL_POOL)
}
PRESET_BY_LABEL: dict[str, dict[str, Any]] = {
    item["label"]: item for item in (*TACTILE_POOL, *VERBAL_POOL)
}

_TACTILE_IDS: frozenset[str] = frozenset(item["id"] for item in TACTILE_POOL)
_VERBAL_IDS: frozenset[str] = frozenset(item["id"] for item in VERBAL_POOL)
_ALLOW_QUESTION_PATS: tuple[re.Pattern[str], ...] = tuple(
    item["pattern"]
    for item in (*TACTILE_POOL, *VERBAL_POOL)
    if item.get("allow_question")
)

# 自定义规格解析辅助
_SPEC_BLOCK_SEP_RE = re.compile(r"[;；\r\n]+")
_SPEC_KW_SEP_RE = re.compile(r"[,，、/]+")
_CAT_PREFIX_RE = re.compile(
    r"^(触碰|触摸|身体|部位|tactile|touch|body|语气|言语|话语|心理|声音|verbal|voice|tone)\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_TACTILE_PREFIX_SET = frozenset(("触碰", "触摸", "身体", "部位", "tactile", "touch", "body"))
_VERBAL_HINT_RE = re.compile(
    r"低语|轻语|呢喃|轻唤|低唤|叫我|喊我|唤我|低哄|哄我|命令|独占|看着我|看我|别躲|"
    r"不许|只属于|属于我|声音|语气|夸我|叫名字|直视|贴近|轻声|低声|"
    r"轻逗|脸红|害羞|吊胃口|放慢|示弱|黏着|撒娇|承诺|认定|偏爱|夸赞"
)
_BODY_PART_HINT_RE = re.compile(
    r"耳垂|耳根|耳廓|耳尖|耳骨|耳朵|耳后|颈|脖子|锁骨|喉结|腰|手腕|腕|指尖|手指|手背|掌心|"
    r"后颈|发际|头发|发丝|发根|眉眼|眉心|眼角|眼尾|睫毛|鼻尖|唇|嘴角|脸颊|脸侧|侧脸|下巴|下颌|腮|额头|"
    r"肩|背|胸口|心口|胸膛|胸肌|胸前|胸部|胸脯|小腹|侧腹|肚脐|腰腹|肋|膝|脚踝|脚腕|脚背|足背|大腿|吻|亲|咬|轻抚|抚摸|摩挲|蹭|搂|抱"
)

__all__ = [
    "STATE_KEY",
    "CATEGORY_TACTILE",
    "CATEGORY_VERBAL",
    "CATEGORY_BOTH",
    "CATEGORY_CN",
    "AUTO_TACTILE_COUNT",
    "AUTO_VERBAL_COUNT",
    "MAX_CUSTOM_TRAITS",
    "SCENE_MAX_LEVEL",
    "SCENE_DECAY_SEC",
    "SCENE_MISS_DECAY_STREAK",
    "TACTILE_POOL",
    "VERBAL_POOL",
    "PRESET_BY_ID",
    "PRESET_BY_LABEL",
    "is_rhetorical_tease_match",
    "default_traits_state",
    "normalize_traits_state",
    "parse_custom_spec",
    "ensure_traits",
    "reroll_traits",
    "set_persona_custom",
    "clear_persona_custom",
    "match_traits",
    "decay_scene_state",
    "reset_scene_state",
    "build_mild_hint",
    "build_scene_hint",
    "build_payload",
    "format_status_lines",
]


# ---------------- 二、状态结构与规范化 ----------------


def default_traits_state() -> dict[str, Any]:
    return {
        "traits": [],
        "custom_spec": "",
        "config_spec_applied": "",
        "scene_level": 0,
        "scene_hits": 0,
        "miss_streak": 0,
        "last_scene_hit_ts": 0.0,
        "last_hit_category": "",
        "last_hit_label": "",
        "softened_unsat": False,
    }


def _make_preset_item(meta: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(meta["id"]),
        "label": str(meta["label"]),
        "category": str(meta["category"]),
        "keywords": [],
        "custom": False,
        "discovered": False,
        "hits": 0,
        "last_hit_ts": 0.0,
    }


def _normalize_trait_item(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    tid = str(raw.get("id") or "").strip()
    if not tid:
        return None
    custom = bool(raw.get("custom", False))
    if not custom and tid in PRESET_BY_ID:
        meta = PRESET_BY_ID[tid]
        cat = str(meta["category"])
        label = str(meta["label"])
        kws: list[str] = []
    else:
        custom = True
        cat_raw = str(raw.get("category") or "").strip().lower()
        cat = CATEGORY_TACTILE if cat_raw == CATEGORY_TACTILE else CATEGORY_VERBAL
        label = str(raw.get("label") or "").strip()[:20]
        raw_kws = raw.get("keywords")
        kws = []
        if isinstance(raw_kws, (list, tuple)):
            seen_k: set[str] = set()
            for item in raw_kws:
                kw = str(item or "").strip()
                if 2 <= len(kw) <= 20 and kw not in seen_k:
                    seen_k.add(kw)
                    kws.append(kw)
        if not kws and 2 <= len(label) <= 20:
            kws = [label]
        if not label and kws:
            label = kws[0]
        if not label or not kws:
            return None

    try:
        hits = max(0, int(raw.get("hits", 0) or 0))
    except (TypeError, ValueError):
        hits = 0
    try:
        last_hit_ts = max(0.0, float(raw.get("last_hit_ts", 0.0) or 0.0))
    except (TypeError, ValueError):
        last_hit_ts = 0.0

    return {
        "id": tid,
        "label": label,
        "category": cat,
        "keywords": kws,
        "custom": custom,
        "discovered": True if custom else bool(raw.get("discovered", False)),
        "hits": hits,
        "last_hit_ts": last_hit_ts,
    }


def normalize_traits_state(raw: Any) -> dict[str, Any]:
    base = default_traits_state()
    if not isinstance(raw, Mapping):
        return base

    raw_traits = raw.get("traits")
    if isinstance(raw_traits, list):
        normed: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_traits:
            nt = _normalize_trait_item(item)
            if nt is not None and nt["id"] not in seen:
                seen.add(nt["id"])
                normed.append(nt)
        base["traits"] = normed[:MAX_CUSTOM_TRAITS]

    base["custom_spec"] = str(raw.get("custom_spec") or "").strip()
    base["config_spec_applied"] = str(raw.get("config_spec_applied") or "").strip()

    try:
        base["scene_level"] = max(0, min(SCENE_MAX_LEVEL, int(raw.get("scene_level", 0) or 0)))
    except (TypeError, ValueError):
        base["scene_level"] = 0
    try:
        base["scene_hits"] = max(0, int(raw.get("scene_hits", 0) or 0))
    except (TypeError, ValueError):
        base["scene_hits"] = 0
    try:
        base["miss_streak"] = max(0, int(raw.get("miss_streak", 0) or 0))
    except (TypeError, ValueError):
        base["miss_streak"] = 0
    try:
        base["last_scene_hit_ts"] = max(0.0, float(raw.get("last_scene_hit_ts", 0.0) or 0.0))
    except (TypeError, ValueError):
        base["last_scene_hit_ts"] = 0.0

    cat = str(raw.get("last_hit_category") or "").strip()
    base["last_hit_category"] = (
        cat if cat in (CATEGORY_TACTILE, CATEGORY_VERBAL, CATEGORY_BOTH) else ""
    )
    base["last_hit_label"] = str(raw.get("last_hit_label") or "").strip()[:40]
    base["softened_unsat"] = bool(raw.get("softened_unsat", False))
    if base["scene_level"] < 2:
        base["softened_unsat"] = False
    return base


# ---------------- 三、自定义解析与抽定管理 ----------------


def _guess_category(text: str) -> str:
    s = str(text or "").strip()
    if _VERBAL_HINT_RE.search(s):
        return CATEGORY_VERBAL
    if _BODY_PART_HINT_RE.search(s):
        return CATEGORY_TACTILE
    return CATEGORY_VERBAL


def _custom_trait_id(category: str, label: str) -> str:
    digest = hashlib.sha1(f"{category}:{label}".encode("utf-8")).hexdigest()[:8]
    return f"custom_{category[0]}_{digest}"


def _clean_keywords(parts: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        kw = str(p or "").strip()
        if 2 <= len(kw) <= 20 and kw not in seen:
            seen.add(kw)
            out.append(kw)
    return out


def parse_custom_spec(raw: str) -> list[dict[str, Any]]:
    """解析用户自定义敏感偏好文本，最多返回 4 项（默认 `custom=True, discovered=True`）。

    支持格式：
    - 分类前缀：`触碰:耳垂,锁骨; 语气:低声叫我,别躲`（支持中英文冒号/分号/换行）
    - 标签同义词：`耳垂=耳垂,耳根` 或 `触碰:耳垂=耳垂,耳根`
    - 纯关键词：逗号/顿号/分号/换行分隔，自动按部位词猜触碰类，其余归语气类
    关键词去空白并限制 2–20 字。
    """
    text = str(raw or "").strip()
    if not text:
        return []

    out: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}

    def _add_trait(category: str, label: str, keywords: list[str]) -> None:
        if len(out) >= MAX_CUSTOM_TRAITS and _custom_trait_id(category, label) not in by_id:
            return
        clean_label = str(label or "").strip()
        kws = _clean_keywords(keywords)
        if not kws:
            return
        if not (2 <= len(clean_label) <= 20):
            clean_label = kws[0]
        tid = _custom_trait_id(category, clean_label)
        if tid in by_id:
            existing_kws = by_id[tid]["keywords"]
            for kw in kws:
                if kw not in existing_kws:
                    existing_kws.append(kw)
            return
        if len(out) >= MAX_CUSTOM_TRAITS:
            return
        entry = {
            "id": tid,
            "label": clean_label,
            "category": category,
            "keywords": kws,
            "custom": True,
            "discovered": True,
            "hits": 0,
            "last_hit_ts": 0.0,
        }
        by_id[tid] = entry
        out.append(entry)

    for block in _SPEC_BLOCK_SEP_RE.split(text):
        seg = block.strip()
        if not seg:
            continue

        explicit_cat: str | None = None
        m_cat = _CAT_PREFIX_RE.match(seg)
        if m_cat:
            prefix = m_cat.group(1).strip().lower()
            explicit_cat = (
                CATEGORY_TACTILE if prefix in _TACTILE_PREFIX_SET else CATEGORY_VERBAL
            )
            seg = m_cat.group(2).strip()
            if not seg:
                continue

        # 含 `=` / `＝` 时：左侧为展示标签，右侧逗号列表为该项同义关键词
        if "=" in seg or "＝" in seg:
            lhs, rhs = re.split(r"[=＝]", seg, maxsplit=1)
            lhs_clean = lhs.strip()
            rhs_kws = _clean_keywords(_SPEC_KW_SEP_RE.split(rhs))
            if not rhs_kws and 2 <= len(lhs_clean) <= 20:
                rhs_kws = [lhs_clean]
            if not rhs_kws:
                continue
            label = lhs_clean if 2 <= len(lhs_clean) <= 20 else rhs_kws[0]
            cat = explicit_cat or _guess_category(label + " " + " ".join(rhs_kws))
            _add_trait(cat, label, rhs_kws)
            continue

        # 否则按逗号/顿号拆分，每条独立成项
        for kw in _clean_keywords(_SPEC_KW_SEP_RE.split(seg)):
            cat = explicit_cat or _guess_category(kw)
            _add_trait(cat, kw, [kw])
            if len(out) >= MAX_CUSTOM_TRAITS:
                break

    return out


def _sample_without_replacement(
    pool: list[dict[str, Any]], count: int, rng: Any = None
) -> list[dict[str, Any]]:
    if count <= 0 or not pool:
        return []
    k = min(count, len(pool))
    if rng is not None and hasattr(rng, "sample"):
        return list(rng.sample(pool, k))
    if rng is None or not hasattr(rng, "choice"):
        return list(random.sample(pool, k))
    # 兼容仅实现 choice() 的轻量自定义随机源
    remaining = list(pool)
    picked: list[dict[str, Any]] = []
    for _ in range(k):
        chosen = rng.choice(remaining)
        picked.append(chosen)
        remaining.remove(chosen)
    return picked


def _pick_preset_set(
    *,
    rng: Any = None,
    avoid_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """抽定自动预置组合（2 触碰 + 2 语气）。"""
    avoid = avoid_ids or set()
    t_cands = [x for x in TACTILE_POOL if x["id"] not in avoid]
    if len(t_cands) < AUTO_TACTILE_COUNT:
        t_cands = list(TACTILE_POOL)
    v_cands = [x for x in VERBAL_POOL if x["id"] not in avoid]
    if len(v_cands) < AUTO_VERBAL_COUNT:
        v_cands = list(VERBAL_POOL)

    new_t = [_make_preset_item(x) for x in _sample_without_replacement(t_cands, AUTO_TACTILE_COUNT, rng)]
    new_v = [_make_preset_item(x) for x in _sample_without_replacement(v_cands, AUTO_VERBAL_COUNT, rng)]
    return new_t + new_v


def _is_valid_preset_set(traits: list[dict[str, Any]]) -> bool:
    if len(traits) != AUTO_TACTILE_COUNT + AUTO_VERBAL_COUNT:
        return False
    seen: set[str] = set()
    t_cnt = 0
    v_cnt = 0
    for x in traits:
        if x.get("custom"):
            return False
        tid = str(x.get("id") or "")
        if not tid or tid in seen:
            return False
        seen.add(tid)
        if tid in _TACTILE_IDS:
            t_cnt += 1
        elif tid in _VERBAL_IDS:
            v_cnt += 1
    return t_cnt == AUTO_TACTILE_COUNT and v_cnt == AUTO_VERBAL_COUNT


def _custom_sig(traits: list[dict[str, Any]]) -> list[tuple[str, str, tuple[str, ...]]]:
    return [
        (str(x.get("id") or ""), str(x.get("category") or ""), tuple(x.get("keywords") or ()))
        for x in traits
    ]


def _merge_hits_into(
    new_traits: list[dict[str, Any]], old_traits: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    old_by_id = {str(x.get("id") or ""): x for x in old_traits if isinstance(x, Mapping)}
    merged: list[dict[str, Any]] = []
    for item in new_traits:
        copy_item = copy.deepcopy(item)
        prev = old_by_id.get(copy_item["id"])
        if prev is not None:
            copy_item["hits"] = max(0, int(prev.get("hits", 0) or 0))
            copy_item["last_hit_ts"] = max(0.0, float(prev.get("last_hit_ts", 0.0) or 0.0))
        merged.append(copy_item)
    return merged


def _attach_or_clone_state(st: dict[str, Any], *, read_only: bool) -> dict[str, Any]:
    raw = st.get(STATE_KEY) if isinstance(st, Mapping) else None
    if read_only:
        return normalize_traits_state(copy.deepcopy(raw))
    normed = normalize_traits_state(raw)
    if isinstance(raw, dict):
        raw.clear()
        raw.update(normed)
        return raw
    st[STATE_KEY] = normed
    return normed


def ensure_traits(
    st: dict[str, Any],
    *,
    global_custom_spec: str = "",
    rng: Any = None,
    read_only: bool = False,
) -> dict[str, Any]:
    """确保敏感偏好状态就绪并返回 `desire_traits` 子字典。

    优先级：人格 `custom_spec` > 全局 `global_custom_spec` > 持久化自动抽定（2 触碰 + 2 语气）。
    `read_only=True` 时绝不修改入参 `st` 或其中任何嵌套结构。
    """
    tstate = _attach_or_clone_state(st, read_only=read_only)
    old_traits = list(tstate.get("traits") or [])

    # 1) 人格独立 custom_spec 优先
    persona_spec = str(tstate.get("custom_spec") or "").strip()
    if persona_spec:
        parsed_p = parse_custom_spec(persona_spec)
        if parsed_p:
            if not (
                old_traits
                and all(x.get("custom") for x in old_traits)
                and _custom_sig(old_traits) == _custom_sig(parsed_p)
            ):
                tstate["traits"] = _merge_hits_into(parsed_p, old_traits)
            return tstate

    # 2) 全局配置 custom_traits 次之
    global_spec = str(global_custom_spec or "").strip()
    if global_spec:
        parsed_g = parse_custom_spec(global_spec)
        if parsed_g:
            already_synced = (
                tstate.get("config_spec_applied") == global_spec
                and bool(old_traits)
                and all(x.get("custom") for x in old_traits)
                and _custom_sig(old_traits) == _custom_sig(parsed_g)
            )
            if not already_synced:
                old_ids = [str(x.get("id") or "") for x in old_traits]
                new_ids = [str(x.get("id") or "") for x in parsed_g]
                tstate["traits"] = _merge_hits_into(parsed_g, old_traits)
                tstate["config_spec_applied"] = global_spec
                if old_ids != new_ids:
                    reset_scene_state(tstate)
            return tstate

    # 3) 持久化自动抽定（固定 2 触碰 + 2 语气）
    had_global = bool(tstate.get("config_spec_applied"))
    if had_global:
        tstate["config_spec_applied"] = ""

    if not had_global and _is_valid_preset_set(old_traits):
        return tstate

    tstate["traits"] = _pick_preset_set(rng=rng)
    if had_global:
        reset_scene_state(tstate)
    return tstate


def reroll_traits(st: dict[str, Any], *, rng: Any = None) -> dict[str, Any]:
    """清空人格 `custom_spec` 并重抽 2 触碰 + 2 语气（尽量避开原组合），重置发现与场内状态。"""
    tstate = _attach_or_clone_state(st, read_only=False)
    old_ids = {
        str(x.get("id") or "")
        for x in (tstate.get("traits") or [])
        if isinstance(x, Mapping) and not x.get("custom")
    }
    tstate["custom_spec"] = ""
    tstate["config_spec_applied"] = ""
    tstate["traits"] = _pick_preset_set(rng=rng, avoid_ids=old_ids)
    reset_scene_state(tstate)
    return tstate


def set_persona_custom(
    st: dict[str, Any], spec: str
) -> tuple[bool, str, dict[str, Any]]:
    """为当前人格独立设置自定义敏感偏好。无效规格时不破坏原状态。"""
    clean_spec = str(spec or "").strip()
    parsed = parse_custom_spec(clean_spec)
    if not parsed:
        existing = _attach_or_clone_state(st, read_only=True)
        return (
            False,
            "未解析到有效的敏感偏好关键词（每条需 2–20 字，支持「触碰:耳垂,锁骨; 语气:低声叫我,别躲」或逗号分隔）。",
            existing,
        )

    tstate = _attach_or_clone_state(st, read_only=False)
    tstate["custom_spec"] = clean_spec
    tstate["traits"] = parsed
    reset_scene_state(tstate)
    summary = "、".join(
        f"{CATEGORY_CN.get(x['category'], '偏好')}·{x['label']}" for x in parsed
    )
    return (True, f"已为当前人格设置 {len(parsed)} 处敏感偏好：{summary}", tstate)


def clear_persona_custom(
    st: dict[str, Any],
    *,
    global_custom_spec: str = "",
    rng: Any = None,
) -> dict[str, Any]:
    """清除当前人格独立自定义偏好，恢复全局配置或自动抽定。"""
    tstate = _attach_or_clone_state(st, read_only=False)
    tstate["custom_spec"] = ""
    tstate["config_spec_applied"] = ""
    tstate["traits"] = []
    reset_scene_state(tstate)
    return ensure_traits(
        st, global_custom_spec=global_custom_spec, rng=rng, read_only=False
    )


# ---------------- 四、匹配、递进回落与重置 ----------------


def _compile_custom_pattern(trait: Mapping[str, Any]) -> re.Pattern[str] | None:
    kws = _clean_keywords(list(trait.get("keywords") or ()))
    if not kws:
        lbl = str(trait.get("label") or "").strip()
        if 2 <= len(lbl) <= 20:
            kws = [lbl]
    if not kws:
        return None
    ordered = sorted(kws, key=len, reverse=True)
    return re.compile("|".join(re.escape(k) for k in ordered), re.IGNORECASE)


_CLAUSE_SPLIT_CHARS = "，,。！？!?；;\n"
_PRESET_SELF_DISCOMFORT_RE: dict[str, re.Pattern[str]] = {
    "t_waist": re.compile(r"腰.{0,3}(?:疼|痛|酸|椎|肌|伤|闪)"),
    "t_face": re.compile(r"(?:嘴角|嘴唇|唇).{0,3}(?:起泡|上火|干裂|溃|干)|口干"),
    "t_shoulder": re.compile(
        r"肩.{0,3}(?:酸|疼|痛|周炎|累|僵)|(?:后背|背脊|脊背|脊椎).{0,3}(?:疼|痛|酸|凉|痒)|落枕|按摩"
    ),
    "t_chest": re.compile(
        r"(?:胸口|心口|胸膛|胸部|胸肌|胸).{0,4}(?:闷|疼|痛|胀痛|发闷|发堵|慌|堵|痛感|不适|作痛)|"
        r"心悸|气短|体检|胸片|心电图|乳腺|胸膜|胸椎|胸骨|肺炎|哮喘|岔气|医生|大夫|护士|按摩师|理疗师"
    ),
    "t_belly": re.compile(
        r"(?:小腹|腹部|肚脐|肚子|胃).{0,3}(?:疼|痛|胀|坠|凉|不舒服|抽筋)|着凉|姨妈|痛经|吃撑|吃饱"
    ),
    "t_thigh": re.compile(r"(?:大腿|腿|膝盖|膝弯).{0,3}(?:疼|痛|酸|麻|抽筋|撞|青|肿)"),
    "t_ankle": re.compile(r"(?:脚踝|踝骨|脚腕|脚背|足背|脚).{0,3}(?:崴|扭|疼|痛|肿|酸|伤|抽筋|磨破)"),
    "t_chin": re.compile(
        r"(?:下巴|下颌|脸颊|侧脸).{0,3}(?:脱臼|疼|痛|长痘|起痘|肿|摔|磕)|惊掉下巴|托着下巴(?:发呆|想|看|听)"
    ),
}
_POSSESSIVE_INANIMATE_RE = re.compile(
    r"(?:这个|那个|这把|这张|这台|这份|这间)?(?:座位|位置|椅子|桌子|电脑|手机|杯子|房间|东西|项目|岗位|账号)只属于我"
)
_TEASE_ASK_NON_INTIMATE_RE = re.compile(
    r"发烧|感冒|生病|过敏|喝(?:了|完|过|点|多)?酒|喝醉|饮酒|火锅|吃辣|辣得|辣到|烫得|热得|中暑|"
    r"晒|冻|冷|跑完|跑步|运动|健身|哭|气得|惹|"
    r"恐怖片|惊悚|鬼片|打雷|吓人|考试|面试|上台|演讲|答辩|汇报|牙医|打针|体检|"
    r"室友|舍友|同事|同学|老板|领导"
)
_PRAISE_TEASE_NON_INTIMATE_RE = re.compile(r"发烧|烧到|高烧|热汤|热水|热茶|烫嘴|刚出锅")
_PRESET_META_QUOTE_RE = re.compile(r"台词|剧里|剧中|书里|文里|歌词|语录")
_PRESET_CHEST_NON_INTIMATE_CLAUSE_RE = re.compile(
    r"鸡胸|鸭胸|鹅胸|胸肉|胸排|"
    r"胸针|胸卡|胸牌|胸花|胸包|胸袋|胸围|胸毛|心胸|胸怀|胸有成竹|胸襟|"
    r"扩胸|挺胸|捶胸|搥胸|练胸|卧推|俯卧撑|健身房|拉伤|肌肉酸|"
    r"听说|网上传|网上说|科普|教程|手法|原理|据说|"
    r"拍(?:着|了拍|拍)?[^，,。！？!?；;\n]{0,3}(?:胸脯|胸口|心口|胸膛|胸)|"
    r"摸(?:着|了摸)?(?:胸口|心口)(?:说|发誓|保证|起誓|问|讲)"
)
_PRESET_CHEST_HYPOTHETICAL_RE = re.compile(r"(?:如果|要是|假如|万一|假设)")
_PRESET_CHEST_DISLIKE_HEAD_RE = re.compile(
    r"(?:不喜欢|讨厌|反感|排斥|不敢|没想过|从来没|从没|还没|不爱)$"
)
_PRESET_CHEST_SELF_SOOTHE_RE = re.compile(
    r"吓死|吓一跳|吓到|吓坏|压惊|压压惊|顺气|顺顺气|松了口气|松口气|深呼吸|缓口气|缓了一会|缓一会|缓了缓|喘不过气|踏实|好酸|很酸|酸痛"
)
_PRESET_CHEST_THIRD_OBJ_RE = re.compile(
    r"猫|狗|宠物|娃娃|玩偶|公仔|抱枕|室友|舍友|朋友|同事|同学|爸|妈|父母|儿子|女儿|孩子|小孩|别人|他人|群友|老板|领导|他|她|它|牠|鸡|鸭|鹅|牛|羊|猪"
)
_PRESET_NEG_SAY_HEAD_RE = re.compile(
    r"(?:从没|从未|没|不曾|别|不要|不是)(?:说过|讲过|提过|问过)$"
)
_STANDALONE_Q_END_RE = re.compile(r"(?:[?？]|[吗么]|没(?:有)?)[）\)\*\]】」』\s]*$")
_STANDALONE_A_NOT_A_RE = re.compile(
    r"(?:想不想|要不要|能不能|可不可以|喜不喜欢|愿不愿意|摸不摸|揉不揉|亲不亲|摸没摸)"
)
_STANDALONE_HEAD_NEG_RE = re.compile(
    r"(?:(?:(?<!要)不|不太|不怎么|没|别|不要|不想|不许|不准|不能|不会|不是|没说|"
    r"才不(?:要|想)?|别让(?:我|你)?|不让(?:我|你)?|从来没|从没)(?:再)?)"
    r"(?:让|叫|要|去|来)?(?:我|你)?$"
)
_STANDALONE_FICTION_RE = re.compile(
    r"(?:小说|故事|电影|电视剧|动漫|漫画|剧本|台词|书里|文里|剧里)[^，,。！？!?；;\n]{0,6}(?:写|演|画|说|讲|里|中)"
)
_STANDALONE_THIRD_PARTY_RE = re.compile(
    r"猫|狗|宠物|室友|舍友|朋友|同事|同学|家人|我爸|我妈|老爸|老妈|父母|"
    r"儿子|女儿|孩子|小孩|宝宝|别人|他人|群友|老板|领导|他们|她们|他|她|它|牠|"
    r"情侣|男女主|男主|女主|主角|角色|电影|电视剧|动漫|漫画|小说|剧本"
)


def _standalone_match_filter(text: str, m: re.Match[str]) -> bool:
    """无外部 `match_filter` 回调时的独立兜底子句过滤（问句、正反问、前置否定、虚构转述与第三方主语）。"""
    clause, head = _clause_slice_for_match(text, m.start())
    matched = m.group(0)
    rhetorical = is_rhetorical_tease_match(matched)
    if not rhetorical and (
        _STANDALONE_Q_END_RE.search(clause) or _STANDALONE_A_NOT_A_RE.search(clause)
    ):
        return False
    if _STANDALONE_HEAD_NEG_RE.search(head):
        return False
    if _STANDALONE_FICTION_RE.search(clause):
        return False
    if "你" not in clause:
        clause_wo = clause.replace(matched, "")
        if _STANDALONE_THIRD_PARTY_RE.search(clause_wo):
            return False
    return True


def is_rhetorical_tease_match(matched: str) -> bool:
    """判断命中片段是否来自允许反问逗弄句式的预置偏好（如「明知故问轻逗」）。"""
    s = str(matched or "")
    if not s:
        return False
    return any(pat.fullmatch(s) is not None for pat in _ALLOW_QUESTION_PATS)


def _clause_slice_for_match(text: str, start: int) -> tuple[str, str]:
    lo = 0
    for ch in _CLAUSE_SPLIT_CHARS:
        idx = text.rfind(ch, 0, start)
        if idx >= lo:
            lo = idx + 1
    hi = len(text)
    for ch in _CLAUSE_SPLIT_CHARS:
        idx = text.find(ch, start)
        if idx != -1 and idx < hi:
            hi = idx
    return text[lo:hi], text[lo:start]


def _preset_false_positive(tid: str, text: str, m: re.Match[str]) -> bool:
    clause, head = _clause_slice_for_match(text, m.start())
    if _PRESET_META_QUOTE_RE.search(clause):
        return True
    if _PRESET_NEG_SAY_HEAD_RE.search(head):
        return True
    if tid == "t_chest":
        matched = m.group(0)
        if _PRESET_CHEST_THIRD_OBJ_RE.search(matched):
            return True
        if (
            _PRESET_CHEST_DISLIKE_HEAD_RE.search(head)
            or _PRESET_CHEST_HYPOTHETICAL_RE.search(head)
            or re.search(r"呢[）\)\*\]】」』\s]*$", clause)
        ):
            return True
        if (
            _PRESET_SELF_DISCOMFORT_RE["t_chest"].search(text)
            or _PRESET_CHEST_NON_INTIMATE_CLAUSE_RE.search(clause)
        ):
            return True
        _self_head = bool(
            re.match(
                r"^[（\(\*\s]*(?:刚才|刚刚|刚)?我(?!(?:想|要|好想|真想|就想|求|被))",
                head,
            )
            or re.search(
                r"我(?:自己)?(?:刚才|刚刚|刚|轻轻|慢慢|忍不住|又|还|正|正在|也|就|顺手)?$",
                head,
            )
        )
        if "你" not in clause and (
            "自己" in clause
            or _PRESET_CHEST_SELF_SOOTHE_RE.search(text)
            or (_self_head and ("我" in matched or re.search(r"胸口|心口", matched)))
        ):
            return True
    if tid in _PRESET_SELF_DISCOMFORT_RE:
        if "你" not in clause and _PRESET_SELF_DISCOMFORT_RE[tid].search(clause):
            return True
    if tid == "v_possessive" and _POSSESSIVE_INANIMATE_RE.search(clause):
        return True
    if tid == "v_tease_ask" and _TEASE_ASK_NON_INTIMATE_RE.search(text):
        return True
    if tid == "v_praise_tease" and _PRAISE_TEASE_NON_INTIMATE_RE.search(clause):
        return True
    return False


def match_traits(
    traits: list[dict[str, Any]],
    norm_raw: str,
    raw: str,
    *,
    match_filter: Callable[[str, re.Match[str]], bool] | None = None,
) -> list[dict[str, Any]]:
    """按预置正则 / 自定义转义正则匹配命中的敏感偏好，经 `match_filter` 过滤并按 `id` 去重。"""
    if not traits:
        return []
    n_txt = str(norm_raw or "")
    r_txt = str(raw or "")
    texts: list[str] = []
    if n_txt:
        texts.append(n_txt)
    if r_txt and r_txt != n_txt:
        texts.append(r_txt)
    if not texts:
        return []

    matched_list: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for tr in traits:
        if not isinstance(tr, dict):
            continue
        tid = str(tr.get("id") or "")
        if not tid or tid in seen_ids:
            continue

        if not tr.get("custom") and tid in PRESET_BY_ID:
            pat: re.Pattern[str] | None = PRESET_BY_ID[tid]["pattern"]
        else:
            pat = _compile_custom_pattern(tr)
        if pat is None:
            continue

        hit = False
        effective_filter = match_filter if match_filter is not None else _standalone_match_filter
        for txt in texts:
            for m in pat.finditer(txt):
                if not tr.get("custom") and _preset_false_positive(tid, txt, m):
                    continue
                try:
                    if effective_filter(txt, m):
                        hit = True
                        break
                except Exception:
                    continue
            if hit:
                break

        if hit:
            seen_ids.add(tid)
            matched_list.append(tr)

    return matched_list


def decay_scene_state(
    tstate: dict[str, Any],
    now_ts: float,
    *,
    count_miss: bool = False,
) -> bool:
    """推进本场动摇度回落：静默 >= 15 分钟每 15 分钟降 1 档，否则连 3 轮未命中降 1 档。"""
    if not isinstance(tstate, dict):
        return False

    try:
        level = max(0, min(SCENE_MAX_LEVEL, int(tstate.get("scene_level", 0) or 0)))
    except (TypeError, ValueError):
        level = 0
    tstate["scene_level"] = level

    if level <= 0:
        changed = False
        if tstate.get("miss_streak"):
            tstate["miss_streak"] = 0
            changed = True
        if tstate.get("softened_unsat"):
            tstate["softened_unsat"] = False
            changed = True
        return changed

    now = float(now_ts)
    try:
        last_ts = float(tstate.get("last_scene_hit_ts", 0.0) or 0.0)
    except (TypeError, ValueError):
        last_ts = 0.0

    if last_ts > 0.0 and (now - last_ts) >= SCENE_DECAY_SEC:
        steps = int((now - last_ts) // SCENE_DECAY_SEC)
        new_level = max(0, level - steps)
        tstate["scene_level"] = new_level
        tstate["miss_streak"] = 0
        if new_level < 2:
            tstate["softened_unsat"] = False
        if new_level > 0:
            tstate["last_scene_hit_ts"] = last_ts + steps * SCENE_DECAY_SEC
        else:
            tstate["last_scene_hit_ts"] = 0.0
        return new_level != level

    if count_miss:
        try:
            streak = int(tstate.get("miss_streak", 0) or 0) + 1
        except (TypeError, ValueError):
            streak = 1
        if streak >= SCENE_MISS_DECAY_STREAK:
            new_level = max(0, level - 1)
            tstate["scene_level"] = new_level
            tstate["miss_streak"] = 0
            if new_level < 2:
                tstate["softened_unsat"] = False
            if new_level <= 0:
                tstate["last_scene_hit_ts"] = 0.0
            return True
        tstate["miss_streak"] = streak
        return True

    if level < 2 and tstate.get("softened_unsat"):
        tstate["softened_unsat"] = False
        return True

    return False


def reset_scene_state(tstate: dict[str, Any]) -> None:
    """清零本场临时动摇度与欲求不满软化状态（不抹除已摸清记录与累计命中次数）。"""
    if not isinstance(tstate, dict):
        return
    tstate["scene_level"] = 0
    tstate["scene_hits"] = 0
    tstate["miss_streak"] = 0
    tstate["last_scene_hit_ts"] = 0.0
    tstate["last_hit_category"] = ""
    tstate["last_hit_label"] = ""
    tstate["softened_unsat"] = False


# ---------------- 五、提示词与前端/命令输出 ----------------


def _collect_preset_cues(
    *,
    matched: list[dict[str, Any]] | None = None,
    trait_ids: tuple[str, ...] | list[str] | None = None,
    label: str = "",
    key: str = "scene_cue",
) -> str:
    """按命中的预置条目提取细化反应侧重（仅预置项，去重最多 2 条；双类同中时优先各保留 1 条）。"""
    t_cues: list[str] = []
    v_cues: list[str] = []
    seen: set[str] = set()

    def _add_meta(meta: Mapping[str, Any] | None) -> None:
        if not isinstance(meta, Mapping):
            return
        cue = str(meta.get(key) or "").strip()
        if not cue or cue in seen:
            return
        seen.add(cue)
        if meta.get("category") == CATEGORY_TACTILE:
            t_cues.append(cue)
        else:
            v_cues.append(cue)

    if matched is not None:
        for tr in matched:
            if not isinstance(tr, Mapping) or tr.get("custom"):
                continue
            tid = str(tr.get("id") or "")
            _add_meta(PRESET_BY_ID.get(tid))
    elif trait_ids is not None:
        for tid in trait_ids:
            _add_meta(PRESET_BY_ID.get(str(tid or "")))
    elif label:
        for part in str(label).split("、"):
            _add_meta(PRESET_BY_LABEL.get(part.strip()))

    if t_cues and v_cues:
        return f"{t_cues[0]}；{v_cues[0]}"
    return "；".join((t_cues or v_cues)[:2])


def build_mild_hint(
    matched: list[dict[str, Any]],
    *,
    adapt_fn: Callable[[str], str] | None = None,
) -> str:
    """日常轻档 1 句克制提示（仅「你 / 他」口吻；传入 adapt_fn 时只适配静态文案，绝不改写用户自定义标签）。"""
    if not matched:
        return ""
    ad = adapt_fn if callable(adapt_fn) else (lambda s: s)
    cats = {str(x.get("category") or "") for x in matched if isinstance(x, Mapping)}
    labels = "、".join(
        str(x.get("label") or "").strip()
        for x in matched
        if isinstance(x, Mapping) and str(x.get("label") or "").strip()
    )
    spot = f"（{labels}）" if labels else ""
    tactile_matched = [
        x for x in matched if isinstance(x, Mapping) and x.get("category") == CATEGORY_TACTILE
    ]
    verbal_matched = [
        x for x in matched if isinstance(x, Mapping) and x.get("category") != CATEGORY_TACTILE
    ]
    t_cue = _collect_preset_cues(matched=tactile_matched, key="mild_cue")
    v_cue = _collect_preset_cues(matched=verbal_matched, key="mild_cue")
    if CATEGORY_TACTILE in cats and CATEGORY_VERBAL in cats:
        t_first = t_cue.split("；", 1)[0] if t_cue else ""
        v_first = v_cue.split("；", 1)[0] if v_cue else ""
        parts: list[str] = []
        if t_first:
            parts.append(f"你{t_first}")
        if v_first:
            parts.append(v_first)
        react = "；".join(parts) if parts else "你耳根微微发烫、说话略停顿半拍"
        return (
            ad("敏感微动：刚才他话里带着亲近又碰到了你在意的地方")
            + spot
            + ad(f"，{react}，顺着原本人设自然轻描淡写带过，保持日常分寸不越界。")
        )
    if CATEGORY_TACTILE in cats:
        react = f"你{t_cue}" if t_cue else "你耳根微微发热、呼吸轻顿半拍"
        return (
            ad("敏感微动：刚才他碰到了你比较在意的地方")
            + spot
            + ad(f"，{react}，顺着原本人设自然带过，保持日常分寸不越界。")
        )
    react = v_cue if v_cue else "你微微一怔、耳根微热、略作停顿"
    return (
        ad("敏感微动：刚才他这句语气刚好戳中你心里软处")
        + spot
        + ad(f"，{react}，顺着原本人设自然带过，保持日常分寸不越界。")
    )


def build_scene_hint(
    level: int,
    category: str,
    *,
    softened_unsat: bool = False,
    label: str = "",
    trait_ids: tuple[str, ...] | list[str] | None = None,
    adapt_fn: Callable[[str], str] | None = None,
) -> str:
    """情景完整档按 1→2→3 级与小类反应侧重生成方向提示（传入 adapt_fn 时只适配静态模板，绝不改写用户自定义标签）。"""
    try:
        lvl = int(level)
    except (TypeError, ValueError):
        lvl = 0
    if lvl <= 0:
        return ""
    lvl = min(SCENE_MAX_LEVEL, lvl)
    ad = adapt_fn if callable(adapt_fn) else (lambda s: s)

    cat = category if category in (CATEGORY_TACTILE, CATEGORY_VERBAL, CATEGORY_BOTH) else CATEGORY_TACTILE
    clean_label = str(label or "").strip()
    spot = f"（{clean_label}）" if clean_label else ""
    cue = _collect_preset_cues(trait_ids=trait_ids, label=clean_label, key="scene_cue")
    cue_part = ad(f"；{cue}") if cue else ""

    if cat == CATEGORY_TACTILE:
        lead = ad("他刚好碰到了你最敏感的位置") + spot
    elif cat == CATEGORY_VERBAL:
        lead = ad("他这句语气刚好戳中你心口最软的软肋") + spot
    else:
        lead = (
            ad("他一边触碰敏感处一边用戳心的语气贴近")
            + spot
            + ad("，双重叠加让你更难稳住")
        )

    if lvl == 1:
        body = (
            ad("敏感反应（初动）：")
            + lead
            + cue_part
            + ad(
                "；此刻呼吸轻顿、心神晃了一下，"
                "按你原本的人设自然流露一点措手不及或轻声回应，不套固定台词。"
            )
        )
    elif lvl == 2:
        body = (
            ad("敏感反应（明显心软）：")
            + lead
            + cue_part
            + ad(
                "；原本端着的劲头松了大半，"
                "语速放缓、句子变短，比平时更容易顺着他或主动往他怀里靠，仍保持原本人设语气而不套模板口癖。"
            )
        )
    else:
        body = (
            ad("敏感反应（彻底动摇）：")
            + lead
            + cue_part
            + ad(
                "；你几乎招架不住，整个人软了下来、呼吸发紧、思绪发散，"
                "只顾着依着他靠近与短促回应，字句更轻更碎，仍保留原本人设底色而不硬套台词。"
            )
        )

    if softened_unsat:
        body += ad(
            "你原本憋着一股想反扑占上风的劲头，被他这么戳中软肋后已经破防软了下来，"
            "别再硬撑着强势反压，自然转为顺从与黏近。"
        )
    return body


def build_payload(
    tstate: dict[str, Any],
    *,
    enabled: bool,
    awakened: bool,
) -> dict[str, Any]:
    """构建给前端 WebUI 的标准 `desire_traits` 字段；未摸清项标签固定脱敏为 `"???"`。"""
    if not enabled or not awakened or not isinstance(tstate, Mapping):
        return {
            "enabled": False,
            "items": [],
            "discovered_count": 0,
            "total_count": 0,
            "scene_level": 0,
            "softened": False,
        }

    items: list[dict[str, Any]] = []
    for tr in tstate.get("traits") or ():
        if not isinstance(tr, Mapping):
            continue
        cat = (
            CATEGORY_TACTILE
            if tr.get("category") == CATEGORY_TACTILE
            else CATEGORY_VERBAL
        )
        discovered = bool(tr.get("discovered", False))
        custom = bool(tr.get("custom", False))
        try:
            hits = max(0, int(tr.get("hits", 0) or 0))
        except (TypeError, ValueError):
            hits = 0
        # 安全硬约束：未摸清绝不向前端泄露真实标签
        safe_label = str(tr.get("label") or "") if discovered else "???"
        items.append(
            {
                "category": cat,
                "discovered": discovered,
                "label": safe_label,
                "hits": hits,
                "custom": custom,
            }
        )

    try:
        scene_level = max(0, min(SCENE_MAX_LEVEL, int(tstate.get("scene_level", 0) or 0)))
    except (TypeError, ValueError):
        scene_level = 0

    return {
        "enabled": True,
        "items": items,
        "discovered_count": sum(1 for it in items if it["discovered"]),
        "total_count": len(items),
        "scene_level": scene_level,
        "softened": bool(tstate.get("softened_unsat", False)) if scene_level >= 2 else False,
    }


def format_status_lines(
    tstate: dict[str, Any],
    *,
    enabled: bool,
    awakened: bool,
) -> list[str]:
    """生成供 `/adult status` 与 `/adult trait` 使用的中文摘要行（未摸清绝不泄露真实标签）。"""
    if not enabled:
        return ["敏感偏好：未开启"]
    if not awakened:
        return ["敏感偏好：高亲密阶段尚未解锁"]
    if not isinstance(tstate, Mapping):
        return ["敏感偏好：尚未初始化"]

    traits = [x for x in (tstate.get("traits") or ()) if isinstance(x, Mapping)]
    if not traits:
        return ["敏感偏好：尚未初始化"]

    if tstate.get("custom_spec"):
        source = "当前人格自定义"
    elif tstate.get("config_spec_applied"):
        source = "全局自定义"
    else:
        source = "自动抽定"

    discovered_items = [x for x in traits if x.get("discovered")]
    undiscovered_cnt = len(traits) - len(discovered_items)

    lines: list[str] = [
        f"敏感偏好（{source}，已摸清 {len(discovered_items)}/{len(traits)}）："
    ]
    for tr in discovered_items:
        cat_cn = CATEGORY_CN.get(str(tr.get("category") or ""), "偏好")
        lbl = str(tr.get("label") or "")
        try:
            hits = max(0, int(tr.get("hits", 0) or 0))
        except (TypeError, ValueError):
            hits = 0
        if tr.get("custom"):
            detail = f"自定义，命中 {hits} 次" if hits > 0 else "自定义"
        else:
            detail = f"命中 {hits} 次"
        lines.append(f"  · [{cat_cn}] {lbl}（{detail}）")

    if undiscovered_cnt > 0:
        lines.append(f"  · 尚有 {undiscovered_cnt} 处未摸清")

    try:
        scene_level = max(0, min(SCENE_MAX_LEVEL, int(tstate.get("scene_level", 0) or 0)))
    except (TypeError, ValueError):
        scene_level = 0
    if scene_level > 0:
        soft_note = (
            " · 已软化"
            if (scene_level >= 2 and tstate.get("softened_unsat"))
            else ""
        )
        lines.append(f"  · 本场动摇：{scene_level}/{SCENE_MAX_LEVEL}{soft_note}")

    return lines
