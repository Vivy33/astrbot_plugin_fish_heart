"""主动消息多模态薄适配层（表情包 + 语音）：纯标准库与 `getattr` 能力探测，不 `import` 任何外部插件。

职责：
1. 通用表情包协议优先：探测外部插件的 `fish_heart_pick_proactive_meme(umo, query, meta)`；
2. 内置 `meme_manager` 只读/选图薄适配：尊重其会话与人格绑定图包（`_resolve_runtime_pack_context`），
   语义索引就绪时优先用其向量检索直出候选（零额外主模型调用），否则按心境/动机/文本匹配分类图库；
3. 通用语音协议优先：探测 `fish_heart_tts_proactive(umo, text, meta)`；
   其次精准调用已装语音插件的出站装饰钩子（如 `breeze_tts` 的 `decorate_reply`，绝不触碰防抖/记忆/群聊插件），
   完整尊重用户原配的概率、白名单、导演判断与保留文字设置；未装外部语音插件时回退 AstrBot 内置 TTS；
4. 统一做场景门控（纯表情试探边界、文字配图边界、群聊中性情绪隔离与防重复记忆），任何异常一律降级回纯文字。
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import inspect
import os
from pathlib import Path
import random
import re
import sys
from typing import Any

from astrbot.api import logger

#: 轻松日常主动 / 停聊轻问走「纯表情包试探（不带文字）」的默认概率
MEME_ONLY_PROB = 0.15

#: 非严肃/非高亲密主动消息发完文字或语音后顺手附带 1 张表情包的默认概率
MEME_ATTACH_PROB = 0.30

#: 表情包选图 / 向量检索 / 转图超时（秒）
MEME_CALL_TIMEOUT_SEC = 6.0

#: 语音合成 / 语音插件导演判定超时（秒）：外部语音插件常串行「模型导演判定 + 流式合成」，过短会白花额度又退回文字
TTS_CALL_TIMEOUT_SEC = 30.0

#: 读取 AstrBot 会话级语音开关的超时（秒）
SESSION_TTS_CHECK_TIMEOUT_SEC = 3.0

#: 近期发过表情包的防连续重复窗口大小
MEME_RECENT_KEEP = 6

#: 视为纯表情包试探允许的常规主动动机
_MEME_ONLY_KINDS = frozenset({"longing", "waiting", "whim", "company"})

#: 不走纯表情包试探的特殊话题线
_MEME_ONLY_BLOCKED_LANES = frozenset({"morning", "dream", "activity"})

#: 合法图片扩展名
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})

#: 不应被误判为「语音插件」的名称片段（防误触防抖/记忆/表情/群聊/自身）
_TTS_EXCLUDE_NAME_PARTS = (
    "fish_heart",
    "debounce",
    "meme",
    "sticker",
    "memory",
    "livingmemory",
    "group_chat",
    "bilibili",
    "draw",
    "image",
)

#: 识别外部语音插件的名称关键词（需同时具备 decorate_reply / on_decorating_result 能力）
_TTS_PLUGIN_NAME_PARTS = (
    "tts",
    "voice",
    "speech",
    "vits",
    "cosyvoice",
    "sovits",
    "fish_speech",
)

#: 轻松场合兜底抽分类时避开的负面/攻击类分类关键词
_NEG_CAT_KEYWORDS = (
    "生气", "愤怒", "怒", "骂", "滚", "刀", "杀", "打人", "黑脸", "厌恶", "嫌弃",
    "恶心", "恐吓", "绝望", "崩溃", "爆粗", "暴躁", "吵架", "冷漠", "拉黑", "待复核",
)

#: 从生成文本中提取情绪线索供分类匹配用
_TEXT_MOOD_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"想你|想见|惦记|贴贴|抱抱|蹭蹭|黏", ("想你", "撒娇", "贴贴", "抱抱", "喜欢", "爱心", "卖萌")),
    (r"早安|早上好|刚醒|睡醒|赖床|起床", ("早安", "问候", "困", "慵懒", "开心", "打招呼")),
    (r"晚安|去睡|要睡|困死|困了|睁不开眼|打哈欠|累", ("困", "睡觉", "晚安", "哈欠", "累", "慵懒")),
    (r"委屈|难过|哭|呜呜|哼|不理我", ("委屈", "撒娇", "哭", "求抱抱", "可怜")),
    (r"哈哈|嘻嘻|嘿嘿|开心|高兴|好玩|太棒|恭喜|生日|纪念", ("开心", "大笑", "高兴", "庆祝", "比心", "卖萌")),
    (r"在吗|在不在|干嘛|忙吗|去哪|跑哪|没回|人呢", ("探头", "戳", "疑问", "问号", "打招呼", "冒头")),
    (r"无聊|好闷|发呆|陪我|聊会儿", ("无聊", "发呆", "撒娇", "卖萌", "探头")),
    (r"吃饭|饿|好吃|奶茶|宵夜|干饭", ("吃", "干饭", "馋", "开心", "关心")),
    (r"梦|梦到|做梦", ("做梦", "发呆", "迷糊", "可爱", "开心")),
    (r"视频|番|动态|看到|刷到", ("分享", "吃瓜", "开心", "惊讶", "安利")),
)


def _fmt_exc(exc: BaseException) -> str:
    name = type(exc).__name__
    msg = str(exc).strip()
    return f"{name}: {msg}" if msg else name


async def _await_with_timeout(awaitable: Any, timeout: float) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return await awaitable
    return await asyncio.wait_for(awaitable, timeout=timeout)


async def _run_sync(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """有事件循环时把同步磁盘/哈希读取放进线程，避免阻塞心跳；无循环（离线探针）时直接调用。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return fn(*args, **kwargs)
    return await _await_with_timeout(
        asyncio.to_thread(fn, *args, **kwargs), timeout=MEME_CALL_TIMEOUT_SEC
    )


