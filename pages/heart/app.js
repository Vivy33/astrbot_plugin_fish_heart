/* 鱼的心 · WebUI 逻辑
   数据来自插件注册的 /fish_heart/state（经 dashboard bridge 代理） */

(() => {
  "use strict";

  let VIEW = null;

  /* endpoint 是"相对于插件"的后缀：
     前端会拼成 /api/v1/plugins/extensions/{pluginName}/{endpoint}，
     所以这里只能写 "state" / "tick"，不能写完整路径。 */
  const API_STATE = "state";
  const API_TICK = "tick";
  const API_WALLPAPER = "wallpaper";
  const API_IDENTITY = "identity";
  const API_UI_PREFS = "ui_prefs";
  const PERSONA_STORAGE_KEY = "fish_heart.selected_persona_id";
  const WP_MAX_BYTES = 4 * 1024 * 1024;
  const WP_MAX_EDGE = 1920;
  const WP_DEFAULT_POS_Y = 31;
  const WP_CUSTOM_DEFAULT_POS_Y = 35;
  const WP_CACHE_MAX = 12;

  function readSavedPersonaId() {
    try {
      return String(window.sessionStorage.getItem(PERSONA_STORAGE_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function writeSavedPersonaId(id) {
    try {
      const val = String(id || "").trim();
      if (val) window.sessionStorage.setItem(PERSONA_STORAGE_KEY, val);
      else window.sessionStorage.removeItem(PERSONA_STORAGE_KEY);
    } catch (_) {
      // 忽略受限 iframe 下的 sessionStorage 读写异常
    }
  }

  let MULTI_PERSONA = false;
  let SELECTED_PERSONA_ID = readSavedPersonaId();
  let CURRENT_PERSONA = null;
  let LOAD_SEQ = 0;
  let STATE_LOADING = false;
  let PERSONA_REV = 0;

  const FX = window.FishHeartFX || null;
  const AUTO_REFRESH_MS = 18000;
  let LAST_LOAD_TS = 0;
  let AUTO_REFRESH_TIMER = 0;
  let LAST_RENDERED_PERSONA_KEY = "";
  let LAST_RENDER_DATA = null;

  function formatPersonaOption(item) {
    const name = String((item && (item.name || item.id)) || "默认人格");
    const tags = [];
    if (item && item.exists_in_astrbot === false) tags.push("已移除");
    if (item && item.has_state === false) tags.push("未互动");
    return tags.length ? `${name}（${tags.join(" · ")}）` : name;
  }

  function getPersonaFlags(d) {
    const persona = (d && d.multi_persona && d.persona && typeof d.persona === "object")
      ? d.persona
      : null;
    return {
      persona,
      removed: !!(persona && persona.exists_in_astrbot === false),
      uninitialized: !!(persona && persona.has_state === false),
      dormant: !!(persona && persona.has_state !== false && persona.active === false),
    };
  }

  function renderPersonaSelector(d) {
    const wrap = $("personaSelectWrap");
    const sel = $("personaSelect");
    const multiOn = !!(d && d.multi_persona);
    MULTI_PERSONA = multiOn;
    CURRENT_PERSONA = (multiOn && d.persona && typeof d.persona === "object") ? d.persona : null;

    if (!wrap || !sel) return;
    if (!multiOn) {
      wrap.hidden = true;
      wrap.removeAttribute("data-persona-state");
      if (SELECTED_PERSONA_ID) {
        SELECTED_PERSONA_ID = "";
        writeSavedPersonaId("");
      }
      return;
    }

    const rawList = Array.isArray(d.personas) ? d.personas : [];
    const list = [];
    const seen = new Set();
    rawList.forEach((item) => {
      if (!item || typeof item !== "object") return;
      const id = String(item.id || "").trim();
      if (!id || seen.has(id)) return;
      seen.add(id);
      list.push(item);
    });
    const curId = CURRENT_PERSONA ? String(CURRENT_PERSONA.id || "").trim() : "";
    if (curId && !seen.has(curId)) {
      seen.add(curId);
      list.unshift(CURRENT_PERSONA);
    }

    if (!list.length) {
      wrap.hidden = true;
      wrap.removeAttribute("data-persona-state");
      return;
    }

    if (SELECTED_PERSONA_ID && !seen.has(SELECTED_PERSONA_ID)) {
      SELECTED_PERSONA_ID = curId || String(list[0].id || "");
      writeSavedPersonaId(SELECTED_PERSONA_ID);
    }
    const displayId = (curId && seen.has(curId))
      ? curId
      : (SELECTED_PERSONA_ID && seen.has(SELECTED_PERSONA_ID) ? SELECTED_PERSONA_ID : String(list[0].id || ""));

    const sig = list.map((it) => `${it.id}\u0000${formatPersonaOption(it)}`).join("\u0001");
    if (sel.dataset.sig !== sig) {
      sel.replaceChildren();
      list.forEach((item) => {
        const opt = document.createElement("option");
        opt.value = String(item.id || "");
        opt.textContent = formatPersonaOption(item);
        sel.appendChild(opt);
      });
      sel.dataset.sig = sig;
    }
    sel.value = displayId;

    const currentItem = CURRENT_PERSONA || list.find((it) => String(it.id || "") === displayId) || null;
    if (currentItem) {
      const stateTag = currentItem.exists_in_astrbot === false
        ? "removed"
        : (currentItem.has_state === false
          ? "uninitialized"
          : (currentItem.active === false ? "dormant" : "active"));
      wrap.dataset.personaState = stateTag;
    } else {
      wrap.removeAttribute("data-persona-state");
    }

    wrap.hidden = false;
  }

  /* AstrBot 把桥接脚本注入在 </body> 之前，也就是本文件之后才执行，
     所以这里要等它出现，不能一上来就断定"没有桥接"。 */
  async function waitForBridge(timeout = 2500) {
    const started = Date.now();
    for (;;) {
      const v = window.AstrBotPluginView || window.AstrBotPluginPage || null;
      if (v) return v;
      if (Date.now() - started >= timeout) return null;
      await new Promise((r) => setTimeout(r, 40));
    }
  }

  const MODES = {
    calm: { cn: "日常", tag: "没在生气", color: "#4fd1c5" },
    wronged: { cn: "委屈", tag: "委屈", color: "#f6ad55" },
    angry: { cn: "生气", tag: "生气", color: "#ff6b6b" },
    afraid: { cn: "害怕", tag: "害怕", color: "#a78bfa" },
    shut: { cn: "回避", tag: "回避", color: "#f17a8a" },
  };

  const DRIVE_ORDER = [
    "attachment", "curiosity", "reflection", "duty", "social",
    "fatigue", "intimacy", "stress", "joy",
  ];

  const KIND_CN = {
    praise: "想被夸", miss: "想你", hug: "想抱抱", talk: "想找你说话",
    ask_day: "问你今天", task: "想找点事做", quiet: "想安静会儿",
    dwell: "等你回话", company: "想让你陪", deep: "走心", intimate: "私密亲密",
  };

  let IDENTITY = {
    fish_gender: "female",
    owner_gender: "male",
    fish_pronoun: "她",
    owner_pronoun: "他",
    fish_label: "女",
    owner_label: "男",
    fish_symbol: "♀",
    owner_symbol: "♂",
    fish_call: "",
    owner_call: "",
    fish_gender_source: "global",
    owner_gender_source: "global",
    fish_gender_override: "",
    owner_gender_override: "",
    fish_gender_default: "female",
    owner_gender_default: "male",
    has_gender_override: false,
  };
  let HAS_IDENTITY = false;

  const P = () => IDENTITY.fish_pronoun || "她";

  function applyIdentity(id) {
    if (id && typeof id === "object") {
      HAS_IDENTITY = true;
      IDENTITY = {
        fish_gender: String(id.fish_gender || "female"),
        owner_gender: String(id.owner_gender || "male"),
        fish_pronoun: String(id.fish_pronoun || "她"),
        owner_pronoun: String(id.owner_pronoun || "他"),
        fish_label: String(id.fish_label || "女"),
        owner_label: String(id.owner_label || "男"),
        fish_symbol: String(id.fish_symbol || "♀"),
        owner_symbol: String(id.owner_symbol || "♂"),
        fish_call: String(id.fish_call || "").trim(),
        owner_call: String(id.owner_call || "").trim(),
        fish_gender_source: String(id.fish_gender_source || "global"),
        owner_gender_source: String(id.owner_gender_source || "global"),
        fish_gender_override: String(id.fish_gender_override || ""),
        owner_gender_override: String(id.owner_gender_override || ""),
        fish_gender_default: String(id.fish_gender_default || id.fish_gender || "female"),
        owner_gender_default: String(id.owner_gender_default || id.owner_gender || "male"),
        has_gender_override: Boolean(id.has_gender_override || id.fish_gender_override || id.owner_gender_override),
      };
    }
    const root = document.documentElement;
    root.dataset.fishGender = IDENTITY.fish_gender;
    root.dataset.ownerGender = IDENTITY.owner_gender;
    const p = P();
    const errTitle = $("errorTitle");
    if (errTitle) errTitle.textContent = `读不到${p}的状态`;
    const thoughtEmptyTitle = $("thoughtEmptyTitle");
    if (thoughtEmptyTitle) thoughtEmptyTitle.textContent = `${p}这会儿什么都没惦记`;
    const btnTick = $("btnTick");
    if (btnTick) btnTick.textContent = `替${p}跳一次心跳`;
    const injectEmpty = $("injectEmpty");
    if (injectEmpty) {
      injectEmpty.textContent =
        `还没有会话报到过 —— 去私聊跟${p}说一句话，${p}注入心境后这里就会记下是哪个会话、什么时候。`;
    }
  }

  /** 展示层统一把"他"换成"你"（仅旧后端未传 identity 时的兼容回退；新后端已分清鱼与鱼主） */
  function toYou(s) {
    const raw = String(s || "");
    if (HAS_IDENTITY) return raw;
    return raw.replace(/(?<!其)他/g, "你");
  }

  const $ = (id) => document.getElementById(id);

  /* ---------------- 工具 ---------------- */

  const clamp100 = (v) => Math.max(0, Math.min(100, Number(v) || 0));

  /** 把数值按满格线 dm 折算成 0–100 整数：
   *  真实值不到满格线（如 79.7 < 80）时绝不进位到 100，
   *  避免面板看着"100 满格"但后端 _desire_bond_full() 仍为 False 的错觉。 */
  function normInt(val, dm) {
    const v = clamp100(val);
    const max = Number(dm) || 100;
    if (v >= max) return 100;
    return Math.min(99, Math.floor((v / max) * 100 + 1e-9));
  }

  function fmtClock(ts) {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  }

  function fmtAgo(ts) {
    if (!ts) return "从未";
    const diff = Date.now() / 1000 - Number(ts);
    if (diff < 60) return "刚刚";
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} 天前`;
    return fmtClock(ts);
  }

  function fmtSpan(sec, compact = false) {
    const s = Math.max(0, Math.round(sec));
    if (s < 60) return compact ? `${s}秒` : `${s} 秒`;
    const m = Math.floor(s / 60);
    if (m < 60) return compact ? `${m}分钟` : `${m} 分钟`;
    const h = Math.floor(m / 60);
    const rm = m % 60;
    if (compact) return rm ? `${h}时${rm}分` : `${h}小时`;
    return rm ? `${h} 小时 ${rm} 分` : `${h} 小时`;
  }

  function svg(tag, attrs) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const k in attrs) el.setAttribute(k, attrs[k]);
    return el;
  }

  /* ---------------- 雷达图 ---------------- */

  /** 该维度的"满格线"：依恋/亲密实际到不了 100，按 85 画满，
   *  否则那两条腿永远是短的、看着像坏了。其余维度仍是 100。 */
  function fillRatio(drives, k) {
    const max = Number((drives._max && drives._max[k]) || 100) || 100;
    return Math.min(1, clamp100(drives[k]) / max);
  }

  function drawRadar(drives, d, isPersonaSwitch) {
    if (FX && typeof FX.updateRadar === "function") {
      FX.updateRadar(drives, d || LAST_RENDER_DATA || {}, !!isPersonaSwitch);
      return;
    }
    const root = $("radar");
    root.replaceChildren();

    const cx = 170, cy = 170, R = 108;
    const n = DRIVE_ORDER.length;
    const angle = (i) => (-Math.PI / 2) + (i * 2 * Math.PI) / n;

    // 参考网格
    [0.25, 0.5, 0.75, 1].forEach((r) => {
      const pts = DRIVE_ORDER.map((_, i) => {
        const a = angle(i);
        return `${cx + Math.cos(a) * R * r},${cy + Math.sin(a) * R * r}`;
      });
      root.appendChild(svg("polygon", {
        points: pts.join(" "),
        class: "grid-line",
        opacity: r === 1 ? 1 : 0.55,
      }));
    });

    // 轴线
    DRIVE_ORDER.forEach((_, i) => {
      const a = angle(i);
      root.appendChild(svg("line", {
        x1: cx, y1: cy,
        x2: cx + Math.cos(a) * R,
        y2: cy + Math.sin(a) * R,
        class: "axis",
      }));
    });

    // 数据面（优先复用 FX.buildWaveRadarPath 单一实现；极端无 FX 时退化为闭合路径）
    const vxList = [];
    const vyList = [];
    DRIVE_ORDER.forEach((k, i) => {
      const a = angle(i);
      const v = fillRatio(drives, k);
      vxList.push(cx + Math.cos(a) * R * v);
      vyList.push(cy + Math.sin(a) * R * v);
    });
    if (FX && typeof FX.buildWaveRadarPath === "function") {
      root.appendChild(svg("path", {
        d: FX.buildWaveRadarPath(vxList, vyList, { wavelength: 28, amp: 4.1, phase: 2.95, edgePhaseStep: 1.48, harmonic: 0.22 }),
        class: "area-wave-echo",
      }));
      root.appendChild(svg("path", {
        d: FX.buildWaveRadarPath(vxList, vyList, { wavelength: 22, amp: 3.4, phase: 0.85, edgePhaseStep: 0.92, harmonic: 0.18 }),
        class: "area",
      }));
    } else {
      const dStr = vxList.map((x, i) => `${i === 0 ? "M" : "L"}${x.toFixed(1)},${vyList[i].toFixed(1)}`).join(" ") + " Z";
      root.appendChild(svg("path", { d: dStr, class: "area" }));
    }

    // 顶点
    DRIVE_ORDER.forEach((k, i) => {
      root.appendChild(svg("circle", {
        cx: vxList[i],
        cy: vyList[i],
        r: 3,
        class: "dot",
      }));
    });

    // 标签
    DRIVE_ORDER.forEach((k, i) => {
      const a = angle(i);
      const lx = cx + Math.cos(a) * (R + 26);
      const ly = cy + Math.sin(a) * (R + 26);
      const t = svg("text", {
        x: lx, y: ly,
        class: fillRatio(drives, k) >= 0.8 ? "label hot" : "label",
        "text-anchor": Math.abs(Math.cos(a)) < 0.2 ? "middle" : (Math.cos(a) > 0 ? "start" : "end"),
        "dominant-baseline": "middle",
      });
      t.textContent = (drives._cn && drives._cn[k]) || k;
      root.appendChild(t);
    });
  }

  /* ---------------- 卡片渲染 ---------------- */

  const VITAL_RING_DEFS = [
    { k: "attachment", cn: "依恋" },
    { k: "intimacy", cn: "亲密" },
    { k: "__exp", cn: "期待" },
    { k: "__blame", cn: "责怪" },
    { k: "__doubt", cn: "怀疑" },
  ];

  const VITAL_METER_DEFS = [
    { k: "stress", cn: "压力" },
    { k: "joy", cn: "喜悦" },
    { k: "social", cn: "社交" },
    { k: "fatigue", cn: "疲惫" },
    { k: "curiosity", cn: "好奇" },
    { k: "reflection", cn: "反刍" },
    { k: "duty", cn: "责任" },
  ];

  const VITAL_NEG_KEYS = new Set(["stress", "fatigue", "__blame", "__doubt"]);

  function collectNumericSnapshot(d) {
    const snap = {};
    VITAL_RING_DEFS.forEach(({ k }) => {
      const val = k === "__exp" ? d.expectation
        : k === "__blame" ? d.blame
          : k === "__doubt" ? (d.doubt || 0)
            : (d.drives || {})[k];
      const dm = k in (d.display_max || {}) ? Number(d.display_max[k]) : 100;
      snap[k] = normInt(val, dm);
    });
    VITAL_METER_DEFS.forEach(({ k }) => {
      const v = clamp100((d.drives || {})[k]);
      const dm = k in (d.display_max || {}) ? Number(d.display_max[k]) : 100;
      snap[k] = normInt(v, dm);
    });
    if (d.desire_awakened && Number.isFinite(Number(d.desire))) {
      snap.__desire = normInt(clamp100(d.desire), 100);
    }
    return snap;
  }

  function renderVitals(d, diffInfo) {
    const fxLevel = FX ? FX.getLevel() : "off";
    const diff = diffInfo || { samePersona: false, prevValues: {}, deltas: {} };
    const box = $("rings");
    const existingRings = {};
    box.querySelectorAll(".ring[data-dim]").forEach((el) => {
      existingRings[el.dataset.dim] = el;
    });
    const rebuildRings = Object.keys(existingRings).length !== VITAL_RING_DEFS.length;
    if (rebuildRings) box.replaceChildren();

    VITAL_RING_DEFS.forEach(({ k, cn }) => {
      const val =
        k === "__exp" ? d.expectation
          : k === "__blame" ? d.blame
            : k === "__doubt" ? (d.doubt || 0)
              : d.drives[k];
      const dm = k in (d.display_max || {}) ? Number(d.display_max[k]) : 100;
      const pct = Math.min(100, (clamp100(val) / dm) * 100);
      const shown = normInt(val, dm);
      // 里程碑刻度线：依恋/亲密在「黏人」门槛处标一道；怀疑在 25 轻度线处标一道
      const tickVal = Number((d.display_tick && d.display_tick[k]) || (k === "__doubt" ? 25 : 0));

      let wrap = rebuildRings ? null : existingRings[k];
      let dial;
      let b;
      let tick;
      if (!wrap) {
        wrap = document.createElement("div");
        wrap.className = "ring";
        wrap.dataset.dim = k;
        dial = document.createElement("div");
        dial.className = "dial";
        tick = document.createElement("i");
        tick.className = "tick";
        tick.hidden = true;
        dial.appendChild(tick);
        b = document.createElement("b");
        b.textContent = shown;
        dial.appendChild(b);
        const cap = document.createElement("div");
        cap.className = "cap";
        cap.textContent = cn;
        wrap.append(dial, cap);
        box.appendChild(wrap);
      } else {
        dial = wrap.querySelector(".dial");
        b = dial.querySelector("b");
        tick = dial.querySelector(".tick");
      }

      wrap.title = k === "__doubt"
        ? `怀疑：${shown}/100｜刻度线 = 25（轻度怀疑门槛，55 起较重暂收隐藏欲）`
        : (dm === 100
          ? `${cn}：${shown}`
          : `${cn}：真实 ${clamp100(val).toFixed(1)}（按 ${dm} 归一成 ${shown}）`
            + (tickVal > 0 ? `｜刻度线 = ${tickVal}（黏人门槛）` : ""));

      if (tick) {
        if (tickVal > 0) {
          tick.hidden = false;
          const tpct = Math.min(100, (tickVal / dm) * 100);
          tick.style.setProperty("--t", tpct);
        } else {
          tick.hidden = true;
        }
      }

      // 语义阈值变色与微颤/脉动标记
      const tone = FX ? FX.semanticTone(k, shown, clamp100(val), d) : null;
      if (tone && tone.color) {
        wrap.dataset.tone = tone.tone;
        wrap.dataset.tremor = tone.tremor ? "true" : "false";
        wrap.dataset.pulse = tone.pulse ? "true" : "false";
        wrap.style.setProperty("--ring-color", tone.color);
        wrap.style.setProperty("--ring-soft", tone.soft || "transparent");
      } else {
        wrap.removeAttribute("data-tone");
        wrap.removeAttribute("data-tremor");
        wrap.removeAttribute("data-pulse");
        wrap.style.removeProperty("--ring-color");
        wrap.style.removeProperty("--ring-soft");
      }

      // 归一化数字滚动与 ±Δ 瞬时浮标（依恋/亲密向下取整，避免 79.7 显示 100）
      const prevShown = diff.samePersona ? diff.prevValues[k] : Number(b.textContent);
      if (FX) FX.animateNumber(b, prevShown, shown, fxLevel);
      else b.textContent = shown;

      const delta = diff.samePersona ? (diff.deltas[k] || 0) : 0;
      if (delta && FX) {
        const isNeg = VITAL_NEG_KEYS.has(k);
        FX.spawnDeltaPop(wrap, delta, isNeg, fxLevel);
        FX.flashElement(dial, isNeg ? delta > 0 : delta < 0, fxLevel);
      }

      requestAnimationFrame(() => dial.style.setProperty("--p", pct));
    });

    const mbox = $("meters");
    const existingMeters = {};
    mbox.querySelectorAll(".meter[data-dim]").forEach((el) => {
      existingMeters[el.dataset.dim] = el;
    });
    const rebuildMeters = Object.keys(existingMeters).length !== VITAL_METER_DEFS.length;
    if (rebuildMeters) mbox.replaceChildren();

    VITAL_METER_DEFS.forEach(({ k, cn }) => {
      const v = clamp100(d.drives[k]);
      const dm = k in (d.display_max || {}) ? Number(d.display_max[k]) : 100;
      const pct = Math.min(100, (v / dm) * 100);
      const shown = normInt(v, dm);

      let row = rebuildMeters ? null : existingMeters[k];
      let barFill;
      let valEl;
      if (!row) {
        row = document.createElement("div");
        row.className = "meter";
        row.dataset.dim = k;
        const nameEl = document.createElement("span");
        nameEl.className = "name";
        nameEl.textContent = cn;
        const barEl = document.createElement("span");
        barEl.className = "bar";
        barFill = document.createElement("i");
        barEl.appendChild(barFill);
        valEl = document.createElement("span");
        valEl.className = "val";
        valEl.textContent = shown;
        row.append(nameEl, barEl, valEl);
        mbox.appendChild(row);
      } else {
        barFill = row.querySelector(".bar i");
        valEl = row.querySelector(".val");
      }

      row.title = dm === 100 ? `${cn}：${shown}` : `${cn}：真实 ${v.toFixed(1)}（按 ${dm} 归一成 ${shown}）`;

      const tone = FX ? FX.semanticTone(k, shown, v, d) : null;
      if (tone && tone.color) {
        row.dataset.tone = tone.tone;
        row.dataset.tremor = tone.tremor ? "true" : "false";
        row.style.setProperty("--meter-color", tone.color);
        row.style.setProperty("--meter-soft", tone.soft || "transparent");
      } else {
        row.removeAttribute("data-tone");
        row.removeAttribute("data-tremor");
        row.style.removeProperty("--meter-color");
        row.style.removeProperty("--meter-soft");
      }

      const prevShown = diff.samePersona ? diff.prevValues[k] : Number(valEl.textContent);
      if (FX) FX.animateNumber(valEl, prevShown, shown, fxLevel);
      else valEl.textContent = shown;

      const delta = diff.samePersona ? (diff.deltas[k] || 0) : 0;
      if (delta && FX) {
        const isNeg = VITAL_NEG_KEYS.has(k);
        FX.spawnDeltaPop(row, delta, isNeg, fxLevel);
        FX.flashElement(barFill, isNeg ? delta > 0 : delta < 0, fxLevel);
      }

      requestAnimationFrame(() => { barFill.style.width = `${pct}%`; });
    });
  }

  /** 念头卡片顶部的"最近完成 / 最近放下"小条 */
  function renderLastEvent(id, data, label, tagText) {
    const el = $(id);
    if (!el) return;  // 旧页面缓存里可能还没有这一行
    const d = data || {};
    if (!d.mood) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.hidden = false;
    const kind = d.kind ? (KIND_CN[d.kind] || d.kind) : "";
    el.textContent = `${label}：${kind ? kind + " · " : ""}${toYou(d.mood)}（${fmtAgo(d.ts)}）`;
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = tagText;
    el.appendChild(tag);
  }

  /** 最近完成：2 小时内可能有多条，逐条列出 */
  function renderRewards(list) {
    const box = $("lastRewardList");
    if (!box) return;
    box.replaceChildren();
    (list || []).forEach((r) => {
      if (!r || !r.mood) return;
      const kind = r.kind ? (KIND_CN[r.kind] || r.kind) : "";
      const self = r.src === "self";
      const p = document.createElement("p");
      p.className = self ? "last-reward self" : "last-reward";
      p.textContent = `${self ? "自己缓过来" : "最近完成"}：${kind ? kind + " · " : ""}${toYou(r.mood)}（${fmtAgo(r.ts)}）`;
      const tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = self ? "自愈" : "回味中";
      p.appendChild(tag);
      box.appendChild(p);
    });
  }

  function renderThoughts(list, recentRewards, cooldownLeft, lastLetGo) {
    const ul = $("thoughtList");
    ul.replaceChildren();
    const cd = Number(cooldownLeft) || 0;
    $("thoughtCount").textContent =
      `${list.length} 条` + (cd > 0 ? ` · 下次可完成 ${fmtSpan(cd)}` : "");
    ul.hidden = list.length === 0;
    $("thoughtEmpty").hidden = list.length > 0;

    renderRewards(recentRewards);
    renderLastEvent("lastLetGo", lastLetGo, "最近放下", "放下");
    const lastCard = $("lastCard");
    if (lastCard) {
      const hasLast = !!((recentRewards && recentRewards.length)
        || (lastLetGo && lastLetGo.mood));
      lastCard.hidden = !hasLast;
    }

    const now = Date.now() / 1000;
    list.forEach((t) => {
      const li = document.createElement("li");
      li.className = "thought";
      if (!t.pending) li.classList.add("done");

      const life = Math.max(1, Number(t.ttl_total) || 1);
      const remain = Math.max(0, Number(t.expires) - now);
      const pct = Math.min(100, (remain / life) * 100);
      const kindCn = toYou(t.kind_cn || KIND_CN[t.kind] || t.kind);
      const isWish = t.kind === "preference";
      const how = toYou(t.how || "");
      const moodText = t.pending
        ? (!isWish && how ? `还没被满足 · ${how}` : "还没被满足")
        : toYou(t.mood || "已经放下");

      const topEl = document.createElement("div");
      topEl.className = "thought-top";
      const kindEl = document.createElement("span");
      kindEl.className = "thought-kind";
      kindEl.textContent = kindCn;
      const txtEl = document.createElement("span");
      txtEl.className = "thought-text";
      txtEl.textContent = toYou(t.text || "");
      // 紧凑版式下单行省略，完整原文挂在 title 上
      txtEl.title = txtEl.textContent;
      topEl.append(kindEl, txtEl);

      const metaEl = document.createElement("div");
      metaEl.className = "thought-meta";
      const moodEl = document.createElement("span");
      moodEl.textContent = moodText;
      moodEl.title = moodText;
      const ttlEl = document.createElement("span");
      ttlEl.className = "ttl";
      const ttlFill = document.createElement("i");
      ttlFill.style.width = `${pct}%`;
      ttlEl.appendChild(ttlFill);
      metaEl.append(moodEl, ttlEl);

      li.appendChild(topEl);
      if (isWish && t.pending && t.text && t.text !== "???" && how) {
        li.classList.add("has-wish-hint");
        const hintEl = document.createElement("div");
        hintEl.className = "wish-hint";
        hintEl.textContent = how;
        li.appendChild(hintEl);
      }
      li.appendChild(metaEl);
      ul.appendChild(li);
    });
  }

  function sleepScheduleChip(d) {
    if (!d.sleep?.enabled) return ["作息", "关", "未开启作息时间表"];
    // 只用面板收到的公开时间，避免浏览器时区和提前睡、熬夜等安排影响揭晓时刻。
    const schedule = d.sleep.show_daily_schedule ? "当日作息" : "平时作息";
    const hours = `${d.sleep.bedtime}–${d.sleep.wake}`;
    let label = "作息";
    let text;
    let tip = "";
    if (d.sleep.catch_up_nap) {
      text = `补睡中 · ${d.sleep.wake} 醒`;
      tip = `正在补睡（预计 ${d.sleep.wake} 醒）`;
    } else if (d.sleep.asleep) {
      const detail = d.sleep.oversleep ? " · 顺延"
        : d.sleep.early_sleep ? " · 早睡"
        : d.sleep.stay_up && Number(d.sleep.stay_up_minutes || 0) >= 30 ? " · 熬夜" : "";
      text = `睡着 · ${d.sleep.wake} 起${detail}`;
      tip = `当前睡眠中（${hours}，预计 ${d.sleep.wake} 起${detail}）`;
    } else if (d.sleep.chat_delayed) {
      const holdUntil = d.sleep.chat_hold_until || d.sleep.bedtime;
      text = `陪聊未睡 · ${holdUntil} 睡`;
      tip = `过了入睡点还在陪聊，停聊后预计 ${holdUntil} 睡`;
    } else if (d.sleep.all_nighter_debt) {
      const fat = Math.round(d.drives?.fatigue || 0);
      const kindLbl = d.sleep.insomnia ? "失眠通宵中" : "通宵欠觉中";
      text = `${kindLbl} · 疲惫 ${fat}`;
      tip = `${kindLbl}（疲惫 ${fat} · 满 50 可催睡 / 95 自动补睡）`;
    } else if (d.sleep.in_base_sleep && (d.sleep.stay_up || d.sleep.all_nighter || d.sleep.insomnia)) {
      const stateLbl = d.sleep.insomnia ? "失眠中" : "熬夜中";
      text = `${stateLbl} · ${hours}`;
      tip = `${stateLbl}（${schedule} ${hours}）`;
    } else {
      label = schedule;
      text = hours + (d.sleep.groggy ? " · 没睡饱" : "");
      tip = `${schedule}：${text}`;
    }
    if (d.sleep.utc_warning) {
      text += " · UTC+0";
      tip = `${tip}｜当前 UTC+0（可在配置改时区）`;
    }
    return [label, text, tip];
  }

  // 说明放在卡片外，避免被主动说话卡片的滚动区裁掉。刷新时复用按钮，保留键盘焦点。
  const groupButton = document.createElement("button");
  groupButton.type = "button";
  groupButton.className = "chip group-chip";
  const groupTip = document.createElement("div");
  groupTip.id = "groupModeTip";
  groupTip.className = "group-tip";
  groupTip.hidden = true;
  groupTip.tabIndex = -1;
  groupTip.setAttribute("role", "tooltip");
  groupButton.setAttribute("aria-describedby", groupTip.id);
  groupButton.setAttribute("aria-pressed", "false");
  document.body.appendChild(groupTip);

  function groupModeChip(cfg, preview) {
    const style = cfg.group_style;
    const social = style === "social";
    const special = style === "owner_special";
    const on = cfg.group_everyone === true;
    const named = on && (social || special || style === "free");
    const name = social ? "群友日常" : special ? "鱼主特别" : "自由亲密";
    const scope = named ? [style, cfg.group_owner_distinct === true, preview].join("/") : "";
    if (scope !== groupButton.dataset.scope) groupTip.scrollTop = 0;
    groupButton.dataset.scope = scope;
    groupTip.replaceChildren();
    const line = (tag, text) => {
      const el = document.createElement(tag);
      el.textContent = text;
      groupTip.appendChild(el);
      return el;
    };
    if (typeof cfg.group_everyone !== "boolean") {
      line("strong", "暂时无法读取群友模式。");
      return ["群友模式", "未知", groupButton];
    }
    if (!named) {
      // 老面板可能已经启用三档却没有返回档位和实际倍率，不猜测。
      line("strong", on ? "群友模式已开启" : "群友模式已关闭");
      line("p", on ? "暂时无法读取相处方式和倍率。" : "普通群聊沿用原有的情绪感知设置。");
      return ["群友模式", on ? "开" : "关", groupButton];
    }

    line("strong", name);
    if (preview) line("small", preview);
    line("p", social ? "普通群聊里，TA 把大家都当朋友，聊天不增减亲密和依恋。"
      : special ? "普通群聊里，只有鱼主能影响亲密和依恋，其他群友按朋友相处。"
      : "普通群聊里，鱼主和群友都能影响亲密和依恋。");

    const separate = !social && cfg.group_owner_distinct === true;
    const values = [cfg.group_scale, cfg.group_negative_scale, cfg.group_channel_weight, cfg.group_member_factor];
    if (separate) values.push(cfg.group_owner_scale, cfg.group_owner_negative_scale);
    if ((!social && typeof cfg.group_owner_distinct !== "boolean")
        || !values.every(n => Number.isFinite(n) && n >= 0)
        || Math.abs(cfg.group_scale - cfg.group_channel_weight * cfg.group_member_factor) > Number.EPSILON) {
      line("small", "暂时无法读取当前倍率。");
      return ["群聊", name, groupButton];
    }
    if (!social && !separate) line("p", "暂未认出鱼主，所有人都按群友计算。");
    // 只消除浮点尾数，保留长时间未互动时的小数和零权重。
    const num = n => String(Number(n.toPrecision(15)));
    const grid = line("div", "");
    grid.className = "group-rates";
    const row = (tag, ...cells) => cells.forEach(text => {
      const cell = document.createElement(tag);
      cell.textContent = text;
      grid.appendChild(cell);
    });
    row("span", preview ? "倍率预览" : "当前基础倍率", "正向", "负向");
    if (separate) row("b", "鱼主", "×" + num(cfg.group_owner_scale), "×" + num(cfg.group_owner_negative_scale));
    row("b", separate ? "群友" : "所有人", "×" + num(cfg.group_scale), "×" + num(cfg.group_negative_scale));
    line("small", `群友正向 = 群聊权重 ${num(cfg.group_channel_weight)} × 群友强度 ${num(cfg.group_member_factor)}`);
    line("small", "权重随近期互动变化。念头奖励和安抚进度另算。");
    line("small", "私聊和高亲密权限照旧。");
    return ["群聊", name, groupButton];
  }

  let groupTipPinned = false;
  let groupTipTimer;
  let groupFocusFrame;
  function showGroupTip() {
    if (!groupButton.isConnected || groupButton.hidden) return;
    const r = groupButton.getBoundingClientRect();
    const view = window.visualViewport;
    const left = view?.offsetLeft || 0, top = view?.offsetTop || 0;
    const right = Math.min(document.documentElement.clientWidth, left + (view?.width || window.innerWidth));
    const bottom = Math.min(window.innerHeight, top + (view?.height || window.innerHeight));
    const clip = groupButton.closest(".proactive-scroll").getBoundingClientRect();
    if (r.bottom <= Math.max(top, clip.top) || r.top >= Math.min(bottom, clip.bottom)
        || r.right <= left || r.left >= right) {
      hideGroupTip();
      return;
    }
    groupTip.hidden = false;
    groupTip.style.maxWidth = Math.max(0, right - left - 16) + "px";
    // 横屏上下都放不下时，留在空间更大的一侧，说明内部可滚动，避免覆盖按钮反复触发移出。
    // 直接测完整内容，临时解除限高会让正在阅读的滚动位置归零。
    const above = r.top - top - 16, below = bottom - r.bottom - 16;
    const up = groupTip.scrollHeight + 2 > below && above > below;
    groupTip.style.maxHeight = Math.max(0, up ? above : below) + "px";
    const w = groupTip.offsetWidth, h = groupTip.offsetHeight;
    groupTip.style.left = Math.max(left + 8, Math.min((r.left + r.right - w) / 2, right - w - 8)) + "px";
    groupTip.style.top = (up ? r.top - h - 8 : r.bottom + 8) + "px";
  }

  function hideGroupTip() {
    clearTimeout(groupTipTimer);
    cancelAnimationFrame(groupFocusFrame);
    groupTipPinned = false;
    groupButton.setAttribute("aria-pressed", "false");
    groupTip.hidden = true;
    groupTip.scrollTop = 0;
  }
  // 刷新、缩放和滚动只重新定位；只有再次进入或主动展开才撤销延迟关闭。
  function openGroupTip() {
    clearTimeout(groupTipTimer);
    showGroupTip();
  }
  groupButton.addEventListener("pointerenter", e => { if (e.pointerType !== "touch") openGroupTip(); });
  groupTip.addEventListener("pointerenter", () => clearTimeout(groupTipTimer));
  for (const el of [groupButton, groupTip]) {
    el.addEventListener("pointerleave", e => {
      if (e.pointerType !== "touch" && !groupTipPinned) {
        clearTimeout(groupTipTimer);
        groupTipTimer = setTimeout(hideGroupTip, 180);
      }
    });
    el.addEventListener("focusout", e => {
      if (e.relatedTarget !== groupButton && e.relatedTarget !== groupTip) hideGroupTip();
    });
  }
  groupButton.addEventListener("focus", () => {
    if (groupButton.matches(":focus-visible")) groupFocusFrame = requestAnimationFrame(() => {
      if (document.activeElement === groupButton) openGroupTip();
    });
  });
  groupButton.addEventListener("keydown", e => {
    if (!groupTip.hidden && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      groupTip.scrollTop += e.key === "ArrowDown" ? 40 : -40;
    }
  });
  groupButton.addEventListener("click", () => {
    if (groupTipPinned) return hideGroupTip();
    groupTipPinned = true;
    groupButton.setAttribute("aria-pressed", "true");
    openGroupTip();
  });
  document.addEventListener("pointerdown", e => {
    if (!groupTip.hidden && !groupButton.contains(e.target) && !groupTip.contains(e.target)) hideGroupTip();
  });
  document.addEventListener("keydown", e => { if (e.key === "Escape") hideGroupTip(); });
  document.addEventListener("scroll", e => {
    if (!groupTip.hidden && e.target.contains(groupButton)) showGroupTip();
  }, true);
  function repositionGroupTip() {
    if (!groupTip.hidden) showGroupTip();
  }
  window.addEventListener("resize", repositionGroupTip);
  window.visualViewport?.addEventListener("resize", repositionGroupTip);
  window.visualViewport?.addEventListener("scroll", repositionGroupTip);

  function renderProactive(d) {
    const cfg = d.config || {};
    const cooldown = d.proactive_cooldown_sec != null
      ? Number(d.proactive_cooldown_sec || 0)
      : Number(cfg.cooldown_hours || 0) * 3600;
    const last = Number(d.last_proactive || 0);
    const nowSec = Number(d.now) || Date.now() / 1000;
    const remain = last ? Math.max(0, last + cooldown - nowSec) : 0;
    const proactiveOn = !!d.enabled && cfg.proactive_enabled !== false;
    const limit = Math.max(0, Number(cfg.daily_limit ?? 0) || 0);
    const count = Number(d.proactive_count || 0);
    const outOfWindow =
      cfg.schedule_mode === "fixed_window"
      && cfg.fixed_window_valid
      && cfg.in_fixed_window === false;
    const stayUpBlocked = !!cfg.stay_up_blocked || (
      !!d.sleep?.in_base_sleep
      && !d.sleep?.asleep
      && !d.sleep?.chat_delayed
      && !!(d.sleep?.stay_up || d.sleep?.all_nighter || d.sleep?.insomnia)
      && cfg.allow_when_stay_up === false
    );
    const mp = getPersonaFlags(d);

    $("pCount").textContent = `${count}/${cfg.daily_limit ?? "?"}`;
    const cooldownEl = $("pCooldown");
    const cooling = mp && !mp.uninitialized && !mp.dormant && proactiveOn && !d.sleep?.asleep
      && !d.sleep?.chat_delayed && !stayUpBlocked && d.mode !== "shut" && !outOfWindow
      && limit > 0 && count < limit && last && remain > 0;
    cooldownEl.textContent = mp.uninitialized
      ? "未互动"
      : (mp.dormant
        ? "休眠冻结"
        : (!proactiveOn
          ? "已关闭"
          : (d.sleep?.asleep
            ? "睡眠中"
            : (d.sleep?.chat_delayed
              ? "陪聊未睡"
              : (stayUpBlocked
                ? "深夜免打扰"
                : (d.mode === "shut"
                  ? "回避中"
                  : (outOfWindow
                    ? "未到时段"
                    : (!limit
                      ? "无额度"
                      : (count >= limit
                        ? "今日已满"
                        : (cooling ? fmtSpan(remain, true) : "可开口"))))))))));
    cooldownEl.title = cooling ? `冷却剩余：${fmtSpan(remain)}` : cooldownEl.textContent;
    $("pLast").textContent = fmtAgo(last);
    $("pWaiting").textContent = d.awaiting_reply ? "是" : "否";

    const mood = moodText(d);
    const bondSeg = (d.bond_cn && d.bond_cn !== mood) ? `（底色·${d.bond_cn}）` : "";
    const tag = d.mode === "calm" && !d.mind_knot
      ? ""
      : ` · ${d.mode_tag_cn || MODES[d.mode]?.tag || ""}`;
    const proactiveStatus = mp.uninitialized
      ? "尚未互动"
      : (mp.dormant
        ? (mp.removed ? "历史存档 · 休眠冻结" : "休眠冻结")
        : (!d.enabled
          ? "已暂停"
          : (!proactiveOn
            ? "主动说话已关"
            : (!limit ? "无主动额度" : (count >= limit ? "今日已满" : "心跳中")))));
    const hintText = `${mood}${bondSeg}${tag} · ${proactiveStatus}`;
    const hintEl = $("proactiveHint");
    hintEl.textContent = hintText;
    hintEl.title = hintText;

    const cooldownHours = cfg.cooldown_hours ?? "?";
    const dailyLimit = cfg.daily_limit ?? "?";
    const scheduleLabel = cfg.schedule_mode === "fixed_window"
      ? `时段 ${cfg.window_start || "18:00"}-${cfg.window_end || "22:00"}`
      : (cfg.schedule_mode === "daily_guarantee" ? "睡前兜底" : "全天随机");
    const minIdle = cfg.min_idle_minutes ?? 0;
    const thoughtWeight = cfg.thought_min_weight ?? 0.2;
    const thoughtPush = cfg.thought_push ?? 0.15;
    const silentCap = cfg.silent_cap || 7;
    const joyGain = Math.round(d.daily_gain?.joy || 0);
    const joyCap = cfg.daily_cap?.joy || 0;
    const groupPreview = !d.enabled ? "鱼心已暂停，当前不结算。"
      : mp.removed ? "该人格已移除，以下为存档预览。"
      : mp.uninitialized ? "该人格尚未互动，以下为初始预览。"
      : mp.dormant ? "该人格正在休眠，以下为当前设置预览。" : "";
    const chips = [
      [
        "冷却/上限",
        `${cooldownHours}h · ${dailyLimit}/日`,
        `主动说话冷却 ${cooldownHours} 小时 · 每日最多开口 ${dailyLimit} 次`,
      ],
      [
        "主动时机",
        scheduleLabel,
        `当前主动时机：${scheduleLabel}（刚聊过 ${minIdle} 分钟内不主动打扰）`,
      ],
      [
        "刚聊过不打扰",
        `${minIdle}min`,
        `最后一条对话 ${minIdle} 分钟内不主动发消息`,
      ],
      sleepScheduleChip(d),
      groupModeChip(cfg, groupPreview),
      [
        "念头",
        d.thought_enabled ? `开 · +${thoughtPush}` : "关",
        d.thought_enabled
          ? `念头主动触发已开启｜入池门槛 ${thoughtWeight}，意愿加成 +${thoughtPush}`
          : `念头生成已关闭（入池门槛 ${thoughtWeight}，意愿加成 +${thoughtPush}）`,
      ],
      [
        "回避不回",
        `私 ${d.silent_streak || 0} · 群 ${d.silent_streak_group || 0}/${silentCap}`,
        `回避状态下累计不回上限 ${silentCap} 条（私聊 ${d.silent_streak || 0} / 群聊 ${d.silent_streak_group || 0}）`,
      ],
      [
        "今日喜悦",
        `${joyGain}/${joyCap}`,
        `今日已获得的喜悦情绪收益：${joyGain} / ${joyCap}`,
      ],
    ];
    const box = $("chips");
    chips.forEach(([k, v, tip], index) => {
      const grouped = tip === groupButton;
      const s = grouped ? groupButton : document.createElement("span");
      if (!grouped) s.className = "chip";
      const val = document.createElement("b");
      val.textContent = v;
      s.replaceChildren(document.createTextNode(`${k} `), val);
      if (!grouped && tip) s.title = tip;
      const old = box.children[index];
      if (!old) box.appendChild(s);
      else if (old !== s) old.replaceWith(s);
    });
    groupButton.hidden = false;
    if (!groupTip.hidden) showGroupTip();

    // 她"现在为什么安静 / 能不能开口"——把三个闸门直白讲出来
    const p = P();
    let readiness;
    let readinessHidden = false; // 顶部四块已经写了同一件事时，这句不再重复
    if (mp.uninitialized) {
      readiness = mp.removed
        ? "该人格已从 AstrBot 移除，且尚未产生历史互动存档 —— 目前显示的是初始心境。"
        : "尚未和这位人格聊过天 —— 目前显示的是初始心境，等聊过第一句后才会开始记录与心跳。";
    } else if (mp.dormant) {
      readiness = mp.removed
        ? "该人格已从 AstrBot 移除，以下为历史心境存档；当前处于休眠冻结（不会消耗心跳，也不会主动开口）。"
        : "当前处于休眠冻结：不会消耗心跳，也不会主动开口，切回聊天时自动唤醒。";
    } else if (!d.enabled) {
      readiness = `总开关已关闭，${p}不会主动开口。`;
    } else if (d.mode === "shut") {
      const pct = Math.round(Number(cfg.silent_next_p ?? 0) * 100);
      const cap = Number(cfg.silent_cap || 7);
      readiness = cfg.shut_enabled === false
        ? `${p}在回避：主动说话被冻结，但「已读不回」已关闭，你说话${p}照常回。`
        : `${p}在回避：主动说话被冻结；私聊 ${d.silent_streak || 0}/${cap} 条（这一条回 ${pct}%）、群聊 ${d.silent_streak_group || 0}/${cap} 条不回。`;
    } else if (d.sleep?.asleep) {
      readiness = d.sleep.catch_up_nap
        ? (d.sleep.catch_up_nap_reason === "owner_urge"
          ? `${p}听你的去补睡了（预计 ${d.sleep.wake} 醒），醒来后才可能开口。`
          : `${p}通宵熬不住了，正在补睡（预计 ${d.sleep.wake} 醒），醒来后才可能开口。`)
        : `${p}睡着了（${d.sleep.bedtime}-${d.sleep.wake}${d.sleep.oversleep ? "，顺延起床" : (d.sleep.early_sleep ? "，今晚早睡" : (d.sleep.stay_up && Number(d.sleep.stay_up_minutes || 0) >= 30 ? "，今晚熬夜" : ""))}），${d.sleep.wake} 之后才可能开口。`;
    } else if (d.sleep?.chat_delayed) {
      readiness = `${p}过了入睡点还在陪聊天（停聊后预计 ${d.sleep.chat_hold_until || d.sleep.bedtime} 睡），暂停主动开口。`;
    } else if (stayUpBlocked) {
      readiness = `${p}过了入睡点还在${d.sleep?.insomnia ? "失眠" : "熬夜"}，当前未开启熬夜主动，不会半夜主动打扰你。`;
    } else if (!proactiveOn) {
      readiness = `主动说话已关闭；你说话${p}会回，但不会主动开口。`;
    } else if (outOfWindow) {
      readiness = `当前不在固定主动时段（${cfg.window_start || "18:00"}-${cfg.window_end || "22:00"}）内，到了时间段才会主动开口。`;
    } else if (d.mode === "angry") {
      const who = topAngerTarget(d.anger_targets);
      const base = `${p}在生气${who ? `（对 ${who.label}）` : ""}：还会回你`;
      if (!limit) {
        readiness = `${base}；每日主动次数是 0，${p}不会主动开口；语气会冷，先道歉/说清楚比只哄有用。`;
      } else if (count >= limit) {
        readiness = `${base}；今天的 ${limit} 次主动已经用完了，但回复时仍会冷；先道歉/说清楚比只哄有用。`;
      } else if (remain > 0) {
        readiness = `${base}；主动说话冷却中，还要等 ${fmtSpan(remain)}；语气会冷，先道歉/说清楚比只哄有用。`;
      } else {
        readiness = `${base}，也可能主动开口；语气会冷，先道歉/说清楚比只哄有用。`;
      }
    } else if (!limit) {
      readiness = `每日主动次数是 0，${p}不会主动开口。`;
    } else if (count >= limit) {
      readiness = `今天的 ${limit} 次已经用完了，明天再来。`;
    } else if (remain > 0) {
      // 「冷却剩余」那一块已经在倒计时了，这里再说一遍就是重复
      readiness = `冷却中，还要等 ${fmtSpan(remain)}。`;
      readinessHidden = true;
    } else {
      readiness = `随时可能开口 —— 取决于${p}的心情。`;
    }
    if (mp.removed && !mp.uninitialized && !mp.dormant) {
      readiness = readinessHidden
        ? "该人格已从 AstrBot 移除，以下为历史心境存档。"
        : `该人格已从 AstrBot 移除，以下为历史心境存档 · ${readiness}`;
      readinessHidden = false;
    }
    const readinessBox = $("readiness");
    readinessBox.textContent = readiness;
    readinessBox.hidden = readinessHidden;
    if (mp.uninitialized || mp.dormant || mp.removed) {
      readinessBox.dataset.notice = "persona";
    } else {
      readinessBox.removeAttribute("data-notice");
    }
  }

  /** 只在展示层过滤：去掉语气标记（&&soft&&）与媒体占位（[图片]），原始数据不动 */
  function stripMarks(s) {
    return String(s || "")
      .replace(/&&[^\s&]{1,16}&&/g, " ")
      .replace(/\[(?:图片|视频|语音|表情|Image[^\]]*|CQ:image[^\]]*)\]/gi, " ")
      .replace(/\s+/g, " ")
      .trim();
  }

  /** 把 AstrBot 附带的 <quoted_message sender="...">...</quoted_message> 拆成引用 + 正文 */
  function splitQuote(s) {
    const raw = String(s || "");
    const m = raw.match(
      /<quoted_message(?:\s+sender="([^"]*)")?\s*>([\s\S]*?)(?:<\/quoted_message>|$)/i,
    );
    if (!m) return { quote: "", text: stripMarks(raw) };
    const sender = (m[1] || "").trim();
    const qBody = stripMarks(m[2] || "");
    const rest = stripMarks(raw.slice(0, m.index) + " " + raw.slice(m.index + m[0].length));
    const quote = qBody ? (sender ? `回复 ${sender}：${qBody}` : `回复：${qBody}`) : "";
    return { quote, text: rest };
  }

  /** 把「最近的变化」渲染成一行行：事件名 + 主要增量 + 时间 */
  const DIM_CN = {
    attachment: "依恋", curiosity: "好奇", reflection: "反刍", duty: "责任",
    social: "社交", fatigue: "疲惫", intimacy: "亲密", stress: "压力",
    joy: "喜悦", blame: "责怪", expectation: "期待", desire: "欲", doubt: "怀疑",
  };

  const TRAIT_CAT_CN = {
    tactile: "触碰",
    verbal: "语气",
    scene: "场景",
  };

  // 同人格刷新仅保留各列表自己的位置。清空或切换时不复用旧线索和位置。
  function renderActivePreferences(d, resetScroll = false) {
    const data = d && d.active_preferences;
    const stages = ["暂无线索", "初步察觉", "逐渐摸清", "完整揭晓"];
    const SVG_NS = "http://www.w3.org/2000/svg";

    function svgEl(tag, attrs) {
      const el = document.createElementNS(SVG_NS, tag);
      if (attrs) {
        for (const k of Object.keys(attrs)) el.setAttribute(k, attrs[k]);
      }
      return el;
    }

    function makePrefIcon(kind, stage) {
      const svg = svgEl("svg", {
        viewBox: "0 0 16 16",
        class: "pref-icon",
        "aria-hidden": "true",
      });
      if (kind === "xp") {
        // 高亲密「火漆秘印」：锁印 → 裂隙初开 → 秘纹绽露 → 启封心焰火漆
        if (stage === 0) {
          svg.append(
            svgEl("path", { d: "M5.5 7V5.4a2.5 2.5 0 0 1 5 0V7", fill: "none", stroke: "currentColor", "stroke-width": "1.25", "stroke-linecap": "round" }),
            svgEl("rect", { x: "3.6", y: "7", width: "8.8", height: "6.4", rx: "2.2", fill: "none", stroke: "currentColor", "stroke-width": "1.25" }),
            svgEl("circle", { cx: "8", cy: "10.1", r: "1", fill: "currentColor" })
          );
        } else if (stage === 1) {
          svg.append(
            svgEl("circle", { cx: "8", cy: "8", r: "5.2", fill: "none", stroke: "currentColor", "stroke-width": "1.2", "stroke-dasharray": "2.2 1.8" }),
            svgEl("path", { d: "M8 10.6S5.5 8.9 5.5 7.2a1.45 1.45 0 0 1 2.5-.95 1.45 1.45 0 0 1 2.5.95C10.5 8.9 8 10.6 8 10.6Z", fill: "none", stroke: "currentColor", "stroke-width": "1.2", "stroke-linejoin": "round" })
          );
        } else if (stage === 2) {
          svg.append(
            svgEl("path", { d: "M8 2.1 13.6 8 8 13.9 2.4 8Z", fill: "none", stroke: "currentColor", "stroke-width": "1.2", "stroke-linejoin": "round", opacity: "0.75" }),
            svgEl("path", { d: "M8 10.8S5.2 9 5.2 7.1a1.55 1.55 0 0 1 2.8-.92 1.55 1.55 0 0 1 2.8.92C10.8 9 8 10.8 8 10.8Z", fill: "currentColor", opacity: "0.85" })
          );
        } else {
          svg.append(
            svgEl("path", { d: "M8 13.6S3.1 10.5 3.1 6.7a2.65 2.65 0 0 1 4.9-1.45 2.65 2.65 0 0 1 4.9 1.45C12.9 10.5 8 13.6 8 13.6Z", fill: "currentColor" }),
            svgEl("path", { d: "M8 1.1v1.4M13.8 4.2l-1.1.8M2.2 4.2l1.1.8", fill: "none", stroke: "currentColor", "stroke-width": "1.2", "stroke-linecap": "round" })
          );
        }
        return svg;
      }

      // 日常「星尘水笺」：未启星印 → 初现星芽 → 弦光双星 → 满辉四芒星
      if (stage === 0) {
        svg.append(
          svgEl("circle", { cx: "8", cy: "8", r: "5.2", fill: "none", stroke: "currentColor", "stroke-width": "1.15", "stroke-dasharray": "2.4 2" }),
          svgEl("path", { d: "M8 5.2 8.7 7.3 10.8 8 8.7 8.7 8 10.8 7.3 8.7 5.2 8 7.3 7.3Z", fill: "none", stroke: "currentColor", "stroke-width": "1.1", "stroke-linejoin": "round" })
        );
      } else if (stage === 1) {
        svg.append(
          svgEl("path", { d: "M8 3.2 9.1 6.9 12.8 8 9.1 9.1 8 12.8 6.9 9.1 3.2 8 6.9 6.9Z", fill: "none", stroke: "currentColor", "stroke-width": "1.25", "stroke-linejoin": "round" }),
          svgEl("circle", { cx: "12.4", cy: "4.2", r: "1", fill: "currentColor", opacity: "0.7" })
        );
      } else if (stage === 2) {
        svg.append(
          svgEl("path", { d: "M7.6 2.5 9 6.6 13.1 8 9 9.4 7.6 13.5 6.2 9.4 2.1 8 6.2 6.6Z", fill: "currentColor", opacity: "0.28" }),
          svgEl("path", { d: "M7.6 2.5 9 6.6 13.1 8 9 9.4 7.6 13.5 6.2 9.4 2.1 8 6.2 6.6Z", fill: "none", stroke: "currentColor", "stroke-width": "1.25", "stroke-linejoin": "round" }),
          svgEl("circle", { cx: "12.8", cy: "3.8", r: "1.15", fill: "currentColor" })
        );
      } else {
        svg.append(
          svgEl("path", { d: "M8 1.8 9.6 6.4 14.2 8 9.6 9.6 8 14.2 6.4 9.6 1.8 8 6.4 6.4Z", fill: "currentColor" }),
          svgEl("circle", { cx: "12.8", cy: "3.4", r: "1.1", fill: "currentColor", opacity: "0.8" }),
          svgEl("circle", { cx: "3.3", cy: "12.6", r: "0.85", fill: "currentColor", opacity: "0.65" })
        );
      }
      return svg;
    }

    function makePrefCrest(kind) {
      const wrap = document.createElement("span");
      wrap.className = "pref-crest";
      wrap.setAttribute("aria-hidden", "true");
      const svg = svgEl("svg", { viewBox: "0 0 64 64" });
      if (kind === "xp") {
        svg.append(
          svgEl("path", { d: "M32 8 56 32 32 56 8 32Z", fill: "none", stroke: "currentColor", "stroke-width": "1.3" }),
          svgEl("path", { d: "M32 16 48 32 32 48 16 32Z", fill: "none", stroke: "currentColor", "stroke-width": "1.1", opacity: "0.7" }),
          svgEl("path", { d: "M32 41.5S22 35.4 22 28.4a5.3 5.3 0 0 1 10-2.7 5.3 5.3 0 0 1 10 2.7c0 7-10 13.1-10 13.1Z", fill: "currentColor", opacity: "0.55" })
        );
      } else {
        svg.append(
          svgEl("circle", { cx: "32", cy: "32", r: "22", fill: "none", stroke: "currentColor", "stroke-width": "1.1", "stroke-dasharray": "4 4", opacity: "0.6" }),
          svgEl("path", { d: "M32 10 36.2 27.8 54 32 36.2 36.2 32 54 27.8 36.2 10 32 27.8 27.8Z", fill: "currentColor", opacity: "0.5" }),
          svgEl("circle", { cx: "48", cy: "16", r: "2.4", fill: "currentColor", opacity: "0.7" })
        );
      }
      wrap.appendChild(svg);
      return wrap;
    }

    function renderProgress(progEl, total, sensed, revealed, stageSum) {
      if (!progEl) return;
      progEl.replaceChildren();
      progEl.hidden = total <= 0;
      if (total <= 0) return;

      const pct = Math.max(0, Math.min(100, Math.round((stageSum / (total * 3)) * 100)));
      const track = document.createElement("span");
      track.className = "pref-prog-track";
      track.setAttribute("aria-hidden", "true");
      const bar = document.createElement("i");
      bar.style.width = `${pct}%`;
      track.appendChild(bar);
      progEl.appendChild(track);

      const stat = document.createElement("span");
      stat.className = sensed > 0 ? "pref-prog-pill active" : "pref-prog-pill";
      if (sensed === 0) {
        stat.textContent = `0/${total} 待发掘`;
      } else if (revealed === total) {
        stat.textContent = `${total}/${total} 全部揭晓`;
      } else if (revealed > 0) {
        stat.textContent = `${sensed}/${total} 已察觉 · ${revealed} 揭晓`;
      } else {
        stat.textContent = `${sensed}/${total} 已察觉`;
      }
      progEl.appendChild(stat);

      if (total > 4) {
        const grown = document.createElement("span");
        grown.className = "pref-prog-pill grown";
        grown.textContent = `+${total - 4} 新养成`;
        progEl.appendChild(grown);
      }
    }

    function renderList(box, list, items, progEl, kind) {
      if (!box || !list) return;
      const offset = resetScroll || box.hidden ? 0 : list.scrollTop;
      const rows = document.createDocumentFragment();
      let total = 0;
      let sensed = 0;
      let revealed = 0;
      let stageSum = 0;
      for (const item of Array.isArray(items) ? items : []) {
        if (!item || !Number.isInteger(item.stage) || item.stage < 0 || item.stage > 3) continue;
        const stage = item.stage;
        if (stage && (typeof item.text !== "string" || !item.text.trim())) continue;
        total += 1;
        stageSum += stage;
        if (stage >= 1) sensed += 1;
        if (stage === 3) revealed += 1;

        const row = document.createElement("li");
        row.dataset.stage = String(stage);
        row.dataset.kind = kind;

        const top = document.createElement("div");
        top.className = "pref-top";

        const badge = document.createElement("span");
        badge.className = "pref-badge";
        badge.append(makePrefIcon(kind, stage), document.createTextNode(stages[stage]));
        top.appendChild(badge);

        if (stage > 0) {
          const meter = document.createElement("span");
          meter.className = "pref-meter";
          meter.setAttribute("aria-hidden", "true");
          meter.append(
            document.createElement("i"),
            document.createElement("i"),
            document.createElement("i")
          );
          top.appendChild(meter);
        }

        const clue = document.createElement("p");
        clue.textContent = stage === 0 ? "???" : item.text;
        row.append(top, clue);
        if (stage === 3) row.appendChild(makePrefCrest(kind));
        rows.appendChild(row);
      }
      list.replaceChildren(rows);
      box.hidden = !list.childElementCount;
      renderProgress(progEl, box.hidden ? 0 : total, sensed, revealed, stageSum);
      list.scrollTop = box.hidden ? 0 : offset;
    }

    $("preferenceTitle").textContent = d ? P() + "的日常主动偏好" : "日常主动偏好";
    renderList($("activePreferences"), $("dailyPreferenceList"), data && data.daily, $("dailyPrefProgress"), "daily");
    renderList($("desirePreferences"), $("xpPreferenceList"), data && d.desire_awakened && data.xp, $("xpPrefProgress"), "xp");
  }

  function renderDesireTraits(d) {
    const box = $("desireTraits");
    const meta = $("desireTraitsMeta");
    const list = $("desireTraitsList");
    if (!box || !meta || !list) return;
    meta.replaceChildren();
    list.replaceChildren();

    const traits = d && d.desire_traits;
    const items = traits && Array.isArray(traits.items) ? traits.items : [];
    const show = !!(d && d.desire_awakened && traits && traits.enabled && items.length > 0);
    box.hidden = !show;
    if (!show) return;

    const total = Number.isFinite(Number(traits.total_count))
      ? Math.max(items.length, Number(traits.total_count))
      : items.length;
    const discoveredCount = Number.isFinite(Number(traits.discovered_count))
      ? Math.max(0, Number(traits.discovered_count))
      : items.filter((it) => it && it.discovered).length;
    const sceneLevel = Math.max(0, Math.min(3, Math.floor(Number(traits.scene_level) || 0)));
    const softened = sceneLevel >= 2 && !!traits.softened;

    const prog = document.createElement("span");
    prog.className = "desire-trait-badge progress";
    prog.textContent = `${discoveredCount}/${total} 已摸清`;
    meta.appendChild(prog);

    if (sceneLevel > 0) {
      const lvl = document.createElement("span");
      lvl.className = `desire-trait-badge sway level-${sceneLevel}`;
      lvl.textContent = `动摇 ${sceneLevel}/3`;
      lvl.title = "本场情景互动中触及敏感偏好带来的临时动摇度（离开或冷场后自动回落）";
      meta.appendChild(lvl);
    }

    if (softened) {
      const soft = document.createElement("span");
      soft.className = "desire-trait-badge softened";
      soft.textContent = "已软化";
      soft.title = "本场多次触及敏感偏好，原本想占上风的劲头已经软了下来";
      meta.appendChild(soft);
    }

    const activeScenes = Array.isArray(traits.active_scenes)
      ? traits.active_scenes.filter((s) => typeof s === "string" && s.trim())
      : [];
    if (activeScenes.length > 0) {
      const scBadge = document.createElement("span");
      scBadge.className = "desire-trait-badge active-scene";
      scBadge.textContent = `情境·${activeScenes.join(" / ")}`;
      scBadge.title = "本场亲密情景中正在持续生效的场景氛围（离场或静默 15 分钟自动消退）";
      meta.appendChild(scBadge);
    }

    items.forEach((item) => {
      if (!item || typeof item !== "object") return;
      const discovered = !!item.discovered;
      const custom = !!item.custom;
      const catKey = String(item.category || "");
      const catCn = TRAIT_CAT_CN[catKey] || "偏好";
      const hits = Math.max(0, Math.floor(Number(item.hits) || 0));
      const label = discovered ? String(item.label || "???") : "???";

      const chip = document.createElement("span");
      chip.className = `desire-trait-chip ${discovered ? "discovered" : "hidden-trait"}`;
      if (catKey === "tactile" || catKey === "verbal" || catKey === "scene") {
        chip.dataset.category = catKey;
      }

      const catEl = document.createElement("span");
      catEl.className = "desire-trait-cat";
      catEl.textContent = catCn;

      const sepEl = document.createElement("span");
      sepEl.className = "desire-trait-sep";
      sepEl.textContent = "·";

      const nameEl = document.createElement("span");
      nameEl.className = "desire-trait-label";
      nameEl.textContent = label;

      chip.append(catEl, sepEl, nameEl);

      if (discovered) {
        if (hits > 0) {
          const hitEl = document.createElement("em");
          hitEl.className = "desire-trait-sub";
          hitEl.textContent = `×${hits}`;
          chip.appendChild(hitEl);
        }
        if (custom) {
          const custEl = document.createElement("em");
          custEl.className = "desire-trait-sub custom";
          custEl.textContent = "自定义";
          chip.appendChild(custEl);
        }
        chip.title = custom
          ? `${catCn} · ${label}（自定义${hits > 0 ? `，已触及 ${hits} 次` : ""}）`
          : `${catCn} · ${label}（已摸清${hits > 0 ? `，已触及 ${hits} 次` : ""}）`;
      } else {
        chip.title = traits.adult_enabled === false
          ? `尚未摸清的${catCn}类敏感偏好 —— 开启高亲密情景互动后可逐步摸清`
          : `尚未摸清的${catCn}类敏感偏好 —— 在高亲密情景互动中触及后会点亮`;
      }

      list.appendChild(chip);
    });
  }

  function renderDesireClimax(d) {
    const box = $("desireClimax");
    if (!box) return;
    box.replaceChildren();
    const cx = d && d.desire_climax;
    const show = !!(d && d.desire_awakened && cx && cx.enabled && cx.active);
    box.hidden = !show;
    if (!show) return;

    const phase = String(cx.phase || "");
    const phaseCn = String(cx.phase_cn || "");
    const cnt = Math.max(0, Math.floor(Number(cx.climax_count) || 0));
    const isInstant = !!(cx.instant_mode || (cx.pace === "instant" && cx.active));
    const safePhase = (
      phase === "warming" || phase === "edge" || phase === "afterglow" || phase === "owner_first"
    )
      ? phase
      : "";

    if (isInstant) {
      const iEl = document.createElement("span");
      iEl.className = "desire-climax-badge mode-instant";
      iEl.textContent = String(cx.pace_cn || "一触即潮");
      iEl.title = `极度淫乱・一触即潮：高亲密状态下任意轻触即可让${P()}直达高潮（无限连潮免受体力限制）`;
      box.appendChild(iEl);
    }

    if (safePhase && phaseCn) {
      const pEl = document.createElement("span");
      pEl.className = `desire-climax-badge phase-${safePhase}`;
      pEl.textContent = phaseCn;
      pEl.title = safePhase === "owner_first"
        ? `你先缴械了，${P()}这边还没到、仍悬在半空还想要`
        : `当前高亲密情景阶段（节奏：${String(cx.pace_cn || "适中")}）`;
      box.appendChild(pEl);
    }

    if (cnt > 0) {
      const cEl = document.createElement("span");
      cEl.className = "desire-climax-badge count";
      cEl.textContent = `本场高潮 ${cnt} 次`;
      cEl.title = `本场高亲密情景中${P()}到达高潮的次数（情景收尾后自动清零）`;
      box.appendChild(cEl);
    }

    const finKey = String(cx.first_finisher || "");
    const finCn = String(cx.first_finisher_cn || "");
    if ((finKey === "fish" || finKey === "owner" || finKey === "together") && finCn) {
      const fEl = document.createElement("span");
      fEl.className = `desire-climax-badge finisher fin-${finKey}`;
      fEl.textContent = finCn;
      fEl.title = finKey === "fish"
        ? `本场由${P()}先到达高潮`
        : (finKey === "owner" ? `本场由你先缴械` : "本场两人同步到达高潮");
      box.appendChild(fEl);
    }

    if (cx.rematch_active) {
      const rEl = document.createElement("span");
      rEl.className = "desire-climax-badge rematch";
      rEl.textContent = "意犹未尽";
      rEl.title = `${P()}先到了却仍意犹未尽，隐约想再来一轮（体力偏低或达上限后会自动缓下来）`;
      box.appendChild(rEl);
    }

    if (!isInstant && cx.stamina_pct != null && Number.isFinite(Number(cx.stamina_pct)) && cx.stamina_cn) {
      const stPct = Math.max(0, Math.min(100, Math.round(Number(cx.stamina_pct))));
      const rawTier = String(cx.stamina_tier || "high");
      const stTier = (rawTier === "high" || rawTier === "mid" || rawTier === "low" || rawTier === "critical" || rawTier === "empty")
        ? rawTier
        : "high";
      const stWrap = document.createElement("span");
      stWrap.className = `desire-stamina tier-${stTier}`;
      stWrap.title = `场内临时体力：${cx.stamina_cn}（${stPct}%）；轻抚或缓一缓会慢慢恢复，耗空后仍可继续但不再触发意犹未尽`;
      const stLbl = document.createElement("span");
      stLbl.className = "desire-stamina-lbl";
      stLbl.textContent = "体力";
      const stTrack = document.createElement("span");
      stTrack.className = "desire-stamina-bar";
      const stFill = document.createElement("i");
      stFill.style.width = `${stPct}%`;
      stTrack.appendChild(stFill);
      const stTxt = document.createElement("span");
      stTxt.className = "desire-stamina-txt";
      stTxt.textContent = String(cx.stamina_cn);
      stWrap.append(stLbl, stTrack, stTxt);
      box.appendChild(stWrap);
    }

    if (!box.childElementCount) {
      box.hidden = true;
    }
  }

  function renderDesire(d, diffInfo) {
    const card = $("desireCard");
    const on = !!d.desire_awakened && Number.isFinite(Number(d.desire));
    card.hidden = !on;
    if (!on) {
      renderDesireClimax(null);
      renderDesireTraits(null);
      return;
    }

    const value = clamp100(d.desire);
    const shown = normInt(value, 100);
    const valEl = $("desireValue");
    const fxLevel = FX ? FX.getLevel() : "off";
    const diff = diffInfo || { samePersona: false, prevValues: {}, deltas: {} };
    const prevDesire = diff.samePersona ? diff.prevValues.__desire : Number(valEl.textContent);
    if (FX) FX.animateNumber(valEl, prevDesire, shown, fxLevel);
    else valEl.textContent = shown;

    const dDelta = diff.samePersona ? (diff.deltas.__desire || 0) : 0;
    if (dDelta && FX) {
      const scoreWrap = valEl.parentElement;
      FX.spawnDeltaPop(scoreWrap, dDelta, false, fxLevel);
      FX.flashElement(valEl, dDelta < 0, fxLevel);
    }

    $("desireStage").textContent = d.desire_stage || "";
    $("desireFill").style.width = `${value}%`;
    const status = [];
    if (d.desire_adult_status) status.push(d.desire_adult_status);
    if (d.desire_adult_group_label) status.push(d.desire_adult_group_label);
    if (
      d.mode === "calm"
      && Number(d.doubt_level || 0) >= 2
      && !String(d.desire_adult_status || "").includes("不可用")
    ) {
      status.push("高怀疑暂收");
    }
    if (d.desire_unsatisfied) {
      status.push(
        d.desire_unsatisfied_mode === "be_pushed"
          ? "欲求不满 · 憋不住想被你按住"
          : "欲求不满 · 憋不住想把你按住",
      );
    }
    if (d.morning_oral_status) status.push(d.morning_oral_status);
    if (d.solo_status) status.push(d.solo_status);
    if (d.desire_bond_full === false) status.push("关系未满，正在退潮");
    if (d.desire_satiated) status.push("饱和中 · 收益减半");
    $("desireStatus").textContent = status.join(" · ");
    $("desireHint").textContent = "已解锁";
    renderDesireClimax(d);
    renderDesireTraits(d);

    const ul = $("desireLog");
    ul.replaceChildren();
    const rows = Array.isArray(d.desire_log) ? d.desire_log.slice(-5) : [];
    if (!rows.length) {
      const li = document.createElement("li");
      li.className = "empty";
      li.textContent = "还没有记录到涨落。";
      ul.appendChild(li);
      return;
    }
    [...rows].reverse().forEach((row) => {
      const li = document.createElement("li");
      const why = document.createElement("span");
      why.textContent = row.why || "变化";
      const delta = document.createElement("b");
      const n = Number(row.d || 0);
      delta.className = n >= 0 ? "up" : "down";
      delta.textContent = `${n >= 0 ? "+" : ""}${n.toFixed(1)} · ${fmtAgo(row.ts)}`;
      li.append(why, delta);
      ul.appendChild(li);
    });
  }

  /** 合并相邻的普通「说话」事件（30 分钟内），避免连聊几句刷满整张表 */
  function groupRecentEvents(list) {
    const rev = [...(list || [])].reverse();
    const out = [];
    rev.forEach((e) => {
      if (!e) return;
      const isChat = (e.n === "user_msg" || e.cn === "说话");
      const prev = out[out.length - 1];
      if (
        isChat
        && prev
        && prev._isChat
        && Math.abs(Number(prev.ts || 0) - Number(e.ts || 0)) <= 1800
      ) {
        prev._count += 1;
        Object.entries(e.d || {}).forEach(([k, v]) => {
          prev._sum[k] = (prev._sum[k] || 0) + Number(v || 0);
        });
        return;
      }
      const sum = {};
      Object.entries(e.d || {}).forEach(([k, v]) => {
        sum[k] = Number(v || 0);
      });
      out.push({
        n: e.n || "",
        cn: e.cn || e.n || "",
        ts: Number(e.ts || 0),
        _isChat: isChat,
        _count: 1,
        _sum: sum,
      });
    });
    return out;
  }

  const NEG_DIMS = new Set(["stress", "fatigue", "blame", "doubt"]);

  function renderEvents(list) {
    const ul = $("eventList");
    ul.replaceChildren();
    const rows = groupRecentEvents(list);
    const cols = $("eventCols");
    if (cols) cols.hidden = rows.length === 0;
    ul.hidden = rows.length === 0;
    $("eventEmpty").hidden = rows.length > 0;
    rows.forEach((e) => {
      const entries = Object.entries(e._sum)
        .map(([k, v]) => [k, Math.round(v * 10) / 10])
        .filter(([, v]) => v !== 0)
        .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
        .slice(0, 3);
      const li = document.createElement("li");
      const nameEl = document.createElement("span");
      nameEl.className = "ev-name";
      const label = e._count > 1 ? `${e.cn} ×${e._count}` : e.cn;
      nameEl.textContent = label;
      nameEl.title = label;

      const deltaEl = document.createElement("span");
      deltaEl.className = "ev-delta";
      const plainParts = [];
      entries.forEach(([k, v], idx) => {
        if (idx > 0) deltaEl.append(" · ");
        const txt = `${DIM_CN[k] || k} ${v > 0 ? "+" : ""}${v}`;
        plainParts.push(txt);
        const chip = document.createElement("em");
        const isWarn = NEG_DIMS.has(k) ? v > 0 : v < 0;
        chip.className = isWarn ? "ev-neg" : "ev-pos";
        chip.textContent = txt;
        deltaEl.appendChild(chip);
      });
      deltaEl.title = plainParts.join(" · ");

      const timeEl = document.createElement("span");
      timeEl.className = "ev-time";
      timeEl.textContent = e.ts ? fmtAgo(e.ts) : "";
      li.append(nameEl, deltaEl, timeEl);
      ul.appendChild(li);
    });
    ul.scrollTop = 0;
  }
  function renderRecent(list, fromHistory) {
    const ol = $("recent");
    ol.replaceChildren();
    $("recentHint").textContent = fromHistory ? "最新在上 · 来自对话历史" : "最新在上 · 只记私聊";

    let shown = 0;
    // 最新对话置顶，打开面板就能直接看到刚说过的话（与「最近的变化」「最近涨落」同序）
    [...list].reverse().forEach((m) => {
      const { quote, text } = splitQuote(m.t);
      if (!text && !quote) return; // 纯图片 / 纯标记的一行不显示
      if (m.r === "bot" && /^(?:output stopped\.?|AstrBot 请求失败[\s\S]*)$/i.test(text)) return;
      const li = document.createElement("li");
      li.dataset.who = m.r === "bot" ? "bot" : "user";
      // 对话历史里没有时间戳，用"此前"占位，避免显示 1970
      const when = m.ts ? fmtAgo(m.ts) : "此前";
      const who = document.createElement("span");
      who.className = "who";
      who.textContent = `${m.r === "bot" ? P() : "你"} · ${when}`;
      li.appendChild(who);
      if (quote) {
        const qEl = document.createElement("span");
        qEl.className = "quote";
        qEl.textContent = quote;
        qEl.title = quote;
        li.appendChild(qEl);
      }
      if (text) {
        const what = document.createElement("span");
        what.className = "what";
        what.textContent = text;
        li.appendChild(what);
      }
      ol.appendChild(li);
      shown += 1;
    });
    ol.scrollTop = 0;
    ol.hidden = shown === 0;
    $("recentEmpty").hidden = shown > 0;
  }

  function renderInject(map, resetScroll = false) {
    const ul = $("injectList");
    const offset = resetScroll || ul.hidden ? 0 : ul.scrollTop;
    const counts = new Map();
    const entries = [];
    for (const [umo, info] of Object.entries(map || {})) {
      if (!info || !Number.isFinite(info.ts) || info.ts <= 0) continue;
      const [platform, channel, id] = umo.split(":");
      let label = umo;
      if (id && channel) {
        const kind = channel === "GroupMessage" ? "群" : channel === "FriendMessage" ? "私聊" : "其他";
        label = kind + " · " + id;
        if (kind === "其他") label += " · " + channel;
      }
      counts.set(label, (counts.get(label) || 0) + 1);
      entries.push({ label, platform, ts: info.ts });
    }
    const rows = document.createDocumentFragment();
    entries.sort((a, b) => b.ts - a.ts);
    for (const { label, platform, ts } of entries) {
      const li = document.createElement("li");
      const name = document.createElement("span");
      const when = document.createElement("span");
      name.className = "umo";
      name.textContent = counts.get(label) > 1 ? label + " · " + platform : label;
      when.className = "when";
      when.textContent = fmtAgo(ts);
      li.append(name, when);
      rows.appendChild(li);
    }
    ul.replaceChildren(rows);
    ul.hidden = entries.length === 0;
    $("injectEmpty").hidden = entries.length > 0;
    ul.scrollTop = ul.hidden ? 0 : offset;
  }

  function topAngerTarget(list) {
    return (Array.isArray(list) ? list : [])
      .filter((t) => t && t.label)
      .sort((a, b) => Number(b.blame || 0) - Number(a.blame || 0))[0] || null;
  }

  /** 主徽章文字：日常且没有明显心情时写“日常”，别写“平常/平静”绕人。 */
  function moodText(d) {
    const mood = d.mood_cn || "平常";
    if (mood === "平常" && d.mode === "calm") return "日常";
    return mood;
  }

  function applyMode(mode, knot, targets, modeTag) {
    const m = MODES[mode] || MODES.calm;
    document.documentElement.style.setProperty("--mode", m.color);
    document.documentElement.style.setProperty("--mode-soft", hexToSoft(m.color));
    // 第一枚 badge 显示“心情”（黏人/开心/累了…），颜色仍按责怪档走；
    // 第二枚 badge 显示“责怪档”（日常=没在生气/委屈/生气…）。
    // 心结：责怪被夹在 40，档位会永远停在「委屈」。不标出来，
    // 用户只会看到一个找不到出处的委屈徽章。
    const stuck = !!knot && mode === "wronged";
    const who = mode === "angry" ? topAngerTarget(targets) : null;
    const target = who ? `·对${String(who.label).slice(0, 8)}` : "";
    const tag = String(modeTag || m.tag || m.cn || "").replace(/·旧账$/, "");
    const tagText = stuck ? `${tag}·旧账` : `${tag}${target}`;
    const tagBadge = $("moodBadge");
    // 日常不显示“没在生气”第二枚：主徽章已经说清心情，下面再写一遍
    // 只会变成「黏人 · 没在生气 · 期待 0 · 责怪 0」。委屈/生气/害怕/回避
    // 才需要这枚副标签。
    tagBadge.style.display = (mode === "calm" && !stuck && !who) ? "none" : "";
    tagBadge.textContent = tagText;
    tagBadge.title = stuck
      ? "责怪已经停在 40（心结），不会再自己往下掉：哄/道歉，或 /心 calm 才能解"
      : who
        ? `${P()}在生 ${who.label} 的气（责怪贡献 ${Math.round(who.blame || 0)}）；对其他人只是委屈/难受`
        : `责怪档：${m.cn}${mode === "calm" ? "（没在生气）" : ""}`;
    $("modeBadge").dataset.mode = mode;
  }

  /** 责怪那一行：数值 + 心结说明 + 最近一次责怪的原句（她"说不出来由"时就靠它）。
   *  返回空串表示这一行不该出现——和「倾向」合并在同一个虚线框里，不再单独占一块。 */
  function blameInfo(d) {
    const blame = Number(d.blame || 0);
    if (!(blame > 0)) return "";
    const floor = Number(d.blame_floor || 0);
    // 和 /心 status 用同一套拆法：40 是心结底，超出的才是新账。
    const parts = [floor > 0 && blame >= floor + 0.5
      ? `${Math.round(blame)}/100（心结 ${Math.round(floor)} + 另 ${Math.round(blame - floor)}）`
      : `${Math.round(blame)}/100`];
    const fade = Number(d.blame_fade_per_6h || 8);
    if (d.mind_knot) {
      parts.push("心结：不哄不会掉（/心 calm 可解）");
    } else if (d.next_fade_ts) {
      const left = Math.max(0, Number(d.next_fade_ts) - Number(d.now || 0));
      parts.push(left > 0 ? `${fmtSpan(left)}后 −${fade}` : `下一次心跳 −${fade}`);
    }
    const log = Array.isArray(d.blame_log) ? d.blame_log : [];
    const last = log[log.length - 1];
    if (last && last.t) {
      const text = String(last.t);
      let where = "私聊";
      if (last.g) {
        // 0.3.6 起记了"谁说的"：鱼主（或自定义称呼） / 群友昵称；老状态没有 o/w，就只写群里。
        if (last.o === false) where = last.w ? `群里·${last.w}` : "群里·群友";
        else if (last.o === true) where = `群里·${IDENTITY.owner_call || "鱼主"}`;
        else where = "群里";
      }
      const shown = text.length > 24 ? `${text.slice(0, 24)}…` : text;
      parts.push(`最近：${fmtClock(last.ts)} ${where}「${shown}」`);
    }
    return parts.join(" · ");
  }

  /** 怀疑那一行：与「责怪」行口径一致，doubt >= 1 即展示潜伏/活跃数值与起因，0 时隐身。
   *  数值与五环/顶栏统一向下取整（normInt），避免 24.9 显示「25/100（未到 25 线）」或 54.9 显示 55。 */
  function doubtInfo(d) {
    const level = Number(d.doubt_level || 0);
    const val = Number(d.doubt || 0);
    const shown = normInt(val, 100);
    if (!(shown >= 1)) return "";
    if (!(level > 0) || val < 25) {
      const parts = [`${shown}/100（未到 25 线）`];
      if (d.doubt_reasons) parts.push(`起因：${toYou(d.doubt_reasons)}`);
      return parts.join(" · ");
    }
    const kindMap = level >= 2
      ? { catch: "不太相信", insecure: "胡思乱想", guarded: "心存戒备" }
      : { catch: "有点怀疑", insecure: "有点多心", guarded: "有点戒心" };
    const codeFallback = level === 1 && d.doubt_code === "goodnight_group" ? "不太买账" : "";
    const cn = d.doubt_cn || codeFallback || kindMap[d.doubt_kind] || (level >= 2 ? "不太相信" : "有点怀疑");
    const parts = [`${cn} ${shown}/100`];
    if (d.doubt_suppressed) parts.push("当前主情绪优先");
    if (d.doubt_reasons) parts.push(`起因：${toYou(d.doubt_reasons)}`);
    if (level >= 2 && d.desire_awakened && d.mode === "calm" && !d.doubt_suppressed) parts.push("暂收隐藏欲");
    return parts.join(" · ");
  }

  /** 九维图例：把九个轴的名字和当前值列出来，避免"责任/责怪"这种误会；支持与雷达悬停双向联动 */
  function syncLegendHover(dimKey) {
    const box = $("radarLegend");
    if (!box) return;
    box.querySelectorAll("span[data-dim]").forEach((el) => {
      el.classList.toggle("active", !!dimKey && el.dataset.dim === dimKey);
    });
  }

  function renderRadarLegend(d) {
    const box = $("radarLegend");
    const existing = {};
    box.querySelectorAll("span[data-dim]").forEach((el) => {
      existing[el.dataset.dim] = el;
    });
    const rebuild = Object.keys(existing).length !== DRIVE_ORDER.length;
    if (rebuild) box.replaceChildren();

    DRIVE_ORDER.forEach((k) => {
      const v = Number((d.drives || {})[k]) || 0;
      const dm = Number((d.display_max || {})[k]) || 100;
      const pct = normInt(v, dm);
      let s = rebuild ? null : existing[k];
      let nameEl;
      let numEl;
      if (!s) {
        s = document.createElement("span");
        s.dataset.dim = k;
        const dot = document.createElement("i");
        nameEl = document.createElement("em");
        numEl = document.createElement("b");
        s.append(dot, nameEl, document.createTextNode(" "), numEl);
        s.addEventListener("pointerenter", (e) => {
          if (e.pointerType !== "mouse") return;
          syncLegendHover(k);
          if (FX && FX.radar) FX.radar.setHoverByKey(k);
        });
        s.addEventListener("pointerleave", (e) => {
          if (e.pointerType !== "mouse") return;
          syncLegendHover("");
          if (FX && FX.radar) FX.radar.setHoverByKey("");
        });
        s.addEventListener("click", (e) => {
          e.stopPropagation();
          if (FX && FX.radar && typeof FX.radar.toggleHoverByKey === "function") {
            FX.radar.toggleHoverByKey(k);
          }
        });
        box.appendChild(s);
      } else {
        nameEl = s.querySelector("em");
        numEl = s.querySelector("b");
      }

      if (nameEl) nameEl.textContent = (d.drives_cn && d.drives_cn[k]) || k;
      if (numEl) numEl.textContent = pct;

      const tone = FX ? FX.semanticTone(k, pct, clamp100(v), d) : null;
      if (tone && tone.color) {
        s.dataset.tone = tone.tone;
        s.style.setProperty("--dim-color", tone.color);
      } else {
        s.removeAttribute("data-tone");
        s.style.removeProperty("--dim-color");
      }
    });

    if (FX && FX.radar && typeof FX.radar.getHoveredKey === "function") {
      syncLegendHover(FX.radar.getHoveredKey());
    }
  }

  function hexToSoft(hex) {
    const n = parseInt(hex.slice(1), 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, 0.14)`;
  }

  /* ---------------- 主流程 ---------------- */

  /* 单块渲染失败不该把整页拖黑：每张卡各自兜底，剩下的照常显示 */
  function guard(label, fn) {
    try {
      fn();
    } catch (e) {
      console.error(`[鱼的心] ${label} 渲染失败`, e);
    }
  }

  function renderSpecialDays(sd, vibe, identity, dream) {
    const box = $("specialStrip");
    if (!box) return;
    box.replaceChildren();
    const pills = [];
    const id = (identity && typeof identity === "object") ? identity : IDENTITY;
    const fishSym = id.fish_symbol || "♀";
    const fishPro = id.fish_pronoun || "她";
    const ownerSym = id.owner_symbol || "♂";
    const ownerPro = id.owner_pronoun || "他";
    const fishCall = String(id.fish_call || "").trim();
    const ownerCall = String(id.owner_call || "").trim();
    const fishPill = fishCall ? `${fishCall} ${fishSym}` : `鱼 ${fishSym}${fishPro}`;
    const ownerPill = ownerCall ? `${ownerCall} ${ownerSym}` : `鱼主 ${ownerSym}${ownerPro}`;
    const fishTip = fishCall
      ? `${fishCall}（${id.fish_label || "女"}·${fishPro}）`
      : `鱼（${id.fish_label || "女"}·${fishPro}）`;
    const ownerTip = ownerCall
      ? `${ownerCall}（${id.owner_label || "男"}·${ownerPro}）`
      : `鱼主（${id.owner_label || "男"}·${ownerPro}）`;
    pills.push({
      text: `${fishPill} · ${ownerPill}`,
      cls: "special-pill identity editable",
      title: `称呼与性别设定：${fishTip}／${ownerTip}（点击可快捷修改性别）`,
      interactive: "identity",
    });
    if (vibe && vibe.enabled && vibe.label) {
      const note = vibe.note ? `${vibe.note} · ` : "";
      const tip = note + (vibe.hint || "") + (vibe.suppressed ? "（当前情绪或压力下暂隐身）" : "");
      const clsParts = ["special-pill", "vibe"];
      if (vibe.disturbed) clsParts.push("disturbed");
      if (vibe.suppressed) clsParts.push("muted");
      pills.push({
        text: `今日气象 · ${vibe.label}`,
        cls: clsParts.join(" "),
        title: tip,
      });
    }
    if (dream && dream.enabled && dream.has_dream && dream.label) {
      const when = dream.is_nap ? "补睡梦境" : "昨夜梦境";
      const status = dream.shared
        ? "已说起"
        : (dream.clarity_cn || (dream.clarity === "forgotten" ? "已淡忘" : "还记得"));
      const muted = dream.shared || dream.clarity === "forgotten";
      const memNote = dream.used_memory ? " · 混进了一点旧回忆" : "";
      const p = id.fish_pronoun || "她";
      pills.push({
        text: `${when} · ${dream.label}（${status}）`,
        cls: muted ? "special-pill dream muted" : "special-pill dream",
        title: `${p}醒来记得一个「${dream.label}」${memNote}；具体梦到什么留到聊天里听${p}自己说（私聊发 /心 梦 可偷看）`,
      });
    }
    if (sd && sd.enabled && sd.has_any) {
      const metDays = Number(sd.met_days || 0);
      if (metDays > 0) {
        pills.push({ text: `相识第 ${metDays} 天`, cls: "special-pill", title: sd.met_date ? `自 ${sd.met_date} 起` : "" });
      }
      const todayItems = Array.isArray(sd.today_items) ? sd.today_items : [];
      if (todayItems.length) {
        todayItems.slice(0, 2).forEach((it) => {
          const name = String(it.name || "");
          const label = name.startsWith("相识") ? `今天 · ${name}` : `今天是 ${name}`;
          pills.push({ text: label, cls: "special-pill today", title: it.date ? `日期：${it.date}` : "" });
        });
      } else if (sd.nearest && sd.nearest.name) {
        const left = Number(sd.nearest.days_left || 0);
        pills.push({
          text: `距 ${sd.nearest.name} 还有 ${left} 天`,
          cls: "special-pill",
          title: sd.nearest.date ? `日期：${sd.nearest.date}` : "",
        });
      }
    }
    if (!pills.length) {
      box.hidden = true;
      return;
    }
    pills.forEach((p) => {
      if (p.interactive === "identity") {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = p.cls || "special-pill identity editable";
        btn.textContent = p.text;
        btn.setAttribute("aria-haspopup", "dialog");
        btn.setAttribute("aria-controls", "idModal");
        if (p.title) btn.title = p.title;
        btn.addEventListener("click", openIdentityEditor);
        box.appendChild(btn);
        return;
      }
      const span = document.createElement("span");
      span.className = p.cls || "special-pill";
      span.textContent = p.text;
      if (p.title) span.title = p.title;
      box.appendChild(span);
    });
    box.hidden = false;
  }

  function renderPromises(rows, enabled) {
    const wrap = $("promiseWrap");
    const list = $("promiseList");
    if (!wrap || !list) return;
    // 约定区封顶后需要内滚：18 秒自动刷新重建列表时保留用户滚动位置，避免跳回顶部
    const keepScroll = list.scrollTop;
    list.replaceChildren();
    if (!enabled || !Array.isArray(rows) || !rows.length) {
      wrap.hidden = true;
      return;
    }
    const hint = $("promiseHint");
    if (hint) hint.textContent = `${rows.length} 条`;
    rows.forEach((r) => {
      const li = document.createElement("li");
      li.className = "promise-item";
      const txt = document.createElement("span");
      txt.className = "promise-text";
      txt.textContent = String(r.text || "");
      const age = document.createElement("span");
      age.className = "promise-age";
      age.textContent = fmtAgo(r.ts) + (r.src === "auto" ? " · 自动记住" : "");
      li.append(txt, age);
      list.appendChild(li);
    });
    wrap.hidden = false;
    if (keepScroll) list.scrollTop = keepScroll;
  }

  function syncThoughtsCardState(d) {
    const tList = Array.isArray(d && d.thoughts) ? d.thoughts : [];
    const pEnabled = !!(d && d.promises_enabled);
    const pList = pEnabled && Array.isArray(d && d.promises) ? d.promises : [];
    const tCount = tList.length;
    const pCount = pList.length;
    const cd = Number(d && d.settle_cooldown_left) || 0;

    const countEl = $("thoughtCount");
    if (countEl) {
      let base = "暂无";
      if (tCount > 0 && pCount > 0) base = `${tCount} 念头 · ${pCount} 约定`;
      else if (tCount > 0) base = `${tCount} 条念头`;
      else if (pCount > 0) base = `0 念头 · ${pCount} 约定`;
      countEl.textContent = base + (cd > 0 ? ` · 下次可完成 ${fmtSpan(cd)}` : "");
    }

    const card = $("thoughtsCard");
    if (card) card.classList.toggle("only-promises", tCount === 0 && pCount > 0);

    const emptyBox = $("thoughtEmpty");
    if (!emptyBox || tCount > 0) return;

    const compact = pCount > 0;
    const asleep = !!(d && d.sleep && d.sleep.asleep);
    const thoughtOn = !d || d.thought_enabled !== false;
    const pluginEnabled = !d || d.enabled !== false;
    const mp = getPersonaFlags(d || {});
    const p = P();

    emptyBox.classList.toggle("compact", compact);
    emptyBox.classList.toggle("is-asleep", asleep && pluginEnabled && !mp.uninitialized && !mp.dormant);

    const titleEl = $("thoughtEmptyTitle");
    const subEl = $("thoughtEmptySub");
    const tStateEl = $("thoughtEmptyState");
    const pStateEl = $("promiseEmptyState");

    let title = compact ? `${p}这会儿没有别的念头` : `${p}这会儿什么都没惦记`;
    let sub = `随心跳偶尔会冒出小念头，私聊里顺口许下的小约定也会自动记在这里。`;
    let tState = cd > 0 ? `冷却 ${fmtSpan(cd)}` : "随心跳偶发";
    let pState = pEnabled ? "私聊自动记住" : "已关闭";

    if (mp.uninitialized) {
      title = `${p}还没跟你聊过天`;
      sub = `去私聊跟${p}说句话，这里就会慢慢长出念头和小约定。`;
      tState = "待开启";
      pState = pEnabled ? "私聊自动记住" : "已关闭";
    } else if (mp.dormant) {
      title = "当前人格休眠中";
      sub = "休眠期间不会冒出新念头，切回这个人格聊天后会继续演进。";
      tState = "休眠冻结";
    } else if (!pluginEnabled) {
      title = "鱼的心已暂停";
      sub = "在私聊发送 /心 on 或在配置页重新开启后恢复记录念头与小约定。";
      tState = "已暂停";
      pState = "已暂停";
    } else if (asleep) {
      title = compact ? `${p}正在熟睡，暂不冒新念头` : `${p}正在熟睡中`;
      sub = "睡着期间不会冒出新念头，醒来后会随心跳自然想起些小事。";
      tState = "睡醒后恢复";
    } else if (!thoughtOn && !pEnabled) {
      title = "念头与约定已暂停";
      sub = "可在插件配置里随时重新开启念头与小约定。";
      tState = "已关闭";
    } else if (!thoughtOn) {
      title = compact ? "念头生成已关闭" : `${p}这会儿没有小约定`;
      sub = "念头生成已关闭；私聊里顺口许下的小约定仍会记在这里。";
      tState = "已关闭";
    } else if (!pEnabled) {
      sub = "随心跳偶尔会冒出想被夸、想抱抱之类的小念头。";
    }

    if (titleEl) titleEl.textContent = title;
    if (subEl) subEl.textContent = sub;
    if (tStateEl) tStateEl.textContent = tState;
    if (pStateEl) pStateEl.textContent = pState;
  }

  function render(d, opts) {
    guard("面板偏好", () => syncUiPrefsFromServer(d.ui_prefs, opts && opts.uiPrefsSeqAtStart));
    applyIdentity(d.identity);
    guard("人格切换", () => renderPersonaSelector(d));
    guard("壁纸", () => syncWallpaperFromMeta(d.wallpaper));
    applyMode(d.mode, d.mind_knot, d.anger_targets, d.mode_tag_cn);
    document.body.dataset.mode = d.mode;

    $("modeBadge").textContent = moodText(d);
    $("modeBadge").title =
      `${P()}的心情：${moodText(d)}；外圈颜色按责怪档：${MODES[d.mode]?.cn || d.mode}`;
    const ver = d.plugin_version ? `v${d.plugin_version} · ` : "";
    const mp = getPersonaFlags(d);
    let subNote = "";
    if (mp.removed) {
      subNote = " · 该人格已从 AstrBot 移除，以下为历史心境存档";
    } else if (mp.uninitialized) {
      subNote = " · 尚未和这位人格聊过天（初始心境）";
    } else if (mp.dormant) {
      subNote = " · 休眠冻结中";
    }
    // 心情和责怪档已经在两枚徽章上；副标题常驻三条快变量数值（期待 / 责怪 / 怀疑）。
    $("subtitle").textContent =
      `${ver}期待 ${Math.round(d.expectation)} · 责怪 ${Math.round(d.blame)} · 怀疑 ${normInt(d.doubt || 0, 100)}${subNote}`;
    $("tickHint").textContent = mp.uninitialized
      ? "尚未互动"
      : (mp.dormant ? `心跳 ${fmtAgo(d.last_tick)} · 休眠` : `心跳 ${fmtAgo(d.last_tick)}`);
    guard("特别的日子", () => renderSpecialDays(d.special_days, d.daily_vibe, d.identity, d.dream));

    const hint = d.hint || "";
    let blameText = "";
    let doubtText = "";
    guard("责怪行", () => { blameText = blameInfo(d); });
    guard("怀疑行", () => { doubtText = doubtInfo(d); });
    $("tendencyRow").hidden = !hint;
    $("tendencyText").textContent = hint;
    $("blameLine").hidden = !blameText;
    $("blameText").textContent = blameText;
    if ($("doubtLine")) {
      $("doubtLine").hidden = !doubtText;
      $("doubtText").textContent = doubtText;
    }
    $("tendency").hidden = !hint && !blameText && !doubtText;

    const personaKey = MULTI_PERSONA
      ? String((d.persona && d.persona.id) || SELECTED_PERSONA_ID || "")
      : "__single__";
    const isPersonaSwitch = LAST_RENDERED_PERSONA_KEY !== "" && LAST_RENDERED_PERSONA_KEY !== personaKey;
    if (isPersonaSwitch) {
      // 自动刷新也可能因目录变化回到默认人格。
      PERSONA_REV++;
      hideGroupTip();
      groupButton.hidden = true;
    }
    LAST_RENDERED_PERSONA_KEY = personaKey;
    LAST_RENDER_DATA = d;
    const diffInfo = FX
      ? FX.diffSnapshot(personaKey, collectNumericSnapshot(d))
      : { samePersona: false, prevValues: {}, deltas: {} };

    const drives = { ...d.drives, _cn: d.drives_cn || {}, _max: d.display_max || {} };
    guard("雷达", () => drawRadar(drives, d, isPersonaSwitch));
    guard("图例", () => renderRadarLegend(d));
    guard("此刻", () => renderVitals(d, diffInfo));
    guard("隐藏的欲", () => renderDesire(d, diffInfo));
    guard("主动偏好", () => renderActivePreferences(d, isPersonaSwitch));
    guard("念头", () => {
      renderThoughts(d.thoughts || [], d.recent_rewards || [],
        d.settle_cooldown_left, d.last_let_go);
    });
    guard("小约定", () => renderPromises(d.promises || [], d.promises_enabled));
    guard("念头与约定状态", () => syncThoughtsCardState(d));
    guard("主动说话", () => renderProactive(d));
    // recent 全是单边（历史遗留）时，改用 AstrBot 的真实对话历史
    const recent = Array.isArray(d.recent) ? d.recent : [];
    const history = Array.isArray(d.history) ? d.history : [];
    const hasBot = recent.some((m) => m.r === "bot");
    guard("最近说过的话", () => {
      if (hasBot || !history.length) {
        renderRecent(recent.slice(-12), false);
      } else {
        renderRecent(history.slice(-12), true);
      }
    });
    guard("最近的变化", () => renderEvents(d.recent_events || []));
    guard("心境报到簿", () => renderInject(d.inject_state || {}, isPersonaSwitch));

    $("grid").hidden = false;
    $("errorCard").hidden = true;
    LAST_LOAD_TS = Date.now();
    guard("氛围动效", () => {
      if (FX) FX.applyHeartAndAtmosphere(d);
    });
  }

  // 在等候新人格的数据时，先撤下旧心愿，保留普通念头和小约定。
  function clearPreferenceWishes() {
    const data = LAST_RENDER_DATA;
    if (!data || !Array.isArray(data.thoughts)) return;
    const thoughts = data.thoughts.filter(t => t.kind !== "preference");
    if (thoughts.length === data.thoughts.length) return;
    LAST_RENDER_DATA = { ...data, thoughts };
    renderThoughts(thoughts, data.recent_rewards || [], data.settle_cooldown_left, data.last_let_go);
    syncThoughtsCardState(LAST_RENDER_DATA);
  }

  function fail(msg) {
    PERSONA_REV++;
    hideGroupTip();
    groupButton.hidden = true;
    clearPreferenceWishes();
    renderActivePreferences(null);
    renderInject(null, true);
    $("errorText").textContent = msg;
    $("errorCard").hidden = false;
    $("grid").hidden = true;
  }

  async function fetchState(personaId) {
    const pid = String(personaId || "").trim();
    if (pid) {
      if (typeof VIEW.apiPost === "function") {
        try {
          const res = await VIEW.apiPost(API_STATE, { persona_id: pid });
          if (!res || res.ok !== false) return res;
          const errMsg = String(res.error || "");
          if (!/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
            return res;
          }
        } catch (e) {
          const errMsg = String((e && e.message) || e || "");
          if (!/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
            throw e;
          }
        }
      }
      if (typeof VIEW.apiGet === "function") {
        try {
          const res = await VIEW.apiGet(`${API_STATE}?persona_id=${encodeURIComponent(pid)}`);
          if (!res || res.ok !== false) return res;
          const errMsg = String(res.error || "");
          if (!/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
            return res;
          }
        } catch (e) {
          const errMsg = String((e && e.message) || e || "");
          if (!/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
            throw e;
          }
        }
        return await VIEW.apiGet(API_STATE);
      }
    }
    if (typeof VIEW.apiGet === "function") {
      return await VIEW.apiGet(API_STATE);
    }
    if (typeof VIEW.apiPost === "function") {
      return await VIEW.apiPost(API_STATE, {});
    }
    throw new Error("当前页面桥接对象不支持请求状态接口");
  }

  async function load(opts) {
    const seq = ++LOAD_SEQ;
    STATE_LOADING = true;
    const requestedId = SELECTED_PERSONA_ID;
    const uiPrefsSeqAtStart = { ...UI_PREFS_KEY_SEQ };
    const switching = !!(opts && opts.switching);
    if (switching) {
      PERSONA_REV++;
      hideGroupTip();
      groupButton.hidden = true;
      clearPreferenceWishes();
      renderActivePreferences(null);
      renderInject(null, true);
    }
    const pickerWrap = $("personaSelectWrap");
    if (switching && pickerWrap) pickerWrap.setAttribute("aria-busy", "true");
    try {
      let data;
      if (!VIEW) VIEW = await waitForBridge();
      if (seq !== LOAD_SEQ) return;

      if (VIEW && (typeof VIEW.apiGet === "function" || typeof VIEW.apiPost === "function")) {
        syncTheme(VIEW);
        data = await fetchState(requestedId);
      } else if (typeof window.__FISH_HEART_DEMO__ === "object") {
        data = window.__FISH_HEART_DEMO__; // 本地预览
      } else {
        throw new Error(
          "等不到 AstrBot 的页面桥接脚本（/api/plugin/page/bridge-sdk.js）。\n" +
          "通常是 AstrBot 版本不支持插件页面，或这个页面被直接打开、没有经过面板。",
        );
      }
      if (seq !== LOAD_SEQ) return;
      if (data && data.ok === false) {
        throw new Error(data.error || "读取状态失败");
      }
      const payload = data && data.data ? data.data : data;
      if (!payload || !payload.drives) throw new Error("返回数据里没有驱动数值");
      if (payload.multi_persona) {
        const currentId = String(payload.persona?.id || "").trim();
        const ids = new Set((Array.isArray(payload.personas) ? payload.personas : [])
          .map(item => String(item?.id || "").trim()));
        // 旧桥接可能忽略参数，返回目录中的另一个人格。只有目标确实离开目录时才接受默认回退。
        if (!currentId || (requestedId && currentId !== requestedId
            && (ids.has(requestedId) || !ids.has(currentId)))) {
          throw new Error("未能读取所选人格的状态，请重试或重新选择人格。");
        }
      }
      render(payload, { uiPrefsSeqAtStart });
    } catch (e) {
      if (seq !== LOAD_SEQ) return;
      const msg = String(e && e.message ? e.message : e);
      if (msg.includes("未找到该路由") || /not found/i.test(msg)) {
        fail(
          "插件还没有注册页面接口。\n" +
          "请在插件管理里重载「鱼的心」——接口是在插件加载时注册的，只刷新页面不会生效。",
        );
        return;
      }
      fail(msg);
    } finally {
      if (seq === LOAD_SEQ) {
        STATE_LOADING = false;
        if (pickerWrap) pickerWrap.removeAttribute("aria-busy");
      }
    }
  }

  function toast(msg) {
    const el = $("toast");
    const text = String(msg || "");
    el.textContent = text;
    el.hidden = false;
    requestAnimationFrame(() => el.classList.add("show"));
    clearTimeout(toast._t);
    toast._t = setTimeout(() => {
      el.classList.remove("show");
      setTimeout(() => { el.hidden = true; }, 320);
    }, text.length > 22 ? 3200 : 2200);
  }

  function personaReady() {
    return !$("grid").hidden && $("personaSelectWrap")?.getAttribute("aria-busy") !== "true"
      && (!MULTI_PERSONA || activePersonaIdForApi() === String(CURRENT_PERSONA?.id || "").trim());
  }

  async function tick() {
    if (!personaReady()) return;
    const revision = PERSONA_REV;
    const tickPersonaId = activePersonaIdForApi();
    const current = () => revision === PERSONA_REV && personaReady() && tickPersonaId === activePersonaIdForApi();
    const btn = $("btnTick");
    btn.disabled = true;
    if (FX) FX.triggerHeartPulse();
    try {
      if (!VIEW) VIEW = await waitForBridge();
      if (!current()) return;
      if (!VIEW || typeof VIEW.apiPost !== "function") throw new Error("当前环境不支持调用");
      const tickBody = tickPersonaId ? { persona_id: tickPersonaId } : {};
      const res = await VIEW.apiPost(API_TICK, tickBody);
      if (!current()) return;
      if (res && res.ok === false) {
        throw new Error(res.error || "心跳失败");
      }
      const rdata = (res && res.data && typeof res.data === "object")
        ? res.data
        : (res && typeof res === "object" ? res : {});
      if ((rdata.multi_persona || rdata.persona?.id) && String(rdata.persona?.id || "").trim() !== tickPersonaId) {
        throw new Error("心跳返回的人格与当前选择不一致，请刷新面板。");
      }
      const sent = !!(res && (res.just_sent || rdata.just_sent));
      const uninitializedSkip = !!(res && (res.uninitialized_skip || rdata.uninitialized_skip));
      const dormantSkipProactive = !!(res && (res.dormant_skip_proactive || rdata.dormant_skip_proactive));
      const cfg = rdata.config || {};
      const tickLimit = Number(cfg.daily_limit ?? 1);
      const tickCount = Number(rdata.proactive_count || 0);
      if (rdata.identity) {
        applyIdentity(rdata.identity);
      }
      const p = P();
      if (uninitializedSkip) {
        toast("还没和这位人格聊过天，等聊过第一句再跳心跳吧");
      } else if (dormantSkipProactive) {
        toast("当前为休眠人格，这次只跳了心跳（不会向其他会话主动发消息）");
      } else if (sent) {
        toast(`${p}刚开口了，去看看消息`);
      } else if (rdata.enabled === false) {
        toast("总开关已关闭，这次只跳了心跳");
      } else if (cfg.proactive_enabled === false) {
        toast("主动说话已关闭，这次只跳了心跳");
      } else if (Number(cfg.daily_limit ?? 1) <= 0) {
        toast("每日主动次数为 0，这次只跳了心跳");
      } else if (tickLimit > 0 && tickCount >= tickLimit) {
        toast("今天的主动次数已经用完了，这次只跳了心跳");
      } else if (rdata.sleep?.asleep) {
        toast(`${p}睡着了，这次只跳了心跳`);
      } else if (rdata.sleep?.chat_delayed) {
        toast(`${p}过了入睡点还在陪聊天，这次只跳了心跳`);
      } else if (cfg.stay_up_blocked) {
        toast(`${p}已过入睡点（未开启熬夜主动），这次只跳了心跳`);
      } else if (rdata.mode === "shut") {
        toast(`${p}在回避，主动说话被冻结，这次只跳了心跳`);
      } else if (
        cfg.schedule_mode === "fixed_window"
        && cfg.fixed_window_valid
        && cfg.in_fixed_window === false
      ) {
        toast(`当前不在固定主动时段（${cfg.window_start || "18:00"}-${cfg.window_end || "22:00"}）内，这次只跳了心跳`);
      } else {
        toast("这次没开口（概率/冷却/目标会话格式，详情看日志）");
      }
      await load();
    } catch (e) {
      if (current()) toast(`操作失败：${e.message || e}`);
    } finally {
      btn.disabled = false;
    }
  }

  /* ---------------- 自定义壁纸 ---------------- */

  const WP_CACHE = new Map();
  let WP_SEQ = 0;
  let WP_META = null;
  let WP_COMMITTED = { dataUrl: "", posY: WP_DEFAULT_POS_Y, isDefault: true, rev: "" };
  const WP_EDITOR = {
    open: false,
    scope: "global",
    pendingDataUrl: "",
    pendingPosY: WP_CUSTOM_DEFAULT_POS_Y,
    pendingMetaText: "",
    slotDataUrl: "",
    slotHasSaved: false,
    saving: false,
    slotSeq: 0,
  };

  function clampPosY(v, fallback = WP_CUSTOM_DEFAULT_POS_Y) {
    const n = Number(v);
    if (!Number.isFinite(n)) return Math.max(0, Math.min(100, Math.round(fallback)));
    return Math.max(0, Math.min(100, Math.round(n)));
  }

  function wpCacheGet(rev) {
    if (!rev || !WP_CACHE.has(rev)) return "";
    const val = WP_CACHE.get(rev);
    WP_CACHE.delete(rev);
    WP_CACHE.set(rev, val);
    return val;
  }

  function wpCacheSet(rev, dataUrl) {
    if (!rev || !dataUrl) return;
    if (WP_CACHE.has(rev)) WP_CACHE.delete(rev);
    WP_CACHE.set(rev, dataUrl);
    while (WP_CACHE.size > WP_CACHE_MAX) {
      const oldest = WP_CACHE.keys().next().value;
      WP_CACHE.delete(oldest);
    }
  }

  function activePersonaIdForApi() {
    if (!MULTI_PERSONA) return "";
    return String(SELECTED_PERSONA_ID || (CURRENT_PERSONA && CURRENT_PERSONA.id) || "").trim();
  }

  function activePersonaLabel() {
    if (CURRENT_PERSONA && (CURRENT_PERSONA.name || CURRENT_PERSONA.id)) {
      return String(CURRENT_PERSONA.name || CURRENT_PERSONA.id);
    }
    return activePersonaIdForApi() || "默认人格";
  }

  function applyWallpaperVisual(dataUrl, posY, isDefault) {
    const root = document.documentElement;
    const safeUrl = (typeof dataUrl === "string" && /^data:image\/(?:jpeg|png|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(dataUrl))
      ? dataUrl
      : "";
    if (safeUrl && !isDefault) {
      const py = clampPosY(posY, WP_CUSTOM_DEFAULT_POS_Y);
      root.style.setProperty("--bg-image", `url("${safeUrl}")`);
      root.style.setProperty("--hero-pos-y", `${py}%`);
      root.style.setProperty("--bg-pos-y", `${py}%`);
    } else {
      const py = clampPosY(posY, WP_DEFAULT_POS_Y);
      root.style.setProperty("--bg-image", 'url("./bg.jpg")');
      root.style.setProperty("--hero-pos-y", `${py}%`);
      root.style.setProperty("--bg-pos-y", "72%");
    }
  }

  async function requestWallpaperApi(body, fallbackQuery) {
    if (!VIEW) VIEW = await waitForBridge();
    if (!VIEW) throw new Error("当前环境不支持壁纸接口");
    const isRead = !body || !body.action || body.action === "get";
    if (typeof VIEW.apiPost === "function") {
      try {
        const res = await VIEW.apiPost(API_WALLPAPER, body || {});
        if (!res || res.ok !== false) return res;
        const errMsg = String(res.error || "");
        if (!isRead || !/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
          return res;
        }
      } catch (e) {
        const errMsg = String((e && e.message) || e || "");
        if (!isRead || !/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
          throw e;
        }
      }
    }
    if (isRead && typeof VIEW.apiGet === "function") {
      const qs = fallbackQuery ? `?${fallbackQuery}` : "";
      return await VIEW.apiGet(`${API_WALLPAPER}${qs}`);
    }
    throw new Error("当前页面桥接对象不支持壁纸接口");
  }

  function unwrapWallpaperData(res) {
    if (res && res.data && typeof res.data === "object") return res.data;
    if (res && typeof res === "object" && ("scope" in res || "rev" in res || "data_url" in res || "has_global" in res || "has_persona" in res)) {
      return res;
    }
    return {};
  }

  async function fetchWallpaperSlot(personaId, scope) {
    const pid = String(personaId || "").trim();
    const sc = String(scope || "auto").trim();
    const params = [];
    if (pid) params.push(`persona_id=${encodeURIComponent(pid)}`);
    if (sc && sc !== "auto") params.push(`scope=${encodeURIComponent(sc)}`);
    const res = await requestWallpaperApi(
      { action: "get", persona_id: pid, scope: sc },
      params.join("&"),
    );
    if (res && res.ok === false) {
      throw new Error(res.error || "读取壁纸失败");
    }
    return unwrapWallpaperData(res);
  }

  async function syncWallpaperFromMeta(meta) {
    if (!meta || typeof meta !== "object") return;
    const seq = ++WP_SEQ;
    WP_META = meta;
    const rev = String(meta.rev || "").trim();
    const posY = clampPosY(meta.pos_y, meta.scope === "default" ? WP_DEFAULT_POS_Y : WP_CUSTOM_DEFAULT_POS_Y);

    if (!rev || meta.scope === "default") {
      WP_COMMITTED = { dataUrl: "", posY: Number(meta.default_pos_y ?? WP_DEFAULT_POS_Y), isDefault: true, rev: "" };
      if (!WP_EDITOR.open) applyWallpaperVisual("", WP_COMMITTED.posY, true);
      return;
    }

    const cached = wpCacheGet(rev);
    if (cached) {
      WP_COMMITTED = { dataUrl: cached, posY, isDefault: false, rev };
      if (!WP_EDITOR.open) applyWallpaperVisual(cached, posY, false);
      return;
    }

    try {
      const data = await fetchWallpaperSlot(activePersonaIdForApi(), "auto");
      if (seq !== WP_SEQ) return;
      const gotRev = String(data.rev || rev).trim();
      const gotUrl = String(data.data_url || "");
      const gotPos = clampPosY(data.pos_y, posY);
      if (gotUrl && gotRev) {
        wpCacheSet(gotRev, gotUrl);
        WP_META = data;
        WP_COMMITTED = { dataUrl: gotUrl, posY: gotPos, isDefault: false, rev: gotRev };
        if (!WP_EDITOR.open) applyWallpaperVisual(gotUrl, gotPos, false);
      } else {
        WP_COMMITTED = { dataUrl: "", posY: Number(data.default_pos_y ?? WP_DEFAULT_POS_Y), isDefault: true, rev: "" };
        if (!WP_EDITOR.open) applyWallpaperVisual("", WP_COMMITTED.posY, true);
      }
    } catch (_) {
      // 拉取壁纸失败时安静回退默认图，避免残留上一个人格的旧壁纸且不阻塞主面板
      if (seq !== WP_SEQ) return;
      WP_COMMITTED = {
        dataUrl: "",
        posY: Number(meta.default_pos_y ?? WP_DEFAULT_POS_Y),
        isDefault: true,
        rev: "",
      };
      if (!WP_EDITOR.open) applyWallpaperVisual("", WP_COMMITTED.posY, true);
    }
  }

  function isGifBytes(bytes) {
    return bytes.length >= 6
      && bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46
      && bytes[3] === 0x38 && (bytes[4] === 0x37 || bytes[4] === 0x39) && bytes[5] === 0x61;
  }

  function isAnimatedWebpBytes(bytes) {
    if (bytes.length < 21) return false;
    if (
      bytes[0] !== 0x52 || bytes[1] !== 0x49 || bytes[2] !== 0x46 || bytes[3] !== 0x46
      || bytes[8] !== 0x57 || bytes[9] !== 0x45 || bytes[10] !== 0x42 || bytes[11] !== 0x50
    ) {
      return false;
    }
    // RFC 9649: VP8X 扩展头第 20 字节 bit 1 (0x02) 为 ANIM 标志位（不受 ICCP/EXIF 长度影响）
    if (
      bytes[12] === 0x56 && bytes[13] === 0x50 && bytes[14] === 0x38 && bytes[15] === 0x58
      && (bytes[20] & 0x02) !== 0
    ) {
      return true;
    }
    // 兜底按 RIFF 块长度步进扫描 ANIM 块（最多 64 块）
    let off = 12;
    for (let n = 0; n < 64 && off + 8 <= bytes.length; n++) {
      if (
        bytes[off] === 0x41 && bytes[off + 1] === 0x4e
        && bytes[off + 2] === 0x49 && bytes[off + 3] === 0x4d
      ) {
        return true;
      }
      const chunkSize = (
        bytes[off + 4]
        | (bytes[off + 5] << 8)
        | (bytes[off + 6] << 16)
        | (bytes[off + 7] << 24)
      ) >>> 0;
      const step = 8 + chunkSize + (chunkSize & 1);
      if (step < 8 || off + step > bytes.length) break;
      off += step;
    }
    return false;
  }

  function normalizeImageDataUrl(rawUrl, fallbackMime) {
    const s = String(rawUrl || "").trim();
    if (/^data:image\/(?:jpeg|png|webp|gif);base64,[A-Za-z0-9+/=]+$/i.test(s)) {
      return s;
    }
    const comma = s.indexOf(",");
    if (comma < 0 || !fallbackMime) return s;
    const b64 = s.slice(comma + 1).replace(/\s+/g, "");
    return b64 ? `data:${fallbackMime};base64,${b64}` : s;
  }

  function estimateDataUrlBytes(dataUrl) {
    const idx = dataUrl.indexOf(",");
    if (idx < 0) return 0;
    const b64 = dataUrl.slice(idx + 1);
    const pad = b64.endsWith("==") ? 2 : (b64.endsWith("=") ? 1 : 0);
    return Math.max(0, Math.floor((b64.length * 3) / 4) - pad);
  }

  function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ""));
      reader.onerror = () => reject(new Error("读取本地图片失败"));
      reader.readAsDataURL(file);
    });
  }

  function loadImageFromFile(file) {
    return new Promise((resolve, reject) => {
      const objUrl = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(objUrl);
        resolve(img);
      };
      img.onerror = () => {
        URL.revokeObjectURL(objUrl);
        reject(new Error("图片无法解码，请换一张 JPG / PNG / WebP / GIF"));
      };
      img.src = objUrl;
    });
  }

  function fmtKB(bytes) {
    if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
    return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }

  async function prepareWallpaperFile(file) {
    if (!file) throw new Error("未选择文件");
    const maxBytes = Number((WP_META && WP_META.max_bytes) || WP_MAX_BYTES);
    const name = String(file.name || "");
    const type = String(file.type || "").toLowerCase();
    const extOk = /\.(?:jpe?g|png|webp|gif)$/i.test(name);
    const mimeOk = /^image\/(?:jpeg|png|webp|gif)$/.test(type);
    if (!mimeOk && !extOk) {
      throw new Error("不支持的文件格式，请选择 JPG、PNG、WebP 或 GIF 图片");
    }

    const buf = await file.arrayBuffer();
    const bytes = new Uint8Array(buf);
    const isGif = isGifBytes(bytes);
    const isAnimWebp = isAnimatedWebpBytes(bytes);

    if (isGif || isAnimWebp) {
      if (bytes.length > maxBytes) {
        throw new Error(`动图体积超过 ${fmtKB(maxBytes)} 上限（当前 ${fmtKB(bytes.length)}），请先压缩后再试`);
      }
      const rawAnimUrl = await readFileAsDataUrl(file);
      const dataUrl = normalizeImageDataUrl(rawAnimUrl, isGif ? "image/gif" : "image/webp");
      return {
        dataUrl,
        summary: `${name || "动图"} · 保留动效 · ${fmtKB(bytes.length)}`,
      };
    }

    const img = await loadImageFromFile(file);
    const w = img.naturalWidth || img.width || 0;
    const h = img.naturalHeight || img.height || 0;
    if (!w || !h) throw new Error("图片尺寸异常，请重新选择");

    // 本身分辨率和体积已足够小：保留原图画质，避免二次有损压缩
    if (Math.max(w, h) <= WP_MAX_EDGE && bytes.length <= 350 * 1024) {
      const rawUrl = await readFileAsDataUrl(file);
      if (/^data:image\/(?:jpeg|png|webp);base64,/i.test(rawUrl)) {
        return {
          dataUrl: rawUrl,
          summary: `${name || "图片"} · ${w}×${h} · ${fmtKB(bytes.length)}`,
        };
      }
    }

    const scale = Math.max(w, h) > WP_MAX_EDGE ? (WP_MAX_EDGE / Math.max(w, h)) : 1;
    const tw = Math.max(1, Math.round(w * scale));
    const th = Math.max(1, Math.round(h * scale));
    const canvas = document.createElement("canvas");
    canvas.width = tw;
    canvas.height = th;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("浏览器画布不可用");
    ctx.drawImage(img, 0, 0, tw, th);

    let outUrl = "";
    let fmtLabel = "WebP";
    const qualities = [0.86, 0.76, 0.66];
    for (const q of qualities) {
      let cand = canvas.toDataURL("image/webp", q);
      if (!cand.startsWith("data:image/webp")) {
        cand = canvas.toDataURL("image/jpeg", Math.min(0.9, q + 0.02));
        fmtLabel = "JPEG";
      } else {
        fmtLabel = "WebP";
      }
      outUrl = cand;
      if (estimateDataUrlBytes(outUrl) <= maxBytes - 64 * 1024) break;
    }
    const finalSize = estimateDataUrlBytes(outUrl);
    if (!outUrl || finalSize > maxBytes) {
      throw new Error(`压缩后图片仍超过 ${fmtKB(maxBytes)} 上限，请换一张分辨率更低的图片`);
    }
    return {
      dataUrl: outUrl,
      summary: `${name || "图片"} · ${tw}×${th} · ${fmtKB(finalSize)} (${fmtLabel})`,
    };
  }

  function updateWallpaperEditorUI() {
    const scopeRow = $("wpScopeRow");
    const btnPersona = $("wpScopePersona");
    const btnGlobal = $("wpScopeGlobal");
    const statusText = $("wpStatusText");
    const dropTitle = $("wpDropTitle");
    const dropMeta = $("wpDropMeta");
    const posRow = $("wpPosRow");
    const posRange = $("wpPosRange");
    const posVal = $("wpPosVal");
    const btnReset = $("wpReset");
    const btnSave = $("wpSave");
    const btnClose = $("wpClose");
    const btnCancel = $("wpCancel");

    const multiOn = !!MULTI_PERSONA;
    if (scopeRow) scopeRow.hidden = !multiOn;
    const pName = activePersonaLabel();
    if (btnPersona) {
      btnPersona.textContent = `当前人格：${pName}`;
      btnPersona.classList.toggle("active", WP_EDITOR.scope === "persona");
      btnPersona.disabled = WP_EDITOR.saving;
    }
    if (btnGlobal) {
      btnGlobal.textContent = "全局默认";
      btnGlobal.classList.toggle("active", WP_EDITOR.scope === "global");
      btnGlobal.disabled = WP_EDITOR.saving;
    }

    const meta = WP_META || {};
    if (statusText) {
      if (multiOn && WP_EDITOR.scope === "persona") {
        statusText.textContent = meta.has_persona
          ? `「${pName}」已设置专属壁纸；修改仅影响这位人格。`
          : (meta.has_global
            ? `「${pName}」尚未设置专属壁纸，当前沿用全局壁纸；上传后将单独覆盖。`
            : `「${pName}」尚未设置专属壁纸，当前显示内置默认图。`);
      } else {
        statusText.textContent = meta.has_global
          ? (multiOn
            ? "已设置全局默认壁纸（未单独设壁纸的人格都会沿用它）。"
            : "当前正在使用全局自定义壁纸，可直接拖动构图或换新图。")
          : "当前使用内置默认壁纸；上传图片后顶部横幅与整页柔焦底图会同步替换。";
      }
    }

    if (dropTitle && dropMeta) {
      if (WP_EDITOR.pendingDataUrl) {
        dropTitle.textContent = "已选好新壁纸（点击或拖入可更换）";
        dropMeta.textContent = WP_EDITOR.pendingMetaText || "拖动下方构图滑块后点击保存生效";
      } else {
        dropTitle.textContent = "点击选择图片，或把图片拖到这里";
        dropMeta.textContent = "支持 JPG / PNG / WebP / GIF；静态图自动高清缩放，GIF 保留动效（≤ 4 MB）";
      }
    }

    const canAdjust = !!(WP_EDITOR.pendingDataUrl || WP_EDITOR.slotHasSaved);
    const py = clampPosY(WP_EDITOR.pendingPosY, WP_CUSTOM_DEFAULT_POS_Y);
    if (posRange) {
      posRange.value = String(py);
      posRange.disabled = !canAdjust || WP_EDITOR.saving;
    }
    if (posVal) posVal.textContent = `${py}%`;
    if (posRow) posRow.classList.toggle("disabled", !canAdjust);

    if (btnReset) {
      btnReset.textContent = (multiOn && WP_EDITOR.scope === "persona") ? "清除专属壁纸" : "恢复默认壁纸";
      btnReset.disabled = !WP_EDITOR.slotHasSaved || WP_EDITOR.saving;
    }
    if (btnSave) {
      btnSave.textContent = WP_EDITOR.saving ? "保存中…" : "保存壁纸";
      btnSave.disabled = !canAdjust || WP_EDITOR.saving;
    }
    if (btnClose) btnClose.disabled = WP_EDITOR.saving;
    if (btnCancel) btnCancel.disabled = WP_EDITOR.saving;
  }

  function applyEditorLivePreview() {
    if (WP_EDITOR.pendingDataUrl) {
      applyWallpaperVisual(WP_EDITOR.pendingDataUrl, WP_EDITOR.pendingPosY, false);
    } else if (WP_EDITOR.slotHasSaved && WP_EDITOR.slotDataUrl) {
      applyWallpaperVisual(WP_EDITOR.slotDataUrl, WP_EDITOR.pendingPosY, false);
    } else {
      applyWallpaperVisual(WP_COMMITTED.dataUrl, WP_COMMITTED.posY, WP_COMMITTED.isDefault);
    }
  }

  async function loadEditorSlot(scope) {
    const seq = ++WP_EDITOR.slotSeq;
    WP_EDITOR.scope = scope;
    WP_EDITOR.pendingDataUrl = "";
    WP_EDITOR.pendingMetaText = "";
    const meta = WP_META || {};
    const hasSaved = scope === "persona" ? !!meta.has_persona : !!meta.has_global;
    const savedRev = scope === "persona" ? String(meta.persona_rev || "") : String(meta.global_rev || "");
    const savedPos = scope === "persona" ? meta.persona_pos_y : meta.global_pos_y;

    WP_EDITOR.slotHasSaved = hasSaved;
    WP_EDITOR.pendingPosY = hasSaved
      ? clampPosY(savedPos, WP_CUSTOM_DEFAULT_POS_Y)
      : WP_CUSTOM_DEFAULT_POS_Y;
    WP_EDITOR.slotDataUrl = hasSaved ? wpCacheGet(savedRev) : "";

    updateWallpaperEditorUI();
    applyEditorLivePreview();

    if (hasSaved && !WP_EDITOR.slotDataUrl) {
      try {
        const data = await fetchWallpaperSlot(activePersonaIdForApi(), scope);
        if (seq !== WP_EDITOR.slotSeq || !WP_EDITOR.open) return;
        const gotUrl = String(data.data_url || "");
        const gotRev = scope === "persona" ? String(data.persona_rev || savedRev) : String(data.global_rev || savedRev);
        if (gotUrl) {
          if (gotRev) wpCacheSet(gotRev, gotUrl);
          WP_EDITOR.slotDataUrl = gotUrl;
          WP_EDITOR.slotHasSaved = true;
          updateWallpaperEditorUI();
          applyEditorLivePreview();
        }
      } catch (_) {
        // 静默忽略读取失败
      }
    }
  }

  function openWallpaperEditor() {
    if (!personaReady()) return;
    const modal = $("wpModal");
    const backdrop = $("wpBackdrop");
    const btn = $("btnWallpaper");
    if (!modal || !backdrop) return;
    if (WP_EDITOR.open) {
      closeWallpaperEditor(true);
      return;
    }
    if (ID_EDITOR.saving) return;
    if (ID_EDITOR.open) closeIdentityEditor(true);
    WP_EDITOR.open = true;
    modal.hidden = false;
    backdrop.hidden = false;
    if (btn) btn.setAttribute("aria-expanded", "true");
    const initScope = MULTI_PERSONA ? "persona" : "global";
    loadEditorSlot(initScope);
  }

  function closeWallpaperEditor(restoreCommitted, force = false) {
    if (WP_EDITOR.saving && !force) return;
    const modal = $("wpModal");
    const backdrop = $("wpBackdrop");
    const btn = $("btnWallpaper");
    const fileInput = $("wpFileInput");
    WP_EDITOR.open = false;
    WP_EDITOR.slotSeq++;
    WP_EDITOR.pendingDataUrl = "";
    WP_EDITOR.pendingMetaText = "";
    if (fileInput) fileInput.value = "";
    if (modal) modal.hidden = true;
    if (backdrop) backdrop.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
    if (restoreCommitted) {
      applyWallpaperVisual(WP_COMMITTED.dataUrl, WP_COMMITTED.posY, WP_COMMITTED.isDefault);
    }
  }

  async function handleWallpaperFileSelect(file) {
    if (!file || WP_EDITOR.saving || !WP_EDITOR.open) return;
    const seqAtStart = WP_EDITOR.slotSeq;
    const scopeAtStart = WP_EDITOR.scope;
    try {
      const prepared = await prepareWallpaperFile(file);
      if (
        !WP_EDITOR.open
        || WP_EDITOR.saving
        || WP_EDITOR.slotSeq !== seqAtStart
        || WP_EDITOR.scope !== scopeAtStart
      ) {
        return;
      }
      WP_EDITOR.pendingDataUrl = prepared.dataUrl;
      WP_EDITOR.pendingMetaText = prepared.summary;
      if (!WP_EDITOR.slotHasSaved) {
        WP_EDITOR.pendingPosY = WP_CUSTOM_DEFAULT_POS_Y;
      }
      updateWallpaperEditorUI();
      applyEditorLivePreview();
    } catch (e) {
      if (WP_EDITOR.open && WP_EDITOR.slotSeq === seqAtStart) {
        toast(String((e && e.message) || e || "图片处理失败"));
      }
    }
  }

  async function saveWallpaper() {
    if (WP_EDITOR.saving) return;
    if (!WP_EDITOR.pendingDataUrl && !WP_EDITOR.slotHasSaved) {
      toast("请先选择一张图片");
      return;
    }
    WP_EDITOR.saving = true;
    updateWallpaperEditorUI();
    const reqMulti = !!MULTI_PERSONA;
    const scope = reqMulti ? WP_EDITOR.scope : "global";
    const reqPid = activePersonaIdForApi();
    const reqLabel = activePersonaLabel();
    const reqLoadSeq = LOAD_SEQ;
    const pendingImg = WP_EDITOR.pendingDataUrl;
    try {
      const body = {
        action: "set",
        scope,
        persona_id: reqPid,
        pos_y: clampPosY(WP_EDITOR.pendingPosY, WP_CUSTOM_DEFAULT_POS_Y),
      };
      if (pendingImg) {
        body.image_data = pendingImg;
      }
      const res = await requestWallpaperApi(body);
      if (res && res.ok === false) {
        throw new Error(res.error || "保存壁纸失败");
      }
      const data = unwrapWallpaperData(res);
      const slotRev = scope === "persona" ? String(data.persona_rev || "") : String(data.global_rev || "");
      const savedOk = scope === "persona"
        ? Boolean((data.has_persona && data.persona_rev) || (!reqMulti && data.has_global && data.global_rev))
        : Boolean(data.has_global && data.global_rev);
      if (!savedOk) {
        throw new Error("服务端未收到壁纸数据（请确认插件已更新并重载后重试）");
      }
      if (pendingImg && slotRev) {
        wpCacheSet(slotRev, pendingImg);
      }
      const effRev = String(data.rev || "").trim();
      const effUrl = String(data.data_url || "") || wpCacheGet(effRev);
      if (effRev && effUrl) {
        wpCacheSet(effRev, effUrl);
      }
      const stillSameView = (
        !!MULTI_PERSONA === reqMulti
        && activePersonaIdForApi() === reqPid
        && LOAD_SEQ === reqLoadSeq
      );
      if (stillSameView) {
        ++WP_SEQ;
        const effPos = clampPosY(data.pos_y, WP_CUSTOM_DEFAULT_POS_Y);
        if (effRev && effUrl) {
          WP_COMMITTED = { dataUrl: effUrl, posY: effPos, isDefault: false, rev: effRev };
        } else {
          WP_COMMITTED = { dataUrl: "", posY: Number(data.default_pos_y ?? WP_DEFAULT_POS_Y), isDefault: true, rev: "" };
        }
        WP_META = data;
        closeWallpaperEditor(false, true);
        applyWallpaperVisual(WP_COMMITTED.dataUrl, WP_COMMITTED.posY, WP_COMMITTED.isDefault);
      } else if (WP_EDITOR.open) {
        closeWallpaperEditor(true, true);
      }
      if (reqMulti && scope === "global" && data.has_persona) {
        toast("已保存全局默认壁纸（当前人格有专属壁纸，优先显示专属壁纸）");
      } else if (reqMulti && scope === "persona") {
        toast(`已保存「${reqLabel}」专属壁纸`);
      } else {
        toast("已保存自定义壁纸");
      }
    } catch (e) {
      toast(`保存失败：${(e && e.message) || e}`);
    } finally {
      WP_EDITOR.saving = false;
      if (WP_EDITOR.open) updateWallpaperEditorUI();
    }
  }

  async function resetWallpaper() {
    if (WP_EDITOR.saving || !WP_EDITOR.slotHasSaved) return;
    WP_EDITOR.saving = true;
    updateWallpaperEditorUI();
    const reqMulti = !!MULTI_PERSONA;
    const scope = reqMulti ? WP_EDITOR.scope : "global";
    const reqPid = activePersonaIdForApi();
    const reqLabel = activePersonaLabel();
    const reqLoadSeq = LOAD_SEQ;
    try {
      const res = await requestWallpaperApi({ action: "reset", scope, persona_id: reqPid });
      if (res && res.ok === false) {
        throw new Error(res.error || "恢复默认壁纸失败");
      }
      const data = unwrapWallpaperData(res);
      const effRev = String(data.rev || "").trim();
      const effUrl = String(data.data_url || "") || wpCacheGet(effRev);
      if (effRev && effUrl && data.scope !== "default") {
        wpCacheSet(effRev, effUrl);
      }
      const stillSameView = (
        !!MULTI_PERSONA === reqMulti
        && activePersonaIdForApi() === reqPid
        && LOAD_SEQ === reqLoadSeq
      );
      if (stillSameView) {
        ++WP_SEQ;
        WP_META = data;
        if (effRev && effUrl && data.scope !== "default") {
          WP_COMMITTED = { dataUrl: effUrl, posY: clampPosY(data.pos_y, WP_CUSTOM_DEFAULT_POS_Y), isDefault: false, rev: effRev };
        } else {
          WP_COMMITTED = { dataUrl: "", posY: Number(data.default_pos_y ?? WP_DEFAULT_POS_Y), isDefault: true, rev: "" };
        }
        closeWallpaperEditor(false, true);
        applyWallpaperVisual(WP_COMMITTED.dataUrl, WP_COMMITTED.posY, WP_COMMITTED.isDefault);
      } else if (WP_EDITOR.open) {
        closeWallpaperEditor(true, true);
      }
      if (reqMulti && scope === "persona") {
        toast(data.has_global ? `已清除「${reqLabel}」专属壁纸，回退为全局壁纸` : `已清除「${reqLabel}」专属壁纸，恢复默认图`);
      } else if (reqMulti && scope === "global" && data.has_persona) {
        toast("已清除全局默认壁纸（当前人格仍使用专属壁纸）");
      } else {
        toast("已恢复内置默认壁纸");
      }
    } catch (e) {
      toast(`操作失败：${(e && e.message) || e}`);
    } finally {
      WP_EDITOR.saving = false;
      if (WP_EDITOR.open) updateWallpaperEditorUI();
    }
  }

  /* ---------------- 性别设定弹窗（按人格 / 单心） ---------------- */

  const ID_EDITOR = {
    open: false,
    saving: false,
    fishGender: "female",
    ownerGender: "male",
    origFishGender: "female",
    origOwnerGender: "male",
    targetMulti: false,
    targetPid: "",
    targetLabel: "",
  };

  const GENDER_SRC_CN = {
    persona_config: "按人格设置",
    wildcard: "通用兜底",
    global: "全局默认",
    override: "按人格设置",
  };

  function unwrapIdentityData(res) {
    if (res && res.data && typeof res.data === "object") return res.data;
    if (res && typeof res === "object" && "identity" in res) return res;
    return {};
  }

  async function requestIdentityApi(body) {
    if (!VIEW) VIEW = await waitForBridge();
    if (!VIEW) throw new Error("当前环境不支持性别设定接口");
    const isRead = !body || !body.action || body.action === "get";
    if (typeof VIEW.apiPost === "function") {
      try {
        const res = await VIEW.apiPost(API_IDENTITY, body || {});
        if (!res || res.ok !== false) return res;
        const errMsg = String(res.error || "");
        if (!isRead || !/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
          return res;
        }
      } catch (e) {
        const errMsg = String((e && e.message) || e || "");
        if (!isRead || !/method not allowed|405|未找到该路由|not found/i.test(errMsg)) {
          throw e;
        }
      }
    }
    if (isRead && typeof VIEW.apiGet === "function") {
      const pid = body && body.persona_id ? `?persona_id=${encodeURIComponent(body.persona_id)}` : "";
      return await VIEW.apiGet(`${API_IDENTITY}${pid}`);
    }
    throw new Error("当前页面桥接对象不支持性别设定接口");
  }

  function updateIdentityEditorUI() {
    const titleEl = $("idTitle");
    const subEl = $("idSub");
    const fishSrcEl = $("idFishSrc");
    const ownerSrcEl = $("idOwnerSrc");
    const resetEl = $("idReset");
    const saveEl = $("idSave");
    const cancelEl = $("idCancel");
    const closeEl = $("idClose");
    const isMulti = ID_EDITOR.open ? ID_EDITOR.targetMulti : !!MULTI_PERSONA;
    const pLabel = (ID_EDITOR.open && ID_EDITOR.targetLabel) ? ID_EDITOR.targetLabel : activePersonaLabel();
    if (titleEl) {
      titleEl.textContent = isMulti ? `性别设定 · ${pLabel}` : "性别设定";
    }
    if (subEl) {
      subEl.textContent = isMulti
        ? `仅作用于当前查看的人格「${pLabel}」，保存后同步至配置页「按人格分别设置性别」（优先于上方默认性别）。`
        : "单心模式：修改后同步至配置页「鱼的默认性别 / 鱼主的默认性别」，随时可点「恢复默认」还原为女/男。";
    }
    if (fishSrcEl) {
      const src = IDENTITY.fish_gender_source || "global";
      fishSrcEl.textContent = !isMulti
        ? (src === "global" ? "配置页" : "配置页兜底")
        : (GENDER_SRC_CN[src] || "全局默认");
      fishSrcEl.dataset.src = (!isMulti && src === "persona_config") ? "wildcard" : src;
    }
    if (ownerSrcEl) {
      const src = IDENTITY.owner_gender_source || "global";
      ownerSrcEl.textContent = !isMulti
        ? (src === "global" ? "配置页" : "配置页兜底")
        : (GENDER_SRC_CN[src] || "全局默认");
      ownerSrcEl.dataset.src = (!isMulti && src === "persona_config") ? "wildcard" : src;
    }
    document.querySelectorAll("#idModal .id-opt-btn").forEach((btn) => {
      const role = btn.dataset.role;
      const val = btn.dataset.val;
      const cur = role === "fish" ? ID_EDITOR.fishGender : ID_EDITOR.ownerGender;
      const on = val === cur;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-checked", on ? "true" : "false");
      btn.disabled = ID_EDITOR.saving;
    });
    if (resetEl) {
      resetEl.disabled = ID_EDITOR.saving || !IDENTITY.has_gender_override;
    }
    if (saveEl) {
      saveEl.disabled = ID_EDITOR.saving;
      saveEl.textContent = ID_EDITOR.saving ? "保存中…" : "保存设定";
    }
    if (cancelEl) cancelEl.disabled = ID_EDITOR.saving;
    if (closeEl) closeEl.disabled = ID_EDITOR.saving;
  }

  function openIdentityEditor() {
    if (!personaReady() || ID_EDITOR.saving || WP_EDITOR.saving) return;
    if (WP_EDITOR.open) closeWallpaperEditor(true);
    ID_EDITOR.open = true;
    ID_EDITOR.fishGender = IDENTITY.fish_gender || "female";
    ID_EDITOR.ownerGender = IDENTITY.owner_gender || "male";
    ID_EDITOR.origFishGender = ID_EDITOR.fishGender;
    ID_EDITOR.origOwnerGender = ID_EDITOR.ownerGender;
    ID_EDITOR.targetMulti = !!MULTI_PERSONA;
    ID_EDITOR.targetPid = activePersonaIdForApi();
    ID_EDITOR.targetLabel = activePersonaLabel();
    updateIdentityEditorUI();
    const bd = $("idBackdrop");
    const md = $("idModal");
    if (bd) bd.hidden = false;
    if (md) md.hidden = false;
  }

  function closeIdentityEditor(force = false) {
    if (ID_EDITOR.saving && !force) return;
    ID_EDITOR.open = false;
    const bd = $("idBackdrop");
    const md = $("idModal");
    if (bd) bd.hidden = true;
    if (md) md.hidden = true;
  }

  async function saveIdentity() {
    if (ID_EDITOR.saving) return;
    const fishChanged = ID_EDITOR.fishGender !== ID_EDITOR.origFishGender;
    const ownerChanged = ID_EDITOR.ownerGender !== ID_EDITOR.origOwnerGender;
    if (!fishChanged && !ownerChanged) {
      closeIdentityEditor(true);
      return;
    }
    ID_EDITOR.saving = true;
    updateIdentityEditorUI();
    const reqMulti = ID_EDITOR.targetMulti;
    const reqPid = ID_EDITOR.targetPid;
    const reqLabel = ID_EDITOR.targetLabel || activePersonaLabel();
    try {
      const body = { action: "set", persona_id: reqPid };
      if (fishChanged) body.fish_gender = ID_EDITOR.fishGender;
      if (ownerChanged) body.owner_gender = ID_EDITOR.ownerGender;
      const res = await requestIdentityApi(body);
      if (res && res.ok === false) {
        throw new Error(res.error || "保存性别设定失败");
      }
      const data = unwrapIdentityData(res);
      if (!data.identity || typeof data.identity !== "object") {
        throw new Error("服务端未返回性别设定结果（请确认插件已更新并重载后重试）");
      }
      const stillSameView = (
        !!MULTI_PERSONA === reqMulti
        && activePersonaIdForApi() === reqPid
      );
      if (stillSameView) {
        applyIdentity(data.identity);
        closeIdentityEditor(true);
        await load();
      } else if (ID_EDITOR.open) {
        closeIdentityEditor(true);
      }
      const savedMulti = typeof data.multi_persona === "boolean" ? data.multi_persona : reqMulti;
      if (savedMulti) {
        if (data.identity.has_gender_override) {
          toast(`已保存「${reqLabel}」并同步至配置页「按人格分别设置性别」`);
        } else if (data.config_saved !== false) {
          toast(`「${reqLabel}」已与默认性别一致，已从「按人格分别设置性别」清除冗余条目`);
        } else {
          toast(`「${reqLabel}」当前已与默认性别一致，无需写入「按人格分别设置性别」`);
        }
      } else {
        toast("已保存并同步至配置页「鱼的默认性别 / 鱼主的默认性别」");
      }
    } catch (e) {
      toast(`保存失败：${(e && e.message) || e}`);
    } finally {
      ID_EDITOR.saving = false;
      if (ID_EDITOR.open) updateIdentityEditorUI();
    }
  }

  async function resetIdentity() {
    if (ID_EDITOR.saving || !IDENTITY.has_gender_override) return;
    ID_EDITOR.saving = true;
    updateIdentityEditorUI();
    const reqMulti = ID_EDITOR.targetMulti;
    const reqPid = ID_EDITOR.targetPid;
    const reqLabel = ID_EDITOR.targetLabel || activePersonaLabel();
    try {
      const res = await requestIdentityApi({
        action: "reset",
        persona_id: reqPid,
        field: "both",
      });
      if (res && res.ok === false) {
        throw new Error(res.error || "恢复默认性别失败");
      }
      const data = unwrapIdentityData(res);
      if (!data.identity || typeof data.identity !== "object") {
        throw new Error("服务端未返回性别设定结果（请确认插件已更新并重载后重试）");
      }
      const stillSameView = (
        !!MULTI_PERSONA === reqMulti
        && activePersonaIdForApi() === reqPid
      );
      if (stillSameView) {
        applyIdentity(data.identity);
        closeIdentityEditor(true);
        await load();
      } else if (ID_EDITOR.open) {
        closeIdentityEditor(true);
      }
      const savedMulti = typeof data.multi_persona === "boolean" ? data.multi_persona : reqMulti;
      toast(
        savedMulti
          ? `已恢复「${reqLabel}」为默认性别（已同步清理「按人格分别设置性别」）`
          : "已恢复默认性别配置（女 / 男）",
      );
    } catch (e) {
      toast(`操作失败：${(e && e.message) || e}`);
    } finally {
      ID_EDITOR.saving = false;
      if (ID_EDITOR.open) updateIdentityEditorUI();
    }
  }

  /* ---------------- 事件绑定 ---------------- */

  $("btnRefresh").addEventListener("click", () => load());
  $("btnRetry").addEventListener("click", () => load());
  $("btnTick").addEventListener("click", tick);
  const personaSelectEl = $("personaSelect");
  if (personaSelectEl) {
    personaSelectEl.addEventListener("change", () => {
      if (WP_EDITOR.saving || ID_EDITOR.saving) {
        personaSelectEl.value = activePersonaIdForApi();
        toast(WP_EDITOR.saving ? "壁纸保存中，请稍候再切换人格" : "性别设定保存中，请稍候再切换人格");
        return;
      }
      if (WP_EDITOR.open) closeWallpaperEditor(true);
      if (ID_EDITOR.open) closeIdentityEditor(true);
      SELECTED_PERSONA_ID = String(personaSelectEl.value || "").trim();
      writeSavedPersonaId(SELECTED_PERSONA_ID);
      const pl = $("promiseList");
      if (pl) pl.scrollTop = 0;
      load({ switching: true });
    });
  }

  const idCloseEl = $("idClose");
  if (idCloseEl) idCloseEl.addEventListener("click", () => closeIdentityEditor(false));
  const idCancelEl = $("idCancel");
  if (idCancelEl) idCancelEl.addEventListener("click", () => closeIdentityEditor(false));
  const idBackdropEl = $("idBackdrop");
  if (idBackdropEl) idBackdropEl.addEventListener("click", () => closeIdentityEditor(false));
  const idSaveEl = $("idSave");
  if (idSaveEl) idSaveEl.addEventListener("click", saveIdentity);
  const idResetEl = $("idReset");
  if (idResetEl) idResetEl.addEventListener("click", resetIdentity);
  document.querySelectorAll("#idModal .id-opt-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (ID_EDITOR.saving) return;
      if (btn.dataset.role === "fish") {
        ID_EDITOR.fishGender = String(btn.dataset.val || "female");
      } else if (btn.dataset.role === "owner") {
        ID_EDITOR.ownerGender = String(btn.dataset.val || "male");
      }
      updateIdentityEditorUI();
    });
  });

  const btnWallpaperEl = $("btnWallpaper");
  if (btnWallpaperEl) btnWallpaperEl.addEventListener("click", openWallpaperEditor);
  const wpCloseEl = $("wpClose");
  if (wpCloseEl) wpCloseEl.addEventListener("click", () => closeWallpaperEditor(true));
  const wpCancelEl = $("wpCancel");
  if (wpCancelEl) wpCancelEl.addEventListener("click", () => closeWallpaperEditor(true));
  const wpBackdropEl = $("wpBackdrop");
  if (wpBackdropEl) wpBackdropEl.addEventListener("click", () => closeWallpaperEditor(true));
  const wpScopePersonaEl = $("wpScopePersona");
  if (wpScopePersonaEl) {
    wpScopePersonaEl.addEventListener("click", () => {
      if (!WP_EDITOR.saving && WP_EDITOR.scope !== "persona") loadEditorSlot("persona");
    });
  }
  const wpScopeGlobalEl = $("wpScopeGlobal");
  if (wpScopeGlobalEl) {
    wpScopeGlobalEl.addEventListener("click", () => {
      if (!WP_EDITOR.saving && WP_EDITOR.scope !== "global") loadEditorSlot("global");
    });
  }
  const wpDropEl = $("wpDropzone");
  const wpFileEl = $("wpFileInput");
  if (wpDropEl && wpFileEl) {
    wpDropEl.addEventListener("click", (e) => {
      if (WP_EDITOR.saving || e.target === wpFileEl) return;
      wpFileEl.click();
    });
    wpDropEl.addEventListener("keydown", (e) => {
      if (WP_EDITOR.saving) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        wpFileEl.click();
      }
    });
    wpFileEl.addEventListener("change", () => {
      const f = wpFileEl.files && wpFileEl.files[0];
      if (f) handleWallpaperFileSelect(f);
      wpFileEl.value = "";
    });
    wpDropEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (!WP_EDITOR.saving) wpDropEl.classList.add("dragover");
    });
    wpDropEl.addEventListener("dragleave", () => wpDropEl.classList.remove("dragover"));
    wpDropEl.addEventListener("drop", (e) => {
      e.preventDefault();
      wpDropEl.classList.remove("dragover");
      if (WP_EDITOR.saving) return;
      const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (f) handleWallpaperFileSelect(f);
    });
  }
  const wpPosRangeEl = $("wpPosRange");
  if (wpPosRangeEl) {
    wpPosRangeEl.addEventListener("input", () => {
      WP_EDITOR.pendingPosY = clampPosY(wpPosRangeEl.value, WP_CUSTOM_DEFAULT_POS_Y);
      const pv = $("wpPosVal");
      if (pv) pv.textContent = `${WP_EDITOR.pendingPosY}%`;
      applyEditorLivePreview();
    });
  }
  const wpSaveEl = $("wpSave");
  if (wpSaveEl) wpSaveEl.addEventListener("click", saveWallpaper);
  const wpResetEl = $("wpReset");
  if (wpResetEl) wpResetEl.addEventListener("click", resetWallpaper);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (WP_EDITOR.open) closeWallpaperEditor(true);
      if (ID_EDITOR.open) closeIdentityEditor(false);
    }
  });

  // 面板显示偏好（主题 / 卡片风格 / 动效）：后端 ui_prefs.json + localStorage 双写，
  // 解决 AstrBot 受限 iframe 下 localStorage 无法持久化、刷新即重置的问题
  const UI_PREFS_KEY_SEQ = { theme_pref: 0, card_style: 0, fx_level: 0 };
  const UI_PREFS_SYNC_FAILED = { theme_pref: false, card_style: false, fx_level: false };
  let UI_PREFS_PENDING = {};
  let UI_PREFS_INFLIGHT_KEYS = {};
  let UI_PREFS_SAVING = false;

  function queueUiPrefsSave(patch) {
    if (!patch || typeof patch !== "object") return;
    let changed = false;
    for (const [k, v] of Object.entries(patch)) {
      if (!(k in UI_PREFS_KEY_SEQ)) continue;
      UI_PREFS_KEY_SEQ[k] += 1;
      UI_PREFS_PENDING[k] = v;
      changed = true;
    }
    if (changed && !UI_PREFS_SAVING) flushUiPrefsSave();
  }

  async function flushUiPrefsSave() {
    if (UI_PREFS_SAVING) return;
    const keys = Object.keys(UI_PREFS_PENDING);
    if (!keys.length) return;
    const batch = UI_PREFS_PENDING;
    UI_PREFS_PENDING = {};
    UI_PREFS_INFLIGHT_KEYS = {};
    keys.forEach((k) => { UI_PREFS_INFLIGHT_KEYS[k] = true; });
    UI_PREFS_SAVING = true;
    try {
      if (!VIEW) VIEW = await waitForBridge();
      if (!VIEW || typeof VIEW.apiPost !== "function") {
        keys.forEach((k) => { UI_PREFS_SYNC_FAILED[k] = true; });
        return;
      }
      const res = await VIEW.apiPost(API_UI_PREFS, { action: "set", ...batch });
      const failed = !!(res && res.ok === false);
      keys.forEach((k) => { UI_PREFS_SYNC_FAILED[k] = failed; });
    } catch (_) {
      keys.forEach((k) => { UI_PREFS_SYNC_FAILED[k] = true; });
    } finally {
      UI_PREFS_SAVING = false;
      UI_PREFS_INFLIGHT_KEYS = {};
      if (Object.keys(UI_PREFS_PENDING).length) {
        flushUiPrefsSave();
      }
    }
  }

  function canSyncUiPrefKey(key, seqSnap) {
    if (!(key in UI_PREFS_KEY_SEQ)) return false;
    if (UI_PREFS_SYNC_FAILED[key]) return false;
    if (UI_PREFS_INFLIGHT_KEYS[key] || Object.prototype.hasOwnProperty.call(UI_PREFS_PENDING, key)) {
      return false;
    }
    if (seqSnap && seqSnap[key] !== UI_PREFS_KEY_SEQ[key]) return false;
    return true;
  }

  function syncUiPrefsFromServer(prefs, seqSnap) {
    if (!prefs || typeof prefs !== "object") return;
    if (
      canSyncUiPrefKey("card_style", seqSnap)
      && typeof prefs.card_style === "string"
      && CARD_STYLES.includes(prefs.card_style)
      && prefs.card_style !== CARD_STYLE
    ) {
      applyCardStyle(prefs.card_style, true, false);
    }
    if (
      canSyncUiPrefKey("theme_pref", seqSnap)
      && typeof prefs.theme_pref === "string"
      && THEME_PREFS.includes(prefs.theme_pref)
      && prefs.theme_pref !== THEME_PREF
    ) {
      applyThemePref(prefs.theme_pref, true, false);
    }
    if (
      FX
      && canSyncUiPrefKey("fx_level", seqSnap)
      && typeof prefs.fx_level === "string"
      && prefs.fx_level
      && prefs.fx_level !== FX.getLevel()
    ) {
      FX.setLevel(prefs.fx_level, true);
    }
  }

  const THEME_STORAGE_KEY = "fish_heart.theme_pref";
  const THEME_PREFS = ["auto", "light", "dark"];
  const THEME_LABEL = { auto: "跟随", light: "亮色", dark: "暗色" };
  let HOST_IS_DARK = null;
  let INITIAL_DOM_THEME = document.documentElement.getAttribute("data-theme") || "";
  let THEME_PREF = (() => {
    try {
      const saved = String(window.localStorage.getItem(THEME_STORAGE_KEY) || "").trim();
      if (THEME_PREFS.includes(saved)) return saved;
    } catch (_) {
      // 忽略受限 iframe 下的 localStorage 访问异常
    }
    return "auto";
  })();

  function resolveThemeName(pref) {
    if (pref === "light" || pref === "dark") return pref;
    if (typeof HOST_IS_DARK === "boolean") return HOST_IS_DARK ? "dark" : "light";
    if (INITIAL_DOM_THEME === "light" || INITIAL_DOM_THEME === "dark") return INITIAL_DOM_THEME;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }

  function nextThemePref(curPref) {
    const autoEff = resolveThemeName("auto");
    const opposite = autoEff === "light" ? "dark" : "light";
    if (curPref === "auto") return opposite;
    if (curPref === opposite) return autoEff;
    return "auto";
  }

  function themeTitleFor(pref) {
    const nxt = nextThemePref(pref);
    const curDesc = pref === "auto"
      ? "跟随面板明暗"
      : (pref === "light" ? "固定亮色" : "固定暗色");
    const nxtDesc = nxt === "auto"
      ? "恢复跟随面板"
      : (nxt === "light" ? "切换为亮色" : "切换为暗色");
    return `主题：${curDesc}（点击${nxtDesc}）`;
  }

  function applyThemePref(pref, persist = false, persistServer = false) {
    const nextPref = THEME_PREFS.includes(pref) ? pref : "auto";
    THEME_PREF = nextPref;
    if (persist) {
      try {
        window.localStorage.setItem(THEME_STORAGE_KEY, nextPref);
      } catch (_) {
        // 忽略受限环境写入失败
      }
    }
    if (persistServer) {
      queueUiPrefsSave({ theme_pref: nextPref });
    }
    const effective = resolveThemeName(nextPref);
    const prevEffective = document.documentElement.getAttribute("data-theme") || "";
    document.documentElement.setAttribute("data-theme", effective);

    const btn = $("btnTheme");
    const lbl = $("themeBtnLabel");
    if (btn) {
      btn.dataset.themePref = nextPref;
      btn.title = themeTitleFor(nextPref);
    }
    if (lbl) lbl.textContent = `主题·${THEME_LABEL[nextPref] || "跟随"}`;

    if (prevEffective !== effective) {
      if (FX) FX.onThemeChange();
      if (LAST_RENDER_DATA) {
        const drives = {
          ...LAST_RENDER_DATA.drives,
          _cn: LAST_RENDER_DATA.drives_cn || {},
          _max: LAST_RENDER_DATA.display_max || {},
        };
        guard("主题同步", () => {
          drawRadar(drives, LAST_RENDER_DATA, false);
          renderRadarLegend(LAST_RENDER_DATA);
          renderVitals(LAST_RENDER_DATA, { samePersona: false, prevValues: {}, deltas: {} });
        });
      }
    }
    return effective;
  }

  let themed = false;
  function syncTheme(view) {
    if (themed || !view || typeof view.onContext !== "function") return;
    themed = true;
    view.onContext((ctx) => {
      if (ctx && typeof ctx.isDark === "boolean") {
        HOST_IS_DARK = ctx.isDark;
        applyThemePref(THEME_PREF, false);
      }
    });
  }

  // 初始化主题按钮与兜底主题（在面板里会被 onContext 同步，手动锁定亮/暗时不被覆盖）
  applyThemePref(THEME_PREF, false);
  const btnTheme = $("btnTheme");
  if (btnTheme) {
    btnTheme.addEventListener("click", () => {
      const next = nextThemePref(THEME_PREF);
      const eff = applyThemePref(next, true, true);
      const desc = next === "auto"
        ? `已恢复跟随面板（当前为${eff === "light" ? "亮色" : "暗色"}）`
        : (next === "light" ? "已切换为亮色主题" : "已切换为暗色主题");
      toast(`主题·${THEME_LABEL[next]}：${desc}`);
    });
  }
  try {
    const mqLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)");
    if (mqLight && typeof mqLight.addEventListener === "function") {
      mqLight.addEventListener("change", () => {
        INITIAL_DOM_THEME = "";
        if (HOST_IS_DARK === null) applyThemePref(THEME_PREF, false);
      });
    }
  } catch (_) {
    // 忽略旧环境媒体查询监听异常
  }

  // 卡片风格切换：典藏鎏金（默认） / 简约玻璃（原版原味），纯前端 localStorage 记忆
  const CARD_STYLE_STORAGE_KEY = "fish_heart.card_style";
  const CARD_STYLES = ["gilt", "clean"];
  const CARD_STYLE_LABEL = { gilt: "典藏", clean: "简约" };
  let CARD_STYLE = (() => {
    try {
      const saved = String(window.localStorage.getItem(CARD_STYLE_STORAGE_KEY) || "").trim();
      if (CARD_STYLES.includes(saved)) return saved;
    } catch (_) {
      // 忽略受限 iframe 下的 localStorage 访问异常
    }
    return "gilt";
  })();

  function svgEl(tag, attrs) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (attrs) {
      Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
    }
    return el;
  }

  function makeCornerSvg(isHero) {
    const svg = svgEl("svg", { viewBox: "0 0 28 28", "aria-hidden": "true" });
    svg.appendChild(svgEl("path", {
      d: isHero
        ? "M 2.5 20 L 2.5 9.5 Q 2.5 2.5 9.5 2.5 L 20 2.5"
        : "M 2.5 22.5 L 2.5 9.5 Q 2.5 2.5 9.5 2.5 L 22.5 2.5",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": isHero ? "1" : "1.12",
      "stroke-linecap": "round",
    }));
    svg.appendChild(svgEl("path", {
      d: "M 6.4 15.2 L 6.4 10.4 Q 6.4 6.4 10.4 6.4 L 15.2 6.4",
      fill: "none",
      stroke: "currentColor",
      "stroke-width": "0.75",
      "stroke-linecap": "round",
      opacity: isHero ? "0.48" : "0.62",
    }));
    svg.appendChild(svgEl("path", {
      d: "M 7.5 4.7 L 8.25 6.75 L 10.3 7.5 L 8.25 8.25 L 7.5 10.3 L 6.75 8.25 L 4.7 7.5 L 6.75 6.75 Z",
      fill: "currentColor",
      opacity: isHero ? "0.78" : "0.9",
    }));
    if (!isHero) {
      svg.appendChild(svgEl("circle", { cx: "18.8", cy: "2.5", r: "0.9", fill: "currentColor", opacity: "0.72" }));
      svg.appendChild(svgEl("circle", { cx: "2.5", cy: "18.8", r: "0.9", fill: "currentColor", opacity: "0.72" }));
    }
    return svg;
  }

  function makeWatermarkSvg(kind) {
    const isShort = kind === "last";
    const vb = kind === "preferences"
      ? "0 0 180 96"
      : (kind === "desire" || kind === "desire-sage"
        ? "0 0 140 120"
        : (isShort ? "0 0 120 72" : "0 0 120 120"));
    const svg = svgEl("svg", {
      class: `deco-wm${kind === "desire" ? " deco-wm-rose" : ""}${kind === "desire-sage" ? " deco-wm-sage" : ""}`,
      viewBox: vb,
      "aria-hidden": "true",
    });
    const addPath = (d, extra) => svg.appendChild(svgEl("path", {
      d, fill: "none", stroke: "currentColor", "stroke-width": "1.05",
      "stroke-linecap": "round", "stroke-linejoin": "round", ...(extra || {}),
    }));
    const addCircle = (cx, cy, r, extra) => svg.appendChild(svgEl("circle", {
      cx, cy, r, fill: "none", stroke: "currentColor", "stroke-width": "0.95", ...(extra || {}),
    }));
    const addStar = (cx, cy, s, op = "0.78") => svg.appendChild(svgEl("path", {
      d: `M ${cx} ${cy - s} L ${cx + s * 0.28} ${cy - s * 0.28} L ${cx + s} ${cy} L ${cx + s * 0.28} ${cy + s * 0.28} L ${cx} ${cy + s} L ${cx - s * 0.28} ${cy + s * 0.28} L ${cx - s} ${cy} L ${cx - s * 0.28} ${cy - s * 0.28} Z`,
      fill: "currentColor",
      opacity: op,
    }));

    if (kind === "radar") {
      addCircle(68, 68, 42, { opacity: "0.8" });
      addCircle(68, 68, 31, { "stroke-dasharray": "3 4", opacity: "0.72" });
      addCircle(68, 68, 17, { opacity: "0.68" });
      addPath("M 68 18 V 114 M 18 68 H 114", { "stroke-width": "0.8", opacity: "0.52" });
      addPath("M 36 36 L 100 100 M 100 36 L 36 100", { "stroke-width": "0.7", opacity: "0.35" });
      addPath("M 28 84 A 46 28 -24 0 1 108 52", { "stroke-width": "0.85", opacity: "0.65" });
      addStar(68, 68, 5.5, "0.85");
      addStar(96, 36, 3.2, "0.72");
    } else if (kind === "vitals") {
      addPath("M 26 98 A 56 56 0 0 1 112 36", { "stroke-width": "0.85", opacity: "0.55" });
      addPath("M 42 108 A 42 42 0 0 1 112 56", { "stroke-width": "0.75", "stroke-dasharray": "3 4", opacity: "0.5" });
      addPath("M 16 74 H 38 L 46 60 L 54 88 L 63 44 L 72 78 L 79 68 H 108", { "stroke-width": "1.2", opacity: "0.9" });
      addPath("M 84 44 C 84 39 78 37 75 41 C 72 37 66 39 66 44 C 66 50 75 55 75 55 C 75 55 84 50 84 44 Z", { "stroke-width": "0.95", opacity: "0.72" });
      addStar(94, 34, 3.4, "0.75");
    } else if (kind === "thoughts") {
      addPath("M 34 96 C 46 72 64 46 96 22 C 92 42 82 64 62 80 C 52 88 42 93 34 96 Z", { "stroke-width": "1.05", opacity: "0.85" });
      addPath("M 26 104 C 44 82 64 56 96 22", { "stroke-width": "1.1", opacity: "0.9" });
      addPath("M 56 64 L 68 62 M 66 52 L 78 50 M 46 76 L 58 74", { "stroke-width": "0.75", opacity: "0.58" });
      addPath("M 46 38 A 11 11 0 1 0 58 50 A 8.5 8.5 0 1 1 46 38 Z", { "stroke-width": "0.9", opacity: "0.68" });
      addStar(36, 46, 3.8, "0.76");
      addStar(86, 84, 3, "0.64");
    } else if (kind === "proactive") {
      const g = svgEl("g", { transform: "rotate(-9 64 68)" });
      g.appendChild(svgEl("rect", {
        x: "28", y: "44", width: "70", height: "48", rx: "6",
        fill: "none", stroke: "currentColor", "stroke-width": "1.05", opacity: "0.84",
      }));
      g.appendChild(svgEl("path", {
        d: "M 30 47 L 63 72 L 96 47 M 30 90 L 53 71 M 96 90 L 73 71",
        fill: "none", stroke: "currentColor", "stroke-width": "0.9", "stroke-linecap": "round", opacity: "0.72",
      }));
      g.appendChild(svgEl("circle", {
        cx: "63", cy: "71", r: "7.5",
        fill: "none", stroke: "currentColor", "stroke-width": "1", opacity: "0.9",
      }));
      svg.appendChild(g);
      addPath("M 24 38 A 26 26 0 0 1 46 24", { "stroke-width": "0.85", opacity: "0.56" });
      addPath("M 18 31 A 36 36 0 0 1 50 15", { "stroke-width": "0.75", "stroke-dasharray": "3 4", opacity: "0.46" });
      addStar(63, 70, 3.2, "0.85");
      addStar(96, 30, 3.6, "0.72");
    } else if (kind === "recent") {
      addPath("M 96 106 C 84 82 78 62 56 44 C 44 34 34 26 24 22", { "stroke-width": "1.05", opacity: "0.82" });
      addPath("M 82 82 C 92 76 98 68 100 60 C 90 62 82 70 82 82 Z", { "stroke-width": "0.9", opacity: "0.68" });
      addPath("M 74 68 C 62 70 52 76 46 84 C 58 84 68 78 74 68 Z", { "stroke-width": "0.9", opacity: "0.64" });
      addPath("M 60 50 C 70 44 76 36 78 28 C 68 30 60 38 60 50 Z", { "stroke-width": "0.9", opacity: "0.64" });
      addPath("M 48 40 C 36 42 28 48 24 56 C 34 55 44 48 48 40 Z", { "stroke-width": "0.9", opacity: "0.6" });
      addPath("M 42 94 A 18 14 0 1 1 70 98 L 76 106 L 64 102", { "stroke-width": "0.85", "stroke-dasharray": "3 3", opacity: "0.52" });
      addStar(32, 30, 3.2, "0.75");
      addStar(98, 44, 2.8, "0.65");
    } else if (kind === "inject") {
      addPath("M 42 26 H 90 M 42 102 H 90", { "stroke-width": "1.2", opacity: "0.85" });
      addPath("M 48 26 C 48 46 66 56 66 64 C 66 72 48 82 48 102", { "stroke-width": "1.05", opacity: "0.85" });
      addPath("M 84 26 C 84 46 66 56 66 64 C 66 72 84 82 84 102", { "stroke-width": "1.05", opacity: "0.85" });
      addPath("M 54 96 Q 66 84 78 96", { "stroke-width": "0.9", opacity: "0.62" });
      addPath("M 24 66 A 44 44 0 0 1 66 20", { "stroke-width": "0.8", "stroke-dasharray": "3 4", opacity: "0.52" });
      addPath("M 108 62 A 44 44 0 0 1 70 108", { "stroke-width": "0.8", opacity: "0.48" });
      addStar(66, 64, 2.8, "0.85");
      addStar(28, 42, 3.2, "0.68");
      addStar(102, 86, 2.8, "0.65");
    } else if (kind === "preferences") {
      addPath("M 18 76 Q 78 24 166 42", { "stroke-width": "1", opacity: "0.72" });
      addPath("M 42 86 Q 102 44 170 60", { "stroke-width": "0.8", "stroke-dasharray": "3 4", opacity: "0.54" });
      addStar(124, 38, 6.2, "0.86");
      addStar(86, 54, 4, "0.72");
      addStar(150, 66, 3.4, "0.68");
      addStar(58, 68, 2.6, "0.56");
    } else if (kind === "desire") {
      // 玫瑰花蕾与荆棘纤蔓（常态与升温/高潮档）
      addPath("M 92 48 C 98 42 104 48 98 56 C 90 64 76 58 78 46 C 80 34 98 30 108 40 C 118 52 110 70 94 74 C 76 78 64 62 68 44", { "stroke-width": "1.1", opacity: "0.88" });
      addPath("M 86 74 C 78 90 62 102 36 110", { "stroke-width": "1.1", opacity: "0.84" });
      addPath("M 74 88 C 62 84 52 86 46 92 C 56 96 66 94 74 88 Z", { "stroke-width": "0.9", opacity: "0.72" });
      addPath("M 80 82 C 92 84 102 90 106 98 C 94 98 84 92 80 82 Z", { "stroke-width": "0.9", opacity: "0.68" });
      addPath("M 64 96 L 60 91 M 52 103 L 55 108", { "stroke-width": "0.9", opacity: "0.68" });
      addPath("M 26 94 Q 50 76 62 62", { "stroke-width": "0.8", "stroke-dasharray": "3 4", opacity: "0.48" });
      addStar(44, 58, 3.6, "0.72");
      addStar(118, 28, 3.2, "0.68");
    } else if (kind === "desire-sage") {
      // 冷却期清冷星月水纹（自动替代玫瑰蔓，零粉红残留）
      addPath("M 92 28 A 20 20 0 1 0 112 52 A 15 15 0 1 1 92 28 Z", { "stroke-width": "1.05", opacity: "0.86" });
      addPath("M 34 86 Q 64 78 94 86 T 128 84", { "stroke-width": "0.95", opacity: "0.72" });
      addPath("M 48 98 Q 76 92 106 98", { "stroke-width": "0.8", "stroke-dasharray": "4 4", opacity: "0.56" });
      addStar(62, 42, 4.2, "0.76");
      addStar(44, 60, 2.8, "0.62");
    } else if (kind === "last") {
      addPath("M 18 54 Q 62 18 110 34", { "stroke-width": "0.95", opacity: "0.72" });
      addStar(84, 30, 5.2, "0.84");
      addStar(56, 44, 3.2, "0.66");
    }
    return svg;
  }

  let CARD_ORNAMENTS_MOUNTED = false;
  function mountCardOrnaments() {
    if (CARD_ORNAMENTS_MOUNTED) return;
    CARD_ORNAMENTS_MOUNTED = true;
    const targets = [
      { sel: ".hero", kind: "hero" },
      { sel: ".card-last", kind: "last" },
      { sel: ".card-radar", kind: "radar" },
      { sel: ".card-vitals", kind: "vitals" },
      { sel: ".card-thoughts", kind: "thoughts" },
      { sel: ".card-proactive", kind: "proactive" },
      { sel: ".card-recent", kind: "recent" },
      { sel: ".card-inject", kind: "inject" },
      { sel: ".card-preferences", kind: "preferences" },
      { sel: ".card-desire", kind: "desire" },
    ];
    for (const item of targets) {
      const host = document.querySelector(item.sel);
      if (!host) continue;
      const isHero = item.kind === "hero";
      const wrap = document.createElement("div");
      wrap.className = isHero ? "card-deco hero-deco" : "card-deco";
      wrap.setAttribute("aria-hidden", "true");

      const inner = document.createElement("span");
      inner.className = "deco-inner";
      wrap.appendChild(inner);

      const topGlow = document.createElement("span");
      topGlow.className = "deco-top-glow";
      wrap.appendChild(topGlow);

      for (const pos of ["tl", "tr", "bl", "br"]) {
        const c = document.createElement("span");
        c.className = `deco-corner ${pos}`;
        c.appendChild(makeCornerSvg(isHero));
        wrap.appendChild(c);
      }

      if (!isHero) {
        wrap.appendChild(makeWatermarkSvg(item.kind));
        if (item.kind === "desire") {
          wrap.appendChild(makeWatermarkSvg("desire-sage"));
        }
      }
      host.insertBefore(wrap, host.firstChild);
    }
  }

  function applyCardStyle(style, persist = false, persistServer = false) {
    const next = CARD_STYLES.includes(style) ? style : "gilt";
    CARD_STYLE = next;
    if (persist) {
      try {
        window.localStorage.setItem(CARD_STYLE_STORAGE_KEY, next);
      } catch (_) {
        // 忽略受限环境写入失败
      }
    }
    if (persistServer) {
      queueUiPrefsSave({ card_style: next });
    }
    document.documentElement.setAttribute("data-card-style", next);
    const btn = $("btnCardStyle");
    const lbl = $("cardStyleBtnLabel");
    if (btn) {
      btn.dataset.cardStyle = next;
      btn.setAttribute("aria-pressed", next === "gilt" ? "true" : "false");
      btn.title = next === "gilt"
        ? "卡片风格：典藏鎏金（点击切回简约玻璃）"
        : "卡片风格：简约玻璃（点击切至典藏鎏金）";
    }
    if (lbl) lbl.textContent = `风格·${CARD_STYLE_LABEL[next] || "典藏"}`;
    return next;
  }

  mountCardOrnaments();
  applyCardStyle(CARD_STYLE, false);
  const btnCardStyle = $("btnCardStyle");
  if (btnCardStyle) {
    btnCardStyle.addEventListener("click", () => {
      const next = CARD_STYLE === "gilt" ? "clean" : "gilt";
      applyCardStyle(next, true, true);
      toast(
        next === "gilt"
          ? "风格·典藏：已启用星辰琉璃与鎏金角饰"
          : "风格·简约：已切回纯净原版玻璃卡片"
      );
    });
  }

  if (FX) {
    FX.init();
    if (FX.radar) {
      FX.radar.onHoverChange((dimKey) => syncLegendHover(dimKey));
    }
    FX.onLevelChange((lvl, label) => {
      queueUiPrefsSave({ fx_level: lvl });
      const hint = lvl === "full"
        ? "已开启全部粒子、颤动与活体动效"
        : (lvl === "soft"
          ? "已切至轻柔（去粒子与颤动，保留变色与平滑过渡）"
          : "已切至静态（仅保留语义配色，零动画）");
      toast(`动效·${label}：${hint}`);
    });
  }

  function canAutoRefresh() {
    // 慢请求可能跨过轮询周期。用户仍可主动刷新或再次切换人格。
    return !STATE_LOADING && !document.hidden && !$("grid").hidden && !WP_EDITOR.saving && !WP_EDITOR.open && !ID_EDITOR.saving && !ID_EDITOR.open;
  }

  function stopAutoRefresh() {
    if (AUTO_REFRESH_TIMER) {
      clearInterval(AUTO_REFRESH_TIMER);
      AUTO_REFRESH_TIMER = 0;
    }
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    if (document.hidden) return;
    AUTO_REFRESH_TIMER = setInterval(() => {
      if (canAutoRefresh()) load();
    }, AUTO_REFRESH_MS);
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopAutoRefresh();
    } else {
      if (canAutoRefresh() && Date.now() - LAST_LOAD_TS >= 4000) {
        load();
      }
      startAutoRefresh();
    }
  });

  load();
  startAutoRefresh();
})();
