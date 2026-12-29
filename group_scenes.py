"""群聊高亲密互动。复用人格的当前场次，菜单按群共享，发言仍按本人处理。"""
from __future__ import annotations

import re
import time
import uuid


def scene_scope(umo):
    """QQ 独立会话的 session_id 是 发送者号_群号，发送仍使用原始 UMO。"""
    parts = str(umo or "").split(":")
    if len(parts) == 3 and parts[1] == "GroupMessage" and re.fullmatch(r"\d+_\d+", parts[2]):
        return ":".join((*parts[:2], parts[2].split("_")[1]))
    return str(umo or "")


def message_segments(event):
    get = getattr(event, "get_messages", None)
    chain = get() if callable(get) else getattr(getattr(event, "message_obj", None), "message", ())
    return getattr(chain, "chain", chain) or ()


def live_claim(batch):
    if batch and time.monotonic() < batch.get("claim_until", 0):
        return batch.get("claim")
    return None


def group_number(event, raw, bot_id, marker):
    """返回 1..4，有指向但已失效的选择返回 -1。普通数字/其他消息返回 0。"""
    if not re.fullmatch(r"选?[1-4]", raw):
        return 0
    direct = raw.startswith("选")
    for seg in message_segments(event):
        kind = type(seg).__name__.lower()
        if kind == "reply":
            if not bot_id or str(getattr(seg, "sender_id", "")) != bot_id:
                return 0
            body = str(getattr(seg, "message_str", "") or "")
            body += "".join(str(getattr(c, "text", "")) for c in getattr(seg, "chain", ()) or ())
            if not marker or marker not in body:
                return -1 if "互动轮次·" in body else 0
            direct = True
        elif kind == "at":
            if not bot_id or str(getattr(seg, "qq", "")) != bot_id:
                return 0
            direct = True
        elif kind != "plain":
            return 0
    return int(raw[-1]) if direct else 0