def _uri_to_path(ref: str) -> str:
    """把本机 `file://` URI 还原为文件路径；其他输入原样返回。"""
    s = str(ref or "").strip()
    if not s.lower().startswith("file://"):
        return s
    try:
        from urllib.parse import urlparse
        from urllib.request import url2pathname

        parsed = urlparse(s)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            return ""
        # url2pathname 自带解码。提前展开 %23 会把路径里的 # 当成片段起点，
        # 也会把文件名中原样存在的 %xx 解码两遍。
        return url2pathname(parsed.path)
    except Exception:
        return ""


def _comp_cls(name: str) -> Any:
    mc = sys.modules.get("astrbot.api.message_components")
    if mc is not None:
        cls = getattr(mc, name, None)
        if cls is not None:
            return cls
    try:
        import importlib
        mc2 = importlib.import_module("astrbot.api.message_components")
        return getattr(mc2, name, None)
    except Exception:
        return None


def _is_comp_type(obj: Any, type_name: str) -> bool:
    if obj is None:
        return False
    cls = _comp_cls(type_name)
    if cls is not None:
        try:
            if isinstance(obj, cls):
                return True
        except TypeError:
            pass
    return type(obj).__name__ == type_name


def _make_image_comp(path_or_url: str) -> Any:
    s = _uri_to_path(str(path_or_url or "").strip())
    if not s:
        return None
    img_cls = _comp_cls("Image")
    if img_cls is None:
        return None
    if s.startswith(("http://", "https://")):
        fn = getattr(img_cls, "fromURL", None)
        return fn(s) if callable(fn) else None
    if os.path.isfile(s):
        fn = getattr(img_cls, "fromFileSystem", None)
        return fn(s) if callable(fn) else None
    return None


def _make_record_comp(path_or_url: str) -> Any:
    s = _uri_to_path(str(path_or_url or "").strip())
    if not s:
        return None
    rec_cls = _comp_cls("Record")
    if rec_cls is None:
        return None
    if s.startswith(("http://", "https://")):
        fn = getattr(rec_cls, "fromURL", None)
        return fn(s) if callable(fn) else None
    if os.path.isfile(s):
        fn = getattr(rec_cls, "fromFileSystem", None)
        return fn(s) if callable(fn) else None
    return None


def _parse_umo(umo: str) -> tuple[str, str, str]:
    parts = str(umo or "").split(":")
    if len(parts) < 3:
        return "", "", ""
    return parts[0].strip(), parts[1].strip(), ":".join(parts[2:]).strip()


def _resolve_platform_name(context: Any, platform_id: str) -> str:
    if not platform_id:
        return ""
    pm = getattr(context, "platform_manager", None)
    insts = getattr(pm, "platform_insts", None) if pm is not None else None
    if not insts and pm is not None:
        getter = getattr(pm, "get_insts", None)
        if callable(getter):
            try:
                insts = getter()
            except Exception:
                insts = None
    for plat in (insts or ()):
        try:
            meta = plat.meta()
            if str(getattr(meta, "id", "") or "") == platform_id:
                name = str(getattr(meta, "name", "") or "").strip()
                if name:
                    return name
        except Exception:
            continue
    return platform_id


class _ProactiveResult:
    """轻量出站结果对象（仅供语音插件的 on_decorating_result 读取/替换 chain，绝不进入消息管线）。"""

    def __init__(self, text: str = ""):
        plain_cls = _comp_cls("Plain")
        if plain_cls is not None and text:
            self.chain: list[Any] = [plain_cls(text)]
        else:
            self.chain = []
        self.result_content_type = "llm_result"

    def is_llm_result(self) -> bool:
        return True

    def is_model_result(self) -> bool:
        return True

    def get_plain_text(self) -> str:
        parts = []
        for comp in self.chain:
            if _is_comp_type(comp, "Plain"):
                t = str(getattr(comp, "text", "") or "")
                if t:
                    parts.append(t)
        return "".join(parts)


class _ProactiveOutboundEvent:
    """轻量出站上下文事件：仅提供只读会话元信息与 result.chain 载体，绝不提交到事件队列。"""

    def __init__(
        self,
        context: Any,
        umo: str,
        *,
        text: str = "",
        persona_id: str = "",
    ):
        plat_id, msg_type, sess_id = _parse_umo(umo)
        self.unified_msg_origin = str(umo or "")
        self.session_id = sess_id
        self.message_str = ""
        self.plugins_name = None
        self._platform_id = plat_id
        self._platform_name = _resolve_platform_name(context, plat_id)
        self._msg_type = msg_type
        self._is_group = msg_type == "GroupMessage"
        self._result: _ProactiveResult | None = _ProactiveResult(text) if text else None
        self._extras: dict[str, Any] = {}
        self._stopped = False
        if persona_id:
            self._extras["persona_id"] = str(persona_id)

    def get_platform_name(self) -> str:
        return self._platform_name

    def get_platform_id(self) -> str:
        return self._platform_id

    def get_group_id(self) -> str:
        return self.session_id if self._is_group else ""

    def get_sender_id(self) -> str:
        return "" if self._is_group else self.session_id

    def get_message_type(self) -> str:
        return self._msg_type

    def is_private_chat(self) -> bool:
        return not self._is_group

    def is_group_chat(self) -> bool:
        return self._is_group

    def get_result(self) -> _ProactiveResult | None:
        return self._result

    def set_result(self, result: Any) -> None:
        self._result = result

    def get_extra(self, key: str, default: Any = None) -> Any:
        return self._extras.get(key, default)

    def set_extra(self, key: str, value: Any) -> None:
        self._extras[key] = value

    def is_stopped(self) -> bool:
        return self._stopped

    def stop_event(self) -> None:
        self._stopped = True


