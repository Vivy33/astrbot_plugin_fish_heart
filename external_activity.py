"""外部活动二阶段计算内核。仅供隔离验证，不注册入口，不读宿主或存档。

固定调用值 -> 核验事实 -> 核算候选 -> 解释提交证据。候选本身不是成功。
调用方负责采集事实、序列化同档操作、保管待定期限，等待后必须重新判定。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from datetime import date, datetime, timezone
from fractions import Fraction
from typing import NamedTuple


class Uncertain(RuntimeError):
    """无法肯定地回答本次请求，不得把它降格为一次可重试的保存失败。"""

    def __init__(self):
        super().__init__("activity result unavailable")


class Limits(NamedTuple):
    """本次已核实的能力。None 表示未开放，工作量上限为零表示仅计时。"""
    multi: bool
    duration: int
    age: int
    hold: int
    quantity: int = 0


_TEXT_UNIT = "text_coverage_v1"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_LABEL = re.compile(r"[a-z][a-z0-9_]{0,31}")
_COMMON = frozenset(("source", "event_id", "persona_id", "ended_at"))
_OPTIONAL = frozenset(("umo", "activity"))
_FAILURES = frozenset((
    "disabled", "scope_denied", "invalid_payload", "unsupported_signal",
    "event_conflict", "stale_event", "rest_blocked", "state_pending",
    "capacity_exceeded", "save_failed",
))


def _plain_map(value):
    return type(value) is dict and all(type(k) is str for k in value)


def _number(value):
    # 拒绝自定义 __float__，绝不靠 float 的舍入结果比较两个整数。
    if type(value) is int:
        return abs(value) <= _MAX_FINITE_INT
    return type(value) is float and math.isfinite(value)


_MAX_FINITE_INT = int(float.fromhex("0x1.fffffffffffffp1023"))


def _positive_int(value):
    return type(value) is int and 0 < value <= _MAX_FINITE_INT


def _exact_string(value):
    return (type(value) is str and bool(value) and value == value.strip()
            and not any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in value))


def _identifier(value):
    return type(value) is str and _IDENTIFIER.fullmatch(value) is not None


def read_limits(declaration):
    """在隔离环境解释一份公开声明的值。结构坏的扩展不影响合法时间型。"""
    if not _plain_map(declaration) or declaration.get("enabled") is not True:
        return None
    multi = declaration.get("multi_persona")
    base = declaration.get("external_experience")
    if type(multi) is not bool or not _plain_map(base):
        return None
    version = base.get("version")
    signals = base.get("supported_signals")
    duration, age, hold = (base.get(k) for k in
                           ("max_duration_seconds", "max_event_age_seconds", "dedupe_seconds"))
    if (type(version) is not int or version != 1 or base.get("activity") is not True
            or type(signals) is not list or not all(type(x) is str for x in signals)
            or "effort" not in signals or not all(map(_positive_int, (duration, age, hold)))
            or hold <= age):
        return None
    work = base.get("workload")
    quantity = 0
    if _plain_map(work) and type(work.get("version")) is int and work.get("version") == 1:
        units = work.get("max_quantity_by_unit")
        if _plain_map(units) and _positive_int(units.get(_TEXT_UNIT)):
            quantity = units[_TEXT_UNIT]
    return Limits(multi, duration, age, hold, quantity)


def _supported_limits(limits):
    # 解析声明不等于批准扩大历史首报窗。隔离实现没有跨队列扩窗交接证明。
    return (type(limits) is Limits and type(limits.multi) is bool
            and all(map(_positive_int, (limits.duration, limits.age, limits.hold)))
            and limits.age <= 300 < limits.hold <= ((1 << 63) - 1) // 10**9
            and type(limits.quantity) is int and 0 <= limits.quantity <= _MAX_FINITE_INT)


def _digest(domain, *parts):
    """v1 域、类型、字节数、值。None 有独立类型，表示可选键缺失。"""
    h = hashlib.sha256(b"fish-heart/activity/v1/" + domain + b"\x00")
    for part in parts:
        if part is None:
            kind, data = b"-", b""
        elif type(part) is str:
            kind, data = b"s", part.encode("utf-8")
        elif type(part) is int:
            kind, data = b"i", str(part).encode("ascii")
        elif isinstance(part, Fraction):
            kind, data = b"r", str(part).encode("ascii")
        else:
            raise TypeError("unsupported digest input")
        h.update(kind + len(data).to_bytes(8, "big") + data)
    return h.hexdigest()


def scope_digest(source, persona_id, umo, unit):
    # 空人格为唯一单心，空会话为独立范围，空单位只表示时间型。
    return _digest(b"scope", source, persona_id, umo, unit)


def target_digest(persona_id):
    return _digest(b"target", "persona" if persona_id else "single", persona_id)


class Request(NamedTuple):
    """首次等待前取得的不可变标量，不保留任何调用方字典。"""
    source: str
    event_id: str
    persona_id: str
    ended_at: int
    umo: str | None
    activity: str | None
    duration: int | float | None
    effort: int | float | None
    unit: str
    quantity: int | None

    @property
    def key(self):
        return _digest(b"key", self.source, self.event_id)

    @property
    def scope(self):
        return scope_digest(self.source, self.persona_id, self.umo or "", self.unit)

    @property
    def payload(self):
        # 两个小数字段的整数形式也取同一精确数义。与记账的二进制差分开。
        if self.unit:
            measure = ("work", self.unit, self.quantity)
        else:
            measure = ("time", Fraction(str(self.duration)), Fraction(str(self.effort)))
        return _digest(b"payload", self.source, self.event_id, self.persona_id,
                       self.ended_at, self.umo, self.activity, *measure)

    def packet(self):
        values = dict(source=self.source, event_id=self.event_id,
                      persona_id=self.persona_id, ended_at=self.ended_at)
        if self.umo is not None:
            values["umo"] = self.umo
        if self.activity is not None:
            values["activity"] = self.activity
        if self.unit:
            values["work"] = dict(unit=self.unit, quantity=self.quantity)
        else:
            values.update(duration_seconds=self.duration, experience=dict(effort=self.effort))
        return values


def _refuse(event_id, code="invalid_payload"):
    if code not in _FAILURES:
        raise Uncertain()
    return dict(ok=False, applied=False, duplicate=False, code=code, event_id=event_id)


def _success(request, *, duplicate):
    return dict(ok=True, applied=not duplicate, duplicate=duplicate,
                code="duplicate" if duplicate else "accepted",
                source=request.source, persona_id=request.persona_id, event_id=request.event_id)


def capture(raw, limits=None, *, environment_ok=True):
    """返回不可变请求或五键拒绝。先看基础能力，数量和年龄上限留到查重后。"""
    # 不拿字符串查含未知键的字典，避免散列冲突触发对方的 __eq__。
    event = next((v for k, v in raw.items() if type(k) is str and k == "event_id"),
                 None) if type(raw) is dict else None
    event = event if _identifier(event) else ""
    if not _supported_limits(limits):
        return _refuse(event, "disabled")
    if environment_ok is not True:
        raise Uncertain()
    if not event or not _plain_map(raw) or not _COMMON.issubset(raw):
        return _refuse(event)
    keys = raw.keys() - _COMMON - _OPTIONAL
    if keys != {"duration_seconds", "experience"} and keys != {"work"}:
        return _refuse(event)
    source, pid, end = raw["source"], raw["persona_id"], raw["ended_at"]
    if (not _identifier(source) or not _positive_int(end) or type(pid) is not str
            or len(pid) > 128 or (pid and not _exact_string(pid)) or pid.lower() == "[%none]"):
        return _refuse(event)
    umo, label = raw.get("umo"), raw.get("activity")
    if "umo" in raw and (not _exact_string(umo) or len(umo) > 512):
        return _refuse(event)
    if "activity" in raw and (type(label) is not str or not _LABEL.fullmatch(label)):
        return _refuse(event)
    if "work" in raw:
        work = raw["work"]
        if not _plain_map(work) or work.keys() != {"quantity", "unit"}:
            return _refuse(event)
        unit, quantity = work["unit"], work["quantity"]
        if not _exact_string(unit) or not _positive_int(quantity):
            return _refuse(event)
        if not limits.quantity:
            return _refuse(event, "disabled")
        if unit != _TEXT_UNIT:
            return _refuse(event, "unsupported_signal")
        return Request(source, event, pid, end, umo, label, None, None, unit, quantity)
    signal = raw["experience"]
    if not _plain_map(signal) or not signal:
        return _refuse(event)
    if signal.keys() != {"effort"}:
        return _refuse(event, "unsupported_signal")
    duration, effort = raw["duration_seconds"], signal["effort"]
    if not _number(duration) or duration <= 0 or not _number(effort) or not 0 <= effort <= 1:
        return _refuse(event)
    return Request(source, event, pid, end, umo, label, duration, effort, "", None)


# 2C。这里处理上层已经核验的值，不持有宿主实例、可变配置或真实档案。
_SCOPE_RECEIVER = "astrbot_plugin_fish_heart"


class ActivityScope(NamedTuple):
    source: str
    persona_id: str
    umo: str       # 空串只表示已明确选择的独立活动
    unit: str      # 空串只表示时间型


class ScopeConfig(NamedTuple):
    enabled: bool = False
    workload_enabled: bool = False
    multi: bool | None = None
    grants: frozenset[ActivityScope] = frozenset()


class SessionProof(NamedTuple):
    """以同一个原始 UMO 查询并由对应版本解析成功的只读证据。"""
    umo: str
    adapter_id: str
    platform_name: str
    message_type: str
    session_id: str
    plugin_set: tuple[str, ...]
    persona_id: str | None  # 最终解析出的真实实体，单心不依赖它
    # 互斥。旧版是逐插件启用核验通过的名称，新版是有效配置的禁用清单。
    enabled_for_session: tuple[str, ...] | None = None
    disabled_plugins: tuple[str, ...] | None = None


class ScopeFacts(NamedTuple):
    """证据按本次调用、当前档案采集。未知、未查与明确空集合不能混用。"""
    grants: frozenset[ActivityScope] = frozenset()
    multi: bool | None = None
    backend_multi: bool | None = None
    target: str | None = None
    entity: str | None = None
    # 只含本轮唯一、已启用、仍为原在用实例且两端不同的注册名。
    registered: tuple[str, ...] = ()
    sessions: tuple[SessionProof, ...] = ()
    origin: str = "unknown"
    dormant: bool | None = None
    index_dormant: bool | None = None
    known: tuple[str, ...] | None = None
    empty_default: str | None = None
    revoked: frozenset[ActivityScope] = frozenset()


def _scope_identifier(text: object, limit: int) -> bool:
    return _exact_string(text) and len(text) <= limit and "*" not in text and "?" not in text


def _grant_projection(rows: object, multi: bool, workload: bool) -> frozenset[ActivityScope]:
    """按完整模板定位一组。即使第二枚许可暂时不能用，也先把两枚一起判冲突。"""
    if type(rows) is not list:
        return frozenset()
    mode = "persona" if multi else "single"
    groups = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        template = row.get("__template_key")
        if type(template) is not str or template not in (mode + "_session", mode + "_independent"):
            continue
        source = row.get("source")
        if not _identifier(source):
            continue
        expected = {"__template_key", "source", "time", _TEXT_UNIT}
        pid = umo = ""
        if multi:
            pid = row.get("persona_id")
            if not _scope_identifier(pid, 128) or pid.upper() == "[%NONE]":
                continue
            expected.add("persona_id")
        if template == mode + "_session":
            umo = row.get("umo")
            if not _scope_identifier(umo, 512):
                continue
            expected.add("umo")
        key = source, pid, umo
        flags = row.get("time"), row.get(_TEXT_UNIT)
        if (set(row) != expected or any(type(flag) is not bool for flag in flags)
                or groups.get(key, flags) != flags):
            groups[key] = None  # 既已冲突，后续完全合法的同组行也不能复活它。
        else:
            groups[key] = flags
    granted = set()
    for key, flags in groups.items():
        if flags is None:
            continue
        if flags[0]:
            granted.add(ActivityScope(*key, ""))
        if flags[1] and workload:
            granted.add(ActivityScope(*key, _TEXT_UNIT))
    return frozenset(granted)


def scope_configuration(config: Mapping) -> ScopeConfig:
    """仅对传入的试验配置取不可变投影。现有总开关和模式只在健康缺省时沿用默认。"""
    if not isinstance(config, Mapping):
        return ScopeConfig()
    try:
        identity = config.get("identity", {})
        activity = config.get("external_activity")
        if (not isinstance(identity, Mapping) or not isinstance(activity, Mapping)
                or "multi_persona" in config or "identity.multi_persona" in config
                or "multi_persona" in activity or "identity" in activity
                or "multi_persona.enabled" in config or "multi_persona.enabled" in identity):
            return ScopeConfig()
        multi = identity.get("multi_persona", False)
        if (type(multi) is not bool or config.get("enabled", True) is not True
                or activity.get("enabled") is not True):
            return ScopeConfig()
        workload = activity.get("workload_enabled") is True
        grants = _grant_projection(activity.get("grants"), multi, workload)
        return ScopeConfig(True, workload, multi, grants)
    except Exception:
        # 宿主 Mapping 读取异常不能当作“缺省且开启”。
        return ScopeConfig()


def packet_scope(packet: dict) -> ActivityScope:
    """仅对已通过静态检查并固定的内部包使用。"""
    return ActivityScope(packet["source"], packet["persona_id"], packet.get("umo", ""),
                         packet["work"]["unit"] if "work" in packet else "")


def invalidate_scope(facts: ScopeFacts, scope: ActivityScope) -> ScopeFacts:
    return facts._replace(revoked=facts.revoked | {scope})


def prior_scope(packet: dict, facts: ScopeFacts, digest: str) -> ActivityScope | None:
    """只在当前有效的本地许可中反查。宿主补核后仍须重新 verify_scope。"""
    found = None
    for scope in facts.grants - facts.revoked:
        if (scope.source == packet["source"] and scope.persona_id == packet["persona_id"]
                and scope_digest(*scope) == digest):
            if found is not None:
                return None
            found = scope
    return found


def _plugin_names(names: object) -> bool:
    return type(names) is tuple and all(_exact_string(s) for s in names)


def _session_ok(facts: ScopeFacts, umo: str, pid: str, source: str = "") -> bool:
    """独立活动只需核对该聊天内的鱼心和目标绑定，不需来源在该聊天内获准。"""
    if (not _scope_identifier(umo, 512) or type(facts.sessions) is not tuple
            or not all(isinstance(p, SessionProof) for p in facts.sessions)):
        return False
    matches = [proof for proof in facts.sessions if proof.umo == umo]
    if len(matches) != 1:
        return False
    proof = matches[0]
    parts = umo.split(":", 2)
    if (parts != [proof.adapter_id, proof.message_type, proof.session_id]
            or not all(p.strip() for p in parts)
            or not _scope_identifier(proof.platform_name, 512)
            or (pid and proof.persona_id != pid)):
        return False
    needed = {_SCOPE_RECEIVER, source} if source else {_SCOPE_RECEIVER}
    allowed = proof.plugin_set
    if not _plugin_names(allowed):
        return False
    if allowed != ("*",) and ("*" in allowed or not needed.issubset(allowed)):
        return False
    enabled, disabled = proof.enabled_for_session, proof.disabled_plugins
    if enabled is not None:
        return (disabled is None and _plugin_names(enabled)
                and "*" not in enabled and needed.issubset(enabled))
    return _plugin_names(disabled) and "*" not in disabled and needed.isdisjoint(disabled)


def verify_scope(scope: ActivityScope, facts: ScopeFacts) -> str:
    """不在获准前读档案来源。只查身份和可信来源，休眠与活跃留到查重之后。"""
    if scope not in facts.grants or scope in facts.revoked:
        return "scope_denied"
    src, pid, umo, unit = scope
    if (facts.multi is not bool(pid) or facts.backend_multi is not facts.multi
            or src == _SCOPE_RECEIVER or unit not in ("", _TEXT_UNIT)
            or not _plugin_names(facts.registered)
            or facts.registered.count(src) != 1 or facts.registered.count(_SCOPE_RECEIVER) != 1
            or (umo and not _session_ok(facts, umo, pid, src))
            or (pid and facts.entity != pid) or facts.target != pid
            or facts.origin in ("missing", "unsaved")):
        return "scope_denied"
    return "" if facts.origin == "primary" else "history_unknown"


def scope_decision(packet: dict, facts: ScopeFacts) -> str:
    return verify_scope(packet_scope(packet), facts)


def active_decision(packet: dict, facts: ScopeFacts) -> str:
    """仅用于身份已核实、查无成功记录的新事件。"""
    pid = packet["persona_id"]
    if facts.dormant is not False or (pid and facts.index_dormant is not False):
        return "scope_denied"
    if not pid or "umo" in packet:  # 绑定已在本轮授权中确认
        return ""
    if facts.known == () and facts.empty_default == pid:
        return ""
    if type(facts.known) is tuple and any(_session_ok(facts, umo, pid) for umo in facts.known):
        return ""
    return "scope_denied"


# 精确额度和最小账本
METER_FIELD = "external_activity_ledger"
_METER_NS = 10 ** 9
_MAX_NS = (1 << 63) - 1


class MeterError(ValueError):
    """原始证据或时间不可信，不能推断这笔从未提交。"""


class CapacityExceeded(ValueError):
    """仅在已通过前置判定后，候选放不下才使用。"""


class MeterPolicy(NamedTuple):
    k: float = 0.1
    b: float = 5
    hour: float | Fraction | None = 6
    day: float | Fraction | None = 18
    hold_s: int = 86400
    receipt_limit: int = 256
    usage_limit: int = 256
    byte_limit: int = 192 * 1024


class MeterClock(NamedTuple):
    wall_ns: int
    monotonic_ns: int
    origin_offset: int
    ok: bool


class Pending(NamedTuple):
    """仅随同一档案复用。持有者在真正固化、过期移除或换档后才丢弃。"""
    target: str
    archive_id: str
    key: str
    accepted_ns: int
    hold_s: int
    committed_ns: int


class MeterView(NamedTuple):
    fatigue: float
    ledger: dict | None
    now_ns: int
    pending: Pending | None
    clock_ok: bool
    mode: str
    target: str


class Charge(NamedTuple):
    fatigue: float
    delta: Fraction
    units: float
    wanted: float
    remaining: Fraction | None
    view: MeterView
    policy: MeterPolicy


def _meter_require(condition: bool) -> None:
    if not condition:
        raise MeterError("invalid activity evidence")


def _meter_time(value: int) -> bool:
    return type(value) is int and 0 < value <= _MAX_NS


def _meter_number(value: object) -> bool:
    return (type(value) is int and value.bit_length() <= 1023
            or type(value) is float and math.isfinite(value))


def _meter_hex(value: object, width: int = 64) -> bool:
    return (type(value) is str and len(value) == width
            and re.fullmatch("[0-9a-f]+", value) is not None)


def sample_clock(previous: MeterClock | None, *, wall_ns: int, monotonic_ns: int,
                 tolerance_ns: int = 0) -> MeterClock:
    """纯样本比较。用起点校验累积漂移，异常不能靠下一次看似正常的读数洗掉。"""
    _meter_require(_meter_time(wall_ns) and type(monotonic_ns) is int and monotonic_ns >= 0
                   and type(tolerance_ns) is int and tolerance_ns >= 0)
    offset = wall_ns - monotonic_ns
    if previous is None:
        return MeterClock(wall_ns, monotonic_ns, offset, True)
    ok = (previous.ok and wall_ns >= previous.wall_ns and monotonic_ns >= previous.monotonic_ns
          and abs(offset - previous.origin_offset) <= tolerance_ns)
    return MeterClock(wall_ns, monotonic_ns, previous.origin_offset, ok)


def _meter_fatigue(state: dict) -> float:
    _meter_require(type(state) is dict and "_storage_recovered" not in state
                   and type(state.get("drives")) is dict)
    fatigue = state["drives"].get("fatigue")
    _meter_require(_meter_number(fatigue) and 0 <= fatigue <= 100)
    return float(fatigue)


def decode_meter_state(raw: bytes) -> dict:
    """严格检查原始候选来源。活动路径不能无损重存重复键，普通读档不经过此处。"""
    def unique(pairs):
        obj = dict(pairs)
        _meter_require(len(obj) == len(pairs))
        return obj

    def finite(text):
        number = float(text)
        _meter_require(math.isfinite(number))
        return number

    _meter_require(type(raw) is bytes)
    try:
        state = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                           parse_constant=finite, parse_float=finite)
        _meter_fatigue(state)
        return state
    except (ValueError, OverflowError, RecursionError):
        pass
    # 在异常块外抛出，防止 JSONDecodeError.doc 进入异常链。
    raise MeterError("unreadable activity history")


def _checked_ledger(ledger: dict, mode: str, target: str) -> tuple[dict, str | None]:
    """校验并复制已知层级，未知子版本、空值和损坏均不回退为空账。"""
    _meter_require(type(ledger) is dict and ledger.keys() == {
        "schema", "archive", "time_floor_ns", "receipts", "usage"})
    archive, floor = ledger["archive"], ledger["time_floor_ns"]
    _meter_require(type(ledger["schema"]) is int and ledger["schema"] == 1 and _meter_time(floor))
    _meter_require(type(archive) is dict and archive.keys() == {"mode", "target", "id"}
                   and _meter_hex(archive["id"], 32)
                   and type(archive["mode"]) is str and archive["mode"] == mode
                   and type(archive["target"]) is str and archive["target"] == target)
    _meter_require(type(ledger["receipts"]) is dict and type(ledger["usage"]) is list)
    receipts, usage = {}, []
    last = 0
    for row in ledger["usage"]:
        _meter_require(type(row) is list and len(row) == 3)
        at, n, e = row
        _meter_require(_meter_time(at) and last <= at <= floor and type(e) is int and 0 <= e <= 1074
                       and type(n) is int and 0 < n <= (100 << e) and (not e or n % 2 == 1))
        last = at
        usage.append(row.copy())
    pending_key = None
    for key, item in ledger["receipts"].items():
        _meter_require(_meter_hex(key) and type(item) is dict and item.keys() == {
            "payload", "scope", "accepted_ns", "hold_s", "until_ns"})
        at, hold, until = item["accepted_ns"], item["hold_s"], item["until_ns"]
        _meter_require(_meter_hex(item["payload"]) and _meter_hex(item["scope"])
                       and _meter_time(at) and at <= floor and type(hold) is int
                       and 300 < hold <= (_MAX_NS - at) // _METER_NS)
        if until is None:
            _meter_require(pending_key is None)
            pending_key = key
        else:
            _meter_require(_meter_time(until) and at <= until - hold * _METER_NS <= floor)
            # 下一候选进入同步区时，旧凭据的提交确认已结束。
            last = max(last, until - hold * _METER_NS)
        last = max(last, at)
        receipts[key] = item.copy()
    if pending_key is not None:
        _meter_require(receipts[pending_key]["accepted_ns"] == last)
    return dict(ledger, archive=archive.copy(), receipts=receipts, usage=usage), pending_key


def read_meter(state: dict, *, mode: str, target: str, now_ns: int,
               pending: Pending | None = None, clock_ok: bool = True) -> MeterView:
    """读当前档独立快照，首次可信装载或确认提交后由调用层记住返回的 pending。"""
    _meter_require(type(mode) is str and mode in ("single", "persona") and _meter_hex(target)
                   and _meter_time(now_ns) and type(clock_ok) is bool)
    fatigue = _meter_fatigue(state)
    if METER_FIELD not in state:
        _meter_require(pending is None)
        return MeterView(fatigue, None, now_ns, None, clock_ok, mode, target)
    ledger, key = _checked_ledger(state[METER_FIELD], mode, target)
    clock_ok = clock_ok and now_ns >= ledger["time_floor_ns"]
    if key is None:
        _meter_require(pending is None)
    else:
        record = ledger["receipts"][key]
        hold = record["hold_s"]
        identity = (target, ledger["archive"]["id"], key, record["accepted_ns"], hold)
        if pending is not None:
            _meter_require(type(pending) is Pending and pending[:-1] == identity
                           and _meter_time(pending.committed_ns)
                           and pending.committed_ns >= record["accepted_ns"])
            clock_ok = clock_ok and pending.committed_ns <= now_ns
        elif clock_ok:
            pending = Pending(*identity, now_ns)
        if pending is not None and pending.committed_ns + hold * _METER_NS > _MAX_NS:
            clock_ok = False
    return MeterView(fatigue, ledger, now_ns, pending, clock_ok, mode, target)


def _meter_until(view: MeterView, receipt: dict) -> int:
    if receipt["until_ns"] is not None:
        return receipt["until_ns"]
    _meter_require(view.pending is not None)
    return view.pending.committed_ns + receipt["hold_s"] * _METER_NS


def meter_receipt(view: MeterView, key: str) -> dict | None:
    """异常时只返还仍留存的历史供核实原成功，不能宣布未命中或释放凭据。"""
    _meter_require(_meter_hex(key))
    record = view.ledger["receipts"].get(key) if view.ledger else None
    if record is not None and (not view.clock_ok or view.now_ns < _meter_until(view, record)):
        return record.copy()
    _meter_require(view.clock_ok)
    return None


def solidify_meter(view: MeterView) -> dict | None:
    """仅供保存候选调用。过滤过期项，期限按提交后的首次可信采样固定。"""
    _meter_require(view.clock_ok)
    if view.ledger is None:
        return None
    receipts = {}
    for key, record in view.ledger["receipts"].items():
        until = _meter_until(view, record)
        if view.now_ns < until:
            receipts[key] = dict(record, until_ns=until)
    usage = [row.copy() for row in view.ledger["usage"] if row[0] > view.now_ns - 86400 * _METER_NS]
    return dict(view.ledger, archive=view.ledger["archive"].copy(), time_floor_ns=view.now_ns,
                receipts=receipts, usage=usage)


def _meter_remaining(view: MeterView, policy: MeterPolicy) -> Fraction | None:
    hour = day = Fraction(0)
    if view.ledger:
        for at, n, e in view.ledger["usage"]:
            age = view.now_ns - at
            if age < 86400 * _METER_NS:
                delta = Fraction(n, 1 << e)
                day += delta
                if age < 3600 * _METER_NS:
                    hour += delta
    balances = []
    for limit, used in ((policy.hour, hour), (policy.day, day)):
        if limit is not None:
            _meter_require((_meter_number(limit) or type(limit) is Fraction) and limit >= 0)
            balances.append(max(Fraction(0), Fraction(limit) - used))
    return min(balances) if balances else None


def meter_charge(view: MeterView, packet: dict, m: float,
                 policy: MeterPolicy = MeterPolicy()) -> Charge:
    """仅处理通过静态校验与单笔上限的包。无凭据容量裁决，供作息对照复用。"""
    _meter_require(view.clock_ok and _meter_number(m) and 0 <= m <= 2
                   and _meter_number(policy.k) and policy.k > 0
                   and _meter_number(policy.b) and policy.b > 0)
    if "work" in packet:
        units = packet["work"]["quantity"] * policy.b / 1000
    else:
        units = packet["duration_seconds"] * packet["experience"]["effort"] / 60
    x = policy.k * units * m
    _meter_require(math.isfinite(x) and x >= 0)
    before = view.fatigue
    # 最小次正规数先除以 200 会直接变成零。此区间二次项已小于最小浮点数。
    wanted = ((1 - before / 200) * x if x < 1e-300
              else (200 - before) * -math.expm1(-x / 200))
    after = min(100.0, before + wanted)
    remaining = _meter_remaining(view, policy)
    # 额度以实际存储的双精度差为准。余额本身不能先舍入后拿来放行。
    if remaining is not None:
        ceiling = Fraction(before) + remaining
        if after > ceiling:
            after = float(ceiling)
            if after > ceiling:
                after = math.nextafter(after, before)
    delta = Fraction(after) - Fraction(before)
    _meter_require(delta >= 0 and (remaining is None or delta <= remaining))
    return Charge(after, delta, units, wanted, remaining, view, policy)


def meter_bytes(ledger: dict) -> int:
    """计根字段缩进至末尾，不计两侧的外层括号和换行，为待定期限预留 19 位。"""
    encoded = json.dumps({METER_FIELD: ledger}, ensure_ascii=False, indent=2, allow_nan=False)
    reserve = sum(15 for row in ledger["receipts"].values() if row["until_ns"] is None)
    return len(encoded.encode("utf-8")) - 4 + reserve


def meter_candidate(view: MeterView, charge: Charge, *, key: str, payload: str, scope: str,
                    archive_id: str, policy: MeterPolicy = MeterPolicy()) -> dict:
    """仅生成独立账本。调用层仍须将 charge.fatigue 和该账本同一原子提交。"""
    _meter_require(view.clock_ok and charge.view is view and charge.policy == policy
                   and _meter_hex(payload) and _meter_hex(scope) and _meter_hex(archive_id, 32)
                   and type(policy.hold_s) is int
                   and 300 < policy.hold_s <= (_MAX_NS - view.now_ns) // _METER_NS
                   and meter_receipt(view, key) is None)
    _meter_require(_meter_number(charge.fatigue) and view.fatigue <= charge.fatigue <= 100
                   and type(charge.delta) is Fraction
                   and charge.delta == Fraction(charge.fatigue) - Fraction(view.fatigue)
                   and (charge.remaining is None or charge.delta <= charge.remaining))
    _meter_require(all(type(limit) is int and limit >= 0 for limit in
                       (policy.receipt_limit, policy.usage_limit, policy.byte_limit)))
    ledger = solidify_meter(view)
    if ledger is None:
        ledger = {"schema": 1, "archive": {"id": archive_id, "mode": view.mode, "target": view.target},
                  "time_floor_ns": view.now_ns, "receipts": {}, "usage": []}
    else:
        _meter_require(ledger["archive"]["id"] == archive_id)
    receipts, usage = ledger["receipts"], ledger["usage"]
    if len(receipts) >= policy.receipt_limit or (charge.delta and len(usage) >= policy.usage_limit):
        raise CapacityExceeded()
    receipts[key] = {"payload": payload, "scope": scope, "accepted_ns": view.now_ns,
                     "hold_s": policy.hold_s, "until_ns": None}
    if charge.delta:
        usage.append([view.now_ns, charge.delta.numerator, charge.delta.denominator.bit_length() - 1])
    # 固定格式下 256 + 256 条按最宽字段为 196414 字节。缩容或大样本才需要实算。
    if not (len(receipts) <= 256 and len(usage) <= 256 and policy.byte_limit >= 196414):
        if meter_bytes(ledger) > policy.byte_limit:
            raise CapacityExceeded()
    return ledger


# 作息和恢复，仅消费同一时刻的副本事实
class SleepFacts(NamedTuple):
    """单次作息观测。布尔值对应实际分支，不是预览后疲惫的差值。"""

    now_ns: int
    enabled: bool = True
    awake: bool = True
    wake: float = 0
    early_due: bool = False
    nap_due: bool = False
    tick: str = "none"            # none / natural / catch_up
    hangover: str = ""            # 当天尚未处理且来源日期有效的 mild / heavy
    pre_hangover: float | None = None  # 自然一跳时，昨夜影响应用前的疲惫
    evaluated_fatigue: float | None = None
    sensitive: bool = False       # 有可能重新解释过去的作息区间
    contrast: SleepFacts | None = None


def sleep_datetime(now_ns: int, zone) -> datetime:
    """日历只精确到微秒，先在 UTC 组成完整瞬间，避免本地加法丢掉 fold。"""
    sec, ns = divmod(now_ns, 1_000_000_000)
    if zone is None:
        return datetime.fromtimestamp(sec).replace(microsecond=ns // 1000)
    utc = datetime.fromtimestamp(sec, timezone.utc).replace(microsecond=ns // 1000)
    return utc.astimezone(zone)


def _sleep_number(value) -> Fraction:
    # D06 按传入数值的十进制语义比较。不可把 float 的二进制误差带入加法。
    if type(value) is int:
        return Fraction(value)
    if type(value) is float and math.isfinite(value):
        return Fraction(str(value))
    raise ValueError("invalid sleep evidence")


def latest_wake(now_ns: int, *snapshots):
    """只查实际完成的睡眠，从原始记录和副本转换中取最新值并保留其表示。"""
    latest = 0
    now = Fraction(now_ns, 1_000_000_000)
    for st in snapshots:
        ends = [st.get("sleep_last_wake_ts", 0), st.get("sleep_last_nap_wake_ts", 0)]
        if "sleep_last_window" in st:
            window = st["sleep_last_window"]
            if type(window) is not dict:
                raise ValueError("invalid window")
            if window:
                day = window.get("day")
                if type(day) is not str or len(day) != 10 or date.fromisoformat(day).isoformat() != day:
                    raise ValueError("invalid day")
                if not 0 < _sleep_number(window.get("start")) < _sleep_number(window.get("end")):
                    raise ValueError("invalid window")
                ends.append(window["end"])
        for stamp in ends:
            value = _sleep_number(stamp)
            if not 0 <= value <= now:
                raise ValueError("invalid wake time")
            if value > _sleep_number(latest):
                latest = stamp
    return latest


def sleep_tick(now_ns: int, *, last_tick, interval_seconds, started) -> str:
    """按 _step_current_persona 实际浮点轮询顺序。D06 的精确十进制只用于醒点。"""
    if not _meter_time(now_ns) or not all(map(_number, (last_tick, interval_seconds, started))):
        raise ValueError("invalid tick evidence")
    now = now_ns / 1_000_000_000
    gap = now - float(last_tick)
    interval = float(interval_seconds)
    if last_tick < 0 or interval <= 0 or started < 0 or gap < 0:
        raise ValueError("invalid tick evidence")
    if gap < interval:
        return "none"
    return "natural" if gap // interval == 1 and now - gap + interval > started else "catch_up"


def sleep_contrast_needed(state, fatigue, candidate_fatigue) -> bool:
    """只有跨相关线，且仍有可能影响已发生区间的条件时，才需同源第二份预览。"""
    if fatigue < 85 <= candidate_fatigue and state.get("adult_scene_intimate"):
        return True
    return bool(fatigue < 65 <= candidate_fatigue and (
        state.get("sleep_chat_hold_until_ts") or state.get("adult_scene_intimate")
        or (state.get("sleep_early_sleep") and state.get("sleep_early_reason") == "casual")
    ))


def sleep_pre_hangover(fatigue, *, decay_rate, idle, gain=0.0, gain_cap=100.0):
    """仅投影自然一跳的前置疲惫变化。分支、倍率和安静条件由目标视图提供。"""
    if not (0 <= decay_rate <= 1 and gain >= 0 and 0 <= gain_cap <= 100):
        raise ValueError("invalid tick projection")
    result = fatigue + (20.0 - fatigue) * decay_rate
    if gain and result < gain_cap:
        result = min(gain_cap, result + gain)
    return min(result, 35.0) if idle else result


def _sleep_pending(view: SleepFacts, fatigue, candidate_fatigue, scale) -> bool:
    if view.tick == "catch_up":
        return True
    if (view.early_due and candidate_fatigue > 15) or (view.nap_due and candidate_fatigue > 30):
        return True
    if not view.enabled or not view.hangover or scale == 0:
        return False
    before = fatigue if view.tick == "none" else view.pre_hangover
    if before is None:
        return True
    if not 0 <= _sleep_number(before) <= 100:
        raise ValueError("invalid tick projection")
    gain, floor, cap = (18, 55, 68) if view.hangover == "heavy" else (10, 42, 62)
    return min(cap, max(before + gain * scale, floor)) > before


def sleep_decision(facts: SleepFacts, *, now_ns: int, ended_at: int, duration_seconds,
                   fatigue, candidate_fatigue, scale) -> str:
    """已通过身份、历史与时效检查的请求。工作量用 None，永远不把投入换成时长。"""
    try:
        if (type(facts) is not SleepFacts or type(now_ns) is not int or now_ns <= 0
                or type(ended_at) is not int or ended_at <= 0
                or not 0 <= _sleep_number(fatigue) <= _sleep_number(candidate_fatigue) <= 100
                or not 0 <= _sleep_number(scale) <= 2):
            return "rest_blocked"
        duration = _sleep_number(duration_seconds) if duration_seconds is not None else None
        if duration is not None and duration <= 0:
            return "rest_blocked"
        observations = [(facts, fatigue)]
        if facts.enabled is True and (facts.sensitive is True or facts.contrast is not None):
            if type(facts.contrast) is not SleepFacts or facts.contrast.evaluated_fatigue is None:
                return "rest_blocked"
            observations.append((facts.contrast, candidate_fatigue))
        for view, expected in observations:
            if (type(view.now_ns) is not int or view.now_ns != now_ns
                    or view.enabled is not facts.enabled
                    or any(type(flag) is not bool for flag in (
                        view.enabled, view.awake, view.early_due, view.nap_due, view.sensitive))
                    or type(view.tick) is not str or view.tick not in ("none", "natural", "catch_up")
                    or type(view.hangover) is not str or view.hangover not in ("", "mild", "heavy")
                    or (view.evaluated_fatigue is not None
                        and _sleep_number(view.evaluated_fatigue) != _sleep_number(expected))):
                return "rest_blocked"
            if view.enabled:
                wake = _sleep_number(view.wake)
                if (not view.awake or not 0 <= wake <= Fraction(now_ns, 1_000_000_000)
                        or (wake and wake + (duration or 0) >= ended_at + 1)):
                    return "rest_blocked"
        if any(_sleep_pending(view, expected, candidate_fatigue, scale)
               for view, expected in observations):
            return "state_pending"
        return ""
    except (ValueError, TypeError, ArithmeticError):
        return "rest_blocked"


# 下列对象只在同步判定区间流转，任何跨等待使用必须重新读取档案并重新判定。
class Recheck(NamedTuple):
    scope: ActivityScope
    archive_id: str
    payload: str
    accepted_ns: int
    expires_ns: int
    key: str


class NeedsActivityProof(NamedTuple):
    """仅新事件可能需要额外核实人格活跃。"""


class Trial(NamedTuple):
    request: Request
    charge: Charge
    scale: float
    revision: int
    contrast_required: bool


class _LedgerImage(NamedTuple):
    """跨越试算与制档的边界只保留标量元组。不共享可变的凭据和用量行。"""
    archive_id: str
    mode: str
    target: str
    floor: int
    records: tuple
    usage: tuple

    @classmethod
    def freeze(cls, checked):
        archive = checked["archive"]
        records = tuple((key, r["payload"], r["scope"], r["accepted_ns"], r["hold_s"], r["until_ns"])
                        for key, r in checked["receipts"].items())
        return cls(archive["id"], archive["mode"], archive["target"], checked["time_floor_ns"],
                   records, tuple(map(tuple, checked["usage"])))

    def thaw(self):
        rows = {key: dict(payload=payload, scope=scope, accepted_ns=at, hold_s=hold, until_ns=until)
                for key, payload, scope, at, hold, until in self.records}
        return dict(schema=1, archive=dict(id=self.archive_id, mode=self.mode, target=self.target),
                    time_floor_ns=self.floor, receipts=rows, usage=list(map(list, self.usage)))


class Candidate(NamedTuple):
    request: Request
    revision: int
    old_fatigue: float
    old_ledger: _LedgerImage | None
    fatigue: float
    delta: Fraction
    ledger: _LedgerImage


class Assessment(NamedTuple):
    result: dict | Recheck | NeedsActivityProof | Trial
    pending: Pending | None


class PrimaryView(NamedTuple):
    """原始主档与热档核验后，同步判定所需的事实。休眠只影响首次事件。"""
    state: dict
    persona_id: str
    now_ns: int
    pending: Pending | None
    clock_ok: bool
    dormant: bool


def _active_archive(state):
    stamp = state.get("_dormant_since", 0)
    return _number(stamp) and stamp == 0


def _assess(request, limits, facts, state, *, now_ns, scale, revision, policy,
            pending, clock_ok, active_ready, prior):
    packet = request.packet()
    if not _supported_limits(limits) or (request.unit and not limits.quantity):
        return Assessment(_refuse(request.event_id, "disabled"), pending)
    reason = scope_decision(packet, facts)
    if reason == "scope_denied" or limits.multi is not facts.multi:
        return Assessment(_refuse(request.event_id, "scope_denied"), pending)
    if reason or type(revision) is not int or revision < 0:
        raise Uncertain()
    if isinstance(state, PrimaryView):
        if (state.persona_id != request.persona_id or state.now_ns != now_ns
                or pending is not None and pending != state.pending):
            raise Uncertain()
        if state.dormant:
            facts = facts._replace(dormant=True)
        clock_ok = clock_ok and state.clock_ok
        state, pending = state.state, state.pending
    view = read_meter(state, mode="persona" if limits.multi else "single",
                      target=target_digest(request.persona_id), now_ns=now_ns,
                      pending=pending, clock_ok=clock_ok)

    def refuse(code):
        return Assessment(_refuse(request.event_id, code), view.pending)

    record = meter_receipt(view, request.key)
    if prior is not None:
        # 补核仅能结束为旧记录的冲突或拒绝。不得降级成新包。
        if (prior.key != request.key or not view.clock_ok or not view.ledger
                or prior.archive_id != view.ledger["archive"]["id"]):
            raise Uncertain()
        if record is None:
            if now_ns >= prior.expires_ns:
                return refuse("scope_denied")
            raise Uncertain()
        if (record["payload"] != prior.payload or record["accepted_ns"] != prior.accepted_ns
                or record["scope"] != scope_digest(*prior.scope)
                or _meter_until(view, record) != prior.expires_ns):
            raise Uncertain()
    if record is not None:
        if record["payload"] == request.payload:
            if record["scope"] != request.scope or prior is not None:
                raise Uncertain()
            return Assessment(_success(request, duplicate=True), view.pending)
        if not view.clock_ok:
            raise Uncertain()
        if record["scope"] != request.scope:
            scope = prior_scope(packet, facts, record["scope"])
            if scope is None or (scope.unit and not limits.quantity):
                return refuse("scope_denied")
            if prior is None and scope.umo and scope.umo != request.umo:
                return Assessment(Recheck(scope, view.ledger["archive"]["id"],
                                          record["payload"], record["accepted_ns"],
                                          _meter_until(view, record), request.key), view.pending)
            if (prior is not None and prior.scope != scope) or verify_scope(scope, facts):
                return refuse("scope_denied")
        return refuse("event_conflict")

    if not _active_archive(state):
        return refuse("scope_denied")
    if (request.persona_id and not request.umo and active_ready is not True
            and facts.dormant is False and facts.index_dormant is False):
        return Assessment(NeedsActivityProof(), view.pending)
    if active_decision(packet, facts):
        return refuse("scope_denied")
    age = now_ns // 1_000_000_000 - request.ended_at
    excess = (request.quantity > limits.quantity if request.unit
              else request.duration > limits.duration)
    if excess or age < 0:
        return refuse("invalid_payload")
    if age > limits.age:
        return refuse("stale_event")
    # 承诺取当前有效声明。历史保留期逐条读取，不能被本笔政策覆盖。
    charge = meter_charge(view, packet, scale, policy._replace(hold_s=limits.hold))
    compare = sleep_contrast_needed(state, view.fatigue, charge.fatigue)
    return Assessment(Trial(request, charge, scale, revision, compare), view.pending)


def assess(request: Request, limits: Limits | None, facts: ScopeFacts, state: dict | PrimaryView, *,
           now_ns: int, scale: float, revision: int, policy: MeterPolicy = MeterPolicy(),
           pending: Pending | None = None, clock_ok: bool = True,
           active_ready: bool = True, prior: Recheck | None = None) -> Assessment:
    """核实当前档至试算。返回所需的下一步和首次定下的期限，绝不读写活对象。

    普通字典仅用于完全合成的已核实事实。存档交接传 primary_snapshot 的完整返回值。
    revision 由协调者在本次同步区重新取得，换档/写入后须更新。
    等待活跃或原范围证据后从头调用，原范围仅能补核一次。
    """
    try:
        return _assess(request, limits, facts, state, now_ns=now_ns, scale=scale,
                       revision=revision, policy=policy, pending=pending, clock_ok=clock_ok,
                       active_ready=active_ready, prior=prior)
    except (MeterError, ArithmeticError):
        pass
    raise Uncertain()


def qualify(trial: Trial, sleep: SleepFacts, *, archive_id: str) -> Candidate | dict:
    """只供尚在同一同步区的首次事件使用。先作息，后容量。"""
    request, charge = trial.request, trial.charge
    view = charge.view
    if trial.contrast_required and type(sleep) is SleepFacts and sleep.enabled is True:
        sleep = sleep._replace(sensitive=True)
    reason = sleep_decision(sleep, now_ns=view.now_ns, ended_at=request.ended_at,
                            duration_seconds=request.duration, fatigue=view.fatigue,
                            candidate_fatigue=charge.fatigue, scale=trial.scale)
    if reason:
        return _refuse(request.event_id, reason)
    try:
        ledger = meter_candidate(view, charge, key=request.key, payload=request.payload,
                                 scope=request.scope, archive_id=archive_id, policy=charge.policy)
        old = _LedgerImage.freeze(view.ledger) if view.ledger is not None else None
        return Candidate(request, trial.revision, view.fatigue, old, charge.fatigue,
                         charge.delta, _LedgerImage.freeze(ledger))
    except CapacityExceeded:
        return _refuse(request.event_id, "capacity_exceeded")
    except MeterError:
        pass
    raise Uncertain()


def candidate_state(candidate: Candidate, state: dict, *, revision: int, persona_id: str) -> dict:
    """制作仅供本轮序列化的候选。其他分支只读共享，不得传递给常规归一化。"""
    request = candidate.request
    target = target_digest(persona_id)
    mode = "persona" if persona_id else "single"
    ledger = candidate.ledger
    # 新凭据由 meter_candidate 最后插入，核准的请求、目标和实际正差缺一不可。
    if (type(revision) is not int or revision != candidate.revision
            or persona_id != request.persona_id or type(state) is not dict
            or ledger.mode != mode or ledger.target != target or not ledger.records
            or ledger.records[-1][:4] != (request.key, request.payload, request.scope, ledger.floor)
            or ledger.records[-1][-1] is not None
            or not _number(candidate.fatigue) or not 0 <= candidate.fatigue <= 100
            or Fraction(candidate.fatigue) - Fraction(candidate.old_fatigue) != candidate.delta
            or candidate.delta < 0
            or (candidate.delta and (not ledger.usage or ledger.usage[-1] != (
                ledger.floor, candidate.delta.numerator, candidate.delta.denominator.bit_length() - 1)))
            or type(state.get("drives")) is not dict
            or not _number(state["drives"].get("fatigue"))
            or state["drives"]["fatigue"] != candidate.old_fatigue
            or "_storage_recovered" in state
            or (METER_FIELD in state) != (candidate.old_ledger is not None)):
        raise Uncertain()
    # Python 宽松相等会令 True == 1。最终旧档不能仅靠字典相等通过。
    if candidate.old_ledger is not None:
        checked = None
        try:
            checked, _ = _checked_ledger(state[METER_FIELD], mode, target)
        except MeterError:
            pass
        if checked is None or checked != candidate.old_ledger.thaw():
            raise Uncertain()
    result = state.copy()
    result["drives"] = state["drives"].copy()
    if candidate.fatigue != candidate.old_fatigue:
        result["drives"]["fatigue"] = candidate.fatigue
    result[METER_FIELD] = ledger.thaw()
    return result


def commit_receipt(candidate: Candidate, *, outcome: str, published: bool) -> dict:
    """仅解释已核实的主档及发布结论。辅助步骤不参与决定。"""
    if outcome == "committed" and published is True:
        return _success(candidate.request, duplicate=False)
    if outcome == "uncommitted" and published is False:
        return _refuse(candidate.request.event_id, "save_failed")
    raise Uncertain()


class Epochs(NamedTuple):
    """只传递观察到的失效代次，不能把布尔开关的最终值当成连续性。"""
    admission: int
    workload: int
    source: int
    archive: int


def current_grants(facts: ScopeFacts, started: Epochs, current: Epochs) -> ScopeFacts:
    """时间请求也可能撞到旧工作包。等待中曾关闭的单位不可用于证明旧范围。"""
    if started.workload != current.workload:
        revoked = facts.revoked.union(s for s in facts.grants if s.unit)
        return facts._replace(revoked=revoked)
    return facts


def after_wait(request: Request, started: Epochs, current: Epochs, limits: Limits | None,
               *, same_receiver: bool, same_source: bool, prior: Recheck | None = None):
    """上层持有两端原实例。可观察到的局部撤权另由 ScopeFacts.revoked 承载。"""
    if (same_receiver is not True or not _supported_limits(limits) or started.admission != current.admission
            or request.unit and (not limits.quantity or started.workload != current.workload)):
        return _refuse(request.event_id, "disabled")
    if (same_source is not True or started.source != current.source
            or started.archive != current.archive
            or prior and prior.scope.unit and started.workload != current.workload):
        return _refuse(request.event_id, "scope_denied")
    return None


def migrated_meter(view: MeterView, *, persona_id: str, archive_id: str):
    """仅计算已证明可迁移的单心档在新目标上的用量及归属，不执行迁移、建档或查索引。"""
    if (not view.clock_ok or view.mode != "single" or view.target != target_digest("")
            or not _exact_string(persona_id) or len(persona_id) > 128 or persona_id.lower() == "[%none]"
            or not _meter_hex(archive_id, 32)):
        raise Uncertain()
    if not view.ledger:
        return None
    ledger = solidify_meter(view)
    source = ledger["archive"]["id"]
    if source == archive_id:
        raise Uncertain()
    ledger["archive"] = dict(mode="persona", target=target_digest(persona_id), id=archive_id)
    ledger["receipts"] = {}
    return ledger, dict(source_archive=source, target_archive=archive_id)


def _archive_provenance(state, pid, ledger):
    if type(state.get("version")) is not int or state["version"] != 4:
        raise Uncertain()
    if "_legacy_migration" not in state:
        return None
    mark = state["_legacy_migration"]
    if (not pid or type(mark) is not dict or mark.get("source") != "state.json"
            or mark.get("target") != pid):
        raise Uncertain()
    if "source_archive" in mark or "target_archive" in mark:
        if (not ledger or not _meter_hex(mark.get("source_archive"), 32)
                or mark.get("target_archive") != ledger["archive"]["id"]
                or mark["source_archive"] == mark["target_archive"]):
            raise Uncertain()
    return mark


def primary_snapshot(raw: bytes, expected: bytes, *, hot: dict | None, persona_id: str,
                     now_ns: int, pending: Pending | None = None, clock_ok: bool = True) -> PrimaryView:
    """在确认目标身份后核对原始旧档。热档可以有未保存的日常变化，但活动账目必须一致。

    调用方保留原始证据至最终替换前。此处既不回落备份，也不进行普通读档的默认值修补。
    """
    if type(expected) is not bytes or type(raw) is not bytes or raw != expected:
        raise Uncertain()
    mode, target = ("persona" if persona_id else "single"), target_digest(persona_id)
    try:
        disk = decode_meter_state(raw)
        disk_view = read_meter(disk, mode=mode, target=target, now_ns=now_ns,
                               pending=pending, clock_ok=clock_ok)
        mark = _archive_provenance(disk, persona_id, disk_view.ledger)
        dormant = not _active_archive(disk)
        if hot is None:
            return PrimaryView(disk, persona_id, now_ns, disk_view.pending, disk_view.clock_ok, dormant)
        live_view = read_meter(hot, mode=mode, target=target, now_ns=now_ns,
                               pending=pending, clock_ok=clock_ok)
        if (live_view.ledger == disk_view.ledger
                and mark == _archive_provenance(hot, persona_id, live_view.ledger)):
            # 独立 F 和账本，其他字段仅用于最终同步序列化。
            snapshot = dict(hot, drives=hot["drives"].copy())
            if live_view.ledger is not None:
                snapshot[METER_FIELD] = live_view.ledger
            return PrimaryView(snapshot, persona_id, now_ns, live_view.pending, live_view.clock_ok,
                               dormant or not _active_archive(hot))
    except MeterError:
        pass
    raise Uncertain()


def replacement_outcome(old: bytes, new: bytes, observed: bytes | None) -> str:
    """只在替换结果不明且仍持有同档写入权时，用已核验的两份字节核对唯一主档。"""
    if type(old) is bytes and type(new) is bytes and old and new and old != new and type(observed) is bytes:
        if observed == old:
            return "uncommitted"
        if observed == new:
            return "committed"
    raise Uncertain()
