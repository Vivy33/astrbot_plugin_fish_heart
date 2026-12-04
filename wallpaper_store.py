"""鱼的心 WebUI 自定义壁纸存储与校验模块（纯标准库，零第三方依赖）。

职责：
1. 图片数据解码与文件头魔数严格校验（支持 JPEG / PNG / WebP / GIF，上限 4 MB，不信任后缀与 MIME 声明）；
2. 安全文件名与路径隔离：壁纸独立存于 `data_dir/wallpapers/`（升级插件不丢失、跨设备同步），
   绝不修改插件源码目录，也绝不干扰 `personas/` 心境档案建档状态；
3. 支持全局壁纸 + 多人格独立壁纸（优先级：当前人格专属 -> 全局自定义 -> 插件内置默认图），
   支持单改构图位置 `pos_y`、替换时自动清理旧后缀文件、恢复默认自动回退。
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import math
import os
import re
import time
import unicodedata
from collections.abc import Mapping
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

MAX_WALLPAPER_BYTES = 4 * 1024 * 1024
DEFAULT_HERO_POS_Y = 31
DEFAULT_CUSTOM_POS_Y = 35
SCOPE_DEFAULT = "default"
SCOPE_GLOBAL = "global"
SCOPE_PERSONA = "persona"

_INDEX_VERSION = 1
_DEFAULT_PERSONA_KEY = "default"
_NONE_PERSONA_SENTINEL = "[%NONE]"
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SAFE_FILENAME_RE = re.compile(r"^[a-z0-9_]+\.(?:jpg|png|webp|gif)$")
_DATA_URL_PREFIX_RE = re.compile(
    r"^data:image/[a-z0-9.+-]+;base64,", re.IGNORECASE
)

__all__ = [
    "MAX_WALLPAPER_BYTES",
    "DEFAULT_HERO_POS_Y",
    "DEFAULT_CUSTOM_POS_Y",
    "SCOPE_DEFAULT",
    "SCOPE_GLOBAL",
    "SCOPE_PERSONA",
    "clamp_pos_y",
    "detect_image_format",
    "decode_image_data",
    "wallpaper_persona_stem",
    "WallpaperStore",
]


def _fmt_exc(exc: BaseException) -> str:
    name = type(exc).__name__
    msg = str(exc).strip()
    return f"{name}: {msg}" if msg else name


def _canon_persona_id(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return _DEFAULT_PERSONA_KEY
    text = str(raw).strip()
    if not text or text.upper() == _NONE_PERSONA_SENTINEL:
        return _DEFAULT_PERSONA_KEY
    return text


def clamp_pos_y(value: Any, default: int = DEFAULT_CUSTOM_POS_Y) -> int:
    """将横幅纵向构图百分比安全归一化为 0–100 整数。"""
    if value is None or isinstance(value, bool):
        return max(0, min(100, int(default)))
    try:
        num = float(value)
    except (TypeError, ValueError):
        return max(0, min(100, int(default)))
    if not math.isfinite(num):
        return max(0, min(100, int(default)))
    return max(0, min(100, int(round(num))))


def wallpaper_persona_stem(persona_id: Any) -> str:
    """将任意人格 ID 映射为与 `global` / `index` 永不冲突的安全文件主干。"""
    pid = _canon_persona_id(persona_id)
    digest = hashlib.sha1(pid.encode("utf-8")).hexdigest()[:10]
    folded = unicodedata.normalize("NFKD", pid).encode("ascii", "ignore").decode("ascii")
    tokens = _ASCII_TOKEN_RE.findall(folded.lower())
    slug = "_".join(tokens)[:20].strip("_")
    if not slug:
        slug = "p"
    return f"p_{slug}_{digest}"


def detect_image_format(data: bytes) -> tuple[str, str] | None:
    """按文件头魔数严格识别图片格式，返回 `(ext, mime)` 或 `None`。"""
    if not isinstance(data, (bytes, bytearray)) or len(data) < 6:
        return None
    buf = bytes(data[:16])
    if buf[:3] == b"\xff\xd8\xff":
        return ("jpg", "image/jpeg")
    if len(buf) >= 8 and buf[:8] == b"\x89PNG\r\n\x1a\n":
        return ("png", "image/png")
    if buf[:6] in (b"GIF87a", b"GIF89a"):
        return ("gif", "image/gif")
    if len(buf) >= 12 and buf[:4] == b"RIFF" and buf[8:12] == b"WEBP":
        return ("webp", "image/webp")
    return None


def decode_image_data(raw: Any) -> tuple[bytes, str, str]:
    """解码 data URL 或纯 base64 图片数据，返回 `(bytes, ext, mime)`。"""
    if not isinstance(raw, str):
        raise ValueError("图片数据格式无效，请重新选择图片")
    text = raw.strip()
    if not text:
        raise ValueError("图片数据为空，请重新选择图片")
    if text.lower().startswith("data:"):
        m = _DATA_URL_PREFIX_RE.match(text)
        if not m:
            raise ValueError("不支持的图片格式，请上传 JPG、PNG、WebP 或 GIF 图片")
        b64_part = text[m.end():]
    else:
        b64_part = text

    b64_clean = re.sub(r"\s+", "", b64_part)
    if not b64_clean:
        raise ValueError("图片数据为空，请重新选择图片")
    # 解码前先拦超大载荷，避免占用过多内存
    max_b64_len = ((MAX_WALLPAPER_BYTES + 2) // 3) * 4 + 16
    if len(b64_clean) > max_b64_len:
        raise ValueError("图片体积超过 4 MB 上限，请换一张或先压缩后再试")

    try:
        payload = base64.b64decode(b64_clean, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("图片编码损坏，请重新选择图片") from exc

    if not payload:
        raise ValueError("图片数据为空，请重新选择图片")
    if len(payload) > MAX_WALLPAPER_BYTES:
        raise ValueError("图片体积超过 4 MB 上限，请换一张或先压缩后再试")

    fmt = detect_image_format(payload)
    if fmt is None:
        raise ValueError("不支持的图片格式，请上传 JPG、PNG、WebP 或 GIF 图片")
    ext, mime = fmt
    return (payload, ext, mime)


def _read_json_dict(path: str) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError(f"JSON 根节点类型异常: {type(raw).__name__}")
    return raw


def _atomic_write_bytes(path: str, data: bytes) -> None:
    tmp = path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    encoded = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    _atomic_write_bytes(path, encoded)


def _atomic_copy_file(src_path: str, dst_path: str) -> bool:
    if not os.path.isfile(src_path):
        return False
    try:
        with open(src_path, "rb") as sf:
            payload = sf.read()
        if not payload:
            return False
        _atomic_write_bytes(dst_path, payload)
        return True
    except Exception:
        return False


def _is_safe_filename(name: Any) -> bool:
    if not isinstance(name, str):
        return False
    return bool(name and os.path.basename(name) == name and _SAFE_FILENAME_RE.match(name))


class WallpaperStore:
    """管理全局与按人格区分的 WebUI 自定义壁纸及构图元数据。"""

    def __init__(self, data_dir: str) -> None:
        self.data_dir = str(data_dir)
        self.wallpapers_dir = os.path.join(self.data_dir, "wallpapers")
        self.index_path = os.path.join(self.wallpapers_dir, "index.json")
        self._index: dict[str, Any] = self._load_index()

    @staticmethod
    def _empty_index() -> dict[str, Any]:
        return {
            "version": _INDEX_VERSION,
            "global": None,
            "personas": {},
        }

    @staticmethod
    def _normalize_slot(raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, Mapping):
            return None
        fname = str(raw.get("file") or "").strip()
        if not _is_safe_filename(fname):
            return None
        ext = fname.rsplit(".", 1)[-1].lower()
        default_mime = {
            "jpg": "image/jpeg",
            "png": "image/png",
            "webp": "image/webp",
            "gif": "image/gif",
        }.get(ext, "image/jpeg")
        mime = str(raw.get("mime") or default_mime).strip().lower()
        if mime not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
            mime = default_mime
        rev = str(raw.get("rev") or "").strip()[:32]
        pos_y = clamp_pos_y(raw.get("pos_y"), default=DEFAULT_CUSTOM_POS_Y)
        try:
            size = max(0, int(raw.get("size", 0) or 0))
        except (TypeError, ValueError):
            size = 0
        try:
            updated_at = float(raw.get("updated_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            updated_at = 0.0
        return {
            "file": fname,
            "mime": mime,
            "rev": rev,
            "pos_y": pos_y,
            "size": size,
            "updated_at": updated_at,
        }

    def _normalize_index(self, raw: dict[str, Any]) -> dict[str, Any]:
        idx = self._empty_index()
        idx["global"] = self._normalize_slot(raw.get("global"))
        raw_personas = raw.get("personas")
        if isinstance(raw_personas, Mapping):
            for k, v in raw_personas.items():
                slot = self._normalize_slot(v)
                if slot is None:
                    continue
                pid = _canon_persona_id(k)
                idx["personas"][pid] = slot
        return idx

    def _load_index(self) -> dict[str, Any]:
        """纯读加载 `wallpapers/index.json`（不创建目录）；损坏时尝试回读 `.bak`。"""
        for candidate in (self.index_path, self.index_path + ".bak"):
            if not os.path.isfile(candidate):
                continue
            try:
                return self._normalize_index(_read_json_dict(candidate))
            except Exception:
                continue
        return self._empty_index()

    def _save_index(self) -> bool:
        try:
            os.makedirs(self.wallpapers_dir, exist_ok=True)
            _atomic_write_json(self.index_path, self._index)
            _atomic_copy_file(self.index_path, self.index_path + ".bak")
            return True
        except Exception as exc:
            logger.warning("[鱼的心] 保存壁纸索引 index.json 失败: %s", _fmt_exc(exc))
            return False

    def _slot_file_path(self, slot: Mapping[str, Any] | None) -> str:
        if not isinstance(slot, Mapping):
            return ""
        fname = str(slot.get("file") or "").strip()
        if not _is_safe_filename(fname):
            return ""
        path = os.path.join(self.wallpapers_dir, fname)
        return path if os.path.isfile(path) else ""

    def _get_live_slot(self, scope: str, persona_id: str = "") -> dict[str, Any] | None:
        if scope == SCOPE_GLOBAL:
            slot = self._index.get("global")
        elif scope == SCOPE_PERSONA:
            pid = _canon_persona_id(persona_id)
            slot = (self._index.get("personas") or {}).get(pid)
        else:
            return None
        if not isinstance(slot, dict):
            return None
        path = self._slot_file_path(slot)
        if not path:
            return None
        return slot

    def _remove_file_if_safe(self, fname: str) -> None:
        if not _is_safe_filename(fname):
            return
        path = os.path.join(self.wallpapers_dir, fname)
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

    def _read_slot_data_url(self, slot: Mapping[str, Any] | None) -> tuple[str, str]:
        """纯读指定槽位的图片文件并编码为 data URL，返回 `(data_url, mime)`。"""
        path = self._slot_file_path(slot)
        if not path:
            return ("", "")
        try:
            if os.path.getsize(path) > MAX_WALLPAPER_BYTES:
                return ("", "")
            with open(path, "rb") as f:
                raw = f.read(MAX_WALLPAPER_BYTES + 1)
            if not raw or len(raw) > MAX_WALLPAPER_BYTES:
                return ("", "")
            fmt = detect_image_format(raw)
            if fmt is None:
                return ("", "")
            _, mime = fmt
            b64 = base64.b64encode(raw).decode("ascii")
            return (f"data:{mime};base64,{b64}", mime)
        except Exception as exc:
            logger.warning("[鱼的心] 读取壁纸文件失败 (%s): %s", os.path.basename(path), _fmt_exc(exc))
            return ("", "")

    def meta_for(
        self, persona_id: str = "", *, multi_persona: bool = False
    ) -> dict[str, Any]:
        """纯读返回指定视图的轻量壁纸元数据（绝不携带 base64，适合高频 `/state` 轮询）。"""
        global_slot = self._get_live_slot(SCOPE_GLOBAL)
        persona_slot = (
            self._get_live_slot(SCOPE_PERSONA, persona_id)
            if multi_persona
            else None
        )
        if persona_slot is not None:
            active_scope = SCOPE_PERSONA
            active_slot = persona_slot
        elif global_slot is not None:
            active_scope = SCOPE_GLOBAL
            active_slot = global_slot
        else:
            active_scope = SCOPE_DEFAULT
            active_slot = None

        return {
            "scope": active_scope,
            "rev": str(active_slot.get("rev") or "") if active_slot else "",
            "pos_y": (
                clamp_pos_y(active_slot.get("pos_y"), default=DEFAULT_CUSTOM_POS_Y)
                if active_slot
                else DEFAULT_HERO_POS_Y
            ),
            "mime": str(active_slot.get("mime") or "") if active_slot else "",
            "has_persona": persona_slot is not None,
            "has_global": global_slot is not None,
            "persona_pos_y": (
                clamp_pos_y(persona_slot.get("pos_y"), default=DEFAULT_CUSTOM_POS_Y)
                if persona_slot
                else None
            ),
            "global_pos_y": (
                clamp_pos_y(global_slot.get("pos_y"), default=DEFAULT_CUSTOM_POS_Y)
                if global_slot
                else None
            ),
            "persona_rev": str(persona_slot.get("rev") or "") if persona_slot else "",
            "global_rev": str(global_slot.get("rev") or "") if global_slot else "",
            "default_pos_y": DEFAULT_HERO_POS_Y,
            "max_bytes": MAX_WALLPAPER_BYTES,
        }

    def get_wallpaper(
        self,
        persona_id: str = "",
        *,
        multi_persona: bool = False,
        scope: str = "auto",
    ) -> dict[str, Any]:
        """读取当前生效壁纸（或指定槽位壁纸）的元数据与 `data_url`。"""
        meta = self.meta_for(persona_id, multi_persona=multi_persona)
        req_scope = str(scope or "auto").strip().lower()
        target_slot: dict[str, Any] | None = None
        resolved_scope = meta["scope"]

        if req_scope == SCOPE_GLOBAL:
            target_slot = self._get_live_slot(SCOPE_GLOBAL)
            resolved_scope = SCOPE_GLOBAL if target_slot is not None else SCOPE_DEFAULT
        elif req_scope == SCOPE_PERSONA:
            target_slot = (
                self._get_live_slot(SCOPE_PERSONA, persona_id)
                if multi_persona
                else None
            )
            resolved_scope = SCOPE_PERSONA if target_slot is not None else SCOPE_DEFAULT
        else:
            if meta["scope"] == SCOPE_PERSONA:
                target_slot = self._get_live_slot(SCOPE_PERSONA, persona_id)
            elif meta["scope"] == SCOPE_GLOBAL:
                target_slot = self._get_live_slot(SCOPE_GLOBAL)

        data_url = ""
        mime = ""
        if target_slot is not None:
            data_url, mime = self._read_slot_data_url(target_slot)
            if not data_url:
                resolved_scope = SCOPE_DEFAULT

        out = dict(meta)
        out["requested_scope"] = req_scope
        out["resolved_scope"] = resolved_scope
        out["data_url"] = data_url
        if mime:
            out["mime"] = mime
        return out

    def set_wallpaper(
        self,
        *,
        scope: str = SCOPE_GLOBAL,
        persona_id: str = "",
        image_data: str = "",
        pos_y: Any = None,
        multi_persona: bool = False,
    ) -> dict[str, Any]:
        """上传新壁纸或仅更新已有壁纸的纵向构图位置 `pos_y`。"""
        req_scope = str(scope or SCOPE_GLOBAL).strip().lower()
        if req_scope not in (SCOPE_GLOBAL, SCOPE_PERSONA):
            raise ValueError("无效的壁纸作用范围")
        if req_scope == SCOPE_PERSONA and not multi_persona:
            req_scope = SCOPE_GLOBAL

        pid = _canon_persona_id(persona_id) if req_scope == SCOPE_PERSONA else ""
        old_slot = (
            self._index.get("global")
            if req_scope == SCOPE_GLOBAL
            else (self._index.get("personas") or {}).get(pid)
        )
        old_fname = str(old_slot.get("file") or "") if isinstance(old_slot, Mapping) else ""
        has_img = bool(isinstance(image_data, str) and image_data.strip())
        now = time.time()

        if has_img:
            raw_bytes, ext, mime = decode_image_data(image_data)
            stem = "global" if req_scope == SCOPE_GLOBAL else wallpaper_persona_stem(pid)
            fname = f"{stem}.{ext}"
            rev = hashlib.sha1(raw_bytes).hexdigest()[:12]
            final_pos_y = clamp_pos_y(pos_y, default=DEFAULT_CUSTOM_POS_Y)

            os.makedirs(self.wallpapers_dir, exist_ok=True)
            dst_path = os.path.join(self.wallpapers_dir, fname)
            dst_existed = os.path.isfile(dst_path)
            _atomic_write_bytes(dst_path, raw_bytes)

            new_slot = {
                "file": fname,
                "mime": mime,
                "rev": rev,
                "pos_y": final_pos_y,
                "size": len(raw_bytes),
                "updated_at": now,
            }
            prev_index = copy.deepcopy(self._index)
            if req_scope == SCOPE_GLOBAL:
                self._index["global"] = new_slot
            else:
                self._index.setdefault("personas", {})[pid] = new_slot
            if not self._save_index():
                self._index = prev_index
                if not dst_existed and fname != old_fname:
                    self._remove_file_if_safe(fname)
                raise OSError("保存壁纸索引失败")
            if old_fname and old_fname != fname:
                self._remove_file_if_safe(old_fname)
        else:
            live = self._get_live_slot(req_scope, pid)
            if live is None:
                raise ValueError("当前位置还没有自定义壁纸，请先选择一张图片")
            prev_index = copy.deepcopy(self._index)
            live["pos_y"] = clamp_pos_y(
                pos_y, default=clamp_pos_y(live.get("pos_y"), default=DEFAULT_CUSTOM_POS_Y)
            )
            live["updated_at"] = now
            if not self._save_index():
                self._index = prev_index
                raise OSError("保存壁纸索引失败")

        return self.get_wallpaper(
            persona_id, multi_persona=multi_persona, scope="auto"
        )

    def reset_wallpaper(
        self,
        *,
        scope: str = SCOPE_GLOBAL,
        persona_id: str = "",
        multi_persona: bool = False,
    ) -> dict[str, Any]:
        """清除全局或指定人格的自定义壁纸并删除磁盘文件，自动返回回退后的当前壁纸。"""
        req_scope = str(scope or SCOPE_GLOBAL).strip().lower()
        if req_scope not in (SCOPE_GLOBAL, SCOPE_PERSONA):
            raise ValueError("无效的壁纸作用范围")
        if req_scope == SCOPE_PERSONA and not multi_persona:
            req_scope = SCOPE_GLOBAL

        changed = False
        removed_fname = ""
        prev_index = copy.deepcopy(self._index)
        if req_scope == SCOPE_GLOBAL:
            old_slot = self._index.get("global")
            if isinstance(old_slot, Mapping):
                removed_fname = str(old_slot.get("file") or "")
                changed = True
            self._index["global"] = None
        else:
            pid = _canon_persona_id(persona_id)
            personas = self._index.get("personas")
            if isinstance(personas, dict) and pid in personas:
                old_slot = personas.pop(pid, None)
                if isinstance(old_slot, Mapping):
                    removed_fname = str(old_slot.get("file") or "")
                changed = True

        if changed or os.path.isfile(self.index_path):
            if not self._save_index():
                self._index = prev_index
                raise OSError("保存壁纸索引失败")
        if removed_fname:
            self._remove_file_if_safe(removed_fname)

        return self.get_wallpaper(
            persona_id, multi_persona=multi_persona, scope="auto"
        )