def _iter_active_stars(context: Any) -> list[tuple[str, str, Any]]:
    """遍历所有已激活的外部插件，返回 `(name, root_dir_name, instance)` 列表。"""
    metas: list[Any] | None = None
    getter = getattr(context, "get_all_stars", None)
    if callable(getter):
        try:
            raw = getter()
            if raw is not None:
                metas = list(raw.values()) if isinstance(raw, Mapping) else list(raw)
        except Exception:
            metas = None
    if metas is None:
        metas = []
        try:
            from astrbot.core.star.star import star_map
        except Exception:
            star_map = None
        if isinstance(star_map, Mapping):
            metas.extend(star_map.values())
    out: list[tuple[str, str, Any]] = []
    seen: set[int] = set()
    for star in metas:
        try:
            if not bool(getattr(star, "activated", True)):
                continue
            name = str(getattr(star, "name", "") or "").strip()
            root = str(getattr(star, "root_dir_name", "") or "").strip()
            if name == "astrbot_plugin_fish_heart" or root == "astrbot_plugin_fish_heart":
                continue
            inst = (
                getattr(star, "star_cls", None)
                or getattr(star, "star_cls_instance", None)
                or getattr(star, "instance", None)
            )
            if inst is None or isinstance(inst, type):
                continue
            oid = id(inst)
            if oid in seen:
                continue
            seen.add(oid)
            out.append((name or type(inst).__name__, root, inst))
        except Exception:
            continue
    return out


# ---------------- 场景门控 ----------------


def can_use_meme_only(
    *,
    enabled: bool,
    source_kind: str = "regular",
    kind: str = "",
    lane: str = "",
    special_item: Any = None,
    nap_check: bool = False,
    unsat: bool = False,
    doubt_focus: bool = False,
    has_pref_prompt: bool = False,
    has_wish: bool = False,
    sensitive: bool = False,
    adult_active: bool = False,
) -> bool:
    """判定本次主动开口是否允许走「纯表情包试探（跳过文字模型）」。"""
    if not enabled:
        return False
    if (
        has_pref_prompt
        or has_wish
        or sensitive
        or unsat
        or doubt_focus
        or nap_check
        or adult_active
    ):
        return False
    if special_item is not None:
        return False
    if source_kind in ("chat_checkin", "friend"):
        return True
    if source_kind != "regular":
        return False
    if kind not in _MEME_ONLY_KINDS:
        return False
    if lane in _MEME_ONLY_BLOCKED_LANES:
        return False
    return True


def can_attach_meme(
    *,
    enabled: bool,
    kind: str = "",
    unsat: bool = False,
    doubt_focus: bool = False,
    sensitive: bool = False,
    adult_active: bool = False,
) -> bool:
    """判定本次带文字/语音的主动消息是否允许在发出后顺手附带 1 张应景表情包。"""
    if not enabled:
        return False
    if kind == "angry" or unsat or doubt_focus or sensitive or adult_active:
        return False
    return True


# ---------------- 意图与选图词构造 ----------------


def build_meme_query(meta: Mapping[str, Any] | None) -> tuple[str, list[str], str]:
    """根据主动场景与心境构造 (语义检索句, 分类匹配关键词列表, 历史占位标签)。

    群聊严格走中性情绪词，绝不泄露私聊黏人/亲密心境。
    """
    m = meta if isinstance(meta, Mapping) else {}
    is_group = bool(m.get("is_group"))
    meme_only = bool(m.get("meme_only"))
    source_kind = str(m.get("source_kind") or "regular")
    kind = str(m.get("kind") or "")
    lane = str(m.get("lane") or "")
    mode = str(m.get("mode") or "")
    text = str(m.get("text") or "").strip()
    fatigue = float(m.get("fatigue", 0.0) or 0.0)

    if source_kind == "friend":
        return ("朋友日常问候 开心挥手打招呼", ["问候", "打招呼", "挥手", "日常"], "打招呼")
    if meme_only:
        if is_group:
            return (
                "冒个泡 打招呼 探头 看看群里有人在吗",
                ["打招呼", "问候", "探头", "冒头", "开心", "卖萌", "无聊", "发呆", "日常"],
                "打招呼",
            )
        if source_kind == "chat_checkin":
            return (
                "探头 戳戳 看看你在不在 等你回消息",
                ["探头", "戳", "疑问", "问号", "卖萌", "撒娇", "委屈", "等待", "打招呼"],
                "看看你在不在",
            )
        if kind == "longing":
            return (
                "想你了 撒娇 贴贴 抱抱 看看你在不在",
                ["想你", "撒娇", "贴贴", "抱抱", "卖萌", "喜欢", "爱心", "开心", "打招呼"],
                "想你",
            )
        if kind == "waiting":
            return (
                "探头 看看你在不在 戳戳 等待回消息",
                ["探头", "等待", "委屈", "问号", "发呆", "戳", "无聊", "卖萌"],
                "看看你在不在",
            )
        if kind == "company":
            return (
                "有点无聊 撒娇求陪伴 过来陪我聊会儿",
                ["无聊", "撒娇", "卖萌", "发呆", "贴贴", "抱抱", "探头"],
                "求陪伴",
            )
        return (
            "冒个泡 打招呼 探头 看看你在不在",
            ["打招呼", "问候", "探头", "卖萌", "开心", "发呆", "无聊"],
            "打招呼",
        )

    kws: list[str] = []
    if text:
        for pat, hint_kws in _TEXT_MOOD_HINTS:
            if re.search(pat, text):
                for kw in hint_kws:
                    if kw not in kws:
                        kws.append(kw)
    if lane == "morning":
        kws.extend(["早安", "问候", "打招呼", "困", "开心"])
    elif source_kind == "goodnight":
        kws.extend(["晚安", "睡觉", "困", "慵懒"])
    elif lane == "dream":
        kws.extend(["做梦", "发呆", "迷糊", "可爱"])
    elif lane == "activity":
        kws.extend(["分享", "开心", "吃瓜", "惊讶"])
    elif source_kind == "special_day":
        kws.extend(["开心", "庆祝", "爱心", "比心", "卖萌"])
    elif not is_group:
        if kind == "longing" or lane == "miss":
            kws.extend(["想你", "撒娇", "贴贴", "抱抱", "卖萌"])
        elif lane == "tease":
            kws.extend(["撒娇", "调皮", "卖萌", "可爱"])
        elif lane == "care":
            kws.extend(["关心", "抱抱", "暖心", "开心"])
        elif mode == "wronged":
            kws.extend(["委屈", "撒娇", "求抱抱", "可怜"])
        elif kind == "company":
            kws.extend(["无聊", "发呆", "撒娇", "卖萌"])
    if fatigue >= 70.0:
        kws.extend(["困", "累", "哈欠", "慵懒"])
    if not kws:
        kws = (
            ["打招呼", "问候", "开心", "卖萌", "日常"]
            if is_group
            else ["开心", "卖萌", "撒娇", "打招呼", "探头"]
        )
    dedup_kws: list[str] = []
    for kw in kws:
        if kw not in dedup_kws:
            dedup_kws.append(kw)
    if text:
        query = text[:120]
    else:
        query = " ".join(dedup_kws[:5])
    label = dedup_kws[0] if dedup_kws else ""
    return query, dedup_kws, label


