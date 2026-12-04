/*
 * UNiNUS Irrigation Card.
 *
 * Displays one field's status: mode, countdown, valve/motor badges, and
 * per-zone state. Editing is done through a custom editor (same file) that
 * stores zones/timing in the card config; the card syncs them to the
 * integration through the sync_field service. Runtime state is read from the
 * uninus_irrigation_control/get websocket command.
 *
 * Editor note: the editor renders via innerHTML. All user-supplied values are
 * rendered through escapeHTML(); static markup contains only fixed labels.
 * Entity values are bound to <ha-entity-picker> via .value (safe DOM property,
 * never innerHTML).
 */
(function () {
  "use strict";

  const TAG = "uninus-irrigation-card";
  const EDITOR_TAG = "uninus-irrigation-card-editor";

  const STYLES = `
    :host { display: block; }
    .card { font-family: "PingFang TC","Microsoft JhengHei","Segoe UI",sans-serif; background:#ffffff; border-radius:26px; overflow:hidden; box-shadow:0 10px 34px rgba(11,58,92,.14), 0 2px 8px rgba(11,58,92,.08); color:#14283a; }
    .hero { background:linear-gradient(135deg,#0288d1 0%,#00acc1 55%,#26a69a 100%); color:#fff; padding:20px 22px; position:relative; overflow:hidden; }
    .hero::after { content:""; position:absolute; right:-46px; top:-46px; width:150px; height:150px; border-radius:50%; background:rgba(255,255,255,.14); }
    .hero-kicker { font-size:10.5px; font-weight:700; letter-spacing:2.5px; opacity:.92; text-transform:uppercase; position:relative; z-index:1; }
    .hero-title { font-size:26px; font-weight:800; margin-top:4px; position:relative; z-index:1; }
    .hero-meta { display:flex; gap:8px; margin-top:10px; position:relative; z-index:1; flex-wrap:wrap; }
    .pill { background:rgba(255,255,255,.22); border:1px solid rgba(255,255,255,.38); border-radius:999px; padding:4px 11px; font-size:11.5px; font-weight:700; }
    .pill.live { background:#fff; color:#01579b; border-color:#fff; }
    .body { padding:12px 14px 14px; }
    .placeholder { padding:10px 8px 6px; text-align:center; color:#6a7f92; font-size:12px; line-height:1.7; }
    .note { text-align:center; color:#93a5b4; font-size:10.5px; padding:12px 14px 14px; line-height:1.6; }
    .sync-error { margin:0 0 10px; padding:9px 11px; background:#fef2f2; border:1px solid #f1c6c2; border-radius:9px; font-size:11.5px; line-height:1.55; color:#b42318; font-weight:600; }
    .zones { display:flex; flex-direction:column; gap:11px; }
    .zone { border-radius:18px; border:1px solid #e5eef5; background:linear-gradient(180deg,#ffffff,#f6fafd); padding:13px 14px; transition:transform .2s, box-shadow .2s, border-color .2s, background .2s; }
    .zone:hover { transform:translateY(-1px); box-shadow:0 6px 18px rgba(11,58,92,.10); }
    .zone.is-watering { border-color:#bfe4d2; box-shadow:0 8px 22px rgba(26,120,80,.13); background:linear-gradient(180deg,#f3fcf8,#eef8f1); }
    .zone-head { display:flex; align-items:center; gap:10px; }
    .z-ico { width:44px; height:44px; border-radius:14px; background:linear-gradient(135deg,#e3f2fd,#d7eefb); display:flex; align-items:center; justify-content:center; font-size:22px; flex:0 0 auto; }
    .zone.is-watering .z-ico { background:linear-gradient(135deg,#d9f6e8,#c9f0dd); animation:bob 1.5s ease-in-out infinite; }
    @keyframes bob { 50% { transform:translateY(-5px); } }
    .z-name-wrap { flex:1; min-width:0; }
    .z-name { font-size:15.5px; font-weight:800; color:#0b3a5c; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .z-sub { font-size:11px; color:#6a7f92; margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .z-timer { text-align:right; font-variant-numeric:tabular-nums; flex:0 0 auto; }
    .z-timer .t { font-size:22px; font-weight:800; color:#0b3a5c; letter-spacing:.5px; }
    .zone.is-watering .z-timer .t { color:#147a44; }
    .z-timer .cap { font-size:9.5px; letter-spacing:1.5px; color:#93a5b4; text-transform:uppercase; margin-top:2px; }
    .z-meta { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:11px; }
    .z-meta .m { background:#eef6fb; border:1px solid #dcebf5; border-radius:12px; padding:8px 10px; }
    .z-meta .m .k { font-size:10px; font-weight:700; letter-spacing:1.5px; color:#6a7f92; }
    .z-meta .m .v { font-size:14.5px; font-weight:800; color:#0b3a5c; margin-top:3px; font-variant-numeric:tabular-nums; }
    .z-foot { display:flex; align-items:center; gap:10px; margin-top:11px; }
    .badges { display:flex; gap:5px; flex-wrap:wrap; flex:1; }
    .badge { font-size:10.5px; font-weight:700; padding:4px 9px; border-radius:999px; background:#f0f4f8; color:#7d8fa0; }
    .badge.on { background:#d9f6e8; color:#147a44; }
    .dip { width:62px; height:32px; border-radius:999px; border:0; cursor:pointer; position:relative; background:#b8c3cd; transition:background .25s; box-shadow:inset 0 2px 5px rgba(0,0,0,.18); flex:0 0 auto; }
    .dip.on { background:linear-gradient(135deg,#00acc1,#0288d1); }
    .dip .knob { position:absolute; top:3px; left:3px; width:26px; height:26px; border-radius:50%; background:#fff; transition:left .25s; box-shadow:0 2px 6px rgba(0,0,0,.28); }
    .dip.on .knob { left:33px; }
    .dip:disabled { opacity:.4; cursor:not-allowed; }
    @media (max-width:420px) { .z-meta { grid-template-columns:1fr; } .z-timer .t { font-size:19px; } }
    .master-bar { margin:0 0 11px; border-radius:16px; background:linear-gradient(135deg,#0b3a5c,#01579b); color:#fff; padding:12px 14px; display:flex; align-items:center; gap:12px; }
    .master-bar .mt { flex:1; min-width:0; }
    .master-bar .l { font-size:10.5px; opacity:.85; font-weight:700; letter-spacing:1.5px; }
    .master-bar .v { font-size:16.5px; font-weight:800; margin-top:3px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .master-bar .master-ico { font-size:26px; flex:0 0 auto; }
    .master-timer { text-align:center; flex:0 0 auto; font-variant-numeric:tabular-nums; }
    .master-timer .t { font-size:24px; font-weight:800; letter-spacing:.5px; }
    .master-timer .cap { font-size:9px; letter-spacing:1.5px; opacity:.85; margin-top:2px; text-transform:uppercase; }
    .linked-steps { display:flex; flex-direction:column; gap:7px; }
    .linked-step { display:grid; grid-template-columns:30px 1fr auto; align-items:center; gap:10px; border-radius:14px; padding:9px 11px; border:1px solid #e5eef5; background:#fdfefe; }
    .linked-step.done { background:#eefaf1; border-color:#c6e7cf; }
    .linked-step.active { background:linear-gradient(135deg,#fdf0d7,#fce8c5); border-color:#f5d9a5; box-shadow:0 4px 12px rgba(180,140,40,.16); }
    .linked-step .num { width:26px; height:26px; border-radius:9px; background:#e5eef5; color:#6a7f92; font-size:11px; font-weight:800; display:flex; align-items:center; justify-content:center; }
    .linked-step.done .num { background:#1b8a50; color:#fff; }
    .linked-step.active .num { background:#e08a00; color:#fff; }
    .linked-step .st { font-size:11px; font-weight:800; color:#6a7f92; text-align:right; font-variant-numeric:tabular-nums; }
    .linked-step.active .st { color:#b36800; }
    .linked-step.done .st { color:#1b8a50; }
    .linked-step .n { font-size:13.5px; font-weight:700; color:#0b3a5c; }
    .linked-step .n small { display:block; font-size:10.5px; color:#6a7f92; font-weight:500; margin-top:2px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .step-note { margin-top:11px; display:grid; grid-template-columns:1fr 1fr; gap:8px; }
    @media (max-width:420px) { .step-note { grid-template-columns:1fr; } }
  `;

  const EDITOR_STYLES = `
    :host { display:block; font-family: "PingFang TC","Microsoft JhengHei","Segoe UI",sans-serif; color:#14283a; }
    .editor { padding:14px; display:flex; flex-direction:column; gap:12px; }
    h2 { font-size:16px; margin:0; font-weight:800; color:#01579b; }
    .notice { padding:9px 11px; background:#ecf9f7; border:1px solid #b9e6de; border-radius:9px; font-size:11.5px; color:#0c5b50; line-height:1.6; }
    .error { padding:9px 11px; background:#fef2f2; border:1px solid #f1c6c2; border-radius:9px; font-size:11.5px; color:#b42318; line-height:1.6; }
    .field { display:flex; flex-direction:column; gap:5px; }
    .field label { font-size:12px; font-weight:700; color:#3c5266; }
    .field input[type=text], .field input[type=number], .field select { width:100%; min-height:42px; padding:8px 10px; border:1px solid #d8e2ea; border-radius:9px; font:inherit; color:#14283a; background:#fff; box-sizing:border-box; }
    .field input:focus, .field select:focus { outline:2px solid #00acc1; outline-offset:0; border-color:#00acc1; }
    .grid-2 { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
    .zones { display:flex; flex-direction:column; gap:10px; }
    .zone-card { border:1px solid #dbe4ec; border-radius:12px; padding:10px; background:#fafcfe; display:flex; flex-direction:column; gap:8px; }
    .zone-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
    .zone-head strong { font-size:13px; color:#14283a; }
    .zone-head .zone-actions { display:flex; gap:6px; }
    button { font:inherit; font-weight:700; cursor:pointer; border-radius:9px; padding:8px 12px; border:1px solid #d8e2ea; background:#fff; color:#14283a; min-height:36px; }
    button:hover:not(:disabled) { border-color:#00acc1; color:#01579b; }
    button:disabled { opacity:.4; cursor:not-allowed; }
    button.danger { color:#b42318; border-color:#f1c6c2; }
    button.danger:hover:not(:disabled) { background:#fef3f2; border-color:#b42318; color:#b42318; }
    button.primary { background:#0288d1; border-color:#0288d1; color:#fff; }
    button.primary:hover { background:#0277bd; border-color:#0277bd; color:#fff; }
    .zone-grid { display:grid; grid-template-columns:1fr 1fr; gap:8px 10px; }
    .zone-grid .field.full { grid-column:1 / -1; }
    .row { display:flex; gap:8px; align-items:center; }
    .row.spaced { justify-content:space-between; }
    .empty { padding:18px 10px; text-align:center; color:#7a8d9e; font-size:13px; border:1px dashed #dbe4ec; border-radius:12px; }
    ha-entity-picker { display:block; min-height:40px; width:100%; }
    @media (max-width:520px) { .grid-2, .zone-grid { grid-template-columns:1fr; } }
  `;

  const PHASE_LABEL = {
    valve_opening: "開啟閥門",
    watering: "澆灌中",
    valve_closing: "關閉閥門",
    pause: "間隔",
    idle: "閒置",
    error: "失敗",
  };

  const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function cleanZone(zone, fallbackName, index) {
    const z = zone && typeof zone === "object" ? zone : {};
    const interval = Number(z.interval);
    const duration = Number(z.duration);
    return {
      id: typeof z.id === "string" && z.id.trim() ? z.id.trim() : `zone-${index + 1}`,
      name: typeof z.name === "string" && z.name.trim() ? z.name.trim() : fallbackName,
      valve: typeof z.valve === "string" ? z.valve.trim() : "",
      motor: typeof z.motor === "string" && z.motor.trim() ? z.motor.trim() : null,
      interval: Number.isFinite(interval) && interval >= 0 ? Math.round(interval) : 3600,
      duration: Number.isFinite(duration) && duration >= 0 ? Math.round(duration) : 90,
    };
  }

  function clean(value) {
    const zones = Array.isArray(value?.zones) ? value.zones : [];
    const interval = Number(value?.shared_interval);
    const duration = Number(value?.shared_duration);
    return {
      type: "custom:uninus-irrigation-card",
      entry_id: typeof value?.entry_id === "string" ? value.entry_id.trim() : "",
      name: typeof value?.name === "string" && value.name.trim() ? value.name.trim() : "第一場育苗區",
      mode: value?.mode === "linked" ? "linked" : "independent",
      zones: zones.map((z, i) => cleanZone(z, `區域 ${i + 1}`, i)),
      shared_interval: Number.isFinite(interval) && interval >= 0 ? Math.round(interval) : 3600,
      shared_duration: Number.isFinite(duration) && duration >= 0 ? Math.round(duration) : 90,
    };
  }

  const notify = (element) => element.dispatchEvent(new CustomEvent("config-changed", {
    bubbles: true,
    composed: true,
    detail: { config: clean(element.config) },
  }));

  class UninusIrrigationCard extends HTMLElement {
    static getStubConfig() {
      return {
        entry_id: "",
        name: "第一場育苗區",
        mode: "independent",
        shared_interval: 3600,
        shared_duration: 90,
        zones: [],
      };
    }

    static getConfigElement() {
      return document.createElement(EDITOR_TAG);
    }

    constructor() {
      super();
      this._syncError = "";
      this._lastSyncAttempt = 0;
    }

    connectedCallback() {
      // Periodic refresh keeps the card alive across transient WebSocket
      // failures (e.g. right after HA startup) even when nothing ticks.
      this._refreshTimer = setInterval(() => {
        if (this.config && this.config.entry_id) this._refresh();
      }, 10000);
    }

    disconnectedCallback() {
      if (this._refreshTimer) clearInterval(this._refreshTimer);
      this._refreshTimer = null;
    }

    setConfig(config) {
      if (!config || typeof config !== "object") throw new Error("Card requires a config object");
      const next = clean(config);
      if (this.config && JSON.stringify(next) === JSON.stringify(clean(this.config))) return;
      this.config = next;
      this._lastSynced = null;
      this._lastError = false;
      this._syncError = "";
      this._lastSyncAttempt = 0;
      this._refresh();
    }

    set hass(hass) {
      this._hass = hass;
      if (this.config) {
        this._syncField();
        this._refresh();
      }
    }

    _syncPayload() {
      if (!this.config.entry_id) return null;
      return {
        entry_id: this.config.entry_id,
        name: this.config.name,
        mode: this.config.mode,
        zones: this.config.zones.map((z) => ({ ...z })),
        shared_interval: this.config.shared_interval,
        shared_duration: this.config.shared_duration,
      };
    }

    _validateZones() {
      const zones = this.config?.zones ?? [];
      for (let i = 0; i < zones.length; i++) {
        const z = zones[i];
        if (!z || typeof z.valve !== "string" || !z.valve.trim()) {
          return `第 ${i + 1} 區電磁閥 未設定實體`;
        }
      }
      return "";
    }

    _syncField() {
      const payload = this._syncPayload();
      if (!payload) {
        this._lastSynced = null;
        this._syncError = "";
        return;
      }
      const key = JSON.stringify(payload);
      const invalid = this._validateZones();
      if (invalid) {
        // Invalid config: don't fire the service — show the problem in the
        // card instead of a hard toast.
        this._lastSynced = key;
        this._lastSyncAttempt = Date.now();
        this._syncError = invalid;
        return;
      }
      if (key === this._lastSynced && !this._syncError) return; // already synced
      if (this._syncError && Date.now() - this._lastSyncAttempt < 15000) return; // backoff after failure
      this._lastSynced = key;
      this._lastSyncAttempt = Date.now();
      this._syncError = "";
      if (!this._hass || !this._hass.callService) return;
      const payloadCopy = JSON.parse(JSON.stringify(payload));
      this._hass.callService("uninus_irrigation_control", "sync_field", payloadCopy)
        .then(() => {
          this._syncError = "";
        })
        .catch((err) => {
          console.warn("[uninus-irrigation] sync_field failed:", err);
          this._syncError = `同步失敗：${err?.message || String(err)}`;
        });
    }

    async _fetchSnapshot() {
      if (!this._hass || !this._hass.callWS) return null;
      if (!this.config || !this.config.entry_id) return null;
      try {
        return await this._hass.callWS({
          type: "uninus_irrigation_control/get",
          entry_id: this.config.entry_id,
        });
      } catch (err) {
        console.warn("[uninus-irrigation] snapshot failed:", err);
        return null;
      }
    }

    async _refresh() {
      const snap = await this._fetchSnapshot();
      this._lastSnapshot = snap;
      this._lastError = snap === null && !!this.config.entry_id;
      this.render(snap);
    }

    render(snap) {
      const config = this.config;
      if (!config) return;
      const name = config.name;
      const mode = config.mode;
      const modeLabel = mode === "linked" ? "連動模式" : "獨立模式";
      const modeMode = mode === "linked" ? "依序澆灌" : "各區獨立";
      const missingEntryId = !config.entry_id;
      const hass = this._hass;

      const fmt = (s) => {
        s = Math.max(0, Math.round(Number(s) || 0));
        return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
      };
      const fmtInterval = (s) => {
        s = Math.max(0, Math.round(Number(s) || 0));
        return s >= 60 ? `${Math.round(s / 60)} 分` : `${s} 秒`;
      };

      const style = document.createElement("style");
      style.textContent = STYLES;

      const card = document.createElement("div");
      card.className = "card";

      // ── Hero ────────────────────────────────────────────────────────────
      const hero = document.createElement("div");
      hero.className = "hero";
      const kicker = document.createElement("div");
      kicker.className = "hero-kicker";
      kicker.textContent = modeLabel;
      const title = document.createElement("div");
      title.className = "hero-title";
      title.textContent = name;
      const meta = document.createElement("div");
      meta.className = "hero-meta";
      const live = document.createElement("span");
      live.className = "pill live";
      if (missingEntryId) {
        live.textContent = "未設定場域";
      } else if (snap) {
        if (mode === "linked") {
          live.textContent = snap.enabled ? `澆灌中 · ${PHASE_LABEL[snap.phase] || snap.phase || "澆灌中"}` : "閒置";
        } else {
          const zones = snap.zones || [];
          const watering = zones.some((z) => z.phase === "watering");
          const error = zones.some((z) => z.phase === "error");
          const anythingOn = zones.some((z) => z.enabled || z?.phase === "valve_opening" || z?.phase === "valve_closing");
          if (watering) live.textContent = "澆灌中 · 澆灌中";
          else if (error) live.textContent = "錯誤 · 閥門未開啟";
          else if (anythingOn) live.textContent = "啟動中";
          else live.textContent = "閒置";
        }
      } else if (this._lastError) {
        live.textContent = "狀態載入失敗";
      } else {
        live.textContent = "狀態載入中…";
      }
      const modePill = document.createElement("span");
      modePill.className = "pill";
      modePill.textContent = modeMode;
      meta.appendChild(live);
      meta.appendChild(modePill);
      hero.appendChild(kicker);
      hero.appendChild(title);
      hero.appendChild(meta);
      card.appendChild(hero);

      // ── Body ────────────────────────────────────────────────────────────
      const body = document.createElement("div");
      body.className = "body";

      if (this._syncError) {
        const syncError = document.createElement("div");
        syncError.className = "sync-error";
        syncError.textContent = this._syncError;
        body.appendChild(syncError);
      }

      const mkDip = (isOn, entityId, zoneLabel) => {
        const dip = document.createElement("button");
        dip.className = "dip" + (isOn ? " on" : "");
        dip.type = "button";
        dip.setAttribute("aria-label", `${zoneLabel} 開關`);
        dip.disabled = !entityId;
        const knob = document.createElement("span");
        knob.className = "knob";
        dip.appendChild(knob);
        if (entityId && hass) {
          dip.addEventListener("click", () => {
            const st = hass.states[entityId]?.state;
            const willOn = st !== "on";
            hass.callService("switch", willOn ? "turn_on" : "turn_off", { entity_id: entityId })
              .catch((err) => console.warn("[uninus-irrigation] switch toggle failed:", err));
          });
        }
        return dip;
      };

      if (missingEntryId) {
        const hint = document.createElement("div");
        hint.className = "placeholder";
        hint.textContent = "請先在卡片設定中選擇要顯示的場域（entry）。場域需要先在「設定 → 裝置與服務 → UNiNUS Irrigation Control」建立。";
        body.appendChild(hint);
      } else if (snap && Array.isArray(snap.zones)) {
        if (mode === "linked") {
          // ── Linked mode: master bar + ordered steps ──
          const fieldSwitchId = snap.switch_entity_id;
          const fieldState = fieldSwitchId ? hass?.states?.[fieldSwitchId]?.state : undefined;
          const fieldOn = fieldState === "on";
          const master = document.createElement("div");
          master.className = "master-bar";
          const mIco = document.createElement("div");
          mIco.className = "master-ico";
          mIco.textContent = "🌀";
          const mt = document.createElement("div");
          mt.className = "mt";
          const ml = document.createElement("div");
          ml.className = "l";
          ml.textContent = "場域連動開關";
          const mv = document.createElement("div");
          mv.className = "v";
          const currentZone = Array.isArray(snap.zones) ? snap.zones.find((z) => z.status === "active") : null;
          mv.textContent = fieldOn ? (currentZone ? `${currentZone.name} · 依序澆灌中` : "開啟 · 依序澆灌中") : "未啟動";
          mt.appendChild(ml);
          mt.appendChild(mv);
          master.appendChild(mIco);
          master.appendChild(mt);
          if (fieldOn && snap.remaining > 0) {
            const mtWrap = document.createElement("div");
            mtWrap.className = "master-timer";
            const mtT = document.createElement("div");
            mtT.className = "t";
            mtT.textContent = fmt(snap.remaining);
            const mtCap = document.createElement("div");
            mtCap.className = "cap";
            mtCap.textContent = snap.phase === "pause" ? "間隔倒數" : "持續倒數";
            mtWrap.appendChild(mtT);
            mtWrap.appendChild(mtCap);
            master.appendChild(mtWrap);
          }
          master.appendChild(mkDip(fieldOn, fieldSwitchId, "場域"));
          body.appendChild(master);

          const steps = document.createElement("div");
          steps.className = "linked-steps";
          snap.zones.forEach((zone, i) => {
            const step = document.createElement("div");
            const status = zone.status || "pending";
            step.className = "linked-step" + (status === "done" ? " done" : status === "active" ? " active" : "");
            const num = document.createElement("span");
            num.className = "num";
            num.textContent = status === "done" ? "✓" : String(i + 1);
            const n = document.createElement("div");
            n.className = "n";
            n.textContent = zone.name;
            const sub = document.createElement("small");
            const valveTxt = zone.valve_on ? "電磁閥 ✓" : "電磁閥 …";
            const motorTxt = zone.motor_bound ? (zone.motor_on ? "馬達 ✓" : "馬達 …") : "馬達未綁定";
            sub.textContent = `${valveTxt} · ${motorTxt}`;
            n.appendChild(sub);
            const st = document.createElement("span");
            st.className = "st";
            if (status === "done") st.textContent = "已完成";
            else if (status === "active") st.textContent = snap.remaining > 0 ? fmt(snap.remaining) : "進行中";
            else st.textContent = "待機";
            step.appendChild(num);
            step.appendChild(n);
            step.appendChild(st);
            steps.appendChild(step);
          });
          body.appendChild(steps);

          const meta = document.createElement("div");
          meta.className = "step-note";
          const mkMeta = (label, value) => {
            const m = document.createElement("div");
            m.className = "m";
            const k = document.createElement("div");
            k.className = "k";
            k.textContent = label;
            const v = document.createElement("div");
            v.className = "v";
            v.textContent = value;
            m.appendChild(k);
            m.appendChild(v);
            return m;
          };
          const mi = mkMeta("共用間隔", fmtInterval(snap.shared_interval ?? config.shared_interval));
          const md = mkMeta("共用持續", fmt(snap.shared_duration ?? config.shared_duration));
          meta.appendChild(mi);
          meta.appendChild(md);
          body.appendChild(meta);
        } else {
          // ── Independent mode: per-zone cards + dips ──
          const list = document.createElement("div");
          list.className = "zones";
          for (const zone of snap.zones) {
            const zoneSwitchId = zone.switch_entity_id;
            const zonest = zoneSwitchId ? hass?.states?.[zoneSwitchId]?.state : undefined;
            const isOn = zonest === "on";
            const isWatering = !!zone.enabled && zone.phase === "watering";
            const idle = !isOn;

            const zoneEl = document.createElement("div");
            zoneEl.className = "zone" + (isWatering ? " is-watering" : "");

            const head = document.createElement("div");
            head.className = "zone-head";
            const ico = document.createElement("div");
            ico.className = "z-ico";
            ico.textContent = isWatering ? "💧" : "🌿";
            const nameWrap = document.createElement("div");
            nameWrap.className = "z-name-wrap";
            const zname = document.createElement("div");
            zname.className = "z-name";
            zname.textContent = zone.name;
            const zsub = document.createElement("div");
            zsub.className = "z-sub";
            zsub.textContent = zone.motor_bound ? `電磁閥 ${zone.valve} · 馬達 ${zone.motor}` : `電磁閥 ${zone.valve} · 馬達未綁定`;
            nameWrap.appendChild(zname);
            nameWrap.appendChild(zsub);
            const timer = document.createElement("div");
            timer.className = "z-timer";
            const t = document.createElement("div");
            t.className = "t";
            const cap = document.createElement("div");
            cap.className = "cap";
            const phase = zone.phase || "idle";
            if (zone.remaining > 0 && (phase === "watering" || phase === "pause")) {
              t.textContent = fmt(zone.remaining);
              cap.textContent = phase === "pause" ? "間隔倒數" : "持續倒數";
            } else if (phase === "error") {
              t.textContent = "錯誤";
              cap.textContent = "閥門未確認";
            } else if (phase === "valve_opening") {
              t.textContent = "—";
              cap.textContent = "閥門開啟中";
            } else if (phase === "valve_closing") {
              t.textContent = "—";
              cap.textContent = "閥門關閉中";
            } else if (phase === "watering" || (isOn && (phase === "watering" || phase === "valve_opening" || phase === "valve_closing"))) {
              t.textContent = "—";
              cap.textContent = "進行中";
            } else if (isOn) {
              t.textContent = "—";
              cap.textContent = "啟動中";
            } else {
              t.textContent = "待機";
              cap.textContent = "—";
            }
            timer.appendChild(t);
            timer.appendChild(cap);
            head.appendChild(ico);
            head.appendChild(nameWrap);
            head.appendChild(timer);

            const metaRow = document.createElement("div");
            metaRow.className = "z-meta";
            const mkMeta = (label, value) => {
              const m = document.createElement("div");
              m.className = "m";
              const k = document.createElement("div");
              k.className = "k";
              k.textContent = label;
              const v = document.createElement("div");
              v.className = "v";
              v.textContent = value;
              m.appendChild(k);
              m.appendChild(v);
              return m;
            };
            const mi = mkMeta("間隔", fmtInterval(zone.interval));
            const md = mkMeta("持續", fmt(zone.duration));
            metaRow.appendChild(mi);
            metaRow.appendChild(md);

            const foot = document.createElement("div");
            foot.className = "z-foot";
            const badges = document.createElement("div");
            badges.className = "badges";
            const valve = document.createElement("span");
            valve.className = "badge" + (zone.valve_on ? " on" : "");
            valve.textContent = "💧 電磁閥";
            badges.appendChild(valve);
            if (zone.motor_bound) {
              const motor = document.createElement("span");
              motor.className = "badge" + (zone.motor_on ? " on" : "");
              motor.textContent = "⚙ 馬達";
              badges.appendChild(motor);
            } else {
              const none = document.createElement("span");
              none.className = "badge";
              none.textContent = "馬達未綁定";
              badges.appendChild(none);
            }
            foot.appendChild(badges);
            foot.appendChild(mkDip(isOn, zoneSwitchId, zone.name));

            zoneEl.appendChild(head);
            zoneEl.appendChild(metaRow);
            zoneEl.appendChild(foot);
            list.appendChild(zoneEl);
          }
          body.appendChild(list);
        }
      } else if (!snap && this._lastError) {
        const note = document.createElement("div");
        note.className = "placeholder";
        note.textContent = "無法取得場域狀態（條目未載入或 WebSocket 錯誤）";
        body.appendChild(note);
      }

      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "狀態來自場域條目 · UNiNUS Irrigation Card";
      card.appendChild(body);
      card.appendChild(note);

      this.replaceChildren(style, card);
    }
  }

  class IrrigationCardEditor extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this.config = null;
      this.entries = null;
      this.error = "";
      this._shadowRootBound = false;
      this._readRequest = 0;
    }

    connectedCallback() {
      this._bind();
      this._loadEntries();
    }

    set hass(hass) {
      this._hass = hass;
      // Keep pickers wired to the latest hass without re-rendering: a full
      // _render() would destroy any open entity-picker menu on every state tick.
      this._syncPickers();
      if (this.config && !this.entries) this._loadEntries();
    }

    _syncPickers() {
      if (!this.shadowRoot) return;
      this.shadowRoot.querySelectorAll("ha-entity-picker").forEach((picker) => {
        picker.hass = this._hass;
      });
    }

    get hass() {
      return this._hass;
    }

    setConfig(config) {
      const next = clean(config);
      if (this.config && JSON.stringify(next) === JSON.stringify(clean(this.config))) return;
      this.config = next;
      this._render();
    }

    invalidate() {
      // no-op; kept for symmetry
    }

    _loadEntries() {
      if (!this._hass || !this._hass.callWS) {
        this.entries = [];
        this._render();
        return Promise.resolve();
      }
      const request = ++this._readRequest;
      this.error = "";
      return this._hass.callWS({ type: "uninus_irrigation_control/list" })
        .then((list) => {
          if (request !== this._readRequest) return;
          this.entries = Array.isArray(list) ? list : [];
          if (this.config && !this.config.entry_id && this.entries.length) {
            this.config.entry_id = this.entries[0].entry_id;
            notify(this);
          }
          this._render();
        })
        .catch((err) => {
          if (request !== this._readRequest) return;
          console.warn("[uninus-irrigation] list failed:", err);
          this.entries = [];
          this.error = "無法讀取場域清單：請確認場域條目已存在";
          this._render();
        });
    }

    _notify() {
      notify(this);
    }

    _setField(field, value) {
      if (!this.config) return;
      this.config[field] = value;
      this._notify();
    }

    _setZoneField(index, field, value) {
      if (!this.config) return;
      const zones = [...this.config.zones];
      if (!zones[index]) return;
      zones[index] = { ...zones[index], [field]: value };
      this.config.zones = zones;
      this._notify();
    }

    _addZone() {
      if (!this.config) return;
      this.config.zones = [...this.config.zones, cleanZone({}, `區域 ${this.config.zones.length + 1}`, this.config.zones.length)];
      this._notify();
      this._render();
    }

    _removeZone(index) {
      if (!this.config) return;
      if (index < 0 || index >= this.config.zones.length) return;
      this.config.zones = this.config.zones.filter((_, i) => i !== index);
      this._notify();
      this._render();
    }

    _moveZone(index, offset) {
      if (!this.config) return;
      const next = index + offset;
      if (next < 0 || next >= this.config.zones.length) return;
      const zones = [...this.config.zones];
      [zones[index], zones[next]] = [zones[next], zones[index]];
      this.config.zones = zones;
      this._notify();
      this._render();
    }

    _entryMarkup() {
      const entries = this.entries ?? [];
      const current = this.config?.entry_id || "";
      const options = entries.map((entry) => {
        const sel = entry.entry_id === current ? " selected" : "";
        const loaded = entry.loaded ? "" : "（未載入）";
        return `<option value="${escapeHTML(entry.entry_id)}"${sel}>${escapeHTML(entry.name)}${escapeHTML(loaded)}</option>`;
      }).join("");
      const savedMissing = current && !entries.some((e) => e.entry_id === current)
        ? `<option value="${escapeHTML(current)}" selected disabled>已儲存場域不存在</option>`
        : "";
      const empty = !entries.length
        ? `<option value="">尚無場域（請先建立）</option>`
        : "";
      return `<div class="field"><label>場域</label><select aria-label="場域" data-field="entry_id"><option value="">請選擇場域</option>${savedMissing}${options}${empty}</select></div>`;
    }

    _zonesMarkup() {
      const zones = this.config?.zones ?? [];
      const linked = this.config?.mode === "linked";
      if (!zones.length) return `<div class="empty">尚未設定區域（可點下方「＋ 新增區域」）</div>`;
      return zones.map((zone, index) => {
        const headAction = linked
          ? `<button data-action="up" data-index="${index}" ${index === 0 ? "disabled" : ""} aria-label="上移">↑</button><button data-action="down" data-index="${index}" ${index === zones.length - 1 ? "disabled" : ""} aria-label="下移">↓</button>`
          : "";
        const timeField = linked
          ? `<div class="field"><label>區域持續時間（秒）</label><input type="number" min="0" step="10" data-field="duration" data-index="${index}" value="${escapeHTML(zone.duration)}"></div>`
          : `<div class="field"><label>間隔（秒）</label><input type="number" min="0" step="60" data-field="interval" data-index="${index}" value="${escapeHTML(zone.interval)}"></div><div class="field"><label>持續時間（秒）</label><input type="number" min="0" step="10" data-field="duration" data-index="${index}" value="${escapeHTML(zone.duration)}"></div>`;
        return `<div class="zone-card">
            <div class="zone-head">
              <strong>區域 ${index + 1}</strong>
              <div class="zone-actions">
                ${headAction}
                <button class="danger" data-action="remove" data-index="${index}" aria-label="移除區域">✕</button>
              </div>
            </div>
            <div class="zone-grid">
              <div class="field"><label>名稱</label><input type="text" data-field="name" data-index="${index}" value="${escapeHTML(zone.name)}"></div>
              ${timeField}
              <div class="field full"><label>電磁閥（switch 實體，必填）</label><ha-entity-picker aria-label="電磁閥" data-field="valve" data-index="${index}"></ha-entity-picker></div>
              <div class="field full"><label>馬達（switch 實體，選填）</label><ha-entity-picker aria-label="馬達" data-field="motor" data-index="${index}"></ha-entity-picker></div>
            </div>
          </div>`;
      }).join("");
    }

    _render() {
      if (!this.shadowRoot) return;
      const config = this.config;
      if (!config) {
        this.shadowRoot.innerHTML = `<style>${EDITOR_STYLES}</style><section class="editor"><h2>UNiNUS Irrigation 卡片</h2><div class="notice">尚未設定卡片</div></section>`;
        return;
      }
      if (this.error) {
        this.shadowRoot.innerHTML = `<style>${EDITOR_STYLES}</style><section class="editor"><h2>UNiNUS Irrigation 卡片</h2><div class="error">${escapeHTML(this.error)}</div></section>`;
        return;
      }
      if (this.entries === null && !config.entry_id) {
        this.shadowRoot.innerHTML = `<style>${EDITOR_STYLES}</style><section class="editor"><h2>UNiNUS Irrigation 卡片</h2><div class="notice">正在讀取場域清單…</div></section>`;
        return;
      }
      const linked = config.mode === "linked";
      this.shadowRoot.innerHTML = `<style>${EDITOR_STYLES}</style><section class="editor">
        <h2>UNiNUS Irrigation 卡片</h2>
        <div class="notice">場域由「設定 → 裝置與服務 → UNiNUS Irrigation Control」建立。此處只設定卡片顯示的資訊、每區的閥門/馬達綁定與計時。</div>
        ${this._entryMarkup()}
        <div class="field"><label>場域名稱</label><input type="text" data-field="name" value="${escapeHTML(config.name)}"></div>
        <div class="field"><label>模式</label><select data-field="mode">
          <option value="independent"${config.mode === "independent" ? " selected" : ""}>獨立模式（每區獨立計時）</option>
          <option value="linked"${linked ? " selected" : ""}>連動模式（區域依序澆灌，共用間隔/時間）</option>
        </select></div>
        ${linked ? `<div class="grid-2">
          <div class="field"><label>共用間隔（秒）</label><input type="number" min="0" step="60" data-field="shared_interval" value="${escapeHTML(config.shared_interval)}"></div>
          <div class="field"><label>共用持續時間（秒）</label><input type="number" min="0" step="10" data-field="shared_duration" value="${escapeHTML(config.shared_duration)}"></div>
        </div>` : ""}
        <div class="field"><label>區域</label></div>
        <div class="zones">${this._zonesMarkup()}</div>
        <div class="row"><button class="primary" data-action="add">＋ 新增區域</button></div>
      </section>`;
      // Wire entity pickers after render (value is set via DOM property, never innerHTML)
      this.shadowRoot.querySelectorAll("ha-entity-picker").forEach((picker) => {
        const field = picker.dataset.field;
        const index = Number(picker.dataset.index);
        const zone = config.zones[index];
        picker.hass = this.hass;
        picker.allowCustomEntity = true;
        const initial = field === "motor" ? (zone?.motor || "") : (zone?.valve || "");
        picker.value = initial;
        picker.label = field === "motor" ? "馬達" : "電磁閥";
      });
    }

    _bind() {
      if (this._shadowRootBound) return;
      if (!this.shadowRoot) return;
      this._shadowRootBound = true;
      this.shadowRoot.addEventListener("input", (e) => this._handleField(e));
      this.shadowRoot.addEventListener("change", (e) => this._handleField(e));
      this.shadowRoot.addEventListener("value-changed", (e) => this._handlePicker(e));
      this.shadowRoot.addEventListener("click", (e) => this._handleClick(e));
    }

    _handleField(event) {
      const target = event.target;
      if (!target?.dataset) return;
      if (target.tagName === "HA-ENTITY-PICKER") return;
      const field = target.dataset.field;
      if (!field) return;
      const index = Number(target.dataset.index);
      if (target.tagName === "SELECT") {
        if (field === "entry_id" || field === "mode") {
          this._setField(field, target.value);
        }
        return;
      }
      if (field === "name" || field === "shared_interval" || field === "shared_duration") {
        this._setField(field, field === "name" ? target.value : Math.max(0, Math.round(Number(target.value) || 0)));
        return;
      }
      if (!Number.isNaN(index) && isZoneField(field)) {
        const value = field === "name" ? target.value : Math.max(0, Math.round(Number(target.value) || 0));
        this._setZoneField(index, field, value);
      }
    }

    _handlePicker(event) {
      const target = event.target;
      if (!target?.dataset) return;
      const field = target.dataset.field;
      if (field !== "valve" && field !== "motor") return;
      const index = Number(target.dataset.index);
      if (Number.isNaN(index)) return;
      const value = typeof event.detail?.value === "string" ? event.detail.value.trim() : "";
      if (field === "motor") {
        this._setZoneField(index, "motor", value || null);
      } else {
        this._setZoneField(index, "valve", value);
      }
    }

    _handleClick(event) {
      const button = event.target.closest?.("button[data-action]");
      if (!button) return;
      const action = button.dataset.action;
      const index = Number(button.dataset.index);
      if (action === "add") this._addZone();
      else if (action === "remove") this._removeZone(index);
      else if (action === "up") this._moveZone(index, -1);
      else if (action === "down") this._moveZone(index, 1);
    }
  }

  function isZoneField(field) {
    return field === "name" || field === "duration" || field === "interval";
  }

  if (!customElements.get(TAG)) customElements.define(TAG, UninusIrrigationCard);
  if (!customElements.get(EDITOR_TAG)) customElements.define(EDITOR_TAG, IrrigationCardEditor);

  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "uninus-irrigation-card")) {
    window.customCards.push({
      type: "uninus-irrigation-card",
      name: "UNiNUS Irrigation",
      description: "獨立/連動模式的場域灑水控制：即時狀態、倒數、閥門/馬達徽章，含自訂場域配置器。",
      preview: false,
    });
  }
})();
