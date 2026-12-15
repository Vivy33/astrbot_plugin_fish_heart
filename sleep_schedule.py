"""按人格和作息周期计算正常作息。特殊事件由调用方在这对时间之上结算。"""

from __future__ import annotations

import hashlib
import os
from datetime import date, datetime, time, timedelta, tzinfo
from functools import lru_cache
from typing import Callable, NamedTuple


REVEAL_MINUTES = 30
STATE_KEY = "sleep_schedule"
_DAY = timedelta(days=1)


def installation_seed(data_dir: str) -> bytes:
    """只在插件初始化时创建。独立安装即使都用默认人格，也有各自的节奏。"""
    path = os.path.join(data_dir, "sleep_seed")
    try:
        with open(path, "xb") as stream:
            seed = os.urandom(32)
            stream.write(seed)
            return seed
    except FileExistsError:
        with open(path, "rb") as stream:
            seed = stream.read(33)
        if len(seed) != 32:
            raise ValueError("作息随机种子长度异常")
        return seed


@lru_cache(maxsize=512)
def offsets(seed: bytes, persona: str, day: str) -> tuple[int, int]:
    """两端共享一半倾向，另一半各自独立。两项边缘分布均呈三角形。"""
    data = (persona + "\0" + day).encode("utf-8")
    raw = hashlib.blake2b(data, key=seed, digest_size=12).digest()
    shared, bed, wake = (
        int.from_bytes(raw[i:i + 4], "big") / 2147483648 - 1
        for i in (0, 4, 8)
    )
    return round(15 * (shared + bed)), round(10 * (shared + wake))


def adjacent(day: str, delta: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=delta)).isoformat()


class Window(NamedTuple):
    bed: datetime
    wake: datetime

    @property
    def minutes(self) -> int:
        return max(0, round((self.wake.timestamp() - self.bed.timestamp()) / 60))

    @property
    def clocks(self) -> tuple[int, int]:
        return self.bed.hour * 60 + self.bed.minute, self.wake.hour * 60 + self.wake.minute

    @property
    def reveal_ts(self) -> float:
        return self.bed.timestamp() - REVEAL_MINUTES * 60


def _valid_day(day: object) -> bool:
    try:
        return isinstance(day, str) and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def _valid(record: object) -> bool:
    if not isinstance(record, dict) or not _valid_day(record.get("day")):
        return False
    try:
        shift = record.get("shift_days", 0)
        if not isinstance(shift, int):
            return False
        adjacent(record["day"], shift + 1)
        if "recovery" in record:
            start, end = record["recovery"]
            if not (0 < float(start) < float(end) < 253402214400):
                return False
        return all(isinstance(record[k], int) and 0 <= record[k] < 1440 for k in ("b", "w")) and (
            isinstance(record["db"], int) and abs(record["db"]) <= 30
            and isinstance(record["dw"], int) and abs(record["dw"]) <= 20
        )
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def normalize(state: dict) -> None:
    """只在载入已有存档时调用。保留未完成的旧周期，避免重启重复迁移。"""
    saved = state.get(STATE_KEY)
    if not isinstance(saved, dict):
        state[STATE_KEY] = {"legacy": True}
        return
    for key in ("current", "previous"):
        if not _valid(saved.get(key)):
            saved.pop(key, None)
    if not _valid_day(saved.get("legacy_through")):
        saved.pop("legacy_through", None)


def _record(day: str, clocks: tuple[int, int], delta: tuple[int, int], shift_days: int = 0) -> dict:
    b, w = clocks
    db, dw = delta
    # 极短的睡眠/清醒段不能被两端相向浮动吃掉。保留至少一分钟。
    span = min((w - b) % 1440, (b - w) % 1440)
    if span <= 50:
        scale = max(0, span - 1) / 50
        db, dw = int(scale * db), int(scale * dw)
    plan = {"day": day, "b": b, "w": w, "db": db, "dw": dw}
    if shift_days:
        plan["shift_days"] = shift_days
    return plan


def _window(record: dict, tz: tzinfo | None) -> Window:
    if "recovery" in record:
        start, end = record["recovery"]
        return Window(datetime.fromtimestamp(float(start), tz), datetime.fromtimestamp(float(end), tz))
    # 初次安排时，名义起床日为周期编号的次日。改时间跨零点后两者
    # 可以相差一天，保留编号以免重抽事件、重置配额。分钟浮动最后加。
    day = date.fromisoformat(record["day"])
    base = datetime.combine(day + (1 + record.get("shift_days", 0)) * _DAY, time(), tz)
    span = (record["w"] - record["b"]) % 1440
    bed = base + timedelta(minutes=record["w"] - span + record["db"])
    wake = base + timedelta(minutes=record["w"] + record["dw"])
    if tz is not None:
        # 春季跳时可能使一个本地时刻不存在。规范化后保证醒来晚于入睡。
        bed = datetime.fromtimestamp(bed.timestamp(), tz)
        wake = datetime.fromtimestamp(wake.timestamp(), tz)
        if span and bed.timestamp() >= wake.timestamp():
            bed = datetime.fromtimestamp(wake.timestamp() - span * 60, tz)
    return Window(bed, wake)


