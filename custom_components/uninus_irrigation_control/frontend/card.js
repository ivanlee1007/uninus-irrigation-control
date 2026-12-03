/*
 * UNiNUS Irrigation Card — skeleton.
 *
 * Renders a single-field status card. The cadence and zone definitions come
 * from the UNiNUS Irrigation Control integration; until the integration backend
 * is wired up, the card renders a demo placeholder (clearly labelled as such).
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
  `;

  class UninusIrrigationCard extends HTMLElement {
    static getStubConfig() {
      return {
        field_id: "",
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
            name: "field_id",
            label: "場域 ID（field_id）",
            selector: { text: {} },
            computeHelper: () => "請從 Settings → 裝置與服務 → UNiNUS Irrigation Control 建立的場域複製 field_id。",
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
      this.render();
    }

    set hass(hass) {
      this._hass = hass;
      if (this.config) {
        this._syncField();
        this.render();
      }
    }

    _syncPayload() {
      if (!this.config.field_id) return null;
      return {
        field_id: this.config.field_id,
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

    render() {
      const config = this.config;
      if (!config) return;
      const name = String(config.name || "第一場育苗區");
      const mode = config.mode === "linked" ? "linked" : "independent";
      const modeLabel = mode === "linked" ? "連動模式" : "獨立模式";
      const modeMode = mode === "linked" ? "依序澆灌" : "各區獨立";
      const missingFieldId = !config.field_id;

      const style = document.createElement("style");
      style.textContent = STYLES; // static, fixed content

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
      live.textContent = missingFieldId ? "未設定 field_id" : "後端已啟動 — 區域待接入";
      const modePill = document.createElement("span");
      modePill.className = "pill";
      modePill.textContent = modeMode;
      meta.appendChild(live);
      meta.appendChild(modePill);
      hero.appendChild(kicker);
      hero.appendChild(title);
      hero.appendChild(meta);

      const body = document.createElement("div");
      body.className = "body";
      const placeholder = document.createElement("div");
      placeholder.className = "placeholder";
      if (missingFieldId) {
        placeholder.textContent = "請先在場域 ID 欄填入 field_id。可在場域建立後，在 Settings → 裝置與服務 → UNiNUS Irrigation Control 中找到該場域並複製 field_id。";
      } else {
        placeholder.textContent = "區域設定／順序編排請透過下一版的自訂編輯器（drag reorder）；目前卡片僅顯示場域名稱與模式的設定。";
      }
      body.appendChild(placeholder);

      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "設定由 HA 原生面板設定頁完成 · UNiNUS Irrigation Card · 0.3.1";

      card.appendChild(hero);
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
