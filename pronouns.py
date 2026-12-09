"""鱼主与鱼的性别及代词适配：纯标准库单次扫描替换模块。

设计要点：
1. 源码内部统一沿用基准约定：「她」= 鱼，「他」/「鱼主」= 鱼主。
2. 全部替换采用单次正则扫描（simultaneous replacement），彻底避免
   「男鱼 × 女鱼主」或自定义称呼含「他 / 她」（如「她哥」「吉他手」）时的二次覆盖。
3. 精确保护常见非指代合成词（其他/他们/她们/他人/吉他/利他/排他等），
   且调用方仅对插件文案模板调用，绝不篡改用户聊天原文与自定义人设。
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

try:
    from astrbot.api import logger
except Exception:  # pragma: no cover - 离线单测无 astrbot 桩时静默降级
    class _NullLogger:
        def debug(self, *args: Any, **kwargs: Any) -> None:
            pass

        def info(self, *args: Any, **kwargs: Any) -> None:
            pass

        def warning(self, *args: Any, **kwargs: Any) -> None:
            pass

        def error(self, *args: Any, **kwargs: Any) -> None:
            pass

    logger = _NullLogger()  # type: ignore[assignment]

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


_GENDER_FEMALE_TOKENS: frozenset[str] = frozenset({
    "female", "f", "girl", "woman", "女", "女性", "女生", "女孩", "她",
})
_GENDER_MALE_TOKENS: frozenset[str] = frozenset({
    "male", "m", "boy", "man", "男", "男性", "男生", "男孩", "他",
})
_GENDER_NEUTRAL_TOKENS: frozenset[str] = frozenset({
    "neutral", "n", "none", "other", "ta", "中性", "不指定", "保密", "未知",
})
_GENDER_KEEP_TOKENS: frozenset[str] = frozenset({
    "", "-", "_", "—", "略", "不改", "保持", "继承", "空", "keep",
})
_GENDER_RESET_TOKENS: frozenset[str] = frozenset({
    "reset", "重置", "恢复默认", "恢复", "默认", "清除", "clear", "default",
})
_GENDER_SKIP_TOKENS: frozenset[str] = _GENDER_KEEP_TOKENS | _GENDER_RESET_TOKENS
_GENDER_ROLE_PAIR_RE = re.compile(
    r"^(?:(鱼主|主人|自己|我|你|鱼|角色|人设)(?:\s*[=＝:：]\s*|\s*)"
    r"|(owner|me|bot|ai|fish)\s*[=＝:：]\s*)"
    r"([^=＝:：\s].*)$",
    re.IGNORECASE,
)
_OWNER_ROLE_KEYS: frozenset[str] = frozenset({"鱼主", "主人", "自己", "我", "你", "owner", "me"})
_FISH_ROLE_KEYS: frozenset[str] = frozenset({"鱼", "角色", "人设", "bot", "ai", "fish"})


def parse_gender_token(raw: Any) -> str:
    """严格解析性别词为 female / male / neutral；无法识别时返回空串（不做默认回退）。"""
    if raw is None or isinstance(raw, bool):
        return ""
    s = str(raw).strip().lower()
    if s in _GENDER_FEMALE_TOKENS:
        return "female"
    if s in _GENDER_MALE_TOKENS:
        return "male"
    if s in _GENDER_NEUTRAL_TOKENS:
        return "neutral"
    return ""


def norm_gender(raw: Any, default: str = "female") -> str:
    """规范化性别配置值为 female / male / neutral。"""
    parsed = parse_gender_token(raw)
    if parsed:
        return parsed
    return default if default in VALID_GENDERS else "female"


def _classify_gender_slot_token(raw: str) -> tuple[str | None, bool]:
    """把单边值词解析为 `(value, ok)`：

    - `None, True`：显式省略/不改（如空串、`-`、`不改`）
    - `"", True`：显式重置/默认（如 `默认`、`重置`、`reset`）
    - `"female"|"male"|"neutral", True`：合法性别值
    - `None, False`：无法识别的非法词
    """
    s = str(raw or "").strip()
    low = s.lower()
    if low in _GENDER_KEEP_TOKENS:
        return None, True
    if low in _GENDER_RESET_TOKENS:
        return "", True
    g = parse_gender_token(s)
    if g:
        return g, True
    return None, False


def _match_role_kv_token(tok: str) -> tuple[str, str] | None:
    m = _GENDER_ROLE_PAIR_RE.match(tok)
    if not m:
        return None
    role = (m.group(1) or m.group(2) or "").strip().lower()
    val_raw = (m.group(3) or "").strip()
    if not role or not val_raw:
        return None
    return role, val_raw


def _parse_gender_pair_core(
    raw: Any, *, strict: bool
) -> tuple[str | None, str | None, str]:
    """统一双性别表达式解析器（支持配置宽松模式与命令严格模式）。"""
    if raw is None or isinstance(raw, bool):
        return None, None, ""
    text = str(raw).strip()
    if not text:
        return None, None, ""

    # 1) 斜杠对（支持半角 / 与全角 ／）；若任一段带角色前缀（如「鱼=女 / 我=男」「鱼男/我女」）转入键控解析
    if "/" in text or "／" in text:
        slash_parts = re.split(r"[/／]", text)
        role_prefixed = False
        for seg in slash_parts:
            seg_s = seg.strip()
            if not seg_s:
                continue
            if _match_role_kv_token(seg_s) is not None:
                role_prefixed = True
                break
            sub = seg_s.split(maxsplit=1)
            if len(sub) == 2 and sub[0].rstrip(":：=＝").strip().lower() in (_OWNER_ROLE_KEYS | _FISH_ROLE_KEYS):
                role_prefixed = True
                break
        if not role_prefixed:
            if strict and len(slash_parts) > 2:
                return None, None, text
            left = slash_parts[0].strip()
            right = slash_parts[1].strip() if len(slash_parts) > 1 else ""
            if not strict and len(slash_parts) > 2:
                right = "/".join(slash_parts[1:]).strip()
            fg_v, fg_ok = _classify_gender_slot_token(left)
            og_v, og_ok = _classify_gender_slot_token(right)
            if strict:
                if not fg_ok:
                    return None, None, left
                if not og_ok:
                    return None, None, right
                if fg_v is None and og_v is None:
                    return None, None, text
            return (fg_v if fg_ok else None), (og_v if og_ok else None), ""
        # 带角色前缀的斜杠写法直接将斜杠视作分隔符交由下方键控解析
        tokens = [t.strip() for t in re.split(r"[,，、/／\s]+", text) if t.strip()]
    else:
        tokens = [t.strip() for t in re.split(r"[,，、\s]+", text) if t.strip()]

    if not tokens:
        return None, None, ""

    fg: str | None = None
    og: str | None = None
    saw_keyed = False
    bare_tokens: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        kv = _match_role_kv_token(tok)
        if kv is not None:
            role, val_raw = kv
            val, ok = _classify_gender_slot_token(val_raw)
            if ok:
                saw_keyed = True
                if role in _OWNER_ROLE_KEYS:
                    og = val
                elif role in _FISH_ROLE_KEYS:
                    fg = val
                i += 1
                continue
            if strict:
                return None, None, tok
        # 兼容空格拆开的「鱼 男」「我 女」「鱼主: 女」「鱼 重置」
        role_only = tok.rstrip(":：=＝").strip().lower()
        if (
            (role_only in _OWNER_ROLE_KEYS or role_only in _FISH_ROLE_KEYS)
            and i + 1 < len(tokens)
        ):
            nxt = tokens[i + 1].strip()
            val, ok = _classify_gender_slot_token(nxt)
            if ok:
                saw_keyed = True
                if role_only in _OWNER_ROLE_KEYS:
                    og = val
                else:
                    fg = val
                i += 2
                continue
            if strict:
                return None, None, nxt
        bare_tokens.append(tok)
        i += 1

    if saw_keyed:
        if strict and bare_tokens:
            return None, None, bare_tokens[0]
        return fg, og, ""

    if len(bare_tokens) == 1:
        t0 = bare_tokens[0]
        v0, ok0 = _classify_gender_slot_token(t0)
        if strict and not ok0:
            return None, None, t0
        return (v0 if ok0 else None), None, ""
    if len(bare_tokens) >= 2:
        if strict and len(bare_tokens) > 2:
            return None, None, bare_tokens[2]
        t0, t1 = bare_tokens[0], bare_tokens[1]
        v0, ok0 = _classify_gender_slot_token(t0)
        v1, ok1 = _classify_gender_slot_token(t1)
        if strict:
            if not ok0:
                return None, None, t0
            if not ok1:
                return None, None, t1
        return (v0 if ok0 else None), (v1 if ok1 else None), ""
    return None, None, ""


def parse_gender_pair_spec(raw: Any) -> tuple[str, str]:
    """解析单人格性别覆盖表达式为 `(fish_gender, owner_gender)`，未指定项返回空串。

    支持写法：
    - `女/男`、`男 / 女`、`女／不指定`（斜杠前为鱼、斜杠后为鱼主）
    - `/女`（只改鱼主）、`男/` 或 `男`（只改鱼）、`默认/女`（只改鱼主）
    - `男 女`、`男, 女`（两个无前缀性别词依次对应鱼、鱼主）
    - `鱼女, 鱼主男`、`鱼=男, 我=女`、`鱼＝男, 我＝女`、`鱼=女 / 我=男`、`fish=male owner=female`
    """
    fg, og, _ = _parse_gender_pair_core(raw, strict=False)
    return (fg or ""), (og or "")


def parse_gender_pair_spec_strict(raw: Any) -> tuple[str | None, str | None, str]:
    """严格解析聊天命令的双性别表达式，返回 `(fish_val, owner_val, bad_token)`。

    - `None` 表示未改动；`""` 表示显式恢复默认；`"female"|"male"|"neutral"` 表示显式设定；
    - 任一字段无法识别或出现多余非法段时返回 `(None, None, bad_token)`，绝不静默丢弃半边。
    """
    return _parse_gender_pair_core(raw, strict=True)


_SCOPE_SPLIT_RE = re.compile(r"[:：]")
_SCOPE_KEY_DELIM_RE = re.compile(r"[:：;；,，、\r\n]+")
_SCOPE_WILDCARD_KEYS: frozenset[str] = frozenset({"*", "＊", "全部", "通用", "all"})
_SCOPE_DEFAULT_KEYS: frozenset[str] = frozenset({"默认", "默认人格", "default"})
_ROLE_KEY_GUARD: frozenset[str] = _OWNER_ROLE_KEYS | _FISH_ROLE_KEYS
_SCOPE_OUTER_PAIRS: tuple[tuple[str, str], ...] = (
    ('"', '"'), ("'", "'"), ("“", "”"), ("‘", "’"),
    ("「", "」"), ("『", "』"), ("（", "）"), ("(", ")"),
    ("【", "】"), ("《", "》"),
)


def _peel_scope_outer_pairs(text: str) -> str:
    s = str(text or "").strip()
    while len(s) >= 2:
        peeled = False
        for left, right in _SCOPE_OUTER_PAIRS:
            if s.startswith(left) and s.endswith(right):
                inner = s[len(left) : -len(right)].strip()
                if left != right:
                    depth = 0
                    balanced = True
                    for ch in inner:
                        if ch == left:
                            depth += 1
                        elif ch == right:
                            depth -= 1
                            if depth < 0:
                                balanced = False
                                break
                    if not balanced or depth != 0:
                        continue
                s = inner
                peeled = True
                break
        if not peeled:
            break
    return s


def _split_scope_clause(segment: str) -> tuple[str, str] | None:
    s = str(segment or "").strip()
    if not s:
        return None
    m = _SCOPE_SPLIT_RE.search(s)
    if not m:
        return None
    lhs_raw = _CTRL_AND_INVIS_RE.sub("", s[: m.start()]).strip()
    lhs = _peel_scope_outer_pairs(lhs_raw)
    if not lhs:
        return None
    rhs = s[m.end() :].strip()
    return lhs, rhs


def format_gender_pair_spec(fish_gender: Any = "", owner_gender: Any = "") -> str:
    """将 `(fish_gender, owner_gender)` 格式化为配置页人类可读写法（如 `女/男`、`男`、`/女`）。"""
    fg = parse_gender_token(fish_gender) if str(fish_gender or "").strip() else ""
    og = parse_gender_token(owner_gender) if str(owner_gender or "").strip() else ""
    fl = GENDER_LABEL[fg] if fg else ""
    ol = GENDER_LABEL[og] if og else ""
    if fl and ol:
        return f"{fl}/{ol}"
    if fl:
        return fl
    if ol:
        return f"/{ol}"
    return ""


def sanitize_persona_scope_key(raw: Any) -> str:
    """清洗写入 `identity.persona_genders` 的人格键名，去除控制字符与分隔符防止注入串句。"""
    if raw is None or isinstance(raw, bool):
        return ""
    s = _CTRL_AND_INVIS_RE.sub("", str(raw))
    s = _SCOPE_KEY_DELIM_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return _peel_scope_outer_pairs(s)


def split_persona_gender_clauses(raw: Any) -> list[str]:
    """将 `identity.persona_genders` 原文按子句拆分（与读取解析完全同源，保护含冒号角色键逗号不误切）。"""
    if not isinstance(raw, str) or not raw.strip():
        return []
    if not _SCOPE_SPLIT_RE.search(raw):
        return [raw.strip()]
    clauses: list[str] = []
    for line in re.split(r"[;；\r\n]+", raw):
        seg = line.strip()
        if not seg:
            continue
        pieces = re.split(r"[,，、]+(?=\s*[^,，、;；\r\n:：]{1,32}[:：])", seg)
        buf = ""
        for pc in pieces:
            p = pc.strip()
            if not p:
                continue
            sp = _split_scope_clause(p)
            if buf and sp is not None and sp[0].strip().lower() in _ROLE_KEY_GUARD:
                buf = f"{buf}, {p}"
            else:
                if buf:
                    clauses.append(buf)
                buf = p
        if buf:
            clauses.append(buf)
    return clauses


def _classify_persona_gender_clauses(
    raw: Any, *, known_exact_keys: set[str] | None = None
) -> list[dict[str, Any]]:
    """把配置原文拆解为保留原文顺序的结构化子句列表（scoped / unscoped）。"""
    clauses = split_persona_gender_clauses(raw)
    if not clauses:
        return []
    known = {str(k).strip().lower() for k in (known_exact_keys or set()) if str(k).strip()}
    temp: list[dict[str, Any]] = []
    has_definite_scoped = False
    for c in clauses:
        sp = _split_scope_clause(c)
        if sp is not None:
            lhs, rhs = sp
            lhs_k = lhs.strip().lower()
            if lhs_k in _ROLE_KEY_GUARD and "/" not in rhs and "／" not in rhs:
                if re.search(r"[,，、\s]", rhs):
                    fg, og = parse_gender_pair_spec(c)
                    temp.append({
                        "raw": c, "kind": "unscoped", "key": "", "label": "",
                        "fg": fg, "og": og,
                    })
                    continue
                if parse_gender_token(rhs):
                    temp.append({
                        "raw": c, "kind": "role_ambig", "key": lhs_k, "label": lhs.strip(),
                        "rhs": rhs, "fg": "", "og": "",
                    })
                    continue
            fg, og = parse_gender_pair_spec(rhs)
            if fg or og:
                has_definite_scoped = True
            temp.append({
                "raw": c, "kind": "scoped", "key": lhs_k, "label": lhs.strip(),
                "fg": fg, "og": og,
            })
        else:
            fg, og = parse_gender_pair_spec(c)
            temp.append({
                "raw": c, "kind": "unscoped", "key": "", "label": "",
                "fg": fg, "og": og,
            })

    out: list[dict[str, Any]] = []
    for row in temp:
        if row["kind"] == "role_ambig":
            if has_definite_scoped or row["key"] in known:
                fg, og = parse_gender_pair_spec(row["rhs"])
                out.append({
                    "raw": row["raw"], "kind": "scoped",
                    "key": row["key"], "label": row["label"],
                    "fg": fg, "og": og,
                })
            else:
                fg, og = parse_gender_pair_spec(row["raw"])
                out.append({
                    "raw": row["raw"], "kind": "unscoped",
                    "key": "", "label": "", "fg": fg, "og": og,
                })
        else:
            out.append(row)
    return out


def update_persona_genders_text(
    raw: Any,
    *,
    match_keys: Iterable[str],
    write_key: str,
    fish_gender: Any = None,
    owner_gender: Any = None,
    fallback_match_keys: Iterable[str] = (),
    inherit_fish: Any = "",
    inherit_owner: Any = "",
) -> str:
    """按人格增量更新或移除 `identity.persona_genders` 配置串，完整保留其他人格与兜底条款。

    - `fish_gender` / `owner_gender` 传 `None` 表示保持原项不变，`""` 表示清除该边，
      合法性别词（女/男/不指定/female/male/neutral）表示设为对应性别，非法非空词抛 `ValueError`。
    - `fallback_match_keys` 用于命名默认人格附带匹配 `默认:` 条款：合并原值与键名时严格遵守
      「精确 `match_keys` > `fallback_match_keys`」，避免排在前面的 `默认:` 覆盖该人格精确值。
    - `inherit_fish` / `inherit_owner` 若传入当前人格继承的兜底值（通配符或全局默认），
      当某边结果与继承值一致时自动剪除该边；若两边均为空则删除该人格条款，避免留下冗余条目。
    - 若新增条款则自动放在通配/兜底条款之前。
    """
    req_f: str | None = None
    if fish_gender is not None:
        raw_fg = str(fish_gender).strip()
        if not raw_fg:
            req_f = ""
        else:
            parsed = parse_gender_token(raw_fg)
            if not parsed:
                raise ValueError(f"无法识别的鱼性别：{raw_fg}（可选：女 / 男 / 不指定）")
            req_f = parsed

    req_o: str | None = None
    if owner_gender is not None:
        raw_og = str(owner_gender).strip()
        if not raw_og:
            req_o = ""
        else:
            parsed = parse_gender_token(raw_og)
            if not parsed:
                raise ValueError(f"无法识别的鱼主性别：{raw_og}（可选：男 / 女 / 不指定）")
            req_o = parsed

    if req_f is None and req_o is None:
        return str(raw or "").strip()

    exact_set = {str(k).strip().lower() for k in match_keys if str(k).strip()}
    fb_set = {
        str(k).strip().lower()
        for k in fallback_match_keys
        if str(k).strip() and str(k).strip().lower() not in exact_set
    }
    clean_wkey = sanitize_persona_scope_key(write_key)
    if clean_wkey and clean_wkey.lower() not in fb_set:
        exact_set.add(clean_wkey.lower())
    all_match = exact_set | fb_set

    rows = _classify_persona_gender_clauses(raw, known_exact_keys=all_match)
    exact_f = ""
    exact_o = ""
    fb_f = ""
    fb_o = ""
    first_idx: int | None = None
    exact_label = ""
    fb_label = ""
    kept: list[tuple[int, dict[str, Any]]] = []
    for idx, row in enumerate(rows):
        if row["kind"] == "scoped" and row["key"] in all_match:
            if first_idx is None:
                first_idx = len(kept)
            if row["key"] in exact_set:
                if not exact_label:
                    exact_label = row["label"]
                if not exact_f and row["fg"]:
                    exact_f = row["fg"]
                if not exact_o and row["og"]:
                    exact_o = row["og"]
            else:
                if not fb_label:
                    fb_label = row["label"]
                if not fb_f and row["fg"]:
                    fb_f = row["fg"]
                if not fb_o and row["og"]:
                    fb_o = row["og"]
            continue
        kept.append((idx, row))

    old_f = exact_f or fb_f
    old_o = exact_o or fb_o
    new_f = old_f if req_f is None else req_f
    new_o = old_o if req_o is None else req_o
    inh_f = parse_gender_token(inherit_fish) if inherit_fish else ""
    inh_o = parse_gender_token(inherit_owner) if inherit_owner else ""
    if inh_f and new_f == inh_f:
        new_f = ""
    if inh_o and new_o == inh_o:
        new_o = ""
    spec = format_gender_pair_spec(new_f, new_o)

    out_clauses: list[str] = []
    for _, r in kept:
        # 若此前仅有无前缀冒号角色写法（如「我: 女」），一旦并列写入具名人格条款必须归一化为无冒号兜底（如「/女」），
        # 否则读回时会被误归类为名为「我」的具名人格导致兜底失效。
        if spec and r["kind"] == "unscoped" and _SCOPE_SPLIT_RE.search(r["raw"]):
            canon_u = format_gender_pair_spec(r["fg"], r["og"])
            if canon_u:
                out_clauses.append(canon_u)
                continue
        out_clauses.append(r["raw"])

    if spec:
        label = (
            sanitize_persona_scope_key(exact_label)
            or clean_wkey
            or sanitize_persona_scope_key(fb_label)
        )
        if not label:
            raise ValueError("无法确定人格标识")
        if label.lower() in _SCOPE_WILDCARD_KEYS:
            raise ValueError("不支持使用通配符作为单人格标识")
        # 若人格标识本身与角色键重名（如 ai / bot / fish / 鱼 / 我）且仅写单边鱼性别（不含 `/`），
        # 补尾斜杠写成「ai: 男/」避免读回时被误归类为无前缀角色兜底而泄漏到其他人格。
        out_spec = (
            f"{spec}/"
            if (label.lower() in _ROLE_KEY_GUARD and "/" not in spec and "／" not in spec)
            else spec
        )
        entry_text = f"{label}: {out_spec}"
        if first_idx is not None:
            out_clauses.insert(first_idx, entry_text)
        else:
            # 新增条款插在通配符/无前缀兜底之前，保持配置清晰
            tail_idx = len(kept)
            for pos, (_, r) in enumerate(kept):
                if r["kind"] == "unscoped" or (
                    r["kind"] == "scoped" and r["key"] in _SCOPE_WILDCARD_KEYS
                ):
                    tail_idx = pos
                    break
            out_clauses.insert(tail_idx, entry_text)

    return "; ".join(c for c in out_clauses if c)


def clear_single_heart_gender_clauses(
    raw: Any,
    *,
    clear_fish: bool = False,
    clear_owner: bool = False,
) -> str:
    """单心模式修改全局性别时，清理 `identity.persona_genders` 中会遮盖单心的兜底条款（保留命名人格条款）。"""
    if (not clear_fish and not clear_owner) or not isinstance(raw, str) or not raw.strip():
        return str(raw or "").strip()
    rows = _classify_persona_gender_clauses(raw)
    out: list[str] = []
    for row in rows:
        is_single_effective = (
            row["kind"] == "unscoped"
            or (
                row["kind"] == "scoped"
                and (row["key"] in _SCOPE_DEFAULT_KEYS or row["key"] in _SCOPE_WILDCARD_KEYS)
            )
        )
        if not is_single_effective:
            out.append(row["raw"])
            continue
        nf = "" if clear_fish else row["fg"]
        no = "" if clear_owner else row["og"]
        spec = format_gender_pair_spec(nf, no)
        if not spec:
            continue
        if row["kind"] == "scoped" and row["label"]:
            out.append(f"{row['label']}: {spec}")
        else:
            out.append(spec)
    return "; ".join(out)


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


# --------------------------------------------------------------------------- #
# 按人格 / 单心独立持久化性别覆盖（独立于 state.json，不触碰未建档人格，/心 reset 不丢）
# --------------------------------------------------------------------------- #

_OVERRIDE_VERSION = 1
_OVERRIDE_DEFAULT_PID = "default"
_OVERRIDE_NONE_SENTINEL = "[%NONE]"
_OVERRIDE_CORRUPT_KEEP = 5


def _canon_override_pid(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return _OVERRIDE_DEFAULT_PID
    text = str(raw).strip()
    if not text or text.upper() == _OVERRIDE_NONE_SENTINEL:
        return _OVERRIDE_DEFAULT_PID
    return text


def _clean_gender_slot(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {"fish_gender": "", "owner_gender": ""}
    return {
        "fish_gender": parse_gender_token(raw.get("fish_gender")),
        "owner_gender": parse_gender_token(raw.get("owner_gender")),
    }


class GenderOverrideStore:
    """按人格（及单心模式）独立保存鱼与鱼主性别覆盖的纯标准库存储。

    文件：`data_dir/identity_overrides.json`（未写入过覆盖前绝不自动建文件）。
    """

    def __init__(self, data_dir: str) -> None:
        self.data_dir = str(data_dir or "")
        self.path = os.path.join(self.data_dir, "identity_overrides.json") if self.data_dir else ""
        self._data: dict[str, Any] = {
            "version": _OVERRIDE_VERSION,
            "single": {"fish_gender": "", "owner_gender": ""},
            "personas": {},
        }
        self._io_blocked = False
        self._load()

    def _empty_data(self) -> dict[str, Any]:
        return {
            "version": _OVERRIDE_VERSION,
            "single": {"fish_gender": "", "owner_gender": ""},
            "personas": {},
        }

    def _backup_corrupt(self) -> None:
        if not self.path or not os.path.isfile(self.path):
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        bak = f"{self.path}.corrupt-{stamp}"
        try:
            os.replace(self.path, bak)
        except OSError:
            return
        try:
            parent = os.path.dirname(self.path)
            base = os.path.basename(self.path) + ".corrupt-"
            olds = sorted(
                os.path.join(parent, f)
                for f in os.listdir(parent)
                if f.startswith(base)
            )
            for p in olds[:-_OVERRIDE_CORRUPT_KEEP]:
                try:
                    os.remove(p)
                except OSError:
                    pass
        except OSError:
            pass

    def _load(self) -> None:
        self._data = self._empty_data()
        self._io_blocked = False
        if not self.path or not os.path.isfile(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logger.warning("[鱼的心] identity_overrides.json 损坏，已备份并重建: %s", e)
            self._backup_corrupt()
            return
        except OSError as e:
            self._io_blocked = True
            logger.warning("[鱼的心] 读取 identity_overrides.json 失败，已启用写保护: %s", e)
            return
        if not isinstance(raw, Mapping):
            self._backup_corrupt()
            return
        single = _clean_gender_slot(raw.get("single"))
        personas_out: dict[str, dict[str, str]] = {}
        raw_personas = raw.get("personas")
        if isinstance(raw_personas, Mapping):
            for k, v in raw_personas.items():
                pid = _canon_override_pid(k)
                slot = _clean_gender_slot(v)
                if slot["fish_gender"] or slot["owner_gender"]:
                    personas_out[pid] = slot
        self._data = {
            "version": _OVERRIDE_VERSION,
            "single": single,
            "personas": personas_out,
        }

    def _save(self) -> None:
        if not self.path:
            return
        if self._io_blocked:
            raise OSError("identity_overrides.json 读取异常，写保护已阻止覆盖")
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = f"{self.path}.tmp.{os.getpid()}.{int(time.time() * 1000)}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise

    def get(self, persona_id: Any = "", *, multi_persona: bool = False) -> dict[str, str]:
        if not multi_persona:
            return dict(_clean_gender_slot(self._data.get("single")))
        pid = _canon_override_pid(persona_id)
        personas = self._data.get("personas")
        if isinstance(personas, Mapping):
            return dict(_clean_gender_slot(personas.get(pid)))
        return {"fish_gender": "", "owner_gender": ""}

    def set(
        self,
        persona_id: Any = "",
        *,
        multi_persona: bool = False,
        fish_gender: Any = None,
        owner_gender: Any = None,
    ) -> dict[str, str]:
        cur = self.get(persona_id, multi_persona=multi_persona)
        if fish_gender is None and owner_gender is None:
            return dict(cur)
        prev = dict(cur)
        if fish_gender is not None:
            raw_fg = str(fish_gender).strip()
            if not raw_fg:
                cur["fish_gender"] = ""
            else:
                parsed = parse_gender_token(raw_fg)
                if not parsed:
                    raise ValueError(f"无法识别的鱼性别：{raw_fg}（可选：女 / 男 / 不指定）")
                cur["fish_gender"] = parsed
        if owner_gender is not None:
            raw_og = str(owner_gender).strip()
            if not raw_og:
                cur["owner_gender"] = ""
            else:
                parsed = parse_gender_token(raw_og)
                if not parsed:
                    raise ValueError(f"无法识别的鱼主性别：{raw_og}（可选：男 / 女 / 不指定）")
                cur["owner_gender"] = parsed

        if cur == prev and not (self.path and os.path.isfile(self.path)):
            return dict(cur)

        if not multi_persona:
            old_single = dict(_clean_gender_slot(self._data.get("single")))
            self._data["single"] = cur
            try:
                self._save()
            except Exception:
                self._data["single"] = old_single
                raise
        else:
            pid = _canon_override_pid(persona_id)
            personas = self._data.setdefault("personas", {})
            had_old = pid in personas
            old_slot = dict(personas[pid]) if had_old else None
            if cur["fish_gender"] or cur["owner_gender"]:
                personas[pid] = cur
            else:
                personas.pop(pid, None)
            try:
                self._save()
            except Exception:
                if had_old and old_slot is not None:
                    personas[pid] = old_slot
                else:
                    personas.pop(pid, None)
                raise
        return dict(cur)

    def reset(
        self,
        persona_id: Any = "",
        *,
        multi_persona: bool = False,
        field: str = "both",
    ) -> dict[str, str]:
        f = str(field or "both").strip().lower()
        cur = self.get(persona_id, multi_persona=multi_persona)
        had_any = bool(cur["fish_gender"] or cur["owner_gender"])
        if f in ("both", "all", ""):
            if not had_any and not (self.path and os.path.isfile(self.path)):
                return {"fish_gender": "", "owner_gender": ""}
            return self.set(
                persona_id,
                multi_persona=multi_persona,
                fish_gender="",
                owner_gender="",
            )
        if f == "fish":
            if not cur["fish_gender"] and not (self.path and os.path.isfile(self.path)):
                return cur
            return self.set(persona_id, multi_persona=multi_persona, fish_gender="")
        if f == "owner":
            if not cur["owner_gender"] and not (self.path and os.path.isfile(self.path)):
                return cur
            return self.set(persona_id, multi_persona=multi_persona, owner_gender="")
        raise ValueError(f"不支持的重置项：{field}")
