"""AstrBot 多人格独立心境存储与人格探测模块（纯标准库，零硬依赖）。

职责：
1. 人格 ID 规范化与跨平台安全文件名映射（兼容中文、斜杠、冒号、空格及 Windows 限制，无碰撞无路径穿越）；
2. 纯 getattr 探测 AstrBot `persona_manager` / `conversation_manager`（兼容 4.24.2–4.29+ 同步/异步接口）；
3. `PersonaStore` 多档持久化：老档 `state.json` 无损幂等迁移、原子写盘 + `.bak` 自动备份 +
   坏档 `.corrupt-YYYYmmdd_HHMMSS` 留档（上限可配，默认 5 份）+ 单人格独立 I/O 读错误写保护；
4. 严格纯读 `peek_state` / `has_saved_state`（绝不给未互动人格落盘或建脏缓存）；
5. 会话绑定记录、休眠冻结与唤醒对齐（防休眠期暴补跳与误扣未回惩罚）及面板下拉目录构建。
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import os
import re
import time
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, Callable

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

DEFAULT_PERSONA_KEY = "default"
DEFAULT_PERSONA_NAME = "默认人格"
NONE_PERSONA_SENTINEL = "[%NONE]"
STATE_CORRUPT_KEEP = 5

_INDEX_VERSION = 1
_DORMANT_STATE_KEY = "_dormant_since"
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")

__all__ = [
    "DEFAULT_PERSONA_KEY",
    "DEFAULT_PERSONA_NAME",
    "NONE_PERSONA_SENTINEL",
    "STATE_CORRUPT_KEEP",
    "normalize_persona_id",
    "persona_file_stem",
    "extract_persona_id",
    "extract_persona_name",
    "list_astrbot_personas",
    "resolve_default_persona_id",
    "resolve_session_persona_id",
    "wake_from_dormant",
    "PersonaStore",
]


def _fmt_exc(exc: BaseException) -> str:
    name = type(exc).__name__
    msg = str(exc).strip()
    return f"{name}: {msg}" if msg else name


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _is_none_sentinel(raw: Any) -> bool:
    if raw is None or isinstance(raw, bool):
        return False
    return str(raw).strip().upper() == NONE_PERSONA_SENTINEL


def _get_conversation_manager(context: Any) -> Any:
    """兼容读取 AstrBot 对话管理器：4.30+ 优先 `context.conversations`，旧版回退 `conversation_manager`。"""
    if context is None:
        return None
    for attr in ("conversations", "conversation_manager"):
        cm = getattr(context, attr, None)
        if cm is not None and (
            callable(getattr(cm, "get_curr_conversation_id", None))
            or callable(getattr(cm, "get_conversation", None))
            or callable(getattr(cm, "create_event_writer", None))
        ):
            return cm
    return getattr(context, "conversation_manager", None) or getattr(
        context, "conversations", None
    )


def _resolver_accepts_conv_pid(resolver: Any) -> bool:
    """判断 `resolve_selected_persona` 是否接受 `conversation_persona_id`（4.24–4.29 为 True，4.30+ 为 False）。"""
    if not callable(resolver):
        return False
    try:
        params = inspect.signature(resolver).parameters
        return "conversation_persona_id" in params or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
        )
    except (TypeError, ValueError):
        return True


async def _call_resolve_selected_persona(
    resolver: Any,
    *,
    umo: str,
    conversation_persona_id: Any = None,
    platform_name: str = "",
) -> Any:
    """双版本调用 `persona_manager.resolve_selected_persona`。

    - AstrBot 4.24–4.29：签名接受 `conversation_persona_id` 时透传；
    - AstrBot 4.30+：已移除 `conversation_persona_id`，仅传 `umo` 与 `platform_name`。
    """
    if _resolver_accepts_conv_pid(resolver):
        try:
            return await _maybe_await(
                resolver(
                    umo=umo,
                    conversation_persona_id=conversation_persona_id,
                    platform_name=platform_name,
                )
            )
        except TypeError as exc:
            err_s = str(exc)
            if (
                "conversation_persona_id" not in err_s
                and "unexpected keyword" not in err_s
            ):
                raise
    return await _maybe_await(resolver(umo=umo, platform_name=platform_name))


async def _lookup_persona_by_id(pm: Any, persona_id: str) -> Any:
    """按 ID 查人格，兼容 4.30+ `get_persona_v3_by_id` 与旧版 `get_persona_v3` / `get_persona`。"""
    if pm is None or not persona_id:
        return None
    for attr in ("get_persona_v3_by_id", "get_persona_v3", "get_persona"):
        getter = getattr(pm, attr, None)
        if not callable(getter):
            continue
        try:
            got = await _maybe_await(getter(persona_id))
        except Exception:
            continue
        if got is not None:
            return got
    return None


# --------------------------------------------------------------------------- #
# 一、常量与安全 ID 映射
# --------------------------------------------------------------------------- #


def normalize_persona_id(raw: Any) -> str:
    """清理空白并将空值 / `[%NONE]` 统一归一化为空字符串 `""`。"""
    if raw is None or isinstance(raw, bool):
        return ""
    text = str(raw).strip()
    if not text or text.upper() == NONE_PERSONA_SENTINEL:
        return ""
    return text


def persona_file_stem(persona_id: str) -> str:
    """将任意人格 ID 映射为跨平台安全、无碰撞、无路径穿越的文件主干。

    规则：
    - 空值 / `[%NONE]` / 精确 `"default"` 映射为 `"default"`；
    - 其余任意 ID（含中文、斜杠、冒号、空格、大小写变体、Windows 保留名等）统一映射为
      `<safe_slug>_<sha1[:10]>`，仅包含 `[a-z0-9_]`，绝不与 `default` 或 `index` 冲突。
    """
    pid = normalize_persona_id(persona_id)
    if not pid or pid == DEFAULT_PERSONA_KEY:
        return DEFAULT_PERSONA_KEY

    digest = hashlib.sha1(pid.encode("utf-8")).hexdigest()[:10]
    folded = unicodedata.normalize("NFKD", pid).encode("ascii", "ignore").decode("ascii")
    tokens = _ASCII_TOKEN_RE.findall(folded.lower())
    slug = "_".join(tokens)[:24].strip("_")
    if not slug:
        slug = "p"
    return f"{slug}_{digest}"


# --------------------------------------------------------------------------- #
# 二、AstrBot persona_manager 纯 getattr 兼容读取
# --------------------------------------------------------------------------- #


def extract_persona_id(persona: Any) -> str:
    """从 AstrBot Personality dict、Persona ORM 对象或字符串中提取规范化人格 ID。"""
    if persona is None or isinstance(persona, bool):
        return ""
    if isinstance(persona, str):
        return normalize_persona_id(persona)
    if isinstance(persona, Mapping):
        for key in ("persona_id", "id", "name"):
            val = persona.get(key)
            if _is_none_sentinel(val):
                return ""
            if key == "id" and isinstance(val, int) and normalize_persona_id(persona.get("name")):
                continue
            pid = normalize_persona_id(val)
            if pid:
                return pid
        return ""
    for attr in ("persona_id", "name", "id"):
        val = getattr(persona, attr, None)
        if _is_none_sentinel(val):
            return ""
        pid = normalize_persona_id(val)
        if pid:
            return pid
    return ""


def extract_persona_name(persona: Any) -> str:
    """从 AstrBot Personality dict、Persona ORM 对象或字符串中提取展示名。"""
    if persona is None or isinstance(persona, bool):
        return ""
    if isinstance(persona, str):
        return normalize_persona_id(persona)
    if isinstance(persona, Mapping):
        for key in ("display_name", "name", "persona_id", "id"):
            val = persona.get(key)
            if _is_none_sentinel(val):
                continue
            name = normalize_persona_id(val)
            if name:
                return name
        return ""
    for attr in ("display_name", "name", "persona_id", "id"):
        val = getattr(persona, attr, None)
        if _is_none_sentinel(val):
            continue
        name = normalize_persona_id(val)
        if name:
            return name
    return ""


def _collect_persona_items(raw: Any) -> list[dict[str, str]]:
    """把列表 / 映射 / 可迭代的人格集合标准化为去重保序的 `[{id, name}]`。"""
    if raw is None or isinstance(raw, (str, bytes, bool)):
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()

    if isinstance(raw, Mapping):
        items = list(raw.items())
        for k, v in items:
            pid = extract_persona_id(v) or normalize_persona_id(k)
            if not pid or pid in seen:
                continue
            pname = extract_persona_name(v) or pid
            seen.add(pid)
            out.append({"id": pid, "name": pname})
        return out

    if isinstance(raw, Iterable):
        for item in raw:
            pid = extract_persona_id(item)
            if not pid or pid in seen:
                continue
            pname = extract_persona_name(item) or pid
            seen.add(pid)
            out.append({"id": pid, "name": pname})
    return out


async def _call_default_persona_v3(pm: Any, fallback_umo: str = "") -> Any:
    fn = getattr(pm, "get_default_persona_v3", None)
    if not callable(fn):
        return None
    try:
        return await _maybe_await(fn(fallback_umo))
    except TypeError:
        try:
            return await _maybe_await(fn())
        except Exception:
            return None
    except Exception:
        return None


async def list_astrbot_personas(context: Any) -> list[dict[str, str]]:
    """探测 AstrBot 当前全部可用人格，返回去重保序的 `[{"id": str, "name": str}, ...]`。

    探测优先级：
    `pm.get_all_personas()` -> `pm.get_personas()` -> `pm.personas_v3` -> `pm.personas`
    -> 回退 `get_default_persona_v3()` / `default_persona` / `selected_default_persona`。
    绝不向外抛未捕获异常。
    """
    try:
        pm = getattr(context, "persona_manager", None) if context is not None else None
        if pm is None:
            return []

        # 1) 依次探测批量列表接口 / 属性
        for attr in ("get_all_personas", "get_personas", "personas_v3", "personas"):
            try:
                member = getattr(pm, attr, None)
                if member is None:
                    continue
                raw = await _maybe_await(member()) if callable(member) else member
                items = _collect_persona_items(raw)
                if items:
                    return items
            except Exception:
                continue

        # 2) 回退单默认人格探测
        got = await _call_default_persona_v3(pm, "")
        pid = extract_persona_id(got)
        if pid:
            return [{"id": pid, "name": extract_persona_name(got) or pid}]

        for attr in ("default_persona", "selected_default_persona"):
            try:
                member = getattr(pm, attr, None)
                if member is None:
                    continue
                raw = await _maybe_await(member()) if callable(member) else member
                pid = extract_persona_id(raw)
                if pid:
                    return [{"id": pid, "name": extract_persona_name(raw) or pid}]
            except Exception:
                continue
    except Exception:
        return []
    return []


async def resolve_default_persona_id(
    context: Any, fallback_umo: str = ""
) -> tuple[str, str]:
    """解析 AstrBot 当前默认人格 `(persona_id, display_name)`，自动过滤 `[%NONE]`。"""
    try:
        pm = getattr(context, "persona_manager", None) if context is not None else None
        if pm is None:
            return (DEFAULT_PERSONA_KEY, DEFAULT_PERSONA_NAME)

        # 1) get_default_persona_v3(fallback_umo)
        got = await _call_default_persona_v3(pm, str(fallback_umo or ""))
        pid = extract_persona_id(got)
        if pid:
            pname = extract_persona_name(got) or pid
            return (pid, pname)

        # 2) default_persona / selected_default_persona
        for attr in ("default_persona", "selected_default_persona"):
            try:
                member = getattr(pm, attr, None)
                if member is None:
                    continue
                if callable(member):
                    try:
                        val = await _maybe_await(member(str(fallback_umo or "")))
                    except TypeError:
                        val = await _maybe_await(member())
                else:
                    val = member
                pid = extract_persona_id(val)
                if pid:
                    pname = extract_persona_name(val) or pid
                    return (pid, pname)
            except Exception:
                continue
    except Exception:
        pass
    return (DEFAULT_PERSONA_KEY, DEFAULT_PERSONA_NAME)


async def resolve_session_persona_id(context: Any, umo: str) -> tuple[str, str]:
    """按与 `main.py` `_persona_system_prompt` 一致的优先级解析该会话此刻生效的人格。

    优先级：
    1. 优先调用 `pm.resolve_selected_persona(...)`（自动适配 4.30+ 签名 `(*, umo, platform_name)`
       与 4.24–4.29 签名；4.30+ 热路径惰性跳过冗余 `get_conversation` 全量历史查库）；
       若显式返回 `[%NONE]` / `[%None]` 则直接返回 `(DEFAULT_PERSONA_KEY, "默认人格")`，不回退全局；
    2. 兼容老版无 `resolve_selected_persona` 或失败时：惰性读取 `conversations` / `conversation_manager`
       当前会话绑定的 `conv_persona_id`，若有效则按其解析（支持 `get_persona_v3_by_id` / `get_persona_v3`
       / `get_persona`；若为 `[%NONE]` / `[%None]` 同样视为显式默认）；
    3. 兜底走 `resolve_default_persona_id(context, fallback_umo=umo)`。
    """
    umo_str = str(umo or "")
    try:
        pm = getattr(context, "persona_manager", None) if context is not None else None
        if pm is None:
            return (DEFAULT_PERSONA_KEY, DEFAULT_PERSONA_NAME)

        conv_loaded = False
        conv_persona_id: Any = None

        async def _load_conv_persona_id() -> Any:
            nonlocal conv_loaded, conv_persona_id
            if conv_loaded:
                return conv_persona_id
            conv_loaded = True
            try:
                cm = _get_conversation_manager(context)
                if cm is not None and umo_str:
                    get_cid = getattr(cm, "get_curr_conversation_id", None)
                    cid = await _maybe_await(get_cid(umo_str)) if callable(get_cid) else None
                    if cid:
                        get_conv = getattr(cm, "get_conversation", None)
                        conv = (
                            await _maybe_await(get_conv(umo_str, cid))
                            if callable(get_conv)
                            else None
                        )
                        if isinstance(conv, Mapping):
                            conv_persona_id = conv.get("persona_id")
                        elif conv is not None:
                            conv_persona_id = getattr(conv, "persona_id", None)
            except Exception:
                conv_persona_id = None
            return conv_persona_id

        platform_name = umo_str.split(":", 1)[0] if ":" in umo_str else ""
        explicit_none = False

        # 1) 优先走 AstrBot 新版会话级解析（4.30+ 跳过冗余查库，4.24–4.29 惰性读 conv_persona_id）
        resolver = getattr(pm, "resolve_selected_persona", None)
        if callable(resolver):
            try:
                c_pid = (
                    await _load_conv_persona_id()
                    if _resolver_accepts_conv_pid(resolver)
                    else None
                )
                res = await _call_resolve_selected_persona(
                    resolver,
                    umo=umo_str,
                    conversation_persona_id=c_pid,
                    platform_name=platform_name,
                )
                raw_id: Any = None
                persona_obj: Any = None
                if isinstance(res, tuple):
                    if len(res) >= 2:
                        raw_id, persona_obj = res[0], res[1]
                    elif len(res) == 1:
                        raw_id = res[0]
                else:
                    persona_obj = res
                    raw_id = res if isinstance(res, str) else extract_persona_id(res)

                if _is_none_sentinel(raw_id):
                    obj_pid = extract_persona_id(persona_obj)
                    if not obj_pid:
                        explicit_none = True
                    else:
                        return (obj_pid, extract_persona_name(persona_obj) or obj_pid)
                else:
                    pid = normalize_persona_id(raw_id) or extract_persona_id(persona_obj)
                    if pid:
                        pname = extract_persona_name(persona_obj) or pid
                        return (pid, pname)
            except Exception:
                pass

        if explicit_none:
            return (DEFAULT_PERSONA_KEY, DEFAULT_PERSONA_NAME)

        # 2) 老版兼容：按会话绑定 conv_persona_id 解析
        c_pid = await _load_conv_persona_id()
        if _is_none_sentinel(c_pid):
            return (DEFAULT_PERSONA_KEY, DEFAULT_PERSONA_NAME)

        conv_pid = normalize_persona_id(c_pid)
        if conv_pid:
            pname = conv_pid
            got = await _lookup_persona_by_id(pm, conv_pid)
            got_name = extract_persona_name(got)
            if got_name:
                pname = got_name
            return (conv_pid, pname)

        # 3) 兜底：默认人格
        return await resolve_default_persona_id(context, fallback_umo=umo_str)
    except Exception:
        return (DEFAULT_PERSONA_KEY, DEFAULT_PERSONA_NAME)


# --------------------------------------------------------------------------- #
# 三、休眠唤醒纯函数（同时供 PersonaStore.wake_from_dormant 复用）
# --------------------------------------------------------------------------- #


def wake_from_dormant(state: dict[str, Any], now_ts: float | None = None) -> bool:
    """将曾休眠冻结的 `state` 对齐唤醒，防止补跳风暴与休眠跨期误扣未回惩罚。

    返回值：`True` 表示该状态原本处于休眠并已完成唤醒对齐；`False` 表示原本未休眠。
    """
    if not isinstance(state, dict):
        return False
    try:
        dormant_since = float(state.get(_DORMANT_STATE_KEY, 0.0) or 0.0)
    except (TypeError, ValueError):
        dormant_since = 0.0
    if dormant_since <= 0.0:
        return False

    now = time.time() if now_ts is None else float(now_ts)
    paused_sec = max(0.0, now - dormant_since)

    state.pop(_DORMANT_STATE_KEY, None)
    state["last_tick"] = now
    # 休眠期间开关可能已改过。保留成长与已行动的日常奖励，不追发旧心愿。
    for session in state.get("preferences", {}).get("sessions", {}).values():
        if not session.get("wish", {}).get("paid"):
            session.pop("wish", None)
        session.pop("asked_until", None)
        session["revision"] = session.get("revision", 0) + 1

    if state.get("awaiting_reply"):
        try:
            old_pro = float(state.get("last_proactive", 0.0) or 0.0)
        except (TypeError, ValueError):
            old_pro = 0.0
        if old_pro > 0.0:
            shifted = min(now, old_pro + paused_sec)
            state["last_proactive"] = shifted
            elapsed = now - shifted
            if elapsed < 6.0 * 3600.0:
                state["penalized_6h"] = False
            if elapsed < 24.0 * 3600.0:
                state["penalized_24h"] = False
        else:
            state["last_proactive"] = now
            state["penalized_6h"] = False
            state["penalized_24h"] = False

    return True


# --------------------------------------------------------------------------- #
# 四、多档存储管理器 PersonaStore
# --------------------------------------------------------------------------- #


def _read_json_dict(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"JSON 根节点类型异常: {type(raw).__name__}")
    return raw


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def state_backup_for_read(path: str) -> str:
    """兼容旧版 0.5.9 遗留的 .bak.pending：主档原子替换移走 .tmp 后优先读取它。"""
    backup = path + ".bak"
    pending = backup + ".pending"
    if os.path.isfile(pending) and not os.path.exists(path + ".tmp"):
        return pending
    return backup


def cleanup_legacy_pending_backup(path: str) -> bool:
    """清理旧版 0.5.9 遗留的 .bak.pending 暂存文件。"""
    pending = path + ".bak.pending"
    if not os.path.exists(pending):
        return False
    try:
        os.remove(pending)
        return True
    except OSError:
        return False


def _file_has_legacy_residue(
    path: str, has_legacy_fn: Callable[[Any], bool] | None
) -> bool:
    if has_legacy_fn is None or not os.path.isfile(path):
        return False
    try:
        return bool(has_legacy_fn(_read_json_dict(path)))
    except Exception:
        return False


def persist_cleaned_state_files(path: str, cleaned_state: dict[str, Any]) -> bool:
    """主动清理旧版个人喜好/限制残留后，同步刷新主档与 .bak 并删除 .bak.pending。"""
    try:
        _atomic_write_json(path, cleaned_state)
        _atomic_copy_file(path, path + ".bak")
        cleanup_legacy_pending_backup(path)
        return True
    except Exception as exc:
        logger.warning("[鱼的心] 主动清理旧版偏好存档失败: %s", _fmt_exc(exc))
        return False


def _atomic_copy_file(src_path: str, dst_path: str) -> bool:
    if not os.path.exists(src_path):
        return False
    dst_tmp = dst_path + ".tmp"
    try:
        with open(src_path, "rb") as sf:
            payload = sf.read()
        if not payload:
            return False
        with open(dst_tmp, "wb") as df:
            df.write(payload)
        os.replace(dst_tmp, dst_path)
        return True
    except Exception:
        try:
            if os.path.exists(dst_tmp):
                os.remove(dst_tmp)
        except OSError:
            pass
        return False


class PersonaStore:
    """按 AstrBot 人格独立管理心境档案、索引、容灾备份与休眠状态。"""

    def __init__(
        self,
        data_dir: str,
        new_state_fn: Callable[[], dict[str, Any]],
        normalize_fn: Callable[[dict[str, Any]], dict[str, Any]],
        corrupt_keep: int = STATE_CORRUPT_KEEP,
        has_legacy_residue_fn: Callable[[Any], bool] | None = None,
    ) -> None:
        self.data_dir = str(data_dir)
        self.personas_dir = os.path.join(self.data_dir, "personas")
        self.index_path = os.path.join(self.personas_dir, "index.json")
        self._new_state_fn = new_state_fn
        self._normalize_fn = normalize_fn
        self._has_legacy_residue_fn = has_legacy_residue_fn
        self._corrupt_keep = max(1, int(corrupt_keep or STATE_CORRUPT_KEEP))

        self._states: dict[str, dict[str, Any]] = {}
        self._display_names: dict[str, str] = {}
        self._io_blocked: set[str] = set()
        self._io_block_logged: set[str] = set()
        self._skip_next_bak: set[str] = set()
        self._index: dict[str, Any] = self._load_index()

    # ---------------- 内部路径与索引 ----------------

    @staticmethod
    def _canon_id(persona_id: Any) -> str:
        pid = normalize_persona_id(persona_id)
        return pid if pid else DEFAULT_PERSONA_KEY

    @staticmethod
    def _fallback_name(pid: str, display_name: str = "") -> str:
        clean = str(display_name or "").strip()
        if clean and not _is_none_sentinel(clean):
            return clean
        return DEFAULT_PERSONA_NAME if pid == DEFAULT_PERSONA_KEY else pid

    def state_path_for(self, persona_id: str) -> str:
        pid = self._canon_id(persona_id)
        stem = persona_file_stem(pid)
        return os.path.join(self.personas_dir, f"{stem}.json")

    def bak_path_for(self, persona_id: str) -> str:
        return self.state_path_for(persona_id) + ".bak"

    @staticmethod
    def _empty_index() -> dict[str, Any]:
        return {
            "version": _INDEX_VERSION,
            "legacy_migrated_to": "",
            "legacy_migrated_at": 0.0,
            "personas": {},
            "sessions": {},
        }

    def _normalize_index(self, raw: dict[str, Any]) -> dict[str, Any]:
        idx = self._empty_index()
        idx["legacy_migrated_to"] = normalize_persona_id(raw.get("legacy_migrated_to"))
        try:
            idx["legacy_migrated_at"] = float(raw.get("legacy_migrated_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            idx["legacy_migrated_at"] = 0.0

        raw_personas = raw.get("personas")
        if isinstance(raw_personas, Mapping):
            for k, v in raw_personas.items():
                if not isinstance(v, Mapping):
                    continue
                pid = self._canon_id(v.get("id") or k)
                dname = self._fallback_name(
                    pid, str(v.get("display_name") or v.get("name") or "")
                )
                try:
                    created_at = float(v.get("created_at", 0.0) or 0.0)
                except (TypeError, ValueError):
                    created_at = 0.0
                try:
                    updated_at = float(v.get("updated_at", 0.0) or 0.0)
                except (TypeError, ValueError):
                    updated_at = 0.0
                try:
                    dormant_since = float(v.get("dormant_since", 0.0) or 0.0)
                except (TypeError, ValueError):
                    dormant_since = 0.0
                idx["personas"][pid] = {
                    "id": pid,
                    "name": dname,
                    "display_name": dname,
                    "stem": str(v.get("stem") or persona_file_stem(pid)),
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "dormant": bool(v.get("dormant", False)),
                    "dormant_since": dormant_since,
                }

        raw_sessions = raw.get("sessions")
        if isinstance(raw_sessions, Mapping):
            for umo, pval in raw_sessions.items():
                u = str(umo or "").strip()
                if not u:
                    continue
                idx["sessions"][u] = self._canon_id(pval)
        return idx

    def _load_index(self) -> dict[str, Any]:
        """纯读加载 `index.json`（不创建目录或文件）；损坏时尝试从 `index.json.bak` 恢复。"""
        for candidate in (self.index_path, self.index_path + ".bak"):
            if not os.path.isfile(candidate):
                continue
            try:
                raw = _read_json_dict(candidate)
                return self._normalize_index(raw)
            except Exception:
                continue
        return self._empty_index()

    def _save_index(self) -> bool:
        try:
            os.makedirs(self.personas_dir, exist_ok=True)
            if os.path.isfile(self.index_path):
                _atomic_copy_file(self.index_path, self.index_path + ".bak")
            _atomic_write_json(self.index_path, self._index)
            return True
        except Exception as e:
            logger.warning("[鱼的心] 保存人格索引 index.json 失败: %s", _fmt_exc(e))
            return False

    def _upsert_index_persona(
        self,
        pid: str,
        display_name: str = "",
        *,
        now_ts: float | None = None,
        dormant: bool | None = None,
        dormant_since: float | None = None,
    ) -> dict[str, Any]:
        now = time.time() if now_ts is None else float(now_ts)
        personas = self._index.setdefault("personas", {})
        existing = personas.get(pid)
        if not isinstance(existing, dict):
            dname = self._fallback_name(
                pid, display_name or self._display_names.get(pid, "")
            )
            entry: dict[str, Any] = {
                "id": pid,
                "name": dname,
                "display_name": dname,
                "stem": persona_file_stem(pid),
                "created_at": now,
                "updated_at": now,
                "dormant": bool(dormant) if dormant is not None else False,
                "dormant_since": float(dormant_since) if dormant_since is not None else 0.0,
            }
            personas[pid] = entry
            return entry

        clean_name = str(display_name or "").strip()
        if clean_name and not _is_none_sentinel(clean_name):
            existing["name"] = clean_name
            existing["display_name"] = clean_name
        elif not existing.get("display_name"):
            dname = self._fallback_name(pid, self._display_names.get(pid, ""))
            existing["name"] = dname
            existing["display_name"] = dname
        existing["stem"] = persona_file_stem(pid)
        existing["updated_at"] = now
        if dormant is not None:
            existing["dormant"] = bool(dormant)
        if dormant_since is not None:
            existing["dormant_since"] = float(dormant_since)
        return existing

    # ---------------- 坏档留档与容灾 ----------------

    def _quarantine_corrupt_file(self, path: str, pid: str) -> str:
        """把损坏的档案移走留档为 `<stem>.json.corrupt-YYYYmmdd_HHMMSS` 并裁剪历史份数。"""
        if not os.path.exists(path):
            return ""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base_corrupt = f"{path}.corrupt-{stamp}"
        corrupt_path = base_corrupt
        idx = 1
        while os.path.exists(corrupt_path):
            corrupt_path = f"{base_corrupt}_{idx:02d}"
            idx += 1

        saved = False
        try:
            os.replace(path, corrupt_path)
            saved = True
        except OSError:
            try:
                with open(path, "rb") as sf, open(corrupt_path, "wb") as df:
                    df.write(sf.read())
                saved = True
                self._skip_next_bak.add(pid)
            except OSError as ce:
                logger.warning(
                    "[鱼的心] 留档损坏的人格状态失败 (%s): %s", pid, _fmt_exc(ce)
                )
                return ""

        if saved:
            try:
                parent = os.path.dirname(path) or "."
                prefix = os.path.basename(path) + ".corrupt-"
                old_files = sorted(
                    f for f in os.listdir(parent) if f.startswith(prefix)
                )
                excess = len(old_files) - self._corrupt_keep
                for fname in old_files[: max(0, excess)]:
                    try:
                        os.remove(os.path.join(parent, fname))
                    except OSError:
                        pass
            except OSError:
                pass
            return os.path.basename(corrupt_path)
        return ""

    # ---------------- 老档无损迁移 ----------------

    def migrate_legacy_if_needed(
        self,
        legacy_state_path: str,
        target_persona_id: str,
        display_name: str = "",
    ) -> bool:
        """将原单心 `state.json` 幂等、无损复制迁移给目标默认人格。

        执行前提（缺一不可）：
        1. `index.json` 尚未记录 `legacy_migrated_to`；
        2. 目标人格磁盘尚无档案文件；
        3. `legacy_state_path` 存在且可正常解析为 JSON dict。

        绝不删除、移动或修改原 `state.json`，确保关回单心模式可无缝回退。
        """
        if self._index.get("legacy_migrated_to"):
            return False

        pid = self._canon_id(target_persona_id)
        target_path = self.state_path_for(pid)
        if os.path.exists(target_path):
            return False

        if not legacy_state_path or not os.path.isfile(legacy_state_path):
            return False

        try:
            raw = _read_json_dict(legacy_state_path)
        except Exception as e:
            logger.warning(
                "[鱼的心] 读取旧版 state.json 失败，跳过多人格迁移: %s", _fmt_exc(e)
            )
            return False

        try:
            normalized = self._normalize_fn(raw)
            if not isinstance(normalized, dict):
                return False
        except Exception as e:
            logger.warning(
                "[鱼的心] 归一化旧版 state.json 失败，跳过多人格迁移: %s", _fmt_exc(e)
            )
            return False

        try:
            os.makedirs(self.personas_dir, exist_ok=True)
            _atomic_write_json(target_path, normalized)
            _atomic_copy_file(target_path, self.bak_path_for(pid))
        except Exception as e:
            logger.warning(
                "[鱼的心] 写入迁移人格档案失败 (%s): %s", pid, _fmt_exc(e)
            )
            return False

        now = time.time()
        self._states[pid] = normalized
        self._io_blocked.discard(pid)
        self._io_block_logged.discard(pid)
        self._skip_next_bak.discard(pid)

        dname = self._fallback_name(pid, display_name)
        self._display_names[pid] = dname
        self._index["legacy_migrated_to"] = pid
        self._index["legacy_migrated_at"] = now
        self._upsert_index_persona(
            pid, dname, now_ts=now, dormant=False, dormant_since=0.0
        )
        self._save_index()
        return True

    # ---------------- 按人格读写与容灾 ----------------

    def has_saved_state(self, persona_id: str) -> bool:
        """检查该人格是否在内存已建档或磁盘存在档案文件（纯读，绝不建档）。"""
        pid = self._canon_id(persona_id)
        if pid in self._states:
            return True
        return os.path.isfile(self.state_path_for(pid))

    def peek_state(self, persona_id: str) -> tuple[dict[str, Any], bool]:
        """严格纯读返回 `(state_dict, has_state)`。

        - 若内存已加载：返回深拷贝与 `True`（调用方误改不影响活状态）；
        - 若仅磁盘有档：纯读解析归一化后返回与 `True`（不写入 `_states`、不落盘、不改 `.bak`/`.corrupt-*`）；
        - 若不存在或不可读：返回一份新的 `new_state_fn()` 与 `False`（绝不建空档或脏缓存）。
        """
        pid = self._canon_id(persona_id)
        if pid in self._states:
            return (copy.deepcopy(self._states[pid]), True)

        path = self.state_path_for(pid)
        if not os.path.isfile(path):
            return (self._new_state_fn(), False)

        try:
            raw = _read_json_dict(path)
            loaded = self._normalize_fn(raw)
            if isinstance(loaded, dict):
                return (loaded, True)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            # 纯读不留档不改磁盘，仅尝试只读 .bak
            bak_path = state_backup_for_read(path)
            if os.path.isfile(bak_path):
                try:
                    bak_raw = _read_json_dict(bak_path)
                    restored = self._normalize_fn(bak_raw)
                    if isinstance(restored, dict):
                        return (restored, True)
                except Exception:
                    pass
        except Exception:
            pass
        return (self._new_state_fn(), False)

    def _sync_dormant_from_index(self, pid: str, state: dict[str, Any]) -> None:
        meta = self._index.get("personas", {}).get(pid)
        if not isinstance(meta, Mapping):
            return
        if meta.get("dormant"):
            try:
                existing = float(state.get(_DORMANT_STATE_KEY, 0.0) or 0.0)
            except (TypeError, ValueError):
                existing = 0.0
            if existing <= 0.0:
                try:
                    ds = float(meta.get("dormant_since", 0.0) or 0.0)
                except (TypeError, ValueError):
                    ds = 0.0
                state[_DORMANT_STATE_KEY] = ds if ds > 0.0 else time.time()

    def get_or_create_state(
        self, persona_id: str, display_name: str = ""
    ) -> dict[str, Any]:
        """获取或初始化指定人格的可写状态，内置坏档留档恢复 `.bak` 与独立 I/O 写保护。"""
        pid = self._canon_id(persona_id)
        clean_name = str(display_name or "").strip()
        if clean_name and not _is_none_sentinel(clean_name):
            self._display_names[pid] = clean_name
            meta = self._index.get("personas", {}).get(pid)
            if isinstance(meta, dict):
                meta["name"] = clean_name
                meta["display_name"] = clean_name

        if pid in self._states:
            return self._states[pid]

        self._io_blocked.discard(pid)
        self._io_block_logged.discard(pid)
        self._skip_next_bak.discard(pid)

        path = self.state_path_for(pid)
        bak_path = state_backup_for_read(path)

        if not os.path.exists(path):
            st = self._new_state_fn()
            self._states[pid] = st
            return st

        try:
            raw = _read_json_dict(path)
            raw_dirty = bool(
                self._has_legacy_residue_fn is not None
                and self._has_legacy_residue_fn(raw)
            )
            loaded = self._normalize_fn(raw)
            if not isinstance(loaded, dict):
                raise ValueError("normalize_fn 返回非 dict")
            pending_bak = path + ".bak.pending"
            needs_clean = bool(
                raw_dirty
                or (
                    self._has_legacy_residue_fn is not None
                    and _file_has_legacy_residue(path + ".bak", self._has_legacy_residue_fn)
                )
                or os.path.exists(pending_bak)
            )
            if needs_clean:
                persist_cleaned_state_files(path, loaded)
            elif not os.path.exists(bak_path):
                _atomic_copy_file(path, bak_path)
            self._sync_dormant_from_index(pid, loaded)
            self._states[pid] = loaded
            return loaded
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as e:
            corrupt_name = self._quarantine_corrupt_file(path, pid)
            if os.path.exists(bak_path):
                try:
                    bak_raw = _read_json_dict(bak_path)
                    bak_dirty = bool(
                        self._has_legacy_residue_fn is not None
                        and self._has_legacy_residue_fn(bak_raw)
                    )
                    restored = self._normalize_fn(bak_raw)
                    if not isinstance(restored, dict):
                        raise ValueError("normalize_fn 返回非 dict")
                    if bak_dirty or os.path.exists(path + ".bak.pending"):
                        persist_cleaned_state_files(path, restored)
                    logger.warning(
                        "[鱼的心] 人格 %s 状态解析失败（已留档 %s），已从备份恢复: %s",
                        pid,
                        corrupt_name or "留档失败",
                        _fmt_exc(e),
                    )
                    self._sync_dormant_from_index(pid, restored)
                    self._states[pid] = restored
                    return restored
                except Exception as be:
                    logger.warning(
                        "[鱼的心] 人格 %s 状态解析失败（已留档 %s），备份也无法读取（%s），已重置: %s",
                        pid,
                        corrupt_name or "留档失败",
                        _fmt_exc(be),
                        _fmt_exc(e),
                    )
                    st = self._new_state_fn()
                    self._states[pid] = st
                    return st
            logger.warning(
                "[鱼的心] 人格 %s 状态解析失败（已留档 %s，无可用备份），已重置: %s",
                pid,
                corrupt_name or "留档失败",
                _fmt_exc(e),
            )
            st = self._new_state_fn()
            self._states[pid] = st
            return st
        except OSError as e:
            self._io_blocked.add(pid)
            logger.warning(
                "[鱼的心] 读取人格 %s 状态发生 I/O 错误，已暂停该人格写盘以保护原文件: %s",
                pid,
                _fmt_exc(e),
            )
            st = self._new_state_fn()
            self._states[pid] = st
            return st
        except Exception as e:
            self._io_blocked.add(pid)
            logger.warning(
                "[鱼的心] 读取人格 %s 状态出现异常，已暂停该人格写盘以保护原文件: %s",
                pid,
                _fmt_exc(e),
            )
            st = self._new_state_fn()
            self._states[pid] = st
            return st

    def set_state(
        self,
        persona_id: str,
        state: dict[str, Any],
        display_name: str = "",
    ) -> dict[str, Any]:
        """在内存中直接绑定该人格状态对象（供 `core.state = ...` 兼容写路径使用，不自动落盘）。"""
        pid = self._canon_id(persona_id)
        clean_name = str(display_name or "").strip()
        if clean_name and not _is_none_sentinel(clean_name):
            self._display_names[pid] = clean_name
        self._states[pid] = state
        return state

    def reset_state(
        self, persona_id: str, display_name: str = ""
    ) -> dict[str, Any]:
        """重置单人格内存状态并解除该人格的 I/O 写保护（不影响其他人格）。"""
        pid = self._canon_id(persona_id)
        self.clear_io_blocked(pid)
        self._skip_next_bak.discard(pid)
        st = self._new_state_fn()
        self._states[pid] = st
        meta = self._index.get("personas", {}).get(pid)
        if isinstance(meta, dict):
            meta["dormant"] = False
            meta["dormant_since"] = 0.0
        clean_name = str(display_name or "").strip()
        if clean_name and not _is_none_sentinel(clean_name):
            self._display_names[pid] = clean_name
        return st

    def save_state(self, persona_id: str, display_name: str = "") -> bool:
        """原子备份 `.bak` 并原子写盘该人格状态，同时更新 `index.json` 元数据。"""
        pid = self._canon_id(persona_id)
        if pid in self._io_blocked:
            if pid not in self._io_block_logged:
                self._io_block_logged.add(pid)
                logger.warning(
                    "[鱼的心] 人格 %s 状态处于读错误保护状态，已跳过覆盖写盘", pid
                )
            return False

        state = self._states.get(pid)
        if state is None:
            return False

        path = self.state_path_for(pid)
        bak_path = self.bak_path_for(pid)
        tmp_path = path + ".tmp"
        try:
            os.makedirs(self.personas_dir, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False, indent=2)
            if pid in self._skip_next_bak:
                self._skip_next_bak.discard(pid)
            elif os.path.exists(path):
                _atomic_copy_file(path, bak_path)
            os.replace(tmp_path, path)
            cleanup_legacy_pending_backup(path)
        except Exception as e:
            logger.warning("[鱼的心] 保存人格 %s 状态失败: %s", pid, _fmt_exc(e))
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            return False

        try:
            dormant_since = float(state.get(_DORMANT_STATE_KEY, 0.0) or 0.0)
        except (TypeError, ValueError):
            dormant_since = 0.0
        self._upsert_index_persona(
            pid,
            display_name,
            dormant=dormant_since > 0.0,
            dormant_since=dormant_since if dormant_since > 0.0 else 0.0,
        )
        self._save_index()
        return True

    def cleanup_legacy_saved_files(self) -> int:
        """启动时扫描已存在的人格档案，主动清理 0.5.9 遗留个人喜好/限制与 .bak.pending；干净档案不动。"""
        if self._has_legacy_residue_fn is None or not os.path.isdir(self.personas_dir):
            return 0
        cleaned_count = 0
        try:
            names = sorted(os.listdir(self.personas_dir))
        except OSError:
            return 0
        for fname in names:
            if not fname.endswith(".json") or fname == "index.json":
                continue
            path = os.path.join(self.personas_dir, fname)
            if not os.path.isfile(path):
                continue
            pending_bak = path + ".bak.pending"
            from_corrupt_bak = False
            try:
                raw = _read_json_dict(path)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                bak_read = state_backup_for_read(path)
                if not os.path.isfile(bak_read):
                    continue
                try:
                    raw = _read_json_dict(bak_read)
                except Exception:
                    continue
                from_corrupt_bak = True
            except Exception:
                continue
            needs_clean = bool(
                self._has_legacy_residue_fn(raw)
                or _file_has_legacy_residue(path + ".bak", self._has_legacy_residue_fn)
                or os.path.exists(pending_bak)
            )
            if not needs_clean:
                continue
            try:
                if from_corrupt_bak:
                    self._quarantine_corrupt_file(path, fname)
                loaded = self._normalize_fn(raw)
                if isinstance(loaded, dict) and persist_cleaned_state_files(path, loaded):
                    cleaned_count += 1
                    for pid in list(self._states.keys()):
                        if self.state_path_for(pid) == path:
                            self._sync_dormant_from_index(pid, loaded)
                            self._states[pid] = loaded
            except Exception as exc:
                logger.warning("[鱼的心] 清理人格档案 %s 旧偏好残留失败: %s", fname, _fmt_exc(exc))
        return cleaned_count

    def save_all(self) -> int:
        """落盘所有已加载在内存中的人格状态，返回成功写入的个数。"""
        saved = 0
        for pid in list(self._states.keys()):
            if self.save_state(pid):
                saved += 1
        return saved

    def loaded_persona_ids(self) -> list[str]:
        return list(self._states.keys())

    def is_io_blocked(self, persona_id: str) -> bool:
        return self._canon_id(persona_id) in self._io_blocked

    def clear_io_blocked(self, persona_id: str) -> None:
        pid = self._canon_id(persona_id)
        self._io_blocked.discard(pid)
        self._io_block_logged.discard(pid)

    def list_saved_personas(self) -> list[dict[str, Any]]:
        """返回 `index.json` 中记录的已建档人格元数据副本列表（含已从 AstrBot 删除的旧档）。"""
        personas = self._index.get("personas", {})
        if not isinstance(personas, Mapping):
            return []
        return [dict(meta) for meta in personas.values() if isinstance(meta, Mapping)]

    # ---------------- 会话绑定与休眠冻结 ----------------

    def record_session_persona(self, umo: str, persona_id: str) -> None:
        """在内存与 `index.json` 中轻量记住会话最近一次绑定的 `persona_id`。"""
        u = str(umo or "").strip()
        if not u:
            return
        pid = self._canon_id(persona_id)
        sessions = self._index.setdefault("sessions", {})
        if sessions.get(u) == pid:
            return
        sessions[u] = pid
        self._save_index()

    def sessions_for_persona(self, persona_id: str) -> list[str]:
        pid = self._canon_id(persona_id)
        sessions = self._index.get("sessions", {})
        if not isinstance(sessions, Mapping):
            return []
        return [u for u, p in sessions.items() if p == pid]

    def known_sessions(self) -> dict[str, str]:
        sessions = self._index.get("sessions", {})
        if not isinstance(sessions, Mapping):
            return {}
        return dict(sessions)

    def is_dormant(self, persona_id: str) -> bool:
        pid = self._canon_id(persona_id)
        st = self._states.get(pid)
        if isinstance(st, dict):
            try:
                if float(st.get(_DORMANT_STATE_KEY, 0.0) or 0.0) > 0.0:
                    return True
            except (TypeError, ValueError):
                pass
        meta = self._index.get("personas", {}).get(pid)
        return bool(isinstance(meta, Mapping) and meta.get("dormant"))

    def mark_dormant(self, persona_id: str, now_ts: float | None = None) -> None:
        """标记已建档人格进入休眠冻结状态（幂等，已休眠时不重复写盘或覆盖休眠起点）。"""
        pid = self._canon_id(persona_id)
        if not self.has_saved_state(pid):
            return
        ts = time.time() if now_ts is None else float(now_ts)

        meta = self._index.get("personas", {}).get(pid)
        meta_already = bool(isinstance(meta, Mapping) and meta.get("dormant"))

        st = self._states.get(pid)
        if isinstance(st, dict):
            try:
                cur_ds = float(st.get(_DORMANT_STATE_KEY, 0.0) or 0.0)
            except (TypeError, ValueError):
                cur_ds = 0.0
            if cur_ds > 0.0 and meta_already:
                return
            if cur_ds <= 0.0:
                st[_DORMANT_STATE_KEY] = ts
                dormant_ts = ts
            else:
                dormant_ts = cur_ds
            # 若未处于 I/O 保护则顺便落盘保存休眠标记，重启后仍知其休眠起点
            if not self.is_io_blocked(pid):
                self.save_state(pid)
            else:
                self._upsert_index_persona(
                    pid, now_ts=ts, dormant=True, dormant_since=dormant_ts
                )
                self._save_index()
            return

        if meta_already:
            return
        self._upsert_index_persona(pid, now_ts=ts, dormant=True, dormant_since=ts)
        self._save_index()

    def wake_from_dormant(
        self,
        state: dict[str, Any],
        now_ts: float | None = None,
        persona_id: str = "",
    ) -> bool:
        """唤醒曾休眠的人格状态并同步清除索引休眠标记。"""
        if not isinstance(state, dict):
            return False

        pid = normalize_persona_id(persona_id) if persona_id else ""
        if not pid:
            for k, v in self._states.items():
                if v is state:
                    pid = k
                    break

        # 若 state 自身缺休眠时间戳但索引已标休眠（例如旧档重启同步场景），先回填
        if pid:
            self._sync_dormant_from_index(pid, state)

        woke = wake_from_dormant(state, now_ts=now_ts)

        if pid:
            meta = self._index.get("personas", {}).get(pid)
            if isinstance(meta, dict) and meta.get("dormant"):
                meta["dormant"] = False
                meta["dormant_since"] = 0.0
                self._save_index()
                if not woke:
                    # 索引记过休眠而 state 标记被外部清掉时仍兜底对齐 last_tick
                    now = time.time() if now_ts is None else float(now_ts)
                    state["last_tick"] = now
                    woke = True

        return woke

    # ---------------- 面板下拉目录构建 ----------------

    def build_persona_catalog(
        self,
        astrbot_personas: Iterable[Any],
        default_id: str,
        active_ids: Iterable[str],
    ) -> list[dict[str, Any]]:
        """合并 AstrBot 现存人格与磁盘已建档但已移除旧档，返回排序后的面板目录。

        排序规则：默认人格 -> 其他活跃现存人格 -> 其他未活跃现存人格 -> 已移除旧档。
        每项固定结构：`{id, name, is_default, exists_in_astrbot, has_state, active}`。
        """
        def_pid = self._canon_id(default_id)
        active_set = {self._canon_id(x) for x in (active_ids or ())}

        saved_meta: dict[str, dict[str, Any]] = {}
        for meta in self.list_saved_personas():
            mpid = self._canon_id(meta.get("id"))
            saved_meta[mpid] = meta

        # 收集 AstrBot 现存人格（去重保序）
        existing_order: list[str] = []
        existing_names: dict[str, str] = {}
        for item in astrbot_personas or ():
            pid = extract_persona_id(item)
            if not pid:
                continue
            if pid not in existing_names:
                existing_order.append(pid)
                existing_names[pid] = extract_persona_name(item) or pid

        def _entry_name(pid: str) -> str:
            if pid in existing_names and existing_names[pid]:
                return existing_names[pid]
            meta = saved_meta.get(pid)
            if meta:
                dn = str(meta.get("display_name") or meta.get("name") or "").strip()
                if dn:
                    return dn
            cached = self._display_names.get(pid, "")
            if cached:
                return cached
            return self._fallback_name(pid)

        def _make_item(pid: str, *, is_default: bool, exists: bool) -> dict[str, Any]:
            return {
                "id": pid,
                "name": _entry_name(pid),
                "is_default": is_default,
                "exists_in_astrbot": exists,
                "has_state": self.has_saved_state(pid),
                "active": pid in active_set,
            }

        # 1) 默认人格始终排首位
        default_item = _make_item(def_pid, is_default=True, exists=True)

        # 2) 其他现存人格按 活跃 -> 非活跃 分桶，桶内保留 AstrBot 返回顺序
        other_active: list[dict[str, Any]] = []
        other_inactive: list[dict[str, Any]] = []
        seen_ids: set[str] = {def_pid}

        for pid in existing_order:
            if pid in seen_ids:
                continue
            seen_ids.add(pid)
            item = _make_item(pid, is_default=False, exists=True)
            if item["active"]:
                other_active.append(item)
            else:
                other_inactive.append(item)

        # 3) 已从 AstrBot 移除但本地仍有档案的旧档（按 updated_at 降序、id 升序）
        removed_candidates: list[tuple[float, str, dict[str, Any]]] = []
        all_local_ids: set[str] = set(saved_meta.keys()) | set(self._states.keys())
        for pid in all_local_ids:
            if pid in seen_ids:
                continue
            if not self.has_saved_state(pid):
                continue
            seen_ids.add(pid)
            meta = saved_meta.get(pid, {})
            try:
                upd = float(meta.get("updated_at", 0.0) or 0.0)
            except (TypeError, ValueError):
                upd = 0.0
            removed_candidates.append(
                (upd, pid, _make_item(pid, is_default=False, exists=False))
            )

        removed_candidates.sort(key=lambda t: (-t[0], t[1]))
        removed_items = [t[2] for t in removed_candidates]

        return [default_item, *other_active, *other_inactive, *removed_items]
