/* 鱼的心 · WebUI 氛围动效与活体渲染引擎
   纯原生 Canvas + SVG，零外部依赖；通过 window.FishHeartFX 供 app.js 编排 */

(() => {
  "use strict";

  const FX_STORAGE_KEY = "fish_heart.fx_level";
  const FX_LEVELS = ["full", "soft", "off"];
  const FX_LABEL = {
    full: "完整",
    soft: "轻柔",
    off: "静态",
  };
  const FX_TITLE = {
    full: "动效：完整（情绪粒子、语义变色、聚焦颤动与活体雷达；点击切换轻柔）",
    soft: "动效：轻柔（保留语义变色、平滑变形、动态心率与数值过渡，无粒子无颤动；点击切换静态）",
    off: "动效：静态（仅保留语义配色，零动画循环；点击恢复完整）",
  };

  const DRIVE_ORDER = [
    "attachment", "curiosity", "reflection", "duty", "social",
    "fatigue", "intimacy", "stress", "joy",
  ];

  const NEG_DIMS = new Set(["stress", "fatigue", "blame", "doubt"]);
  const SVG_NS = "http://www.w3.org/2000/svg";

  function clamp(v, lo, hi) {
    const n = Number(v);
    if (!Number.isFinite(n)) return lo;
    return Math.max(lo, Math.min(hi, n));
  }

  function isLightTheme() {
    return document.documentElement.getAttribute("data-theme") === "light";
  }

  function isMobileViewport() {
    return window.innerWidth <= 820;
  }

  function prefersReducedMotion() {
    try {
      return !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    } catch (_) {
      return false;
    }
  }

  function readSavedFxLevel() {
    try {
      const raw = String(window.localStorage.getItem(FX_STORAGE_KEY) || "").trim();
      if (FX_LEVELS.includes(raw)) return raw;
    } catch (_) {
      // 忽略受限 iframe 下的 localStorage 访问异常
    }
    return "";
  }

  function writeSavedFxLevel(level) {
    try {
      if (FX_LEVELS.includes(level)) {
        window.localStorage.setItem(FX_STORAGE_KEY, level);
      }
    } catch (_) {
      // 忽略存储异常
    }
  }

  function createSvg(tag, attrs) {
    const el = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const k in attrs) el.setAttribute(k, attrs[k]);
    }
    return el;
  }

  /* ---------------- 语义色彩与状态映射 ---------------- */

  /** 计算单个维度/快变量的语义色与动效标签（低值返回 null，平滑回归主情绪色） */
  function semanticTone(key, shownPct, rawVal, ctx) {
    const pct = clamp(shownPct, 0, 100);
    const val = clamp(rawVal, 0, 100);
    const light = isLightTheme();
    const mode = String((ctx && ctx.mode) || "calm");
    const knot = !!(ctx && ctx.mind_knot);

    if (key === "attachment" || key === "intimacy") {
      if (pct >= 98) {
        return {
          tone: "love-hot",
          color: light ? "#db2777" : "#f472b6",
          soft: light ? "rgba(219, 39, 119, 0.2)" : "rgba(244, 114, 182, 0.24)",
          tremor: false,
          pulse: true,
        };
      }
      if (pct >= 75) {
        return {
          tone: "love",
          color: light ? "#e11d48" : "#fb7185",
          soft: light ? "rgba(225, 29, 72, 0.16)" : "rgba(251, 113, 133, 0.2)",
          tremor: false,
          pulse: false,
        };
      }
      return null;
    }

    if (key === "joy" || key === "__exp") {
      if (pct >= 70) {
        return {
          tone: "joy",
          color: light ? "#d97706" : "#fbbf24",
          soft: light ? "rgba(217, 119, 6, 0.18)" : "rgba(251, 191, 36, 0.22)",
          tremor: false,
          pulse: pct >= 82,
        };
      }
      return null;
    }

    if (key === "stress") {
      if (pct >= 70) {
        return {
          tone: "warn-high",
          color: light ? "#dc2626" : "#ff6b6b",
          soft: light ? "rgba(220, 38, 38, 0.2)" : "rgba(255, 107, 107, 0.24)",
          tremor: true,
          pulse: true,
        };
      }
      if (pct >= 45) {
        return {
          tone: "warn",
          color: light ? "#ea580c" : "#fb923c",
          soft: light ? "rgba(234, 88, 12, 0.16)" : "rgba(251, 146, 60, 0.2)",
          tremor: false,
          pulse: false,
        };
      }
      return null;
    }

    if (key === "fatigue") {
      if (pct >= 75) {
        return {
          tone: "tired",
          color: light ? "#d97706" : "#f59e0b",
          soft: light ? "rgba(217, 119, 6, 0.18)" : "rgba(245, 158, 11, 0.22)",
          tremor: false,
          pulse: false,
        };
      }
      return null;
    }

    if (key === "reflection") {
      if (pct >= 70) {
        return {
          tone: "deep",
          color: light ? "#7c3aed" : "#a78bfa",
          soft: light ? "rgba(124, 58, 237, 0.16)" : "rgba(167, 139, 250, 0.22)",
          tremor: false,
          pulse: false,
        };
      }
      return null;
    }

    if (key === "curiosity" && pct >= 80) {
      return {
        tone: "curious",
        color: light ? "#0284c7" : "#38bdf8",
        soft: light ? "rgba(2, 132, 199, 0.16)" : "rgba(56, 189, 248, 0.22)",
        tremor: false,
        pulse: true,
      };
    }

    if (key === "social" && pct >= 80) {
      return {
        tone: "social",
        color: light ? "#059669" : "#34d399",
        soft: light ? "rgba(5, 150, 105, 0.16)" : "rgba(52, 211, 153, 0.22)",
        tremor: false,
        pulse: false,
      };
    }

    if (key === "duty" && pct >= 80) {
      return {
        tone: "duty",
        color: light ? "#4f46e5" : "#818cf8",
        soft: light ? "rgba(79, 70, 229, 0.16)" : "rgba(129, 140, 248, 0.22)",
        tremor: false,
        pulse: false,
      };
    }

    if (key === "__blame") {
      if (val >= 50 || mode === "angry" || mode === "shut") {
        return {
          tone: "warn-high",
          color: light ? "#dc2626" : "#ff6b6b",
          soft: light ? "rgba(220, 38, 38, 0.22)" : "rgba(255, 107, 107, 0.26)",
          tremor: val >= 30 || mode === "angry",
          pulse: true,
        };
      }
      if (val >= 20 || knot) {
        return {
          tone: "warn",
          color: light ? "#d97706" : "#f6ad55",
          soft: light ? "rgba(217, 119, 6, 0.18)" : "rgba(246, 173, 85, 0.22)",
          tremor: val >= 32,
          pulse: knot,
        };
      }
      return null;
    }

    if (key === "__doubt") {
      if (val >= 55) {
        return {
          tone: "doubt-high",
          color: light ? "#9333ea" : "#c084fc",
          soft: light ? "rgba(147, 51, 234, 0.22)" : "rgba(192, 132, 252, 0.26)",
          tremor: true,
          pulse: true,
        };
      }
      if (val >= 25) {
        return {
          tone: "doubt",
          color: light ? "#7c3aed" : "#a78bfa",
          soft: light ? "rgba(124, 58, 237, 0.18)" : "rgba(167, 139, 250, 0.22)",
          tremor: false,
          pulse: true,
        };
      }
      return null;
    }

    return null;
  }

  /** 计算「隐藏的欲」7 阶色温与颤动档位 */
  function computeDesireVisual(d) {
    if (!d || !d.desire_awakened || !Number.isFinite(Number(d.desire))) {
      return { tier: "low", tremor: "none", particles: "off" };
    }
    const val = clamp(d.desire, 0, 100);
    const cx = (d.desire_climax && typeof d.desire_climax === "object") ? d.desire_climax : {};
    const traits = (d.desire_traits && typeof d.desire_traits === "object") ? d.desire_traits : {};
    const cxActive = !!(cx.enabled && cx.active);
    const phase = String(cx.phase || "");
    const isInstant = !!(cxActive && (cx.instant_mode || cx.pace === "instant"));
    const sway = Math.max(0, Math.min(3, Math.floor(Number(traits.scene_level) || 0)));

    if (d.desire_sage_active || d.desire_bond_full === false) {
      return { tier: "sage", tremor: "none", particles: "off" };
    }
    const asleep = !!(d.sleep && (d.sleep.asleep || d.sleep.catch_up_nap));
    const suppressed = asleep || (String(d.mode || "calm") !== "calm") || (Number(d.doubt_level || 0) >= 2 && !cxActive);
    if (suppressed) {
      return { tier: val >= 40 ? "warming" : "low", tremor: "none", particles: "off" };
    }
    if (isInstant) {
      if (phase === "afterglow") {
        return { tier: "instant-afterglow", tremor: "wave", particles: "instant-soft" };
      }
      return { tier: "instant", tremor: "intense", particles: "instant" };
    }
    if ((cxActive && phase === "edge") || sway >= 3) {
      return { tier: "edge", tremor: "intense", particles: "edge" };
    }
    if (cxActive && (cx.rematch_active || cx.fish_wants_more || phase === "owner_first")) {
      return { tier: "unsatisfied", tremor: "med", particles: "hot" };
    }
    if (cxActive && phase === "afterglow") {
      return { tier: "afterglow", tremor: "wave", particles: "afterglow" };
    }
    if (d.desire_unsatisfied || val >= 75) {
      return { tier: "unsatisfied", tremor: "med", particles: "hot" };
    }
    if ((cxActive && phase === "warming") || sway >= 1 || val >= 40) {
      const tr = (cxActive && phase === "warming") || sway >= 2 ? "soft" : "calm-breath";
      return { tier: "warming", tremor: tr, particles: val >= 52 || cxActive ? "warm" : "low" };
    }
    return { tier: "low", tremor: "calm-breath", particles: "low" };
  }

  /** 计算顶栏心率与色泽状态 */
  function computeHeartState(d) {
    if (!d) return { state: "calm", dur: 2.35, color: "" };
    const light = isLightTheme();
    const asleep = !!(d.sleep && (d.sleep.asleep || d.sleep.catch_up_nap));
    const mode = String(d.mode || "calm");
    const stress = clamp((d.drives && d.drives.stress) || 0, 0, 100);
    const joy = clamp((d.drives && d.drives.joy) || 0, 0, 100);
    const exp = clamp(d.expectation || 0, 0, 100);
    const moodCn = String(d.mood_cn || "");
    const cx = (d.desire_climax && typeof d.desire_climax === "object") ? d.desire_climax : {};
    const cxActive = !!(d.desire_awakened && cx.enabled && cx.active);
    const phase = String(cx.phase || "");
    const isInstant = !!(cxActive && (cx.instant_mode || cx.pace === "instant"));

    if (asleep) {
      return { state: "sleep", dur: 3.8, color: light ? "#3b82f6" : "#93c5fd" };
    }
    const highDoubtSuppressed = Number(d.doubt_level || 0) >= 2 && !cxActive;
    if (mode === "calm" && !d.desire_sage_active && !highDoubtSuppressed) {
      if (isInstant && phase !== "afterglow") {
        return { state: "climax-instant", dur: 0.72, color: light ? "#a21caf" : "#e879f9" };
      }
      if (cxActive && phase === "edge") {
        return { state: "climax-edge", dur: 0.78, color: light ? "#e11d48" : "#fb7185" };
      }
      if (cxActive && (cx.rematch_active || cx.fish_wants_more || phase === "owner_first")) {
        return { state: "desire-hot", dur: 1.15, color: light ? "#e11d48" : "#fb7185" };
      }
      if (cxActive && phase === "afterglow") {
        return { state: "climax-afterglow", dur: 2.05, color: light ? "#db2777" : "#f9a8d4" };
      }
      if (d.desire_unsatisfied || (cxActive && phase === "warming")) {
        return { state: "desire-hot", dur: 1.22, color: light ? "#e11d48" : "#fb7185" };
      }
    }
    if (mode === "angry" || mode === "afraid" || stress >= 75) {
      return { state: "tense", dur: 1.08, color: "" };
    }
    if (mode === "wronged" || mode === "shut") {
      return { state: "low-mood", dur: 2.85, color: "" };
    }
    if (mode === "calm" && (joy >= 70 || exp >= 65 || moodCn === "黏人" || moodCn === "开心" || moodCn === "撒娇")) {
      return { state: "happy", dur: 1.68, color: "" };
    }
    return { state: "calm", dur: 2.35, color: "" };
  }

  /** 计算全页背景粒子当前氛围模式 */
  function computeAmbientProfile(d) {
    if (!d) return { kind: "calm", special: false, gender: "female" };
    const asleep = !!(d.sleep && (d.sleep.asleep || d.sleep.catch_up_nap));
    const mode = String(d.mode || "calm");
    const gender = String((d.identity && d.identity.fish_gender) || "female");
    const sd = d.special_days;
    const special = !!(sd && sd.enabled && Array.isArray(sd.today_items) && sd.today_items.length > 0);
    const dv = computeDesireVisual(d);

    let kind = "calm";
    if (asleep) {
      kind = "sleep";
    } else if (mode === "angry") {
      kind = "angry";
    } else if (mode === "wronged") {
      kind = "wronged";
    } else if (mode === "afraid") {
      kind = "afraid";
    } else if (mode === "shut") {
      kind = "shut";
    } else if (dv.tier === "instant") {
      kind = "desire-instant";
    } else if (dv.tier === "edge" || dv.tier === "unsatisfied") {
      kind = "desire-hot";
    } else if (dv.tier === "afterglow" || dv.tier === "instant-afterglow") {
      kind = "desire-afterglow";
    }

    return { kind, special: special && !asleep, gender };
  }

  /* ---------------- 1. 全页情绪氛围 Canvas 粒子 ---------------- */

  class AmbientParticleLayer {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas ? canvas.getContext("2d") : null;
      this.w = 0;
      this.h = 0;
      this.dpr = 1;
      this.particles = [];
      this.profile = { kind: "calm", special: false, gender: "female" };
      this.mouse = { x: -9999, y: -9999, active: false };
      this.resize();
      this._bindMouse();
    }

    _bindMouse() {
      window.addEventListener("mousemove", (e) => {
        this.mouse.x = e.clientX;
        this.mouse.y = e.clientY;
        this.mouse.active = true;
      }, { passive: true });
      window.addEventListener("mouseleave", () => {
        this.mouse.active = false;
      }, { passive: true });
    }

    resize() {
      if (!this.canvas || !this.ctx) return;
      this.w = Math.max(1, window.innerWidth || 1);
      this.h = Math.max(1, window.innerHeight || 1);
      this.dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = Math.round(this.w * this.dpr);
      this.canvas.height = Math.round(this.h * this.dpr);
      this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      this._syncCount();
    }

    setProfile(profile) {
      const prev = this.profile;
      const changed = (
        prev.kind !== profile.kind
        || prev.special !== profile.special
        || prev.gender !== profile.gender
      );
      this.profile = profile;
      if (changed) {
        this._syncCount(true);
      }
    }

    _targetCount() {
      const mobile = isMobileViewport();
      const baseMap = {
        sleep: 30,
        angry: 42,
        wronged: 40,
        afraid: 34,
        shut: 18,
        "desire-instant": 48,
        "desire-hot": 44,
        "desire-afterglow": 34,
        calm: 36,
      };
      let n = baseMap[this.profile.kind] || 36;
      if (this.profile.special) n += 8;
      if (mobile) n = Math.max(12, Math.round(n * 0.52));
      return n;
    }

    _palette(kind, isSpecialDot) {
      const light = isLightTheme();
      if (isSpecialDot) {
        return light
          ? ["#d97706", "#ea580c", "#db2777"]
          : ["#fde047", "#fbbf24", "#f9a8d4"];
      }
      if (kind === "sleep") {
        return light
          ? ["#6366f1", "#3b82f6", "#818cf8"]
          : ["#93c5fd", "#c4b5fd", "#e0e7ff"];
      }
      if (kind === "angry") {
        return light
          ? ["#dc2626", "#ea580c", "#f97316"]
          : ["#ff6b6b", "#fb923c", "#fca5a5"];
      }
      if (kind === "wronged") {
        return light
          ? ["#d97706", "#b45309", "#64748b"]
          : ["#f6ad55", "#fcd34d", "#94a3b8"];
      }
      if (kind === "afraid") {
        return light
          ? ["#7c3aed", "#6d28d9", "#4f46e5"]
          : ["#a78bfa", "#c4b5fd", "#818cf8"];
      }
      if (kind === "shut") {
        return light
          ? ["#64748b", "#94a3b8", "#be123c"]
          : ["#94a3b8", "#cbd5e1", "#fda4af"];
      }
      if (kind === "desire-instant") {
        return light
          ? ["#a21caf", "#e11d48", "#c026d3"]
          : ["#e879f9", "#f43f5e", "#f5d0fe"];
      }
      if (kind === "desire-hot") {
        return light
          ? ["#e11d48", "#ea580c", "#db2777"]
          : ["#fb7185", "#f43f5e", "#fdba74"];
      }
      if (kind === "desire-afterglow") {
        return light
          ? ["#db2777", "#ec4899", "#f43f5e"]
          : ["#f9a8d4", "#fbcfe8", "#fda4af"];
      }
      const g = this.profile.gender;
      if (g === "male") {
        return light
          ? ["#0d9488", "#0284c7", "#4f46e5"]
          : ["#4fd1c5", "#38bdf8", "#818cf8"];
      }
      if (g === "neutral") {
        return light
          ? ["#0d9488", "#7c3aed", "#4f46e5"]
          : ["#4fd1c5", "#a78bfa", "#818cf8"];
      }
      return light
        ? ["#0d9488", "#db2777", "#6366f1"]
        : ["#4fd1c5", "#f472b6", "#818cf8"];
    }

    _spawn(isSpecialDot, randomY) {
      const kind = this.profile.kind;
      const colors = this._palette(kind, isSpecialDot);
      const color = colors[Math.floor(Math.random() * colors.length)];
      const x = Math.random() * this.w;
      const y = randomY
        ? Math.random() * this.h
        : (kind === "wronged" ? -12 : (kind === "sleep" || kind === "shut" || kind === "afraid" ? Math.random() * this.h : this.h + 12));

      let vx = (Math.random() - 0.5) * 10;
      let vy = -(10 + Math.random() * 18);
      let r = 1.4 + Math.random() * 2.1;
      let alpha = 0.28 + Math.random() * 0.34;
      let shape = "dot";

      if (isSpecialDot) {
        vx = (Math.random() - 0.5) * 8;
        vy = -(6 + Math.random() * 12);
        r = 2.0 + Math.random() * 1.9;
        alpha = 0.42 + Math.random() * 0.36;
        shape = "star";
      } else if (kind === "sleep") {
        vx = (Math.random() - 0.5) * 4;
        vy = -(2 + Math.random() * 5);
        r = 1.2 + Math.random() * 1.8;
        alpha = 0.24 + Math.random() * 0.36;
        shape = Math.random() < 0.28 ? "star" : "dot";
      } else if (kind === "angry") {
        vx = (Math.random() - 0.5) * 18;
        vy = -(26 + Math.random() * 36);
        r = 1.3 + Math.random() * 2.0;
        alpha = 0.36 + Math.random() * 0.4;
        shape = "ember";
      } else if (kind === "wronged") {
        vx = -(4 + Math.random() * 6);
        vy = 24 + Math.random() * 28;
        r = 1.2 + Math.random() * 1.4;
        alpha = 0.26 + Math.random() * 0.3;
        shape = "drop";
      } else if (kind === "afraid") {
        vx = (Math.random() - 0.5) * 10;
        vy = (Math.random() - 0.5) * 10;
        r = 1.5 + Math.random() * 2.2;
        alpha = 0.24 + Math.random() * 0.32;
        shape = "tremor";
      } else if (kind === "shut") {
        vx = 3 + Math.random() * 5;
        vy = (Math.random() - 0.5) * 3;
        r = 1.2 + Math.random() * 1.4;
        alpha = 0.16 + Math.random() * 0.2;
      } else if (kind === "desire-instant") {
        vx = (Math.random() - 0.5) * 18;
        vy = -(24 + Math.random() * 34);
        r = 1.5 + Math.random() * 2.3;
        alpha = 0.34 + Math.random() * 0.42;
        shape = Math.random() < 0.25 ? "star" : "dot";
      } else if (kind === "desire-hot") {
        vx = (Math.random() - 0.5) * 12;
        vy = -(16 + Math.random() * 26);
        r = 1.6 + Math.random() * 2.3;
        alpha = 0.32 + Math.random() * 0.38;
      } else if (kind === "desire-afterglow") {
        vx = (Math.random() - 0.5) * 8;
        vy = -(7 + Math.random() * 12);
        r = 1.8 + Math.random() * 2.5;
        alpha = 0.26 + Math.random() * 0.32;
      } else {
        // calm: 深海柔光微泡
        vx = (Math.random() - 0.5) * 7;
        vy = -(8 + Math.random() * 15);
        r = 1.4 + Math.random() * 2.4;
        alpha = 0.24 + Math.random() * 0.32;
        shape = Math.random() < 0.32 ? "bubble" : "dot";
      }

      return {
        x, y, vx, vy, r, alpha, color, shape,
        special: !!isSpecialDot,
        phase: Math.random() * Math.PI * 2,
        twinkle: 1.2 + Math.random() * 2.4,
        pushX: 0,
        pushY: 0,
      };
    }

    _syncCount(recolor) {
      const target = this._targetCount();
      const specialCount = this.profile.special ? (isMobileViewport() ? 4 : 8) : 0;
      if (recolor) {
        this.particles.forEach((p, idx) => {
          const isSpec = idx < specialCount;
          const fresh = this._spawn(isSpec, true);
          fresh.x = p.x;
          fresh.y = p.y;
          this.particles[idx] = fresh;
        });
      }
      while (this.particles.length < target) {
        const isSpec = this.particles.length < specialCount;
        this.particles.push(this._spawn(isSpec, true));
      }
      if (this.particles.length > target) {
        this.particles.length = target;
      }
    }

    clear() {
      if (this.ctx) this.ctx.clearRect(0, 0, this.w, this.h);
    }

    step(dt, nowSec) {
      if (!this.ctx || !this.w || !this.h) return;
      const ctx = this.ctx;
      ctx.clearRect(0, 0, this.w, this.h);

      const light = isLightTheme();
      const kind = this.profile.kind;
      const mx = this.mouse.x;
      const my = this.mouse.y;
      const mouseOn = this.mouse.active;

      for (let i = 0; i < this.particles.length; i++) {
        const p = this.particles[i];
        const sway = Math.sin(nowSec * (p.shape === "tremor" ? 7.5 : 1.1) + p.phase);
        const swayAmp = p.shape === "tremor" ? 26 : (kind === "angry" ? 14 : 7);

        let boostAlpha = 1;
        if (mouseOn) {
          const dx = p.x - mx;
          const dy = p.y - my;
          const distSq = dx * dx + dy * dy;
          if (distSq > 1 && distSq < 12100) { // 110px
            const dist = Math.sqrt(distSq);
            const f = (1 - dist / 110);
            p.pushX += (dx / dist) * f * 48 * dt;
            p.pushY += (dy / dist) * f * 48 * dt;
            boostAlpha = 1 + f * 0.45;
          }
        }
        p.pushX *= Math.pow(0.08, dt);
        p.pushY *= Math.pow(0.08, dt);

        p.x += (p.vx + sway * swayAmp) * dt + p.pushX;
        p.y += p.vy * dt + p.pushY;

        if (p.shape === "tremor") {
          p.y += Math.cos(nowSec * 8.2 + p.phase) * 18 * dt;
        }

        // 边界循环
        if (p.y < -18) {
          p.y = this.h + 14;
          p.x = Math.random() * this.w;
        } else if (p.y > this.h + 18) {
          p.y = -14;
          p.x = Math.random() * this.w;
        }
        if (p.x < -18) p.x = this.w + 14;
        else if (p.x > this.w + 18) p.x = -14;

        const tw = 0.65 + 0.35 * Math.sin(nowSec * p.twinkle + p.phase);
        const a = clamp(p.alpha * tw * boostAlpha * (light ? 0.85 : 1), 0.05, 0.85);

        ctx.save();
        ctx.globalAlpha = a;
        ctx.fillStyle = p.color;
        ctx.strokeStyle = p.color;

        if (p.shape === "drop") {
          ctx.lineWidth = Math.max(1, p.r * 0.65);
          ctx.lineCap = "round";
          ctx.beginPath();
          ctx.moveTo(p.x, p.y);
          ctx.lineTo(p.x + 1.8, p.y - p.r * 4.2);
          ctx.stroke();
        } else if (p.shape === "star") {
          const s = p.r * 2.1;
          ctx.beginPath();
          ctx.moveTo(p.x, p.y - s);
          ctx.quadraticCurveTo(p.x, p.y, p.x + s, p.y);
          ctx.quadraticCurveTo(p.x, p.y, p.x, p.y + s);
          ctx.quadraticCurveTo(p.x, p.y, p.x - s, p.y);
          ctx.quadraticCurveTo(p.x, p.y, p.x, p.y - s);
          ctx.fill();
        } else if (p.shape === "bubble") {
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.arc(p.x, p.y, p.r * 1.45, 0, Math.PI * 2);
          ctx.stroke();
          ctx.globalAlpha = a * 0.32;
          ctx.fill();
        } else {
          // 双层柔光光晕（替代高开销 ctx.shadowBlur，集显与移动端更省电）
          if (!light) {
            ctx.globalAlpha = a * 0.24;
            ctx.beginPath();
            ctx.arc(p.x, p.y, p.r * 2.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.globalAlpha = a;
          }
          ctx.beginPath();
          ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.restore();
      }
    }
  }

  /* ---------------- 2. 「隐藏的欲」卡内局部热雾微粒 ---------------- */

  class DesireLocalParticles {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas ? canvas.getContext("2d") : null;
      this.w = 0;
      this.h = 0;
      this.dpr = 1;
      this.mode = "off";
      this.dots = [];
    }

    resize() {
      if (!this.canvas || !this.ctx) return;
      const parent = this.canvas.parentElement;
      if (!parent) return;
      const rect = parent.getBoundingClientRect();
      if (rect.width < 10 || rect.height < 10) return;
      const wasEmpty = this.w < 10 || this.h < 10;
      this.w = rect.width;
      this.h = rect.height;
      this.dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = Math.round(this.w * this.dpr);
      this.canvas.height = Math.round(this.h * this.dpr);
      this.ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
      if (wasEmpty && this.mode !== "off") {
        this._rebuild();
      }
    }

    setMode(mode) {
      if (this.mode === mode) return;
      this.mode = mode || "off";
      if (this.mode === "off") {
        this.dots = [];
        this.clear();
        return;
      }
      this.resize();
      this._rebuild();
    }

    _palette() {
      const light = isLightTheme();
      if (this.mode === "instant" || this.mode === "instant-soft") {
        return light
          ? ["#a21caf", "#e11d48", "#c026d3"]
          : ["#e879f9", "#f43f5e", "#f5d0fe"];
      }
      if (this.mode === "edge") {
        return light
          ? ["#e11d48", "#db2777", "#f97316"]
          : ["#fb7185", "#f43f5e", "#fda4af"];
      }
      if (this.mode === "afterglow") {
        return light
          ? ["#db2777", "#ec4899", "#f472b6"]
          : ["#f9a8d4", "#fbcfe8", "#fda4af"];
      }
      if (this.mode === "hot") {
        return light
          ? ["#ea580c", "#e11d48", "#f97316"]
          : ["#fb7185", "#fb923c", "#fdba74"];
      }
      if (this.mode === "low") {
        return light
          ? ["#d97706", "#f59e0b"]
          : ["#fcd34d", "#f6ad55"];
      }
      return light
        ? ["#d97706", "#ea580c"]
        : ["#f6ad55", "#fdba74"];
    }

    _spawn(randomY) {
      const colors = this._palette();
      const fast = this.mode === "instant" || this.mode === "edge";
      const low = this.mode === "low";
      const soft = low || this.mode === "afterglow" || this.mode === "instant-soft" || this.mode === "warm";
      return {
        x: Math.random() * Math.max(100, this.w),
        y: randomY ? Math.random() * Math.max(80, this.h) : Math.max(80, this.h) + 8,
        vx: (Math.random() - 0.5) * (fast ? 16 : (low ? 4 : 8)),
        vy: -(fast ? (18 + Math.random() * 24) : (low ? (3.5 + Math.random() * 4.5) : (soft ? (6 + Math.random() * 10) : (12 + Math.random() * 16)))),
        r: (fast ? 1.5 : (low ? 1.4 : 1.8)) + Math.random() * (low ? 1.6 : 2.4),
        alpha: (fast ? 0.34 : (low ? 0.16 : 0.24)) + Math.random() * (low ? 0.22 : 0.3),
        color: colors[Math.floor(Math.random() * colors.length)],
        phase: Math.random() * Math.PI * 2,
      };
    }

    _rebuild() {
      const mobile = isMobileViewport();
      const countMap = {
        instant: 26,
        edge: 24,
        hot: 18,
        "instant-soft": 16,
        afterglow: 14,
        warm: 11,
        low: 6,
      };
      let n = countMap[this.mode] || 0;
      if (mobile) n = Math.max(this.mode === "low" ? 4 : 0, Math.round(n * 0.55));
      this.dots = [];
      for (let i = 0; i < n; i++) this.dots.push(this._spawn(true));
    }

    clear() {
      if (this.ctx) this.ctx.clearRect(0, 0, this.w, this.h);
    }

    step(dt, nowSec) {
      if (!this.ctx || this.mode === "off" || !this.dots.length) return;
      const card = this.canvas.parentElement;
      if (!card || card.hidden || card.offsetParent === null) return;
      if (this.w < 10 || this.h < 10) this.resize();
      if (this.w < 10 || this.h < 10) return;

      const ctx = this.ctx;
      ctx.clearRect(0, 0, this.w, this.h);
      const light = isLightTheme();
      const fast = this.mode === "instant" || this.mode === "edge";

      for (let i = 0; i < this.dots.length; i++) {
        const p = this.dots[i];
        p.x += (p.vx + Math.sin(nowSec * (fast ? 3.6 : 1.5) + p.phase) * (fast ? 14 : 6)) * dt;
        p.y += p.vy * dt;
        if (p.y < -12) {
          p.y = this.h + 8;
          p.x = Math.random() * this.w;
        }
        if (p.x < -10) p.x = this.w + 8;
        else if (p.x > this.w + 10) p.x = -8;

        // 顶部柔和渐隐，像升腾消散的热雾
        const yFade = clamp(p.y / (this.h * 0.32), 0, 1);
        const tw = 0.72 + 0.28 * Math.sin(nowSec * 3.1 + p.phase);
        const a = clamp(p.alpha * yFade * tw * (light ? 0.72 : 1), 0, 0.78);

        ctx.save();
        ctx.fillStyle = p.color;
        if (!light) {
          ctx.globalAlpha = a * 0.26;
          ctx.beginPath();
          ctx.arc(p.x, p.y, p.r * 2.6, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.globalAlpha = a;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }
  }

  /* ---------------- 3. 持久化活体九维雷达图 ---------------- */

  class LivingRadar {
    constructor(svgEl, tipEl) {
      this.svg = svgEl;
      this.tip = tipEl;
      this.cx = 170;
      this.cy = 170;
      this.R = 108;
      this.built = false;
      this.hoveredIdx = -1;
      this.hoverCb = null;

      this.current = DRIVE_ORDER.map(() => 0);
      this.target = DRIVE_ORDER.map(() => 0);
      this.raw = DRIVE_ORDER.map(() => 0);
      this.maxVals = DRIVE_ORDER.map(() => 100);
      this.cn = DRIVE_ORDER.slice();
      this.tones = DRIVE_ORDER.map(() => null);
      this.phases = DRIVE_ORDER.map((_, i) => i * 0.73 + 0.4);
      this.mode = "calm";
      this.sparks = [];
      this.sparkCooldown = 0;

      this.axisEls = [];
      this.dotEls = [];
      this.haloEls = [];
      this.labelEls = [];
      this.hitEls = [];
      this.sparkEls = [];
      this.areaEl = null;
    }

    _angle(i) {
      return (-Math.PI / 2) + (i * 2 * Math.PI) / DRIVE_ORDER.length;
    }

    _ensureBuilt() {
      if (this.built || !this.svg) return;
      this.built = true;
      const root = this.svg;
      root.replaceChildren();

      const n = DRIVE_ORDER.length;

      // 参考网格
      [0.25, 0.5, 0.75, 1].forEach((r) => {
        const pts = DRIVE_ORDER.map((_, i) => {
          const a = this._angle(i);
          return `${this.cx + Math.cos(a) * this.R * r},${this.cy + Math.sin(a) * this.R * r}`;
        });
        root.appendChild(createSvg("polygon", {
          points: pts.join(" "),
          class: "grid-line",
          opacity: r === 1 ? 1 : 0.55,
        }));
      });

      // 轴线
      for (let i = 0; i < n; i++) {
        const a = this._angle(i);
        const line = createSvg("line", {
          x1: this.cx,
          y1: this.cy,
          x2: this.cx + Math.cos(a) * this.R,
          y2: this.cy + Math.sin(a) * this.R,
          class: "axis",
          "data-dim": DRIVE_ORDER[i],
        });
        root.appendChild(line);
        this.axisEls.push(line);
      }

      // 数据多边形
      this.areaEl = createSvg("polygon", { points: "", class: "area" });
      root.appendChild(this.areaEl);

      // 热点星点对象池（最多 14 颗）
      for (let s = 0; s < 14; s++) {
        const c = createSvg("circle", {
          cx: this.cx,
          cy: this.cy,
          r: 1.6,
          class: "radar-spark",
          opacity: 0,
        });
        root.appendChild(c);
        this.sparkEls.push(c);
      }

      // 顶点外晕 + 顶点圆点 + 交互热区 + 标签
      for (let i = 0; i < n; i++) {
        const k = DRIVE_ORDER[i];
        const halo = createSvg("circle", {
          cx: this.cx,
          cy: this.cy,
          r: 6,
          class: "dot-halo",
          opacity: 0,
          "data-dim": k,
        });
        root.appendChild(halo);
        this.haloEls.push(halo);

        const dot = createSvg("circle", {
          cx: this.cx,
          cy: this.cy,
          r: 3.3,
          class: "dot",
          "data-dim": k,
        });
        root.appendChild(dot);
        this.dotEls.push(dot);

        const a = this._angle(i);
        const lx = this.cx + Math.cos(a) * (this.R + 26);
        const ly = this.cy + Math.sin(a) * (this.R + 26);
        const label = createSvg("text", {
          x: lx,
          y: ly,
          class: "label",
          "data-dim": k,
          "text-anchor": Math.abs(Math.cos(a)) < 0.2 ? "middle" : (Math.cos(a) > 0 ? "start" : "end"),
          "dominant-baseline": "middle",
        });
        label.textContent = k;
        label.addEventListener("pointerenter", (e) => {
          if (e.pointerType === "mouse") this.setHover(i, true);
        });
        label.addEventListener("pointerleave", (e) => {
          if (e.pointerType === "mouse") this.setHover(-1, true);
        });
        label.addEventListener("click", (e) => {
          e.stopPropagation();
          this.setHover(this.hoveredIdx === i ? -1 : i, true);
        });
        root.appendChild(label);
        this.labelEls.push(label);

        const hit = createSvg("circle", {
          cx: this.cx,
          cy: this.cy,
          r: 13,
          class: "dot-hit",
          "data-dim": k,
        });
        hit.addEventListener("pointerenter", (e) => {
          if (e.pointerType === "mouse") this.setHover(i, true);
        });
        hit.addEventListener("pointerleave", (e) => {
          if (e.pointerType === "mouse") this.setHover(-1, true);
        });
        hit.addEventListener("click", (e) => {
          e.stopPropagation();
          this.setHover(this.hoveredIdx === i ? -1 : i, true);
        });
        root.appendChild(hit);
        this.hitEls.push(hit);
      }

      document.addEventListener("click", (e) => {
        if (this.hoveredIdx < 0) return;
        const card = this.svg && this.svg.closest ? this.svg.closest(".card-radar") : null;
        if (card && e.target && card.contains(e.target)) return;
        this.setHover(-1, true);
      });
    }

    onHoverChange(cb) {
      this.hoverCb = cb;
    }

    getHoveredKey() {
      return this.hoveredIdx >= 0 ? (DRIVE_ORDER[this.hoveredIdx] || "") : "";
    }

    toggleHoverByKey(key) {
      const idx = DRIVE_ORDER.indexOf(String(key || ""));
      this.setHover(this.hoveredIdx === idx ? -1 : idx, true);
    }

    setHover(idx, notify) {
      const next = (typeof idx === "number" && idx >= 0 && idx < DRIVE_ORDER.length) ? idx : -1;
      if (this.hoveredIdx === next) return;
      this.hoveredIdx = next;
      this._applyHoverStyles();
      if (this.built) {
        this.renderGeometry(0, performance.now() / 1000, FX.level);
      }
      if (notify && typeof this.hoverCb === "function") {
        this.hoverCb(next >= 0 ? DRIVE_ORDER[next] : "");
      }
    }

    setHoverByKey(key) {
      const idx = DRIVE_ORDER.indexOf(String(key || ""));
      this.setHover(idx, false);
    }

    _applyHoverStyles() {
      const idx = this.hoveredIdx;
      for (let i = 0; i < DRIVE_ORDER.length; i++) {
        const on = i === idx;
        if (this.axisEls[i]) this.axisEls[i].classList.toggle("active", on);
        if (this.dotEls[i]) this.dotEls[i].classList.toggle("active", on);
        if (this.labelEls[i]) this.labelEls[i].classList.toggle("active", on);
      }
      if (!this.tip) return;
      if (idx < 0) {
        this.tip.hidden = true;
        return;
      }
      const cn = this.cn[idx] || DRIVE_ORDER[idx];
      const max = this.maxVals[idx] || 100;
      const raw = this.raw[idx] || 0;
      const shown = raw >= max ? 100 : Math.min(99, Math.floor((raw / max) * 100 + 1e-9));
      const detail = max !== 100
        ? `${cn} ${shown}/100（真实 ${raw.toFixed(1)}/${max}）`
        : `${cn} ${shown}/100`;
      this.tip.textContent = detail;
      const tone = this.tones[idx];
      if (tone && tone.color) {
        this.tip.style.setProperty("--tip-accent", tone.color);
      } else {
        this.tip.style.removeProperty("--tip-accent");
      }
      this.tip.hidden = false;
    }

    update(drives, ctx, instantSnap) {
      this._ensureBuilt();
      if (!this.built) return;
      this.mode = String((ctx && ctx.mode) || "calm");
      const maxMap = (drives && drives._max) || {};
      const cnMap = (drives && drives._cn) || {};

      for (let i = 0; i < DRIVE_ORDER.length; i++) {
        const k = DRIVE_ORDER[i];
        const raw = clamp(drives && drives[k], 0, 100);
        const max = Number(maxMap[k] || 100) || 100;
        const ratio = Math.min(1, raw / max);
        const shown = raw >= max ? 100 : Math.min(99, Math.floor((raw / max) * 100 + 1e-9));

        this.raw[i] = raw;
        this.maxVals[i] = max;
        this.target[i] = ratio;
        if (instantSnap) this.current[i] = ratio;
        this.cn[i] = cnMap[k] || k;
        this.tones[i] = semanticTone(k, shown, raw, ctx);

        const lbl = this.labelEls[i];
        if (lbl) {
          lbl.textContent = this.cn[i];
          lbl.classList.toggle("hot", ratio >= 0.8);
          if (this.tones[i] && this.tones[i].color) {
            lbl.style.fill = this.tones[i].color;
          } else {
            lbl.style.fill = "";
          }
        }
        const dot = this.dotEls[i];
        const halo = this.haloEls[i];
        const axis = this.axisEls[i];
        const toneColor = (this.tones[i] && this.tones[i].color) || "";
        if (dot) {
          dot.style.fill = toneColor;
        }
        if (halo) {
          halo.style.stroke = toneColor;
        }
        if (axis) {
          if (toneColor) axis.style.setProperty("--axis-color", toneColor);
          else axis.style.removeProperty("--axis-color");
        }
      }
      this._applyHoverStyles();
      this.renderGeometry(0, performance.now() / 1000, instantSnap ? "off" : FX.level);
    }

    hasPendingInterpolation() {
      for (let i = 0; i < this.current.length; i++) {
        if (Math.abs(this.target[i] - this.current[i]) > 0.0015) return true;
      }
      return false;
    }

    renderGeometry(dt, nowSec, fxLevel) {
      if (!this.built || !this.areaEl) return;
      const n = DRIVE_ORDER.length;
      const full = fxLevel === "full";
      const soft = fxLevel === "soft";
      const ease = dt > 0 ? (1 - Math.exp(-dt * 7.2)) : 0;

      const pts = [];
      const vxList = [];
      const vyList = [];
      const globalTense = this.mode === "angry" || this.mode === "afraid";
      const globalBreath = Math.sin(nowSec * 1.5);

      for (let i = 0; i < n; i++) {
        if (fxLevel === "off") {
          this.current[i] = this.target[i];
        } else {
          const diff = this.target[i] - this.current[i];
          if (Math.abs(diff) < 0.001) this.current[i] = this.target[i];
          else this.current[i] += diff * ease;
        }

        const baseV = this.current[i];
        const a = this._angle(i);
        const tone = this.tones[i];

        let rRatio = baseV;
        let jitterX = 0;
        let jitterY = 0;

        if (full && baseV > 0.02) {
          // 肉眼可辨的复合生命呼吸：4.2s 整体慢吐纳 + 各轴轻微相位浪涌（0 值轴保持钉死圆心）
          const axisWave = Math.sin(nowSec * 1.15 + this.phases[i]);
          const weight = Math.max(0.48, baseV);
          const centerBias = baseV >= 0.94 ? -0.008 : 0;
          rRatio += centerBias + (globalBreath * 0.028 + axisWave * 0.015) * weight;
          // 紧张/高压力/生气害怕微颤
          const isTenseAxis = !!(tone && tone.tremor) || (globalTense && (DRIVE_ORDER[i] === "stress" || DRIVE_ORDER[i] === "reflection"));
          if (isTenseAxis) {
            const amp = (tone && tone.tremor ? 1.65 : 1.05) * Math.max(0.45, baseV);
            jitterX = Math.sin(nowSec * 29 + i * 2.1) * amp;
            jitterY = Math.cos(nowSec * 33 + i * 1.7) * amp;
          }
        }

        rRatio = clamp(rRatio, 0, 1.035);
        const x = this.cx + Math.cos(a) * this.R * rRatio + jitterX;
        const y = this.cy + Math.sin(a) * this.R * rRatio + jitterY;
        vxList.push(x);
        vyList.push(y);
        pts.push(`${x.toFixed(1)},${y.toFixed(1)}`);

        if (this.dotEls[i]) {
          this.dotEls[i].setAttribute("cx", x.toFixed(1));
          this.dotEls[i].setAttribute("cy", y.toFixed(1));
          const hot = baseV >= 0.8;
          const hovered = i === this.hoveredIdx;
          const rDot = hovered ? 5.2 : (hot ? 4.0 : 3.2);
          this.dotEls[i].setAttribute("r", rDot.toFixed(1));
        }
        if (this.hitEls[i]) {
          this.hitEls[i].setAttribute("cx", x.toFixed(1));
          this.hitEls[i].setAttribute("cy", y.toFixed(1));
        }
        if (this.haloEls[i]) {
          const halo = this.haloEls[i];
          const shouldHalo = full && ((tone && (tone.pulse || tone.tremor)) || baseV >= 0.82 || i === this.hoveredIdx);
          if (shouldHalo) {
            const pWave = ((nowSec * ((tone && tone.tremor) ? 1.35 : 0.72) + i * 0.19) % 1);
            const hr = 4.2 + pWave * 9.5;
            const hop = (1 - pWave) * (i === this.hoveredIdx ? 0.72 : 0.52);
            halo.setAttribute("cx", x.toFixed(1));
            halo.setAttribute("cy", y.toFixed(1));
            halo.setAttribute("r", hr.toFixed(1));
            halo.setAttribute("opacity", hop.toFixed(2));
          } else if (soft && i === this.hoveredIdx) {
            halo.setAttribute("cx", x.toFixed(1));
            halo.setAttribute("cy", y.toFixed(1));
            halo.setAttribute("r", "8.5");
            halo.setAttribute("opacity", "0.45");
          } else {
            halo.setAttribute("opacity", "0");
          }
        }
      }

      this.areaEl.setAttribute("points", pts.join(" "));
      if (full) {
        // 填充明暗与吸气舒张同频共振
        const fillOp = 0.72 + 0.28 * (0.5 + 0.5 * globalBreath);
        this.areaEl.setAttribute("fill-opacity", fillOp.toFixed(3));
      } else {
        this.areaEl.removeAttribute("fill-opacity");
      }

      // 超过 80% 的热点顶点间歇逸出轻星点（仅 full 模式）
      if (full && dt > 0) {
        this.sparkCooldown -= dt;
        if (this.sparkCooldown <= 0 && this.sparks.length < this.sparkEls.length) {
          const hotIdxs = [];
          for (let i = 0; i < n; i++) {
            if (this.current[i] >= 0.8) hotIdxs.push(i);
          }
          if (hotIdxs.length) {
            const pick = hotIdxs[Math.floor(Math.random() * hotIdxs.length)];
            const a = this._angle(pick) + (Math.random() - 0.5) * 0.55;
            const spd = 13 + Math.random() * 14;
            this.sparks.push({
              x: vxList[pick],
              y: vyList[pick],
              vx: Math.cos(a) * spd,
              vy: Math.sin(a) * spd,
              life: 0,
              maxLife: 1.1 + Math.random() * 0.75,
              color: (this.tones[pick] && this.tones[pick].color) || "",
            });
            this.sparkCooldown = 0.22 + Math.random() * 0.28;
          } else {
            this.sparkCooldown = 0.6;
          }
        }
        for (let s = this.sparks.length - 1; s >= 0; s--) {
          const sp = this.sparks[s];
          sp.life += dt;
          if (sp.life >= sp.maxLife) {
            this.sparks.splice(s, 1);
            continue;
          }
          sp.x += sp.vx * dt;
          sp.y += sp.vy * dt;
        }
        for (let s = 0; s < this.sparkEls.length; s++) {
          const el = this.sparkEls[s];
          if (s < this.sparks.length) {
            const sp = this.sparks[s];
            const frac = sp.life / sp.maxLife;
            const op = Math.sin(frac * Math.PI) * 0.9;
            el.setAttribute("cx", sp.x.toFixed(1));
            el.setAttribute("cy", sp.y.toFixed(1));
            el.setAttribute("r", (1.4 + (1 - frac) * 1.3).toFixed(1));
            el.setAttribute("opacity", op.toFixed(2));
            el.style.fill = sp.color || "";
          } else {
            el.setAttribute("opacity", "0");
          }
        }
      } else if (this.sparks.length) {
        this.sparks.length = 0;
        for (let s = 0; s < this.sparkEls.length; s++) {
          this.sparkEls[s].setAttribute("opacity", "0");
        }
      }
    }
  }

  /* ---------------- 4. 数值滚动与 ±Δ 瞬时浮标 ---------------- */

  const ROLL_TIMERS = new WeakMap();

  function animateNumber(el, fromVal, toVal, fxLevel) {
    if (!el) return;
    const prevId = ROLL_TIMERS.get(el);
    if (prevId) cancelAnimationFrame(prevId);

    const target = Math.round(Number(toVal) || 0);
    if (fxLevel === "off" || !Number.isFinite(fromVal) || Math.round(fromVal) === target) {
      el.textContent = String(target);
      return;
    }
    const startVal = Math.round(fromVal);
    const startTs = performance.now();
    const dur = 420;
    function step(now) {
      const t = clamp((now - startTs) / dur, 0, 1);
      const eased = 1 - Math.pow(1 - t, 3);
      el.textContent = String(Math.round(startVal + (target - startVal) * eased));
      if (t < 1) {
        ROLL_TIMERS.set(el, requestAnimationFrame(step));
      } else {
        ROLL_TIMERS.delete(el);
      }
    }
    ROLL_TIMERS.set(el, requestAnimationFrame(step));
  }

  function spawnDeltaPop(hostEl, delta, isNegativeDim, fxLevel) {
    if (!hostEl || !delta || fxLevel === "off") return;
    const d = Math.round(delta);
    if (!d) return;
    const isWarn = isNegativeDim ? d > 0 : d < 0;
    const pop = document.createElement("span");
    pop.className = `fx-delta-pop ${isWarn ? "warn" : "good"}`;
    pop.textContent = d > 0 ? `+${d}` : `${d}`;
    hostEl.appendChild(pop);
    setTimeout(() => {
      if (pop.parentNode) pop.parentNode.removeChild(pop);
    }, 1650);
  }

  function flashElement(el, isWarn, fxLevel) {
    if (!el || fxLevel === "off") return;
    const cls = isWarn ? "fx-flash-warn" : "fx-flash-good";
    el.classList.remove("fx-flash-warn", "fx-flash-good");
    void el.offsetWidth;
    el.classList.add(cls);
    clearTimeout(el._fxFlashT);
    el._fxFlashT = setTimeout(() => {
      el.classList.remove("fx-flash-warn", "fx-flash-good");
    }, 560);
  }

  /* ---------------- 5. 卡片玻璃悬停微光 ---------------- */

  function bindCardSheen() {
    if (!window.matchMedia || !window.matchMedia("(hover: hover)").matches) return;
    const grid = document.getElementById("grid");
    if (!grid) return;
    let activeCard = null;
    grid.addEventListener("pointermove", (e) => {
      if (document.documentElement.dataset.fx === "off") return;
      const card = e.target && e.target.closest ? e.target.closest(".card") : null;
      if (activeCard && activeCard !== card) {
        activeCard.classList.remove("fx-sheen-on");
      }
      activeCard = card;
      if (!card) return;
      const rect = card.getBoundingClientRect();
      const x = clamp(((e.clientX - rect.left) / Math.max(1, rect.width)) * 100, 0, 100);
      const y = clamp(((e.clientY - rect.top) / Math.max(1, rect.height)) * 100, 0, 100);
      card.style.setProperty("--mx", `${x.toFixed(1)}%`);
      card.style.setProperty("--my", `${y.toFixed(1)}%`);
      card.classList.add("fx-sheen-on");
    }, { passive: true });
    grid.addEventListener("pointerleave", () => {
      if (activeCard) {
        activeCard.classList.remove("fx-sheen-on");
        activeCard = null;
      }
    }, { passive: true });
  }

  /* ---------------- 6. 总控单例 ---------------- */

  const FX = {
    level: "full",
    ambient: null,
    desireLocal: null,
    radar: null,
    lastState: null,
    lastSnapshot: null,
    onLevelChangeCb: null,
    _lastTheme: "",
    rafId: 0,
    lastFrameTs: 0,
    initialized: false,

    init() {
      if (this.initialized) return;
      this.initialized = true;

      const saved = readSavedFxLevel();
      this.level = saved || (prefersReducedMotion() ? "off" : "full");
      this._lastTheme = document.documentElement.getAttribute("data-theme") || "";
      this._applyLevelDom();

      this.ambient = new AmbientParticleLayer(document.getElementById("fxBgCanvas"));
      this.desireLocal = new DesireLocalParticles(document.getElementById("fxDesireCanvas"));
      this.radar = new LivingRadar(
        document.getElementById("radar"),
        document.getElementById("radarTip"),
      );

      bindCardSheen();

      const btnFx = document.getElementById("btnFx");
      if (btnFx) {
        btnFx.addEventListener("click", () => {
          this.cycleLevel();
        });
      }

      window.addEventListener("resize", () => {
        if (this.ambient) this.ambient.resize();
        if (this.desireLocal) this.desireLocal.resize();
      }, { passive: true });

      const desireCardEl = document.getElementById("desireCard");
      if (desireCardEl && typeof ResizeObserver === "function") {
        const ro = new ResizeObserver(() => {
          if (this.desireLocal) this.desireLocal.resize();
        });
        ro.observe(desireCardEl);
      }

      if (typeof MutationObserver === "function") {
        const mo = new MutationObserver(() => this.onThemeChange());
        mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
      }

      document.addEventListener("visibilitychange", () => {
        if (document.hidden) {
          this._stopLoop();
        } else {
          this._ensureLoop();
        }
      });

      this._ensureLoop();
    },

    getLevel() {
      return this.level;
    },

    setLevel(level, persist = true) {
      if (!FX_LEVELS.includes(level)) return;
      this.level = level;
      if (persist) writeSavedFxLevel(level);
      this._applyLevelDom();
      if (this.level !== "full") {
        if (this.ambient) this.ambient.clear();
        if (this.desireLocal) this.desireLocal.setMode("off");
      } else {
        if (this.ambient) this.ambient.resize();
        if (this.desireLocal) {
          this.desireLocal.resize();
          if (this.lastState) {
            const dv = computeDesireVisual(this.lastState);
            this.desireLocal.setMode(dv.particles);
          }
        }
      }
      if (this.lastState && this.radar) {
        const drives = {
          ...this.lastState.drives,
          _cn: this.lastState.drives_cn || {},
          _max: this.lastState.display_max || {},
        };
        this.radar.update(drives, this.lastState, this.level === "off");
      }
      this._ensureLoop();
    },

    cycleLevel() {
      const idx = FX_LEVELS.indexOf(this.level);
      const next = FX_LEVELS[(idx + 1) % FX_LEVELS.length];
      this.setLevel(next, true);
      if (typeof this.onLevelChangeCb === "function") {
        this.onLevelChangeCb(next, FX_LABEL[next] || next);
      }
      return next;
    },

    onLevelChange(cb) {
      this.onLevelChangeCb = cb;
    },

    _applyLevelDom() {
      document.documentElement.dataset.fx = this.level;
      const btn = document.getElementById("btnFx");
      const label = document.getElementById("fxBtnLabel");
      if (label) label.textContent = `动效·${FX_LABEL[this.level] || "完整"}`;
      if (btn) {
        btn.title = FX_TITLE[this.level] || "";
        btn.dataset.fxLevel = this.level;
      }
    },

    /** 主题切换后重刷色板 */
    onThemeChange() {
      const cur = document.documentElement.getAttribute("data-theme") || "";
      if (cur === this._lastTheme) return;
      this._lastTheme = cur;
      if (this.ambient) this.ambient._syncCount(true);
      if (this.desireLocal && this.desireLocal.mode !== "off") this.desireLocal._rebuild();
      if (this.lastState) {
        this.applyHeartAndAtmosphere(this.lastState);
        if (this.radar) {
          const drives = {
            ...this.lastState.drives,
            _cn: this.lastState.drives_cn || {},
            _max: this.lastState.display_max || {},
          };
          this.radar.update(drives, this.lastState, this.level === "off");
        }
      }
    },

    /** 每次 render(d) 调用：同步全局氛围、心率、欲卡色温颤动与局部粒子 */
    applyHeartAndAtmosphere(d) {
      this.init();
      this.lastState = d;

      // 1. 背景粒子与睡眠柔和压暗标记
      const asleep = !!(d && d.sleep && (d.sleep.asleep || d.sleep.catch_up_nap));
      document.body.dataset.asleep = asleep ? "true" : "false";
      const profile = computeAmbientProfile(d);
      document.body.dataset.ambient = profile.kind;
      if (this.ambient) this.ambient.setProfile(profile);

      // 2. 顶栏动态心率
      const heartBox = document.querySelector(".heart");
      const hs = computeHeartState(d);
      if (heartBox) {
        heartBox.dataset.heartState = hs.state;
        heartBox.style.setProperty("--heart-dur", `${hs.dur}s`);
        if (hs.color) heartBox.style.setProperty("--heart-color", hs.color);
        else heartBox.style.removeProperty("--heart-color");
      }

      // 3. 「隐藏的欲」7 阶色温、颤动档位与卡内局部微粒
      const desireCard = document.getElementById("desireCard");
      const dv = computeDesireVisual(d);
      if (desireCard) {
        desireCard.dataset.desireTier = dv.tier;
        desireCard.dataset.desireTremor = dv.tremor;
      }
      if (this.desireLocal) {
        this.desireLocal.setMode(this.level === "full" ? dv.particles : "off");
      }

      this._ensureLoop();
      return dv;
    },

    /** 更新活体雷达图 */
    updateRadar(drives, d, isPersonaSwitch) {
      this.init();
      if (!this.radar) return;
      this.radar.update(drives, d, this.level === "off");
      if (isPersonaSwitch && this.radar) {
        this.radar.setHover(-1, true);
      }
      this._ensureLoop();
    },

    /** 点击「替TA跳一次心跳」时触发心波扩散反馈 */
    triggerHeartPulse() {
      if (this.level === "off") return;
      const heart = document.querySelector(".heart");
      if (!heart) return;
      heart.classList.remove("pulse-burst");
      void heart.offsetWidth;
      heart.classList.add("pulse-burst");
      clearTimeout(heart._fxPulseT);
      heart._fxPulseT = setTimeout(() => heart.classList.remove("pulse-burst"), 950);
    },

    /** 同人格前后快照对比，切人格重置基线不误报涨跌 */
    diffSnapshot(personaKey, nextValues) {
      const prev = this.lastSnapshot;
      const samePersona = !!(prev && prev.personaKey === personaKey);
      const deltas = {};
      if (samePersona) {
        for (const k in nextValues) {
          const oldV = prev.values[k];
          const newV = nextValues[k];
          if (Number.isFinite(oldV) && Number.isFinite(newV)) {
            const diff = Math.round(newV) - Math.round(oldV);
            if (diff !== 0) deltas[k] = diff;
          }
        }
      }
      this.lastSnapshot = {
        personaKey,
        values: { ...nextValues },
      };
      return {
        samePersona,
        prevValues: samePersona ? prev.values : {},
        deltas,
      };
    },

    semanticTone,
    computeDesireVisual,
    animateNumber,
    spawnDeltaPop,
    flashElement,
    NEG_DIMS,

    _needsLoop() {
      if (document.hidden) return false;
      if (this.level === "full") return true;
      if (this.level === "soft") {
        return !!(this.radar && this.radar.hasPendingInterpolation());
      }
      return false;
    },

    _ensureLoop() {
      if (!this._needsLoop()) {
        this._stopLoop();
        return;
      }
      if (this.rafId) return;
      this.lastFrameTs = performance.now();
      const tick = (now) => {
        if (!this._needsLoop()) {
          this.rafId = 0;
          return;
        }
        const dt = Math.min(0.05, Math.max(0.001, (now - this.lastFrameTs) / 1000));
        this.lastFrameTs = now;
        const nowSec = now / 1000;

        if (this.level === "full") {
          if (this.ambient) this.ambient.step(dt, nowSec);
          if (this.desireLocal) this.desireLocal.step(dt, nowSec);
        }
        if (this.radar) {
          this.radar.renderGeometry(dt, nowSec, this.level);
        }
        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);
    },

    _stopLoop() {
      if (this.rafId) {
        cancelAnimationFrame(this.rafId);
        this.rafId = 0;
      }
    },
  };

  window.FishHeartFX = FX;
})();