class GroupScenes:
    def _choice_key(self, umo):
        return self._adult_track_key(scene_scope(umo))

    def _scene_elsewhere(self, umo):
        if not umo:
            return False
        st = self.state
        bound = st.get("adult_scene_umo") or (st.get("adult_scene_script") or {}).get("umo")
        return bool(bound and scene_scope(bound) != scene_scope(umo))

    def _legacy_scene_scope(self, raw):
        """旧档清洗会移除会话临时标记。先取证，None 表示无需迁移，空串表示无法唯一归属。"""
        scope = raw.get("adult_scene_umo")
        if isinstance(scope, str) and self._valid_umo(scope):
            return None
        until = raw.get("adult_scene_consent_until")
        if not until and not raw.get("adult_scene_intimate"):
            return None
        scopes = set()
        docs = raw.get("adult_doc_done_umos") or {}
        if not isinstance(docs, dict):
            return ""
        for umo, ts in docs.items():
            if not ts:
                continue
            if (not isinstance(umo, str) or not self._valid_umo(umo)
                    or umo.split(":")[1] not in ("FriendMessage", "GroupMessage")):
                return ""
            scopes.add(scene_scope(umo))
        pref = raw.get("preferences")
        sessions = pref.get("sessions") if isinstance(pref, dict) else None
        if isinstance(sessions, dict) and type(until) in (int, float) and until > 0:
            for key, sess in sessions.items():
                if not isinstance(sess, dict):
                    continue
                # 私聊同一轮的两次计时可能相差几毫秒。
                if not any(type(t) in (int, float) and t > 0 and abs(t - until) < 1
                           for t in (sess.get("scene_until"), sess.get("layer_until"))):
                    continue
                if not isinstance(key, str) or key.count(":") != 1 or not all(key.split(":")):
                    return ""
                scopes.add(key.replace(":", ":FriendMessage:", 1))
        return scopes.pop() if len(scopes) == 1 else ""

    def _bind_scene(self, umo):
        if umo and not self._scene_elsewhere(umo):
            self.state["adult_scene_umo"] = scene_scope(umo)

    def _forget_scene_scope(self):
        umo = self.state.pop("adult_scene_umo", "")
        self.state["adult_scene_umo"] = ""
        if umo and self._peek_state_ctx.get() is None:
            key = self._choice_key(umo)
            self._group_public.pop(key, None)
            self._group_actors.pop(key, None)

    def _choice_setting(self, umo):
        key = scene_scope(umo)
        overrides = self.state.get("adult_choices_by_umo") or {}
        if key in overrides:
            return overrides[key]
        if not self._is_group(umo):
            return self.state.get("adult_choices_override")
        return None

    def _set_choice_setting(self, umo, value):
        values = self.state.setdefault("adult_choices_by_umo", {})
        key = scene_scope(umo)
        if value is None and (self._is_group(umo) or self.state.get("adult_choices_override") is None):
            values.pop(key, None)
        else:
            # None 显式恢复默认，不能再继承老档中没有会话归属的私聊覆盖值。
            values[key] = value

    def _group_participant(self, event, umo):
        sid = self._sender_id(event)
        return bool(self._adult_group_allowed(umo) and sid and sid.isascii() and sid.isdigit()
                    and sid.strip("0") and not self._is_agent_wakeup_event(event)
                    and (sid in self._configured_owner_ids() or self._group_members_allowed()))

    def _group_script_access(self, event, umo):
        parts = (getattr(event, "message_str", "") or "").strip().lower().split(maxsplit=3)
        return (len(parts) > 1 and parts[1] in ("script", "scripts", "剧本", "情景", "场景")
                and (len(parts) == 2 or parts[2] not in ("off", "关闭", "关", "清除", "退出", "clear", "stop"))
                and self._group_participant(event, umo))

    def _group_prompt_marker(self, umo, choices):
        if self._is_group(umo) and choices:
            return "互动轮次·" + uuid.uuid4().hex[:10]
        return ""

    def _claim_group_number(self, event, umo, raw):
        """在平台调用模型前占用本轮。检查到占用之间无 await，后到者不会打断先到者。"""
        key = self._choice_key(umo)
        batch = self._intimate_pending_choices.get(key)
        num = group_number(event, raw, self._bot_self_id(event), (batch or {}).get("marker"))
        stamp = getattr(event, "_fish_heart_group_choice", None)
        if not num or not self._adult_group_allowed(umo):
            return -1 if stamp else 0
        mid = self._event_message_id(event)
        claim = live_claim(batch)
        if stamp:
            if claim is not event or stamp != (key, batch["rev"], num):
                return -1
        elif self._seen_choice_message(key, mid):
            return -1
        elif not batch and (not self.state.get("adult_scene_umo") or self._scene_elsewhere(umo)
                            or not self._interactive_choices_enabled(umo)):
            return 0
        elif mid:
            # 失败的抢选和生成期间的迟到消息同样属于旧轮，重投时不能再选。
            self._intimate_choice_ids.setdefault(key, {})[mid] = time.time() + sc.PENDING_CHOICES_TTL_SEC
        if (num < 1 or not batch or not self._group_participant(event, umo)
                or num > len(batch["choices"]) or (claim is not None and claim is not event)
                or time.time() - batch["ts"] > sc.PENDING_CHOICES_TTL_SEC
                or not self._can_expand_pending_intimate_choice(umo)
                or self._intimate_pending_choices.get(key) is not batch):
            return -1
        if claim is not event:
            event._fish_heart_group_choice = (key, batch["rev"], num)
            batch["claim"] = event
            batch["claim_until"] = time.monotonic() + 30
        return num

    def _hold_group_reply(self, key, batch, event):
        """编号展开或手动选中后，原菜单仍在历史里，保留占用直至本轮回复。"""
        batch["reply_rev"] = self._intimate_choice_rev[key]
        batch["claim"] = event
        batch["claim_until"] = time.monotonic() + 180.0

    def _waiting_group_batch(self, key):
        history = self._intimate_choice_history.get(key)
        if not history or history[-1].get("reply_rev") != self._intimate_choice_rev.get(key, 0):
            return None
        batch = history[-1]
        claim = live_claim(batch)
        if claim is None or self._is_event_stale_or_aborted(claim, check_stopped=False):
            return None
        return batch

    def _finish_group_reply(self, umo, event):
        batch = self._waiting_group_batch(self._choice_key(umo))
        if batch and (batch["claim"] is event or (
                batch.get("reply_id") and batch["reply_id"] == self._event_message_id(event)
                and self._sender_id(batch["claim"]) == self._sender_id(event))):
            batch.pop("reply_rev", None)
            batch.pop("claim", None)

    def _group_input(self, umo, text, *, joined=False):
        """本场的明确动作可直接加入。简短的续接只认本场已经参与的本人。"""
        batch = self._intimate_pending_choices.get(self._choice_key(umo)) or {}
        if not sc or not text or re.fullmatch(r"选?\d+", text):
            return False
        if text in batch.get("choices", ()):
            return True
        # 后面的台词或未来安排不否定已经做出的动作，也不把转述当作本人动作。
        text = re.split(r'[“「『"]|(?:对|跟)?你说|[，,。；;]\s*(?=明天|下次|假如|如果|假设|听说)',
                        text, maxsplit=1)[0].strip()
        if not text or re.search(
                r"旁观|围观|路过|吃瓜|你们|你俩|他们|她们|不参与|不加入|群公告|^【(?:公告|通知|群消息)"
                r"|^[（(【]?[他她]|(?:抱|牵|亲|吻|跟|和)(?:着|住|了|一下)*[他她]"
                r"|什么意思|什么感觉|听说|举例|说过|假如|如果|假设|明天|下次", text):
            return False
        if batch.get("options") and sc.typed_selections(text, batch["options"]):
            return True
        if joined and self._social_group(umo):
            # 参与过不代表每一句都是续接。保留明确的场内短句，日常同形词和转述仍按场外处理。
            text = self._group_entry_text(text)
            if not text.strip("，,。！!；;？?…"):
                return False
        if re.search(r"我(?:喜欢|偏爱|想让|希望|更想)", text) and pg.invitation_keys(text, True):
            return True
        if self._social_group(umo) and not joined:
            if self._group_explicit_entry(text):
                return True
        else:
            if self._has_affirmative_adult_phrase(text, invites):
                return True
            if self._match_intimate_desire_tier(
                    self._normalize_intimate_action_text(text), in_adult_scene=True,
                    alias_re=self._fish_alias_regex(), exclude_wish_future=True):
                return True
        if re.fullmatch(r"(?:我也?(?:想要?|要|来)?(?:加入|参与|参加|接着演|继续剧情)|继续剧情|接着演)[吧啦。！!]*", text):
            return True
        if joined and self._is_scene_reactive(text):
            return True
        # 动作块要有动作，普通括号、公告以及「帮忙看着点」不算。
        script = self._active_adult_script(umo) or {}
        setting = "".join([script.get("setting", ""), script.get("summary", ""), *script.get("openers", ())])
        for part in re.split(r"[，,。！!；;\n]", text):
            part = part.strip()
            if re.search(r"[?？]|^(?:我)?(?:不|没|别|假如|如果|要是|想象|听说)", part):
                continue
            movement = re.match(
                r"^[（(【]我?(?:慢慢|轻轻|悄悄)?(?:走到|走向|起身|坐下|转身|俯身|低头|抬头|靠近|凑近|伸手|牵起|拉住|握住|松开|望向|看着)"
                r"([^）)】]*)", part)
            if movement:
                target = movement[1].strip()
                if ("你" in target or target in ("窗边", "窗前", "床边", "门口")
                        or (len(target) >= 2 and target in setting) or (joined and not target)):
                    return True
            if re.match(r"^(?:[（(【])?(?:我)?(?:轻轻|慢慢|悄悄)?(?:拉住|牵起|握住|靠近|靠在|贴近|看着|望向|走向|走到|松开|凑近)你", part):
                return True
            if re.match(r"^[（(【]?我?(?:把.{1,12}(?:往|向|盖在|披在|递给|推到)你|"
                        r"(?:给|替|帮|为)你(?:倒|盖|披|递|端|掖|系|整理(?:衣|头发|领)))", part):
                return True
            prop = re.match(r"^[（(【]?我?把(.{2,6}?)(?:关掉|关上|打开|拉开|拉上|拨到|放下|拿起|推开)", part)
            if prop and prop[1] in setting:
                return True
        return False

    @staticmethod
    def _group_direct_text(text):
        """引号外的转述、假设和翻译指令可能用逗号分隔，作用到本句结束。"""
        raw = re.sub(r"\s+", "", text or "")
        raw = re.sub(r'“[^”]*”|「[^」]*」|『[^』]*』|《[^》]*》|"[^"]*"|‘[^’]*’', "…", raw)
        return re.sub(
            r"(?:^|(?<=[，,。！!；;？?]))(?:"
            r"(?:如果|假如|假设|要是|举例|比如|听说|有人说|(?:请|帮我|请帮我)?翻译)"
            r"|[^，,。！!；;？?]{1,12}(?:[：:]|说(?:过|道)?[，,]|说(?=我想|我要)))"
            r"[^。！!；;？?]*", "…", raw,
        )

    @classmethod
    def _group_scene_refusal(cls, text):
        """已在场的本人明确拒绝当前动作。引用、条件句和问句不算。"""
        raw = cls._group_direct_text(text)
        return any(re.fullmatch(
            r"(?:我|请你?|你)?(?:现在|真的|已经|先)?(?:不想|不愿意|不要|不许|拒绝|别|不)"
            r"(?:再|继续)?(?:(?:和|跟|与)[你我])?(?:亲热|亲亲?|接吻|吻|碰|做爱|缠绵|继续)"
            r"(?:一下)?[你我]?[了吧啊呀…]*", part
        ) for part in re.split(r"[，,。！!；;]", raw))

    def _group_turn_context(self, event, umo, raw, forwarded, picked):
        key = self._choice_key(umo)
        allowed = self._group_participant(event, umo)
        selected = allowed and picked
        bot = self._bot_self_id(event)
        elsewhere = any(
            type(seg).__name__.lower() in ("at", "atall", "reply")
            and (not bot or str(getattr(seg, "qq", None) or getattr(seg, "sender_id", "")) != bot)
            for seg in message_segments(event)
        ) or any(target != bot for target in re.findall(r"@(\d+)", raw))
        muted = not allowed or forwarded or elsewhere or (not selected and bool(re.fullmatch(r"选?\d+", raw)))
        here = bool(self.state.get("adult_scene_umo") and not self._scene_elsewhere(umo)
                    and self._adult_group_allowed(umo))
        joined = self._sender_id(event) in self._group_actors.get(key, ())
        refusal = bool(here and joined and not muted and not selected
                       and self._social_group(umo) and self._group_scene_refusal(raw))
        advance = selected or (not muted and not self._scene_elsewhere(umo)
                               and self._group_input(umo, raw, joined=joined))
        preserve_turn = False
        if here and not selected:
            if refusal or (not forwarded and self._is_adult_stop(re.sub(r"\s+", "", raw))):
                advance = False
                muted = not allowed
            elif not (joined and (self._is_soft_exit(raw) or self._finish_match_kind(raw))):
                waiting = self._waiting_group_batch(key)
                busy = waiting is not None and waiting["claim"] is not event
                preserve_turn = busy and self._sender_id(waiting["claim"]) == self._sender_id(event)
                muted = muted or not advance or busy or live_claim(self._intimate_pending_choices.get(key)) is not None
        spectator = here and muted and self._adult_scene_in_progress_for_choices(umo)
        return {"muted": muted, "selected": selected, "spectator": spectator, "preserve_turn": preserve_turn,
                "refusal": refusal, "advance": advance and not muted, "rev": self._intimate_choice_rev.get(key, 0)}

    def _group_script_prompt(self, request, umo, blocks):
        ctx = self._group_turn.get() or {}
        script = self._active_adult_script(umo)
        if ctx.get("spectator"):
            key = self._choice_key(umo)
            if (not self._cfg("inject.enabled", True) or not self.state.get("adult_scene_umo")
                    or self._scene_elsewhere(umo) or self.state.get("adult_paused")
                    or ctx["rev"] != self._intimate_choice_rev.get(key, 0)):
                return
            if self._social_group(umo):
                self._attach_injection(request, "【本群场景·旁观】这位群友在场外聊天，只接眼前的话题，保持朋友间的分寸。场景进度保持原样。")
                return
            block = "【本群场景·旁观】延续本群当前的高亲密氛围和语气，自然回应闲聊、调侃或提问。"
            if script:
                summary = script.get("summary") or ""
                block += f"群内公开场景《{script['title']}》" + (summary if script.get("custom") else self._adapt_ui(summary))
            rows = self._group_public.get(key, {}).get("rows", ())
            if rows and rows[-1]["r"] == "bot":
                block += f"本场上一句公开回复（仅供参考）「{rows[-1]['t'][:160]}」"
            block += "当前发言人仅在旁观。不要把上一句的互动对象或他人的同意套给对方，不向对方发起亲密动作，不推进剧情，不列选项。"
            self._attach_injection(request, block)
            return
        if (not sc or not script or not ctx.get("advance")
                or not self._cfg("inject.enabled", True)
                or not self._adult_layer_allowed(umo)):
            return
        # 同群换人后模型历史可能独立，不能只给首个发言人注入。
        block = sc.build_script_prompt_block(
            script, adapt_fn=lambda s: self._adapt_desire_partner(s, for_owner=False)
        )
        if block and self._attach_injection(request, block):
            blocks["adult_script"] = [block]

    def _group_advance(self, umo, turn, event):
        """在请求完成时绑定菜单版本，回复晚到时不能覆盖已关闭、已替换或已推进的场次。"""
        ctx = self._group_turn.get()
        if (not ctx or not ctx.get("advance") or ctx.get("muted")
                or not self._group_participant(event, umo) or self._scene_elsewhere(umo)
                or not self._adult_scene_in_progress_for_choices(umo)):
            return
        key = self._choice_key(umo)
        if ctx.get("rev") != self._intimate_choice_rev.get(key, 0):
            return
        if not turn.get("raw_choice_text"):
            old = self._intimate_pending_choices.get(key)
            if live_claim(old) is not None or self._waiting_group_batch(key) is not None:
                return
            if old:
                old["selected"] = sc.typed_selections(turn["text"], old["options"])
                old["reply_id"] = turn.get("msg_id", "")
            self._invalidate_pending_intimate_choices(umo)
            if old:
                self._hold_group_reply(key, old, event)
        self._group_actors.setdefault(key, set()).add(self._sender_id(event))
        turn["group_rev"] = self._intimate_choice_rev.get(key, 0)

    def _group_reply(self, event, umo, turn, text):
        key = self._choice_key(umo)
        if (not turn or turn.get("group_rev") != self._intimate_choice_rev.get(key, 0)
                or not self._group_participant(event, umo)
                or not self._adult_scene_in_progress_for_choices(umo)):
            return
        public = self._group_public.setdefault(key, {"rows": [], "traits": {}, "xp": {}, "refused": set()})
        user = turn["text"]
        public["rows"].extend([{"r": "user", "t": user[:500], "ts": turn["ts"]},
                               {"r": "bot", "t": text[:500], "ts": time.time()}])
        if len(public["rows"]) > 6:
            # 丢弃早期原文，只延续本场地点、姿态、距离和物品。新场沿用原有清理路径。
            script = self._active_adult_script(umo) or {}
            public["prior_scene"] = sc.infer_scene(
                script.get("setting") or "", public["rows"][:-6], prior=public.get("prior_scene")
            )
            del public["rows"][:-6]
        public["numbered"] = bool(turn.get("raw_choice_text"))
        public["action"] = "" if public["numbered"] else user
        rejected, _ = pg.detect_refusal(public["action"], adult=True)
        public["refused"].update(rejected)
        # 只认本场实际表达的内容。菜单和私聊的发现进度都不作为证据。
        sources = [text]
        for part in re.split(r"[，,。！？!?\n]", public["action"]):
            p_clean = part.strip()
            if (not re.search(r"喜欢|偏爱|最爱|我想要|我希望|更想|我想让", p_clean)
                    or re.search(r"不喜欢|不想|不要|讨厌|(?<!特)别", p_clean)
                    or re.search(r"^(?:他|她|别人|有人|朋友|同事|听说|据说|假设|假如|如果|要是|万一|哪怕|就算)", p_clean)
                    or re.search(r"(?:他|她|别人|有人|朋友|同事)[^，,。！？!?\n]{0,4}(?:喜欢|偏爱|最爱|想要|希望|更想|想让)", p_clean)
                    or pg.detect_refusal(p_clean, adult=True)[0]):
                continue
            # 预置匹配器按“动作指向你”识别。只转换发言人明确指向对方的偏好分句。
            m_pref = re.search(r"(?:喜欢|偏爱|最爱|我想要|我希望|更想|我想让)(被?你)?", p_clean)
            if m_pref and m_pref.group(1):
                sources.append(p_clean[m_pref.end():].replace("我的", "你的"))
            if self._pref_switches()[1]:
                for action in pg.invitation_keys(p_clean, True):
                    if action in pg.XP:
                        public["xp"][action] = pg.label("xp", action)
        for line in sources:
            if traits and self._traits_enabled():
                for hit in traits.match_traits(list(traits.PRESET_BY_LABEL.values()), line, line):
                    public["traits"][hit["label"]] = hit
            if self._pref_switches()[1]:
                for action in pg._observed(line, "xp").values():
                    if action in pg.XP:
                        public["xp"][action] = pg.label("xp", action)
        self._schedule_intimate_choices_delivery(umo, msg_id=turn["msg_id"], event=event)