def format_meme_only_placeholder(label: str = "") -> str:
    clean = str(label or "").strip()
    return f"[发了一张表情包（{clean}）]" if clean else "[发了一张表情包]"


# ---------------- 表情包适配与选图 ----------------


def _normalize_meme_result(res: Any, fallback_label: str = "") -> tuple[Any, str, str] | None:
    if res is None or res is False:
        return None
    if _is_comp_type(res, "Image"):
        key = str(getattr(res, "file", "") or getattr(res, "url", "") or id(res))
        return res, key, fallback_label
    if isinstance(res, Mapping):
        lbl = str(res.get("label") or fallback_label or "").strip()
        if _is_comp_type(res.get("image"), "Image"):
            img = res["image"]
            key = str(res.get("key") or getattr(img, "file", "") or getattr(img, "url", "") or id(img))
            return img, key, lbl
        raw_ref = str(res.get("path") or res.get("url") or "").strip()
        img = _make_image_comp(raw_ref)
        if img is not None:
            return img, str(res.get("key") or raw_ref), lbl
        return None
    if isinstance(res, (str, Path)):
        raw_ref = str(res).strip()
        img = _make_image_comp(raw_ref)
        if img is not None:
            return img, raw_ref, fallback_label
    return None


def _score_category(cat_name: str, desc: str, keywords: Sequence[str], text: str) -> int:
    name_l = str(cat_name or "").strip().lower()
    desc_l = str(desc or "").strip().lower()
    if not name_l or name_l.startswith((".", "_")) or name_l == "待复核":
        return -100
    if not _is_safe_fallback_category(cat_name, desc):
        return -100
    score = 0
    for rank, kw in enumerate(keywords):
        kw_l = str(kw or "").strip().lower()
        if not kw_l:
            continue
        bonus = max(1, 6 - rank // 2)
        if kw_l == name_l:
            score += 20 + bonus
        elif kw_l in name_l or name_l in kw_l:
            score += 10 + bonus
        elif desc_l and kw_l in desc_l:
            score += 5 + bonus
    if text and len(name_l) >= 2 and name_l in text.lower():
        score += 12
    return score


def _is_safe_fallback_category(cat_name: str, desc: str) -> bool:
    merged = f"{cat_name} {desc}"
    if not str(cat_name or "").strip() or str(cat_name).startswith((".", "_")):
        return False
    return not any(bad in merged for bad in _NEG_CAT_KEYWORDS)


def _collect_category_files(inst: Any, ev: _ProactiveOutboundEvent, pack_ctx: Mapping[str, Any], cat: str) -> list[str]:
    getter = getattr(inst, "_get_category_meme_files", None)
    if callable(getter):
        try:
            files = getter(ev, cat) or []
            out = [str(p) for p in files if os.path.isfile(str(p))]
            if out:
                return out
        except Exception:
            pass
    roots: list[Path] = []
    pack_dirs = pack_ctx.get("pack_dirs")
    if isinstance(pack_dirs, Mapping):
        for d in pack_dirs.values():
            if d:
                roots.append(Path(str(d)) / "memes")
    if not roots and pack_ctx.get("memes_dir"):
        roots.append(Path(str(pack_ctx["memes_dir"])))
    found: list[str] = []
    for root in roots:
        cdir = root / cat
        try:
            if not cdir.is_dir():
                continue
            for entry in cdir.iterdir():
                if entry.is_file() and entry.suffix.lower() in IMAGE_EXTENSIONS:
                    found.append(str(entry))
        except Exception:
            continue
    return found


async def _prepare_meme_manager_image(inst: Any, file_path: str) -> tuple[Any, str]:
    """按 meme_manager 的发送规范准备图片，返回 `(Image, 本次转换产生的临时文件路径)`；失败返回 `(None, "")`。"""
    source_path = str(file_path or "").strip()
    final_path = source_path
    if not final_path or not os.path.isfile(final_path):
        return None, ""
    temp_path = ""
    conv = getattr(inst, "_convert_to_gif", None)
    if callable(conv):
        try:
            converted = await _run_sync(conv, final_path)
            if converted and os.path.isfile(str(converted)):
                final_path = str(converted)
                if os.path.normcase(os.path.abspath(final_path)) != os.path.normcase(
                    os.path.abspath(source_path)
                ):
                    temp_path = final_path
        except Exception:
            pass
    img = _make_image_comp(final_path)
    if img is None:
        _remove_quietly(temp_path)
        return None, ""
    norm = getattr(inst, "_ensure_image_send_format", None)
    if callable(norm):
        try:
            res = norm(img)
            if inspect.isawaitable(res):
                res = await _await_with_timeout(res, timeout=MEME_CALL_TIMEOUT_SEC)
            if _is_comp_type(res, "Image"):
                return res, temp_path
        except Exception:
            pass
    return img, temp_path


def _remove_quietly(path: str) -> None:
    p = str(path or "").strip()
    if not p:
        return
    try:
        os.remove(p)
    except OSError:
        pass


def cleanup_meme_temp(picked: Any) -> None:
    """清理选图时转换产生的临时文件（发送完成、发送失败或竞态放弃后都应调用）。"""
    if not isinstance(picked, tuple) or len(picked) < 4:
        return
    for p in picked[3] or ():
        _remove_quietly(p)


def _meme_semantic_ready(inst: Any, ev: _ProactiveOutboundEvent) -> bool:
    """判断当前会话绑定的图包是否已有可用向量索引（尊重用户是否开启语义模式）。

    `_semantic_mode_active` 只读入站消息阶段写入的事件标记，主动消息上永远为假；
    真正检查向量模型与磁盘索引的是 `_semantic_pack_ready`。
    """
    fn = getattr(inst, "_semantic_pack_ready", None)
    if callable(fn):
        try:
            return bool(fn(event=ev))
        except TypeError:
            try:
                return bool(fn(ev))
            except Exception:
                return False
        except Exception:
            return False
    legacy = getattr(inst, "_semantic_mode_active", None)
    if callable(legacy):
        try:
            return bool(legacy(ev, include_direct=True))
        except TypeError:
            try:
                return bool(legacy(ev))
            except Exception:
                return False
        except Exception:
            return False
    return False


async def _resolve_semantic_candidates(
    inst: Any,
    ev: _ProactiveOutboundEvent,
    search_fn: Any,
    pack_contexts: list[dict[str, Any]],
    pack_dir_map: dict[str, Path],
    pack_ctx: Mapping[str, Any],
    cands: Sequence[Any],
    fallback_label: str,
) -> list[tuple[str, str]]:
    """把语义候选还原为已校验的本地图片路径与分类，过滤待复核与负面分类。

    优先复用 meme_manager 自己的 `candidate_records_multi_pack` + `validate_selected_ids`
    （候选只含 id / _source_pack_id，需按元数据还原并校验哈希与路径不越界）；
    兼容直接返回文件路径的简化实现。
    """
    resolved: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(fp: str, cat: str) -> None:
        key = os.path.normcase(os.path.abspath(fp))
        if key in seen:
            return
        if cat and not _is_safe_fallback_category(cat, ""):
            return
        seen.add(key)
        resolved.append((fp, cat or str(fallback_label or "").strip()))

    qmod = sys.modules.get(str(getattr(search_fn, "__module__", "") or ""))
    imod = sys.modules.get(str(getattr(inst.__class__, "__module__", "") or ""))
    rec_fn = (
        getattr(qmod, "candidate_records_multi_pack", None)
        or getattr(imod, "candidate_records_multi_pack", None)
    )
    remember_fn = (
        getattr(qmod, "remember_candidates", None)
        or getattr(imod, "remember_candidates", None)
    )
    validate_fn = (
        getattr(qmod, "validate_selected_ids", None)
        or getattr(imod, "validate_selected_ids", None)
    )
    if callable(rec_fn) and callable(remember_fn) and callable(validate_fn):
        try:
            records = await _run_sync(rec_fn, pack_contexts, list(cands))
            records = [r for r in (records or []) if isinstance(r, Mapping)]
            remember_fn(ev, records)
            ids = [str(r.get("id") or "") for r in records if r.get("id")][:6]
            if ids:
                verified = await _run_sync(validate_fn, ev, ids, dict(pack_ctx))
                if isinstance(verified, Mapping):
                    for cid in ids:
                        item = verified.get(cid)
                        if not isinstance(item, (tuple, list)) or len(item) < 2:
                            continue
                        fp = str(item[1] or "")
                        if fp and os.path.isfile(fp):
                            _add(fp, Path(fp).parent.name)
        except Exception as e:
            logger.debug("[鱼的心] meme_manager 语义候选校验失败: %s", _fmt_exc(e))
    if resolved:
        return resolved

    for cand in list(cands)[:6]:
        if not isinstance(cand, Mapping):
            continue
        fp = str(cand.get("file_path") or cand.get("path") or "").strip()
        if not fp or not os.path.isfile(fp):
            fp = ""
            rel = str(cand.get("rel_path") or cand.get("relative_path") or "").strip()
            pid = str(cand.get("pack_id") or cand.get("_source_pack_id") or "").strip()
            root = pack_dir_map.get(pid)
            if rel and root is not None:
                for base in (root / "memes", root):
                    try:
                        cand_p = (base / rel).resolve()
                        cand_p.relative_to(root.resolve())
                    except (OSError, ValueError):
                        continue
                    if cand_p.is_file():
                        fp = str(cand_p)
                        break
        if fp and os.path.isfile(fp):
            _add(fp, str(cand.get("category") or Path(fp).parent.name or "").strip())
    return resolved


async def _pick_from_meme_manager(
    inst: Any,
    ev: _ProactiveOutboundEvent,
    query: str,
    keywords: Sequence[str],
    text: str,
    fallback_label: str,
    recent_keys: Sequence[str],
) -> tuple[Any, str, str, tuple[str, ...]] | None:
    resolver = getattr(inst, "_resolve_runtime_pack_context", None)
    pack_ctx: dict[str, Any] = {}
    if callable(resolver):
        try:
            raw_ctx = resolver(event=ev)
            if isinstance(raw_ctx, Mapping):
                pack_ctx = dict(raw_ctx)
        except Exception as e:
            logger.debug("[鱼的心] meme_manager 解析图包上下文失败: %s", _fmt_exc(e))
            pack_ctx = {}

    recent_set = set(recent_keys or ())

    # 1) 语义索引优先（直接调用 meme_manager 已加载模块的向量检索，零额外主模型调用）
    sem_active = False
    try:
        sem_active = bool(await _run_sync(_meme_semantic_ready, inst, ev))
    except Exception:
        sem_active = False

    if sem_active and query:
        mod = sys.modules.get(inst.__class__.__module__)
        search_fn = getattr(mod, "search_memes_multi_pack", None) if mod is not None else None
        get_paths_fn = getattr(mod, "get_pack_paths", None) if mod is not None else None
        data_dir = getattr(mod, "PLUGIN_DATA_DIR", None) if mod is not None else None
        emb_fn = getattr(inst, "_resolve_embedding_provider", None)
        pack_ids = pack_ctx.get("pack_ids") or []
        if callable(search_fn) and callable(get_paths_fn) and callable(emb_fn) and data_dir and pack_ids:
            try:
                pack_contexts = []
                pack_dir_map: dict[str, Path] = {}
                for pid in pack_ids:
                    paths = get_paths_fn(pid)
                    pdir = paths.get("pack_dir") if isinstance(paths, Mapping) else None
                    if pdir:
                        pack_contexts.append({"pack_id": pid, "pack_dir": pdir})
                        pack_dir_map[str(pid)] = Path(str(pdir))
                if pack_contexts:
                    top_k = max(3, int(getattr(inst, "semantic_top_k", 5) or 5))
                    min_score = float(getattr(inst, "semantic_min_score", 0.35) or 0.35)
                    res = search_fn(
                        pack_contexts, data_dir, query, emb_fn,
                        top_k=top_k, min_score=min_score,
                    )
                    if inspect.isawaitable(res):
                        res = await _await_with_timeout(res, timeout=MEME_CALL_TIMEOUT_SEC)
                    cands = (res.get("candidates") if isinstance(res, Mapping) else None) or []
                    resolved_paths = await _resolve_semantic_candidates(
                        inst, ev, search_fn, pack_contexts, pack_dir_map,
                        pack_ctx, cands, fallback_label,
                    )
                    if resolved_paths:
                        fresh = [item for item in resolved_paths[:3] if item[0] not in recent_set]
                        chosen_fp, chosen_lbl = random.choice(fresh or resolved_paths[:3])
                        img, tmp = await _prepare_meme_manager_image(inst, chosen_fp)
                        if img is not None:
                            return img, chosen_fp, (chosen_lbl or fallback_label), ((tmp,) if tmp else ())
            except Exception as e:
                logger.debug("[鱼的心] meme_manager 语义检索降级分类图库: %s", _fmt_exc(e))

    # 2) 分类图库匹配（不依赖向量索引，纯本地零成本）
    raw_map = pack_ctx.get("category_mapping")
    if not isinstance(raw_map, Mapping) or not raw_map:
        raw_map = getattr(inst, "category_mapping", None)
    cat_map: dict[str, str] = {}
    if isinstance(raw_map, Mapping):
        for k, v in raw_map.items():
            ks = str(k or "").strip()
            if ks:
                cat_map[ks] = str(v or "").strip()
    if not cat_map:
        # 兜底扫描图包 memes 目录子文件夹
        roots: list[Path] = []
        pdirs = pack_ctx.get("pack_dirs")
        if isinstance(pdirs, Mapping):
            roots.extend(Path(str(d)) / "memes" for d in pdirs.values() if d)
        elif pack_ctx.get("memes_dir"):
            roots.append(Path(str(pack_ctx["memes_dir"])))
        for root in roots:
            try:
                if root.is_dir():
                    for sub in root.iterdir():
                        if sub.is_dir() and not sub.name.startswith((".", "_")):
                            cat_map.setdefault(sub.name, "")
            except Exception:
                continue
    if not cat_map:
        return None

    scored: list[tuple[int, str]] = []
    for cat, desc in cat_map.items():
        sc = _score_category(cat, desc, keywords, text)
        if sc > 0:
            scored.append((sc, cat))
    scored.sort(key=lambda x: x[0], reverse=True)

    candidate_cats: list[str] = []
    if scored:
        top_score = scored[0][0]
        candidate_cats = [c for s, c in scored if s >= max(1, top_score - 6)][:4]
        random.shuffle(candidate_cats)
        for _, c in scored:
            if c not in candidate_cats:
                candidate_cats.append(c)
    else:
        safe_cats = [c for c, desc in cat_map.items() if _is_safe_fallback_category(c, desc)]
        random.shuffle(safe_cats)
        candidate_cats = safe_cats

    for cat in candidate_cats:
        files = _collect_category_files(inst, ev, pack_ctx, cat)
        if not files:
            continue
        fresh = [f for f in files if f not in recent_set]
        chosen = random.choice(fresh or files)
        img, tmp = await _prepare_meme_manager_image(inst, chosen)
        if img is not None:
            return img, chosen, (fallback_label or cat), ((tmp,) if tmp else ())
    return None


def _is_meme_manager(name: str, root: str, inst: Any) -> bool:
    nl = str(name or "").strip().lower()
    rl = str(root or "").strip().lower()
    if nl == "meme_manager" or "meme_manager" in rl:
        return True
    return callable(getattr(inst, "_resolve_runtime_pack_context", None)) and callable(
        getattr(inst, "_get_category_meme_files", None)
    )


def has_meme_provider(context: Any) -> bool:
    """轻量探测是否装有兼容的表情包插件（零 I/O、零随机消耗）。"""
    if context is None:
        return False
    for name, root, inst in _iter_active_stars(context):
        if callable(getattr(inst, "fish_heart_pick_proactive_meme", None)):
            return True
        if _is_meme_manager(name, root, inst):
            return True
    return False


async def pick_proactive_meme(
    context: Any,
    umo: str,
    meta: Mapping[str, Any] | None = None,
    *,
    persona_id: str = "",
    recent_keys: Sequence[str] = (),
) -> tuple[Any, str, str, tuple[str, ...]] | None:
    """为主动消息挑选 1 张应景表情包：通用协议优先，其次适配 `meme_manager`。

    返回 `(Image, 去重键, 占位标签, 临时文件元组)`；调用方发送结束后需调 `cleanup_meme_temp`。
    """
    if context is None or not umo:
        return None
    query, keywords, fallback_label = build_meme_query(meta)
    text = str((meta or {}).get("text") or "").strip()
    stars = _iter_active_stars(context)
    if not stars:
        return None

    # 1) 通用协议：fish_heart_pick_proactive_meme(umo, query, meta)
    call_meta = dict(meta or {})
    call_meta["keywords"] = list(keywords)
    call_meta["persona_id"] = persona_id
    for name, _root, inst in stars:
        fn = getattr(inst, "fish_heart_pick_proactive_meme", None)
        if not callable(fn):
            continue
        try:
            res = fn(umo, query, call_meta)
            if inspect.isawaitable(res):
                res = await _await_with_timeout(res, timeout=MEME_CALL_TIMEOUT_SEC)
            norm = _normalize_meme_result(res, fallback_label)
            if norm is not None:
                return norm[0], norm[1], norm[2], ()
        except Exception as e:
            logger.debug("[鱼的心] 外部表情协议 %s 调用失败: %s", name, _fmt_exc(e))

    # 2) 内置 meme_manager 纯 getattr 薄适配
    ev = _ProactiveOutboundEvent(context, umo, text=text, persona_id=persona_id)
    for name, root, inst in stars:
        if not _is_meme_manager(name, root, inst):
            continue
        try:
            picked = await _pick_from_meme_manager(
                inst, ev, query, keywords, text, fallback_label, recent_keys
            )
            if picked is not None:
                return picked
        except Exception as e:
            logger.debug("[鱼的心] meme_manager 选图失败，降级纯文字: %s", _fmt_exc(e))
    return None


# ---------------- 语音（TTS）桥接 ----------------


def _is_tts_plugin_name(name: str, root: str, inst: Any) -> bool:
    nl = str(name or "").strip().lower()
    rl = str(root or "").strip().lower()
    cls_l = type(inst).__name__.lower()
    merged = f"{nl} {rl} {cls_l}"
    if any(bad in merged for bad in _TTS_EXCLUDE_NAME_PARTS):
        return False
    return any(kw in merged for kw in _TTS_PLUGIN_NAME_PARTS)


def _find_tts_decorate_hook(inst: Any) -> Any:
    """查找外部语音插件的出站装饰钩子：优先从 AstrBot 注册表按实例精准匹配，兼容自定义方法名。"""
    try:
        from astrbot.core.star.star import star_map
        from astrbot.core.star.star_handler import EventType, star_handlers_registry

        handlers = star_handlers_registry.get_handlers_by_event_type(
            EventType.OnDecoratingResultEvent,
            only_activated=True,
        )
        for h in handlers or ():
            fn = getattr(h, "handler", None)
            if callable(fn) and getattr(fn, "__self__", None) is inst:
                return fn
            mod_path = getattr(h, "handler_module_path", None)
            meta = star_map.get(mod_path) if isinstance(star_map, Mapping) and mod_path else None
            if meta is not None and getattr(meta, "star_cls", None) is inst:
                if callable(fn) and getattr(fn, "__self__", None) is not None:
                    return fn
                hname = str(getattr(h, "handler_name", "") or "").strip()
                bound = getattr(inst, hname, None) if hname else None
                if callable(bound):
                    return bound
    except Exception:
        pass
    hook = getattr(inst, "decorate_reply", None)
    if callable(hook):
        return hook
    hook2 = getattr(inst, "on_decorating_result", None)
    return hook2 if callable(hook2) else None


def _is_tts_plugin(name: str, root: str, inst: Any) -> bool:
    if not _is_tts_plugin_name(name, root, inst):
        return False
    return callable(_find_tts_decorate_hook(inst))


async def _session_tts_allowed(umo: str) -> bool:
    """检查 AstrBot 4.24–4.29 会话级 `/tts` 开关；缺失或异常时静默放行，不阻断降级。

    注：AstrBot 4.30+ 已移除 `SessionServiceManager`，会话级 `/tts` 开关并入
    `context.get_config(umo=umo)["provider_tts_settings"]["enable"]`，由上层先行校验。
    """
    if not umo:
        return True
    try:
        from astrbot.core.star.session_llm_manager import SessionServiceManager
    except Exception:
        return True
    fn = getattr(SessionServiceManager, "is_tts_enabled_for_session", None)
    if not callable(fn):
        return True
    try:
        res = fn(umo)
        if inspect.isawaitable(res):
            res = await _await_with_timeout(res, timeout=SESSION_TTS_CHECK_TIMEOUT_SEC)
        return bool(res)
    except Exception:
        return True


def _normalize_tts_protocol_result(res: Any, text: str) -> tuple[list[Any], bool] | None:
    if res is None or res is False:
        return None
    if _is_comp_type(res, "Record"):
        return [res], False
    if isinstance(res, Mapping):
        if str(res.get("mode") or "").lower() == "text":
            return [], False  # 明确表示本次保持文字（不回退内置 TTS）
        chain = res.get("chain")
        if isinstance(chain, list) and any(_is_comp_type(c, "Record") for c in chain):
            has_plain = any(_is_comp_type(c, "Plain") for c in chain)
            return list(chain), has_plain
        rec = res.get("record")
        if not _is_comp_type(rec, "Record"):
            rec = _make_record_comp(str(res.get("path") or res.get("url") or ""))
        if rec is None:
            return None
        keep_text = bool(res.get("keep_text"))
        out: list[Any] = []
        if keep_text and text:
            plain_cls = _comp_cls("Plain")
            if plain_cls is not None:
                out.append(plain_cls(text))
        out.append(rec)
        return out, keep_text
    if isinstance(res, list) and any(_is_comp_type(c, "Record") for c in res):
        has_plain = any(_is_comp_type(c, "Plain") for c in res)
        return list(res), has_plain
    if isinstance(res, (str, Path)):
        rec = _make_record_comp(str(res))
        if rec is not None:
            return [rec], False
    return None


_TTS_ACTION_PAREN_RE = re.compile(r"（[^（）\n]{0,200}）|\([^()\n]{0,200}\)")


def _strip_action_parens_for_tts(text: str) -> str:
    """剥离供语音合成朗读的成对动作括号（兼容嵌套），避免旁白被念出来。"""
    cur = str(text or "").strip()
    if not cur:
        return ""
    for _ in range(3):
        nxt = _TTS_ACTION_PAREN_RE.sub("", cur)
        if nxt == cur:
            break
        cur = nxt
    return re.sub(r"\s+", " ", cur).strip()


async def _try_builtin_astrbot_tts(
    context: Any, umo: str, text: str, *, display_text: str = ""
) -> tuple[list[Any], bool] | None:
    async_getter = getattr(context, "get_using_tts_provider_async", None)
    sync_getter = getattr(context, "get_using_tts_provider", None)
    getter = async_getter if callable(async_getter) else sync_getter
    if not callable(getter):
        return None
    cfg_getter = getattr(context, "get_config", None)
    cfg = None
    if callable(cfg_getter):
        try:
            cfg = cfg_getter(umo=umo)
        except TypeError:
            try:
                cfg = cfg_getter()
            except Exception:
                cfg = None
        except Exception:
            cfg = None
    if cfg is None:
        cfg = getattr(context, "_config", None)
    tts_cfg = cfg.get("provider_tts_settings") if isinstance(cfg, Mapping) else None
    if isinstance(tts_cfg, Mapping):
        if not bool(tts_cfg.get("enable", False)):
            return None
        if not await _session_tts_allowed(umo):
            return None
        try:
            prob = float(tts_cfg.get("trigger_probability", 1.0))
        except (TypeError, ValueError):
            prob = 1.0
        if prob <= 0.0 or (prob < 1.0 and random.random() > prob):
            return None
        dual = bool(tts_cfg.get("dual_output", False))
    else:
        if not await _session_tts_allowed(umo):
            return None
        dual = False
    async def _call_tts_getter(fn: Any) -> Any:
        try:
            res = fn(umo)
            if inspect.isawaitable(res):
                return await _await_with_timeout(res, timeout=SESSION_TTS_CHECK_TIMEOUT_SEC)
            return res
        except TypeError:
            res = fn()
            if inspect.isawaitable(res):
                return await _await_with_timeout(res, timeout=SESSION_TTS_CHECK_TIMEOUT_SEC)
            return res

    try:
        provider = await _call_tts_getter(getter)
    except NotImplementedError:
        if getter is async_getter and callable(sync_getter):
            try:
                provider = await _call_tts_getter(sync_getter)
            except Exception:
                provider = None
        else:
            provider = None
    except Exception:
        provider = None
    if provider is None:
        return None
    gen = getattr(provider, "get_audio", None)
    if not callable(gen):
        return None
    try:
        audio_ref = gen(text)
        if inspect.isawaitable(audio_ref):
            audio_ref = await _await_with_timeout(audio_ref, timeout=TTS_CALL_TIMEOUT_SEC)
    except Exception as e:
        logger.debug("[鱼的心] AstrBot 内置 TTS 合成失败，降级文字: %s", _fmt_exc(e))
        return None
    rec = _make_record_comp(str(audio_ref or ""))
    if rec is None:
        return None
    out: list[Any] = []
    shown = display_text or text
    if dual and shown:
        plain_cls = _comp_cls("Plain")
        if plain_cls is not None:
            out.append(plain_cls(shown))
    out.append(rec)
    return out, dual


async def build_proactive_tts_chain(
    context: Any,
    umo: str,
    text: str,
    meta: Mapping[str, Any] | None = None,
    *,
    persona_id: str = "",
) -> tuple[list[Any], bool] | None:
    """为主动文本构造语音发送链（含 Record 组件）。返回 `(chain, keep_text)` 或 `None`（走文字）。"""
    clean = str(text or "").strip()
    if context is None or not umo or not clean:
        return None
    # 仅剥离送给语音合成的动作括号；展示文字（Plain / 降级文字）保留原文。
    spoken = _strip_action_parens_for_tts(clean)
    if not spoken:
        return None
    stars = _iter_active_stars(context)

    # 1) 通用语音协议：fish_heart_tts_proactive(umo, text, meta)
    call_meta = dict(meta or {})
    call_meta["persona_id"] = persona_id
    call_meta["text"] = spoken
    for name, _root, inst in stars:
        fn = getattr(inst, "fish_heart_tts_proactive", None)
        if not callable(fn):
            continue
        try:
            res = fn(umo, spoken, call_meta)
            if inspect.isawaitable(res):
                res = await _await_with_timeout(res, timeout=TTS_CALL_TIMEOUT_SEC)
            norm = _normalize_tts_protocol_result(res, clean)
            if norm is not None:
                chain, keep_text = norm
                return (chain, keep_text) if chain else None
        except Exception as e:
            logger.debug("[鱼的心] 外部语音协议 %s 调用失败: %s", name, _fmt_exc(e))

    # 2) 精准触发已装外部语音插件（如 breeze_tts）的出站装饰钩子
    external_evaluated = False
    for name, root, inst in stars:
        if not _is_tts_plugin(name, root, inst):
            continue
        ev = _ProactiveOutboundEvent(context, umo, text=spoken, persona_id=persona_id)
        enabled_fn = getattr(inst, "_voice_enabled", None)
        if callable(enabled_fn):
            try:
                if not bool(enabled_fn()):
                    continue
            except Exception:
                continue
        allowed_fn = getattr(inst, "_allowed_here", None)
        if callable(allowed_fn):
            try:
                if not bool(allowed_fn(ev)):
                    external_evaluated = True
                    continue
            except Exception:
                continue
        hook = _find_tts_decorate_hook(inst)
        if not callable(hook):
            continue
        external_evaluated = True
        try:
            res = hook(ev)
            if inspect.isawaitable(res):
                await _await_with_timeout(res, timeout=TTS_CALL_TIMEOUT_SEC)
            out_res = ev.get_result()
            chain = list(getattr(out_res, "chain", None) or [])
            if any(_is_comp_type(c, "Record") for c in chain):
                has_plain = any(_is_comp_type(c, "Plain") for c in chain)
                if has_plain and clean != spoken:
                    plain_idxs = [i for i, c in enumerate(chain) if _is_comp_type(c, "Plain")]
                    if (
                        len(plain_idxs) == 1
                        and str(getattr(chain[plain_idxs[0]], "text", "") or "").strip() == spoken
                    ):
                        plain_cls = _comp_cls("Plain")
                        if plain_cls is not None:
                            chain[plain_idxs[0]] = plain_cls(clean)
                return chain, has_plain
        except Exception as e:
            logger.debug("[鱼的心] 外部语音插件 %s 装饰失败，降级文字: %s", name, _fmt_exc(e))

    # 3) 仅在没有启用的外部语音插件做出决策时，回退 AstrBot 内置 TTS
    if not external_evaluated:
        return await _try_builtin_astrbot_tts(context, umo, spoken, display_text=clean)
    return None