class Schedule:
    """只读查询与写入分开。查询历史周期不改变当前计划或重置事件。"""

    def __init__(self, state: dict, clocks: tuple[int, int], tz: tzinfo | None,
                 draw: Callable[[str], tuple[int, int]]):
        self.state = state
        self.clocks = clocks
        self.tz = tz
        self.draw = draw
        self.saved = state.get(STATE_KEY) or {}

    def _place_after(self, plan: dict, prior: dict, now_ts: float = 0.0) -> int:
        """以上一次起床为锚点，选择之后第一个尚未结束的睡眠窗口。"""
        anchor = _window(prior, self.tz).wake
        last = self.state.get("sleep_last_window")
        if isinstance(last, dict) and last.get("day") == prior["day"]:
            end = last.get("end")
            if isinstance(end, (float, int)) and abs(end - anchor.timestamp()) <= 12 * 3600:
                anchor = datetime.fromtimestamp(end, self.tz)
        elif self.state.get("sleep_oversleep_day") == prior["day"]:
            end = float(self.state.get("sleep_oversleep_until_ts") or 0)
            if end > anchor.timestamp():
                anchor = datetime.fromtimestamp(end, self.tz)
        # 先将浮动后的睡点放在起床当天。若已经错过这一整觉，取再下一晚。
        shift = (anchor.date() - date.fromisoformat(plan["day"])).days
        shift -= int(plan["b"] < plan["w"]) + (plan["b"] + plan["db"]) // 1440
        candidate = _window({**plan, "shift_days": shift}, self.tz)
        if candidate.bed.timestamp() <= anchor.timestamp():
            shift += 1
            candidate = _window({**plan, "shift_days": shift}, self.tz)
        if candidate.wake.timestamp() <= now_ts:
            shift += 1
        return shift

    def _calendar_shift(self) -> int:
        """已揭晓的作息保持原样，新配置从其结束后开始投射。"""
        cur = self.saved.get("current")
        b, w = self.clocks
        if not cur or cur["b"] == cur["w"] or b == w:
            return 0
        if (cur["b"], cur["w"]) == self.clocks:
            return cur.get("shift_days", 0)
        following = adjacent(cur["day"], 1)
        return self._place_after(_record(following, self.clocks, self.draw(following)), cur)

    def remember_legacy_oversleep(self) -> None:
        """旧档即使在赖床结束后首次上线，也先还原旧起床点再清理时间戳。"""
        day = self.state.get("sleep_oversleep_day")
        if self.saved.get("legacy") and _valid_day(day) and self.state.get("sleep_oversleep_start_ts"):
            self.remember(day)

    def _legacy_clocks(self, day: str) -> tuple[int, int]:
        """旧档虽未保存配置，赖床的起点和通宵的起止仍可还原原有时分。"""
        def clock(field: str, default: int) -> int:
            ts = float(self.state.get(field) or 0)
            if ts <= 0:
                return default
            dt = datetime.fromtimestamp(ts, self.tz)
            return dt.hour * 60 + dt.minute

        b, w = self.clocks
        if self.state.get("sleep_oversleep_day") == day:
            w = clock("sleep_oversleep_start_ts", w)
        elif self.state.get("sleep_an_day") == day:
            b = clock("sleep_an_start_ts", b)
            w = clock("sleep_an_wake_ts", w)
        return b, w

    def _plan(self, day: str, *, include_recovery: bool = True) -> dict:
        for key in ("current", "previous"):
            item = self.saved.get(key)
            if item and item["day"] == day:
                return item
        legacy = self.saved.get("legacy") or day <= self.saved.get("legacy_through", "")
        delta = (0, 0) if legacy or self.clocks[0] == self.clocks[1] else self.draw(day)
        plan = _record(day, self._legacy_clocks(day) if legacy else self.clocks, delta,
                       self._calendar_shift())
        # 通宵计划已经决定了次晚的两端。合并补觉后，旧档升级或修改配置
        # 都不能让她在刚睡醒时重新落入另一段浮动出来的睡眠窗口。
        if include_recovery and self.state.get("sleep_an_day") == adjacent(day, -1):
            start = float(self.state.get("sleep_an_next_bed_ts") or 0)
            end = float(self.state.get("sleep_an_max_ts") or 0)
            if 0 < start < end:
                plan["recovery"] = [start, end]
        return plan

    def window(self, day: str) -> Window:
        return _window(self._plan(day), self.tz)

    def configured_window(self, day: str) -> Window:
        return _window(_record(day, self.clocks, (0, 0), self._calendar_shift()), self.tz)

    def day_for(self, now: datetime) -> str:
        """以相邻两次正常起床为界。起床本身也可能跨过零点。"""
        d = now.date()
        ts = now.timestamp()
        cur = self.saved.get("current")
        if self.clocks[0] == self.clocks[1] and (
            not cur or cur["b"] == cur["w"] or ts >= _window(cur, self.tz).wake.timestamp()
        ):
            return d.isoformat()
        # 已确定的这一轮按实存边界判断，哪怕新配置只影响尚未排定的下一轮。
        prev = self.saved.get("previous")
        if cur and prev:
            boundary = _window(cur, self.tz).wake.timestamp()
            if _window(prev, self.tz).wake.timestamp() <= ts < boundary:
                return cur["day"]
            if ts >= boundary:
                following = adjacent(cur["day"], 1)
                if ts < self.window(following).wake.timestamp():
                    return following
        # 还原日历日期对应的周期编号，再判断起床分钟是否跨过零点。
        d -= self._calendar_shift() * _DAY
        for shift in (0, -1, -2):
            day = (d + shift * _DAY).isoformat()
            if self.window(day).wake.timestamp() <= ts:
                return adjacent(day, 1)
        return (d - 2 * _DAY).isoformat()

    def awake_minutes(self, day: str) -> int:
        start = self.window(adjacent(day, -1)).wake
        end = self.window(day).bed
        return max(1, round((end.timestamp() - start.timestamp()) / 60))

    def _store(self, saved: dict) -> None:
        self.saved = saved
        self.state[STATE_KEY] = saved

    def remember(self, day: str) -> None:
        """只保留本轮和上一轮，避免用今晚的睡点倒推昨晚。"""
        cur = self.saved.get("current")
        if cur and cur["day"] == day:
            return
        saved = {"current": self._plan(day), "previous": self._plan(adjacent(day, -1))}
        if self.saved.get("legacy"):
            saved["legacy_through"] = day
        elif self.saved.get("legacy_through"):
            saved["legacy_through"] = self.saved["legacy_through"]
        self._store(saved)

    def reconfigure(self, now: datetime) -> bool:
        """仅在原揭晓时间前平移未开始的计划。已发生的睡眠流程不受影响。"""
        cur = self.saved.get("current")
        if not cur or (cur["b"], cur["w"]) == self.clocks:
            return False
        st = self.state
        day = cur["day"]
        if cur["b"] == cur["w"] and self.clocks[0] != self.clocks[1]:
            # 等时时一直按自然日计数，没有可继承的睡眠窗口。按新设置
            # 一次选定本轮和上一轮，不能在首次读取时又捡回旧的等时记录。
            self._store({k: v for k, v in self.saved.items() if k not in ("current", "previous")})
            self.remember(self.day_for(now))
            return True
        old = self.window(day)
        ts = now.timestamp()
        if old.minutes and ts >= old.reveal_ts:
            return False
        if (st.get("goodnight_notice") or {}).get("sent_day") == day:
            return False
        if st.get("sleep_chat_hold_day") == day and st.get("sleep_chat_hold_until_ts"):
            return False
        if st.get("sleep_day") == day and st.get("sleep_early_sleep"):
            early_ts = st.get("sleep_early_bed_ts") or old.bed.timestamp() - 60 * int(
                st.get("sleep_early_minutes") or 0)
            if ts >= early_ts or st.get("sleep_early_reason") == "owner_goodnight":
                return False
        if any(float(st.get(key + "_start_ts") or 0) <= ts < float(st.get(key + "_until_ts") or 0)
               for key in ("sleep_nap", "sleep_oversleep")):
            return False
        # 常规长度的作息直接沿用存档偏移。短窗口调整过的偏移从原始种子恢复。
        span = min((cur["w"] - cur["b"]) % 1440, (cur["b"] - cur["w"]) % 1440)
        if day <= self.saved.get("legacy_through", ""):
            delta = (0, 0)
        else:
            delta = self.draw(day) if span <= 50 else (cur["db"], cur["dw"])
        # 连续修改都从同一次起床重新定位，避免每改一遍就累加一天。
        updated = _record(day, self.clocks, delta)
        prev = self.saved.get("previous")
        if prev and self.clocks[0] != self.clocks[1]:
            shift = self._place_after(updated, prev, ts)
            if shift:
                updated["shift_days"] = shift
        self._store({**self.saved, "current": updated})
        # 未开始的特殊事件保持已抽到的时长。已保存的绝对窗口跟随新基准平移。
        new = self.window(day)
        if st.get("sleep_an_day") == day:
            following = _window(self._plan(adjacent(day, 1), include_recovery=False), self.tz)
            st["sleep_an_start_ts"] = new.bed.timestamp()
            st["sleep_an_wake_ts"] = new.wake.timestamp()
            st["sleep_an_next_bed_ts"] = following.bed.timestamp()
            st["sleep_an_max_ts"] = following.wake.timestamp()
            if st.get("sleep_an_nap_earliest_ts"):
                st["sleep_an_nap_earliest_ts"] += new.wake.timestamp() - old.wake.timestamp()
        return True
