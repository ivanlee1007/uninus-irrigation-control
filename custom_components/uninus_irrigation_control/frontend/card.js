/*
 * UNiNUS Irrigation Card.
 *
 * Displays one field's status: mode, countdown, valve/motor badges, and
 * per-zone state. The card configures zones through HA's native panel (native
 * card editor) only via sync_field — zones come from the entry's stored data.
 * The card re-renders when HA pushes states.
 */
(function () {
  "use strict";

  const TAG = "uninus-irrigation-card";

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
    .body { padding:14px; }
    .placeholder { padding:10px 8px 6px; text-align:center; color:#6a7f92; font-size:12px; line-height:1.7; }
    .note { text-align:center; color:#93a5b4; font-size:10.5px; padding:0 14px 14px; line-height:1.6; }
    .zones { display:flex; flex-direction:column; gap:6px; }
    .zone-row { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:9px 11px; background:#f7fafc; border:1px solid #e5edf3; border-radius:12px; }
    .zone-left { display:flex; flex-direction:column; gap:2px; min-width:0; }
    .zone-name { font-size:14px; font-weight:700; color:#14283a; }
    .zone-phase { font-size:11px; color:#6a7f92; }
    .badges { display:flex; gap:6px; flex:0 0 auto; }
    .badge { font-size:10.5px; font-weight:700; padding:3px 9px; border-radius:999px; border:1px solid #d8e2ea; color:#7a8d9e; background:#eef3f7; }
    .badge.on { background:#26a69a; border-color:#26a69a; color:#fff; }
    .badge.off { background:#eef3f7; border-color:#d8e2ea; color:#7a8d9e; }
    @media (max-width:420px) { .zone-row { flex-direction:column; align-items:flex-start; } .badges { align-self:stretch; } }
  `;

  const PHASE_LABEL = {
    valve_opening: "開啟閥門",
    watering: "澆灌中",
    valve_closing: "關閉閥門",
    pause: "間隔",
    idle: "閒置",
    error: "失敗",
  };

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

    static getConfigForm() {
      return {
        schema: [
          {
            name: "entry_id",
            label: "條目 ID（entry_id）",
            selector: { text: {} },
            computeHelper: () => "至「設定 → 裝置與服務 → UNiNUS Irrigation Control」的場域右上選單中點「複製條目 ID」。",
          },
          { name: "name", label: "場域名稱", selector: { text: {} }, default: "第一場育苗區" },
          {
            name: "mode", label: "模式",
            selector: {
              select: {
                options: [
                  { value: "independent", label: "獨立模式" },
                  { value: "linked", label: "連動模式" },
                ],
              },
            },
            default: "independent",
          },
          {
            name: "shared_interval", label: "共用間隔時間（秒）",
            selector: { number: { min: 0, step: 60 } },
            default: 3600,
            visible: { mode: "linked" },
          },
          {
            name: "shared_duration", label: "共用持續時間（秒）",
            selector: { number: { min: 0, step: 10 } },
            default: 90,
            visible: { mode: "linked" },
          },
        ],
      };
    }

    setConfig(config) {
      if (!config || typeof config !== "object") throw new Error("Card requires a config object");
      this.config = config;
      this._lastSynced = null;
      this._lastError = false;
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
        name: this.config.name || "第一場育苗區",
        mode: this.config.mode === "linked" ? "linked" : "independent",
        zones: Array.isArray(this.config.zones) ? this.config.zones : [],
        shared_interval: Number(this.config.shared_interval) || 3600,
        shared_duration: Number(this.config.shared_duration) || 90,
      };
    }

    _syncField() {
      const payload = this._syncPayload();
      if (!payload) {
        this._lastSynced = null;
        return;
      }
      const key = JSON.stringify(payload);
      if (key === this._lastSynced) return;
      this._lastSynced = key;
      if (!this._hass || !this._hass.callService) return;
      const payloadCopy = JSON.parse(JSON.stringify(payload));
      this._hass.callService("uninus_irrigation_control", "sync_field", payloadCopy)
        .catch((err) => {
          console.warn("[uninus-irrigation] sync_field failed:", err);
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
      const name = String(config.name || "第一場育苗區");
      const mode = config.mode === "linked" ? "linked" : "independent";
      const modeLabel = mode === "linked" ? "連動模式" : "獨立模式";
      const modeMode = mode === "linked" ? "依序澆灌" : "各區獨立";
      const missingEntryId = !config.entry_id;
      const style = document.createElement("style");
      style.textContent = STYLES;

      const card = document.createElement("div");
      card.className = "card";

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
        live.textContent = "未設定條目 ID";
      } else if (snap) {
        live.textContent = snap.enabled ? `澆灌中 · ${snap.phase}` : "閒置";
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

      const body = document.createElement("div");
      body.className = "body";

      if (missingEntryId) {
        const hint = document.createElement("div");
        hint.className = "placeholder";
        hint.textContent = "請先在條目 ID 欄填入 entry_id。可在場域建立後，在「設定 → 裝置與服務 → UNiNUS Irrigation Control」的場域右上選單中點「複製條目 ID」。";
        body.appendChild(hint);
      } else if (snap && Array.isArray(snap.zones)) {
        const list = document.createElement("div");
        list.className = "zones";
        for (const zone of snap.zones) {
          const row = document.createElement("div");
          row.className = "zone-row";
          const left = document.createElement("div");
          left.className = "zone-left";
          const zname = document.createElement("span");
          zname.className = "zone-name";
          zname.textContent = zone.name;
          const phase = document.createElement("span");
          phase.className = "zone-phase";
          phase.textContent = zone.enabled ? `${PHASE_LABEL[zone.phase] || zone.phase}${zone.remaining ? " · " + zone.remaining + "s" : ""}` : "閒置";
          left.appendChild(zname);
          left.appendChild(phase);
          const badges = document.createElement("div");
          badges.className = "badges";
          const valve = document.createElement("span");
          valve.className = "badge " + (zone.valve_on ? "on" : "off");
          valve.textContent = "閥門";
          badges.appendChild(valve);
          if (zone.motor_bound) {
            const motor = document.createElement("span");
            motor.className = "badge " + (zone.motor_on ? "on" : "off");
            motor.textContent = "馬達";
            badges.appendChild(motor);
          }
          row.appendChild(left);
          row.appendChild(badges);
          list.appendChild(row);
        }
        body.appendChild(list);
      } else if (!snap && this._lastError) {
        const note = document.createElement("div");
        note.className = "placeholder";
        note.textContent = "無法取得場域狀態（條目未載入或 WebSocket 錯誤）";
        body.appendChild(note);
      }

      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "狀態來自場域條目 · UNiNUS Irrigation Card · 0.3.2";
      card.appendChild(body);
      card.appendChild(note);

      this.replaceChildren(style, card);
    }
  }

  if (!customElements.get(TAG)) customElements.define(TAG, UninusIrrigationCard);

  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "uninus-irrigation-card")) {
    window.customCards.push({
      type: "uninus-irrigation-card",
      name: "UNiNUS Irrigation",
      description: "顯示灑水場域狀態：獨立/連動，區域間隔/持續計時，依 HA 原生卡片編輯模式提供設定。",
      preview: false,
    });
  }
})();
