/*
 * Displays one irrigation entry. The card settings panel selects the entry and,
 * for administrators, edits the field (name, mode, timing, zones) through the
 * same admin-only sync_field path as the Reconfigure flow. The YAML never
 * carries zones or timing; the card never writes on render or refresh.
 */
(function () {
  "use strict";

  const TAG = "uninus-irrigation-card";
  const EDITOR_TAG = "uninus-irrigation-card-editor";

  const STYLES = `
    @keyframes uninus-irrigation-bob { 50% { transform:translateY(-5px); } }
    @keyframes uninus-irrigation-sprout-halo { 0% { box-shadow:0 0 0 0 rgba(102,187,106,.6); } 70% { box-shadow:0 0 0 12px rgba(102,187,106,0); } 100% { box-shadow:0 0 0 0 rgba(102,187,106,0); } }
    @keyframes uninus-irrigation-sprout-fall { 0% { opacity:0; transform:translateY(0) rotate(45deg) scale(.4); } 12% { opacity:1; transform:translateY(4px) rotate(45deg) scale(1); } 55% { opacity:1; transform:translateY(24px) rotate(45deg) scale(.95); } 64% { opacity:0; transform:translateY(28px) rotate(45deg) scale(.6); } 100% { opacity:0; transform:translateY(28px) rotate(45deg) scale(.6); } }
    @keyframes uninus-irrigation-sprout-splash { 0%,52% { opacity:0; transform:scale(.3); } 62% { opacity:.95; transform:scale(.9); } 80%,100% { opacity:0; transform:scale(1.5); } }
    @keyframes uninus-irrigation-sprout-sway { 0%,52% { transform:rotate(0) scale(1); } 62% { transform:rotate(-11deg) scale(1.12); } 72% { transform:rotate(9deg) scale(1.06); } 84% { transform:rotate(-4deg) scale(1.02); } 94%,100% { transform:rotate(0) scale(1); } }
    uninus-irrigation-card { display:block;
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
    .zone { border-radius:18px; border:1px solid #e5eef5; background:linear-gradient(180deg,#ffffff,#f6fafd); padding:13px 14px; transition:transform .2s, box-shadow .2s, border-color .2s, background .2s; }
    .zone:hover { transform:translateY(-1px); box-shadow:0 6px 18px rgba(11,58,92,.10); }
    .zone.is-watering { border-color:#bfe4d2; box-shadow:0 8px 22px rgba(26,120,80,.13); background:linear-gradient(180deg,#f3fcf8,#eef8f1); }
    .zone-head { display:flex; align-items:center; gap:10px; }
    .z-ico { width:44px; height:44px; border-radius:14px; background:linear-gradient(135deg,#e3f2fd,#d7eefb); display:flex; align-items:center; justify-content:center; font-size:22px; flex:0 0 auto; }
    .zone.is-watering .z-ico { background:linear-gradient(135deg,#d9f6e8,#c9f0dd); animation:uninus-irrigation-bob 1.5s ease-in-out infinite; }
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
    .master-bar { margin:0; border-radius:16px; background:linear-gradient(135deg,#0b3a5c,#01579b); color:#fff; padding:12px 14px; display:grid; grid-template-columns:minmax(0,1fr) auto auto; gap:8px 12px; align-items:center; }
    .master-bar .mt { flex:1; min-width:0; }
    .master-bar .l { font-size:10.5px; opacity:.85; font-weight:700; letter-spacing:1.5px; }
    .master-bar .v { white-space:normal; overflow-wrap:anywhere; font-size:clamp(17px,3.3cqi,25px); line-height:1.25; }
    .master-timer { min-width:0; text-align:left; font-variant-numeric:tabular-nums; }
    .master-timer .t { font:800 clamp(30px,8cqi,57px)/1.06 ui-monospace,Consolas,monospace; font-variant-numeric:tabular-nums; }
    .master-timer .cap { color:#e0f3ff; font-size:11px; letter-spacing:0; opacity:1; text-transform:uppercase; }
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
    .step-note { margin-top:11px; display:grid; grid-template-columns:1fr 1fr; gap:8px; }
    .card { container: irrigation-card / inline-size; }
    .hero::before { content:""; position:absolute; right:34px; bottom:-86px; width:190px; height:190px; border-radius:50%; background:#ffffff17; }
    .hero-title, .linked-step .n, .z-name { overflow-wrap:anywhere; }
    .hero-mode { background:#075482; border-color:#ffffff72; }
    .body { display:grid; gap:10px; min-width:0; }
    .master-bar { background:radial-gradient(ellipse at 78% -40%,#0288d14a,transparent 64%),linear-gradient(135deg,#0b3a5c,#01579b); }
    .master-stage { color:#e0f3ff; font-size:12px; margin-top:3px; }
    .master-bar .step-note { grid-column:1/-1; margin:0; grid-template-columns:repeat(2,minmax(0,1fr)); }
    .master-bar .m { min-width:0; padding:5px 7px; background:#ffffff1c; border:1px solid #ffffff25; border-radius:10px; }
    .master-bar .m .k { font-size:11px; color:#e0f3ff; }
    .master-bar .m .v { font-weight:800; font-variant-numeric:tabular-nums; }
    .countdown-bar { grid-column:1/-1; width:100%; height:6px; border:0; border-radius:8px; background:#ffffff30; overflow:hidden; }
    .countdown-fill { display:block; height:100%; width:0%; background:linear-gradient(90deg,#b7e6ff,#7ad9ff); border-radius:8px; transition:width .5s linear; }
    .sequence-title { margin:0; color:#516a7d; font-size:12px; font-weight:750; }
    .independent-summary { background:linear-gradient(180deg,#fff,#f6fafd); border:1px solid #e5eef5; border-radius:16px; padding:10px 12px; color:#0b3a5c; }
    .independent-summary strong { font-size:17px; }
    .round-fault { color:#b42318; font-weight:700; }
    .linked-steps,.zones { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr)); gap:7px; }
    .linked-step { min-width:0; grid-template-columns:minmax(0,1fr) auto; gap:6px 8px; align-content:start; border-top-width:3px; }
    .linked-step.done { border-top-color:#1b8a50; }
    .linked-step.failed { background:#fef2f2; border-color:#f1c6c2; border-top-color:#b42318; }
    .linked-step.failed .num { background:#fbe0dd; color:#b42318; }
    .linked-step.active .num { color:#1d180f; }
    .step-id { display:flex; align-items:center; gap:7px; min-width:0; }
    .linked-step .n { white-space:normal; min-width:0; }
    .linked-step .num { flex:none; }
    .step-state { display:inline-block; width:max-content; max-width:100%; margin-top:4px; border-radius:999px; padding:2px 7px; background:#f0f4f8; color:#516a7d; font-size:11px; font-weight:750; }
    .linked-step.active .step-state { background:#e08a0019; color:#844c00; }
    .linked-step.done .step-state { background:transparent; color:#147a44; }
    .linked-step.failed .step-state { background:transparent; color:#b42318; }
    .linked-step .st { color:#844c00; font:800 16px ui-monospace,Consolas,monospace; font-variant-numeric:tabular-nums; }
    .linked-step .step-meta { grid-column:1/-1; display:grid; grid-template-columns:1fr 1fr; gap:8px; }
    .linked-step .step-meta .sm { min-width:0; background:#eef6fb; border:1px solid #dcebf5; border-radius:10px; padding:6px 9px; }
    .linked-step .step-meta .sm .k { font-size:10px; font-weight:700; letter-spacing:1px; color:#6a7f92; text-transform:uppercase; }
    .linked-step .step-meta .sm .v { font-size:13.5px; font-weight:800; color:#0b3a5c; margin-top:2px; font-variant-numeric:tabular-nums; }
    .linked-step.active .step-meta .sm { background:#fff8ec; border-color:#f5e1b5; }
    .linked-step.active .step-meta .sm .v { color:#844c00; }
    .linked-step .badges { grid-column:1/-1; }
    .badge { color:#516a7d; }
    .badge.unknown { background:#fef2f2; color:#b42318; }
    .badge.on { color:#147a44; }
    .zone { min-width:0; padding:9px; }
    .zone .z-name,.zone .z-sub { white-space:normal; overflow-wrap:anywhere; }
    .zone .z-head { gap:6px; }
    .zone .z-ico { width:28px; height:28px; font-size:17px; border-radius:10px; }
    .zone .z-timer .t { font:800 17px ui-monospace,Consolas,monospace; }
    .zone .z-timer .cap { color:#516a7d; letter-spacing:0; }
    .zone .z-meta { grid-template-columns:repeat(2,minmax(0,1fr)); margin-top:7px; gap:5px; }
    .zone .z-meta .m { min-width:0; padding:5px 6px; }
    .zone .z-foot { margin-top:6px; gap:4px; flex-wrap:wrap; }
    .zone .z-foot .badges { min-width:0; }
    .badge { overflow-wrap:anywhere; }
    .dip { width:54px; height:44px; background:none; box-shadow:none; }
    .dip.on { background:none; }
    .dip::before { content:""; position:absolute; inset:8px 0; border-radius:999px; background:#b8c3cd; box-shadow:inset 0 2px 5px #0003; }
    .dip.on::before { background:linear-gradient(135deg,#00acc1,#0288d1); }
    .dip .knob { top:11px; width:22px; height:22px; }
    .dip.on .knob { left:29px; }
    .dip:focus-visible { outline:2px solid #0288d1; outline-offset:1px; }
    .master-bar .dip:focus-visible { outline-color:#e0f3ff; }
    .retry-stop { min-height:44px; border:1px solid #ffffff72; border-radius:9px; padding:4px 8px; background:#fff; color:#8f2017; font:inherit; font-size:12px; font-weight:750; cursor:pointer; }
    .retry-stop:disabled { opacity:.55; cursor:not-allowed; }
    .retry-stop:focus-visible { outline:2px solid #e0f3ff; outline-offset:2px; }
    .note { color:#516a7d; padding-top:0; }
    .sprout-badge { width:40px; height:40px; border-radius:13px; position:relative; flex:none; display:flex; align-items:center; justify-content:center; background:linear-gradient(135deg,#e8f5e9,#c8e6c9); border:1px solid #a5d6a7; box-shadow:0 3px 10px rgba(76,175,80,.3); margin-right:3px; }
    .sprout-badge .sb-halo { position:absolute; inset:-3px; border-radius:15px; pointer-events:none; animation:uninus-irrigation-sprout-halo 2.2s ease-out infinite; }
    .sprout-badge .sb-sprout { font-size:21px; line-height:1; transform-origin:50% 88%; animation:uninus-irrigation-sprout-sway 2.2s ease-in-out infinite; }
    .sprout-badge .sb-drop { position:absolute; left:50%; top:-7px; width:7px; height:7px; margin-left:-3.5px; background:#29b6f6; border-radius:0 50% 50% 50%; transform:rotate(45deg); opacity:0; box-shadow:0 0 4px rgba(41,182,246,.6); animation:uninus-irrigation-sprout-fall 2.2s cubic-bezier(.5,0,.9,.4) infinite; }
    .sprout-badge .sb-splash { position:absolute; left:50%; top:21px; width:18px; height:6px; margin-left:-9px; border:2px solid rgba(41,182,246,.75); border-radius:50%; opacity:0; animation:uninus-irrigation-sprout-splash 2.2s ease-out infinite; }
    @container irrigation-card (max-width:445px) {
      .linked-steps,.zones { grid-template-columns:minmax(0,1fr); }
      .linked-steps { padding-inline-start:9px; border-inline-start:2px solid #e5eef5; }
      .linked-step { border-top-width:1px; }
      .linked-step .badges { padding-inline-start:33px; }
    }
    @container irrigation-card (max-width:380px) {
      .hero { padding:12px; } .hero-title { font-size:22px; } .body { padding-inline:9px; }
      .master-bar { grid-template-columns:minmax(0,1fr) auto; padding:8px 10px; }
      .master-bar .mt { grid-column:1; grid-row:1; }
      .master-timer { grid-column:1; grid-row:2; display:flex; gap:6px; align-items:baseline; flex-wrap:wrap; }
      .master-timer .t { font-size:35px; }
      .master-bar .dip { grid-column:2; grid-row:1 / span 2; }
    }
    @media(prefers-reduced-motion:reduce) { .zone.is-watering .z-ico { animation:none; } .dip .knob { transition:none; } .sprout-badge .sb-halo, .sprout-badge .sb-sprout, .sprout-badge .sb-drop, .sprout-badge .sb-splash { animation:none; } }
    }
  `;

  const EDITOR_STYLES = `
    :host { display:block; font-family: "PingFang TC","Microsoft JhengHei","Segoe UI",sans-serif; color:#14283a; }
    .editor { padding:14px; display:flex; flex-direction:column; gap:12px; }
    h2 { font-size:16px; margin:0; font-weight:800; color:#01579b; }
    .notice { padding:9px 11px; background:#ecf9f7; border:1px solid #b9e6de; border-radius:9px; font-size:11.5px; color:#0c5b50; line-height:1.6; }
    .error { padding:9px 11px; background:#fef2f2; border:1px solid #f1c6c2; border-radius:9px; font-size:11.5px; color:#b42318; line-height:1.6; }
    .field { display:flex; flex-direction:column; gap:5px; }
    .field label { font-size:12px; font-weight:700; color:#3c5266; }
    .field select { width:100%; min-height:42px; padding:8px 10px; border:1px solid #d8e2ea; border-radius:9px; font:inherit; color:#14283a; background:#fff; box-sizing:border-box; }
    .field select:focus { outline:2px solid #00acc1; outline-offset:0; border-color:#00acc1; }
    .field input[type=text], .field input[type=number] { width:100%; min-height:42px; padding:8px 10px; border:1px solid #d8e2ea; border-radius:9px; font:inherit; color:#14283a; background:#fff; box-sizing:border-box; }
    .field input:focus { outline:2px solid #00acc1; outline-offset:0; border-color:#00acc1; }
    .zones-section { display:flex; flex-direction:column; gap:10px; border-top:1px solid #e5edf3; padding-top:12px; }
    .zones-head { font-size:12.5px; font-weight:800; letter-spacing:1.5px; color:#3c5266; }
    .zones-list { display:flex; flex-direction:column; gap:10px; }
    .zone-row { border:1px solid #dbe4ec; border-radius:12px; padding:10px; background:#fafcfe; display:flex; flex-direction:column; gap:8px; }
    .zone-row .zone-head { display:flex; align-items:center; justify-content:space-between; gap:8px; }
    .zone-row .zone-head strong { font-size:13px; color:#14283a; flex:1; min-width:0; }
    .zone-tools { display:flex; gap:6px; align-items:center; flex:0 0 auto; }
    .zone-tools button { padding:6px 10px; min-height:34px; }
    .zone-grid { display:grid; grid-template-columns:1fr 1fr; gap:8px 10px; }
    .zone-grid .field:first-child, .zone-grid .field:nth-child(2), .zone-grid .field:nth-child(3) { grid-column:1 / -1; }
    .empty { padding:16px 10px; text-align:center; color:#7a8d9e; font-size:13px; border:1px dashed #dbe4ec; border-radius:12px; }
    .helper { font-size:10.5px; color:#93a5b4; line-height:1.5; }
    button { font:inherit; font-weight:700; cursor:pointer; border-radius:9px; padding:10px 14px; border:1px solid #d8e2ea; background:#fff; color:#14283a; min-height:40px; }
    button:hover:not(:disabled) { border-color:#00acc1; color:#01579b; }
    button:disabled { opacity:.45; cursor:not-allowed; }
    button.primary { background:#0288d1; border-color:#0288d1; color:#fff; }
    button.primary:hover:not(:disabled) { background:#0277bd; border-color:#0277bd; color:#fff; }
    button.danger { background:#fef3f2; border-color:#f1c6c2; color:#b42318; }
    button.danger:hover:not(:disabled) { background:#fde4e2; border-color:#b42318; color:#b42318; }
    .actions { display:flex; gap:8px; justify-content:space-between; padding-top:2px; }
    ha-entity-picker { display:block; min-height:42px; width:100%; }
    @media (max-width:520px) { .zone-grid { grid-template-columns:1fr; } }
  `;

  const PHASE_LABEL = {
    valve_opening: "開啟閥門",
    watering: "澆灌中",
    valve_closing: "關閉閥門",
    pause: "間隔",
    idle: "閒置",
    error: "失敗",
  };

  function formatTime(seconds) {
    const s = Math.max(0, Math.round(Number(seconds) || 0));
    return String(Math.floor(s / 60)).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
  }

  const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const LINKED_MODES = ["linked", "linked_independent"];
  const MODE_LABEL = { independent: "獨立模式", linked: "連動模式", linked_independent: "連動-獨立計時" };
  const isLinkedMode = (mode) => LINKED_MODES.includes(mode);
  const isPerZoneTimingMode = (mode) => mode === "linked_independent";

  function timingTotals(snap, mode) {
    const phase = snap?.phase;
    if (phase !== "watering" && phase !== "pause") return { total: 0, remaining: 0 };
    const remaining = Number(snap?.remaining) || 0;
    if (isPerZoneTimingMode(mode)) {
      const zone = (snap?.zones ?? []).find((z) => z.id === snap?.current_zone_id);
      const total = phase === "watering" ? (Number(zone?.duration) || 0) : (Number(zone?.interval) || 0);
      return { total, remaining };
    }
    const total = phase === "watering" ? (Number(snap?.shared_duration) || 0) : (Number(snap?.shared_interval) || 0);
    return { total, remaining };
  }

  const CARD_TYPE = `custom:${TAG}`;
  const DOMAIN = "uninus_irrigation_control";
  const NATIVE_SETTINGS = "設定 → 裝置與服務 → UNiNUS Irrigation Control";
  const entryId = (config) => typeof config?.entry_id === "string" ? config.entry_id : "";
  const hassScope = (hass) => [hass?.connection, hass?.connection?.connected, hass?.callWS,
    hass?.user?.id, hass?.user?.is_admin];
  const sameScope = (old, next) => old?.every((part, index) => part === next[index]);

  function readFailure(error, fallback, admin = false) {
    switch (error?.code) {
      case "unauthorized": return "沒有權限讀取場域資料。";
      case "not_found": return "場域條目不存在，請在卡片設定中重新選擇。";
      case "recovery_required": return admin
        ? `場域已隔離。請前往「${NATIVE_SETTINGS} → 重新設定」，依指示完成復原。`
        : "場域尚未載入。";
      case "not_loaded": return "場域尚未載入。";
      default: return fallback;
    }
  }

  function isPreview(card) {
    // HuiCard supplies preview and the backwards-compatible editMode property.
    // Also fail closed in HA preview hosts when a nested/legacy wrapper doesn't
    // forward those flags, including across shadow roots and slotted content.
    for (let node = card; node; node = node.assignedSlot || node.parentNode || node.host) {
      if (node.preview || node.editMode || node.hasAttribute?.("preview") || node.hasAttribute?.("inert") ||
          node.matches?.("hui-dialog-edit-card, hui-dialog-suggest-card, hui-card-picker, hui-dialog-create-card")) {
        return true;
      }
    }
    return false;
  }

  class UninusIrrigationCard extends HTMLElement {
    static getStubConfig() {
      return { entry_id: "" };
    }

    static getConfigElement() {
      return document.createElement(EDITOR_TAG);
    }

    static observedAttributes = ["preview", "inert"];

    attributeChangedCallback() {
      this._updateSwitches();
    }

    set preview(value) {
      this._preview = value;
      this._updateSwitches();
    }

    get preview() { return this._preview; }

    set editMode(value) {
      this._editMode = value;
      this._updateSwitches();
    }

    get editMode() { return this._editMode; }

    _switchState(entityId) {
      const hass = this._hass;
      const state = hass?.states?.[entityId]?.state;
      return this.isConnected && !isPreview(this) && hass?.connection?.connected !== false &&
        typeof hass?.callService === "function" && entityId?.startsWith("switch.") &&
        (state === "on" || state === "off") ? state : null;
    }

    _updateSwitches() {
      for (const dip of this.querySelectorAll("[data-switch-entity]")) {
        const disabled = !this._switchState(dip.dataset.switchEntity);
        if (dip.disabled !== disabled) dip.disabled = disabled;
      }
    }

    connectedCallback() {
      // Periodic refresh keeps the card alive across transient WebSocket
      // failures (e.g. right after HA startup) even when nothing ticks.
      this._refreshTimer = setInterval(() => {
        if (this.config?.entry_id) this._refresh();
      }, 10000);
      this._refresh();
    }

    disconnectedCallback() {
      if (this._refreshTimer) clearInterval(this._refreshTimer);
      this._refreshTimer = null;
      this._resetRead();
    }

    setConfig(config) {
      if (!config || typeof config !== "object") throw new Error("Card requires a config object");
      const id = entryId(config);
      if (id === this.config?.entry_id) return;
      this.config = { entry_id: id };
      this._resetRead();
      this._refresh();
    }

    set hass(hass) {
      const scope = hassScope(hass);
      const changed = !sameScope(this._hassScope, scope);
      this._hass = hass;
      this._hassScope = scope;
      if (changed) this._resetRead();
      this._refresh();
    }

    _resetRead() {
      this._readFlight = null;
      this._refreshPending = false;
      this._renderKey = null;
      this._readError = this._hass?.connection?.connected === false ? "與 Home Assistant 的連線已中斷。" : "";
      this.render(null);
    }

    async _refresh() {
      const config = this.config;
      const hass = this._hass;
      if (!this.isConnected || !config?.entry_id || !hass?.callWS || hass.connection?.connected === false) return;
      if (this._readFlight) {
        this._refreshPending = true;
        return;
      }
      const flight = {};
      this._readFlight = flight;
      try {
        let data;
        let error = "";
        try {
          data = await hass.callWS({ type: `${DOMAIN}/get`, entry_id: config.entry_id });
        } catch (err) {
          error = readFailure(err, "無法取得場域狀態，請確認連線後再試。", hass.user?.is_admin);
        }
        if (this._readFlight !== flight || !this.isConnected || this.config !== config) return;
        const snap = Array.isArray(data?.zones) && typeof data.name === "string" &&
          Object.hasOwn(MODE_LABEL, data.mode) ? data : null;
        this._readError = snap ? "" : error || "無法讀取場域狀態。";
        const entities = this._hass?.states;
        const keys = snap ? [snap.switch_entity_id, ...snap.zones.flatMap((zone) => [zone.switch_entity_id, zone.valve, zone.motor])] : [];
        const key = JSON.stringify([this._readError, snap, keys.map((id) => entities?.[id]?.state)],
          (name, value) => name === "remaining" ? undefined : value);
        if (key === this._renderKey && snap) {
          // HA owns time; patch readouts only, so a tick never detaches the controls.
          this.querySelectorAll("[data-timer]").forEach((node) => {
            const id = node.dataset.timer;
            const remaining = id === "field" ? snap.remaining : snap.zones[Number(id)]?.remaining;
            const next = formatTime(remaining);
            if (node.textContent !== next) node.textContent = next;
          });
          this._patchCountdownFill(snap);
          this._updateSwitches();
        } else if (key !== this._renderKey) {
          this._renderKey = key;
          this.render(snap);
        }
      } finally {
        if (this._readFlight === flight) {
          this._readFlight = null;
          if (this._refreshPending) {
            this._refreshPending = false;
            this._refresh();
          }
        }
      }
    }

    _patchCountdownFill(snap) {
      const { total, remaining } = timingTotals(snap, snap.mode);
      this.querySelectorAll("[data-countdown-fill]").forEach((fill) => {
        const pct = total > 0 ? Math.min(100, Math.max(0, (remaining / total) * 100)) : 0;
        fill.style.width = pct + "%";
        const rail = fill.parentElement;
        if (rail) {
          rail.setAttribute("aria-valuemax", String(total > 0 ? total : 1));
          rail.setAttribute("aria-valuenow", String(remaining));
        }
      });
    }

    render(snap) {
      const config = this.config;
      if (!config) return;
      const name = snap?.name ?? "場域灌溉控制";
      const mode = snap?.mode;
      const linkedFault = snap?.phase === "error";
      const linkedPhase = snap?.enabled || linkedFault ? snap.phase : "idle";
      const linkedStatus = linkedFault ? "區域未完成" : linkedPhase === "idle" && snap?.enabled
        ? "啟動中" : PHASE_LABEL[linkedPhase] || "狀態未確認";
      const missingEntryId = !config.entry_id;
      const hass = this._hass;

      const fmt = (seconds) => seconds == null ? "—" : formatTime(seconds);
      const focused = this.contains(document.activeElement) ? document.activeElement.dataset : null;
      const el = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
      };
      const sproutBadge = () => {
        const badge = el("span", "sprout-badge");
        badge.setAttribute("aria-hidden", "true");
        badge.append(el("i", "sb-halo"), el("span", "sb-sprout", "🌱"), el("i", "sb-drop"), el("i", "sb-splash"));
        return badge;
      };
      const setting = (label, value) => {
        const node = el("div", "m");
        node.append(el("div", "k", label), el("div", "v", value));
        return node;
      };
      const metaCell = (label, value) => {
        const node = el("div", "sm");
        node.append(el("div", "k", label), el("div", "v", value));
        return node;
      };
      const stepMeta = (zone) => {
        const node = el("div", "step-meta");
        node.append(metaCell("間隔", fmt(zone.interval)), metaCell("持續", fmt(zone.duration)));
        return node;
      };
      const equipment = (zone) => {
        const list = el("div", "badges");
        const status = (label, id, on) => {
          const state = hass?.states?.[id]?.state;
          return state === "on" || (state === undefined && on) ? el("span", "badge on", `${label}開`)
            : state === "off" ? el("span", "badge", `${label}關`)
            : el("span", "badge unknown", `${label}未確認`);
        };
        list.append(status("電磁閥", zone.valve, zone.valve_on), zone.motor_bound
          ? status("馬達", zone.motor, zone.motor_on) : el("span", "badge", "馬達未綁定"));
        return list;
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
      kicker.textContent = "UNiNUS / IRRIGATION CONTROL";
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
        if (isLinkedMode(mode)) {
          live.textContent = linkedStatus;
        } else {
          const zones = snap.zones || [];
          const watering = zones.some((z) => z.phase === "watering");
          const error = zones.some((z) => z.phase === "error");
          const anythingOn = zones.some((z) => z.enabled || z?.phase === "valve_opening" || z?.phase === "valve_closing");
          if (error) live.textContent = "區域未完成";
          else if (watering) live.textContent = "澆灌中";
          else if (zones.some((z) => z.phase === "pause")) live.textContent = "間隔中";
          else if (anythingOn) live.textContent = "處理中";
          else live.textContent = "閒置";
        }
      } else if (this._readError) {
        live.textContent = "狀態載入失敗";
      } else {
        live.textContent = "狀態載入中…";
      }
      meta.append(live);
      if (snap) meta.append(el("span", "pill hero-mode", MODE_LABEL[mode]),
        el("span", "pill hero-mode", `${snap.zones.length} 區`));
      hero.appendChild(kicker);
      hero.appendChild(title);
      hero.appendChild(meta);
      card.appendChild(hero);

      // ── Body ────────────────────────────────────────────────────────────
      const body = document.createElement("div");
      body.className = "body";

      const mkControl = (isOn, entityId, zoneLabel, retryStop = false) => {
        const dip = document.createElement("button");
        dip.type = "button";
        dip.disabled = !this._switchState(entityId);
        dip.dataset.switchAction = retryStop ? "stop" : "toggle";
        if (entityId) dip.dataset.switchEntity = entityId;
        if (retryStop) {
          dip.className = "retry-stop";
          dip.textContent = "重試停止";
        } else {
          dip.className = "dip" + (isOn ? " on" : "");
          dip.setAttribute("role", "switch");
          dip.setAttribute("aria-label", `${zoneLabel} 開關`);
          dip.setAttribute("aria-checked", String(isOn));
          dip.append(el("span", "knob"));
        }
        if (entityId) {
          dip.addEventListener("click", () => {
            if (!this.contains(dip) || dip.disabled) return;
            const st = this._switchState(entityId);
            if (!st) return;
            const service = retryStop || st === "on" ? "turn_off" : "turn_on";
            this._hass.callService("switch", service, { entity_id: entityId })
              .catch((err) => console.warn("[uninus-irrigation] switch action failed:", err));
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
        if (isLinkedMode(mode)) {
          const fieldSwitchId = snap.switch_entity_id;
          const fieldOn = hass?.states?.[fieldSwitchId]?.state === "on";
          const zones = snap.zones;
          const phase = linkedPhase;
          const index = zones.findIndex((zone) => zone.id === snap.current_zone_id);
          const current = zones[index];
          const completed = zones.filter((zone) => zone.status === "done").length;
          const failed = zones.filter((zone) => zone.status === "failed").length;
          const onBreak = phase === "pause";
          const nextRound = onBreak && index === zones.length - 1;
          const timing = phase === "watering" || onBreak;
          const cap = onBreak ? (nextRound ? "下輪倒數" : "下一區倒數")
            : phase === "watering" ? "灑水剩餘" : linkedStatus;

          const master = el("section", "master-bar");
          const desc = el("div", "mt");
          desc.append(el("div", "l", "場域控制"),
            el("div", "v", onBreak ? (nextRound ? "等待下一輪" : "等待下一區")
              : current?.name || (linkedFault ? "場域運作異常" : snap.enabled ? "準備依序澆灌" : "場域未啟動")),
            el("div", "master-stage", onBreak && !nextRound && zones[index + 1]
              ? `下一區：${zones[index + 1].name}`
              : !onBreak && current ? `第 ${index + 1} / ${zones.length} 區 · ${cap === "灑水剩餘" ? "澆灌中" : cap}`
              : snap.enabled ? "依序澆灌" : "場域連動開關"));
          if (linkedFault && snap.closure_unconfirmed === true) {
            desc.append(el("div", "master-stage", "設備關閉未確認"));
          }
          const mst = el("div", "master-timer");
          const value = el("div", "t", timing ? fmt(snap.remaining) : "—");
          if (timing) value.dataset.timer = "field";
          mst.append(value, el("div", "cap", cap));
          // The integration switch can report OFF before its stop obligations clear.
          // A fault action must request Stop, not toggle that OFF report into Start.
          master.append(desc, mst, mkControl(fieldOn, fieldSwitchId, "場域", linkedFault));
          if (!isPerZoneTimingMode(mode)) {
            const shared = el("div", "step-note");
            shared.append(setting("共用間隔", fmt(snap.shared_interval)),
              setting("共用持續", fmt(snap.shared_duration)));
            master.append(shared);
          }
          if (zones.length) {
            const rail = el("div", "countdown-bar");
            const fill = el("div", "countdown-fill");
            fill.dataset.countdownFill = "true";
            rail.setAttribute("role", "progressbar");
            rail.setAttribute("aria-label", "本區倒數進度");
            rail.setAttribute("aria-valuemin", "0");
            const { total, remaining } = timingTotals(snap, mode);
            rail.setAttribute("aria-valuemax", String(total > 0 ? total : 1));
            rail.setAttribute("aria-valuenow", String(remaining));
            const pct = total > 0 ? Math.min(100, Math.max(0, (remaining / total) * 100)) : 0;
            fill.style.width = pct + "%";
            rail.append(fill);
            master.append(rail);
          }
          body.append(master);

          const heading = el("h3", "sequence-title", `本輪進度 · ${completed} / ${zones.length} 區完成`);
          if (failed) heading.append(el("span", "round-fault", ` · ${failed} 區未完成`));
          const steps = el("div", "linked-steps");
          steps.setAttribute("role", "list");
          zones.forEach((zone, i) => {
            const status = snap.enabled || (linkedFault && ["done", "failed"].includes(zone.status))
              ? zone.status : "pending";
            const suffix = ["done", "active", "failed"].includes(status) ? ` ${status}` : "";
            const step = el("div", `linked-step${suffix}`);
            step.setAttribute("role", "listitem");
            if (status === "active") step.setAttribute("aria-current", "step");
            const id = el("div", "step-id");
            // While watering, the active step's sequence number becomes the animated
            // sprout-drinking icon (pure CSS; rendered only for the watering phase).
            const num = status === "active" && phase === "watering" ? sproutBadge()
              : el("span", "num", status === "done" ? "✓" : String(i + 1).padStart(2, "0"));
            num.setAttribute("aria-hidden", "true");
            const n = el("div", "n", zone.name);
            const label = status === "done" ? "已完成" : status === "failed" ? "未完成"
              : status === "active" ? PHASE_LABEL[phase] || "處理中" : "待機";
            n.append(el("br"), el("span", "step-state", label));
            id.append(num, n);
            step.append(id);
            if (status === "active" && phase === "watering") {
              const timer = el("span", "st", fmt(snap.remaining));
              timer.dataset.timer = "field";
              step.append(timer);
            }
            if (isPerZoneTimingMode(mode)) step.append(stepMeta(zone));
            step.append(equipment(zone));
            steps.append(step);
          });
          body.append(heading, steps);
        } else {
          // ── Independent mode: per-zone cards + dips ──
          const list = document.createElement("div");
          list.className = "zones";
          const running = snap.zones.filter((zone) => zone.phase === "watering").length;
          const waiting = snap.zones.filter((zone) => zone.phase === "pause").length;
          const summary = el("section", "independent-summary");
          summary.append(el("div", "sequence-title", "場域摘要"),
            el("strong", "", running ? `${running} 區正在澆灌` : waiting ? `${waiting} 區間隔中` : "目前無澆灌"),
            el("div", "sequence-title", "各區獨立計時與控制"));
          body.append(summary, el("h3", "sequence-title", "區域控制"));
          for (const [index, zone] of snap.zones.entries()) {
            const zoneSwitchId = zone.switch_entity_id;
            const zonest = zoneSwitchId ? hass?.states?.[zoneSwitchId]?.state : undefined;
            const isOn = zonest === "on";
            const isWatering = !!zone.enabled && zone.phase === "watering";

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
            zsub.textContent = zone.phase === "error" ? "區域未完成" : PHASE_LABEL[zone.phase] || "狀態未確認";
            nameWrap.appendChild(zname);
            nameWrap.appendChild(zsub);
            const timer = document.createElement("div");
            timer.className = "z-timer";
            const t = document.createElement("div");
            t.className = "t";
            const cap = document.createElement("div");
            cap.className = "cap";
            const phase = zone.phase || "idle";
            if (phase === "watering" || phase === "pause") {
              t.textContent = fmt(zone.remaining);
              t.dataset.timer = String(index);
              cap.textContent = phase === "pause" ? "間隔倒數" : "持續倒數";
            } else if (phase === "error") {
              t.textContent = "—";
              cap.textContent = "區域未完成";
            } else if (phase === "valve_opening") {
              t.textContent = "—";
              cap.textContent = "閥門開啟中";
            } else if (phase === "valve_closing") {
              t.textContent = "—";
              cap.textContent = "閥門關閉中";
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
            const mi = mkMeta("間隔", fmt(zone.interval));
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
            foot.appendChild(mkControl(isOn, zoneSwitchId, zone.name));

            zoneEl.appendChild(head);
            zoneEl.appendChild(metaRow);
            zoneEl.appendChild(foot);
            list.appendChild(zoneEl);
          }
          body.appendChild(list);
        }
      } else if (this._readError) {
        body.append(el("div", "placeholder", this._readError));
      }

      const note = document.createElement("div");
      note.className = "note";
      note.textContent = "狀態來自場域條目 · UNiNUS Irrigation Card";
      card.appendChild(body);
      card.appendChild(note);

      this.replaceChildren(style, card);
      if (focused?.switchEntity) {
        const control = [...card.querySelectorAll("[data-switch-entity]")].find((node) =>
          node.dataset.switchEntity === focused.switchEntity && node.dataset.switchAction === focused.switchAction);
        if (control && !control.disabled) control.focus({ preventScroll: true });
      }
    }
  }

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  const sanitize = (value) => String(value ?? "").trim();

  const validTiming = (value) => Number.isSafeInteger(value) && value >= 0;
  // Older peers expose the configured values only when shared timing is active.
  const configuredSharedTiming = (snap) => snap.mode === "linked" &&
      !Object.hasOwn(snap, "config_shared_interval") && !Object.hasOwn(snap, "config_shared_duration")
    ? [snap.shared_interval, snap.shared_duration]
    : [snap.config_shared_interval, snap.config_shared_duration];
  const validConfigSnapshot = (snap) => snap && typeof snap.name === "string" &&
    ["independent", ...LINKED_MODES].includes(snap.mode) &&
    configuredSharedTiming(snap).every(validTiming) &&
    typeof snap.config_revision === "string" && snap.config_revision.length > 0 &&
    Array.isArray(snap.config_zones) && snap.config_zones.every((zone) => zone &&
      typeof zone.id === "string" && typeof zone.name === "string" && typeof zone.valve === "string" &&
      (zone.motor === null || typeof zone.motor === "string") &&
      validTiming(zone.interval) && validTiming(zone.duration));

  const draftFromSnapshot = (snap) => {
    const [shared_interval, shared_duration] = configuredSharedTiming(snap);
    return {
      name: snap.name, mode: snap.mode, shared_interval, shared_duration,
      zones: snap.config_zones.map(({ id, name, valve, motor, interval, duration }) => ({
        id, name, valve, motor, interval, duration,
      })),
    };
  };

  const wiringUnchanged = (snapshot, draft) => {
    const norm = (arr) => (arr ?? [])
      .map((zone) => [sanitize(zone?.id), sanitize(zone?.valve), zone?.motor ? sanitize(zone.motor) : null])
      .sort()
      .join("|");
    return snapshot?.mode === draft?.mode && norm(snapshot?.config_zones) === norm(draft?.zones);
  };

  const newZoneId = () => {
    try {
      if (crypto && typeof crypto.randomUUID === "function") return `zone-${crypto.randomUUID()}`;
    } catch (err) { /* fall through */ }
    return `zone-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  };

  // Compatibility fallback mirroring the backend field_schema.schema_payload().
  // Used only when the /schema WebSocket read is unavailable (older backend);
  // the live backend definition is the source of truth.
  const FALLBACK_SCHEMA = {
    fields: [
      { key: "name", type: "text", required: true, label: "場域名稱" },
      { key: "mode", type: "select", required: true, label: "模式",
        options: ["independent", "linked", "linked_independent"],
        option_labels: { independent: "獨立模式", linked: "連動模式", linked_independent: "連動-獨立計時" } },
      { key: "shared_interval", type: "number", required: true, label: "共用間隔（秒）", min: 0 },
      { key: "shared_duration", type: "number", required: true, label: "共用持續（秒）", min: 0 },
    ],
    zone_fields: [
      { key: "name", type: "text", required: true, label: "區域名稱" },
      { key: "valve", type: "entity", required: true, label: "電磁閥開關", domain: "switch" },
      { key: "motor", type: "entity", required: false, label: "馬達開關（選填）", domain: "switch" },
      { key: "interval", type: "number", required: true, label: "間隔（秒）", min: 0 },
      { key: "duration", type: "number", required: true, label: "持續（秒）", min: 0 },
    ],
    mode_option_labels: { independent: "獨立模式", linked: "連動模式", linked_independent: "連動-獨立計時" },
  };

  class IrrigationCardEditor extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this.entries = null;
      this.entriesLoaded = false;
      this._snapshot = null;
      this._snapshotForEntry = null;
      this._listError = "";
      this._snapError = "";
      this._draft = null;
      this._draftForEntry = null;
      this._dirty = false;
      this._saveError = "";
      this._saving = false;
      this._schema = null;
    }

    connectedCallback() {
      this._render();
      this._load();
    }

    disconnectedCallback() {
      this._retireList();
    }

    set hass(hass) {
      const scope = hassScope(hass);
      const changed = !sameScope(this._hassScope, scope);
      this._hass = hass;
      this._hassScope = scope;
      if (changed) {
        this._retireList();
        this._render();
        this._load();
        return;
      }
      for (const picker of this._manageRefs ?? []) {
        if (picker) picker.hass = hass;
      }
      if (this._picker?.localName === "ha-selector") this._picker.hass = hass;
    }

    setConfig(config) {
      const id = entryId(config);
      if (id === this.config?.entry_id) return;
      this.config = { entry_id: id };
      this._retireList();
      this._render();
      this._load();
    }

    _retireList() {
      this._listFlight = null;
      this.entries = null;
      this.entriesLoaded = false;
      this._snapshot = null;
      this._snapshotForEntry = null;
      this._draft = null;
      this._draftForEntry = null;
      this._dirty = false;
      this._saveError = "";
      // The retired draft cannot accept a reply. Its in-flight write still
      // holds the save gate until the transport promise settles.
      this._needsReload = false;
      this._draftRevision = null;
      this._listError = this._hass?.connection?.connected === false ? "與 Home Assistant 的連線已中斷。" : "";
      this._snapError = "";
    }

    async _load() {
      const hass = this._hass;
      if (!this.isConnected || !hass?.callWS || hass.connection?.connected === false || this._listFlight) return;
      const flight = {};
      this._listFlight = flight;
      try {
        const list = await hass.callWS({ type: `${DOMAIN}/list` });
        if (this._listFlight !== flight) return;
        if (!Array.isArray(list)) throw new Error("Invalid field list");
        this.entries = list.filter((entry) => typeof entry?.entry_id === "string" && entry.entry_id &&
          typeof entry.name === "string");
        this.entriesLoaded = true;
        this._listError = "";
        const current = this.config?.entry_id;
        if (current && hass.user?.is_admin) {
          try {
            const schema = await hass.callWS({ type: `${DOMAIN}/schema` });
            if (this._listFlight !== flight) return;
            this._schema = schema && Array.isArray(schema.fields) && Array.isArray(schema.zone_fields)
              ? schema : FALLBACK_SCHEMA;
          } catch {
            this._schema = FALLBACK_SCHEMA;
          }
          try {
            const snap = await hass.callWS({ type: `${DOMAIN}/get`, entry_id: current });
            if (this._listFlight !== flight) return;
            if (!validConfigSnapshot(snap)) throw new Error("Invalid field settings snapshot");
            this._snapshot = snap;
            this._snapshotForEntry = current;
            this._snapError = "";
            if (this._draftForEntry !== current) {
              this._resetDraft();
            }
          } catch (err) {
            if (this._listFlight !== flight) return;
            this._snapshot = null;
            this._snapshotForEntry = null;
            this._draft = null;
            this._draftForEntry = null;
            this._draftRevision = null;
            this._snapError = readFailure(err, "無法讀取場域設定快照。", hass.user?.is_admin);
          }
        }
      } catch (err) {
        if (this._listFlight !== flight) return;
        this._listError = readFailure(err, "無法讀取場域清單。");
        this.entries = null;
        this.entriesLoaded = false;
      } finally {
        if (this._listFlight === flight) {
          this._listFlight = null;
          this._render();
        }
      }
    }

    _selectEntry(picker, value) {
      if (!this.isConnected || picker !== this._picker || !this.config) return;
      const id = value === undefined ? "" : value;
      if (typeof id !== "string" || (id && !this.entries?.some((entry) => entry.entry_id === id))) return;
      if (id === this.config.entry_id) return;
      this.config = { entry_id: id };
      if (picker.localName === "ha-selector") picker.value = id || undefined;
      this._retireList();
      this._render();
      this._load();
      this.dispatchEvent(new CustomEvent("config-changed", {
        bubbles: true,
        composed: true,
        detail: { config: { type: CARD_TYPE, entry_id: id } },
      }));
    }

    _manageEnabled() {
      const current = this.config?.entry_id;
      return !!(this._hass?.user?.is_admin && current && this._snapshot &&
        this._snapshotForEntry === current && !this._snapError && this.entriesLoaded);
    }

    // Resolve a field spec from the backend-provided architecture, falling back
    // to the built-in mirror so rendering never depends on a missing key.
    _schemaField(key, scope) {
      const schema = this._schema || FALLBACK_SCHEMA;
      const found = (Array.isArray(schema[scope]) ? schema[scope] : [])
        .find((field) => field && field.key === key);
      return found || { key, type: "text", required: false, label: key, min: 0 };
    }

    _validateDraft() {
      const draft = this._draft;
      if (!draft) return "場域設定尚未載入";
      if (!draft.name.trim()) return "場域名稱不可為空";
      if (!["independent", "linked", "linked_independent"].includes(draft.mode)) return "模式錯誤";
      const linked = draft.mode === "linked";
      const isLinked = LINKED_MODES.includes(draft.mode);
      if (linked) {
        if (draft.zones.length && draft.shared_duration < 1) return "連動模式共用持續時間至少為 1 秒";
        if (draft.shared_interval < 0) return "共用間隔時間不可為負數";
      }
      const ids = new Set();
      const valves = new Set();
      const motors = new Map();
      const wiringLegacy = wiringUnchanged(this._snapshot, draft);
      for (let i = 0; i < draft.zones.length; i++) {
        const zone = draft.zones[i];
        const label = `區域 ${i + 1}`;
        if (!zone.id.trim()) return `${label}：缺少 id`;
        if (ids.has(zone.id.trim())) return `區域 id 重複（${zone.id}）`;
        ids.add(zone.id.trim());
        if (!zone.name.trim()) return `${label}：缺少名稱`;
        if (!zone.valve.trim()) return `${label}：電磁閥未設定實體`;
        if (!/^switch\.[a-z0-9_]+$/.test(zone.valve)) return `${label}：電磁閥格式錯誤 (${zone.valve})`;
        if (valves.has(zone.valve)) return `電磁閥不可重複綁定（${zone.valve}）`;
        valves.add(zone.valve);
        if (zone.motor) {
          if (!/^switch\.[a-z0-9_]+$/.test(zone.motor)) return `${label}：馬達格式錯誤 (${zone.motor})`;
          motors.set(zone.motor, (motors.get(zone.motor) ?? 0) + 1);
        }
        if (!linked && zone.duration < 1) return `${label}：持續時間至少為 1 秒`;
        if (zone.duration < 0) return `${label}：持續時間不可為負數`;
        if (zone.interval < 0) return `${label}：間隔時間不可為負數`;
      }
      for (const valve of valves) {
        if (motors.has(valve)) return "同一輸出不可同時綁定為電磁閥與馬達";
      }
      if (!isLinked && !wiringLegacy) {
        for (const [motor, count] of motors) {
          if (count > 1) return "獨立區域不可共用馬達";
        }
      }
      return "";
    }

    _payload() {
      const draft = this._draft;
      const payload = {
        entry_id: this.config.entry_id,
        config_revision: this._draftRevision,
        name: draft.name.trim(),
        mode: draft.mode,
        shared_interval: Math.round(draft.shared_interval),
        shared_duration: Math.round(draft.shared_duration),
        zones: draft.zones.map((zone) => ({
          id: zone.id.trim(),
          name: zone.name.trim(),
          valve: zone.valve.trim(),
          motor: zone.motor ? zone.motor.trim() : null,
          interval: Math.round(zone.interval),
          duration: Math.round(zone.duration),
        })),
      };
      return payload;
    }

    _resetDraft() {
      this._draft = draftFromSnapshot(this._snapshot);
      this._draftForEntry = this._snapshotForEntry;
      this._draftRevision = this._snapshot.config_revision;
      this._dirty = false;
      this._saveError = "";
      this._needsReload = false;
    }

    async _save(reset = false) {
      if (!this.isConnected || !this._manageEnabled() || this._saving ||
          this._draftForEntry !== this.config.entry_id || !this._draftRevision) return;
      if (reset && !this._needsReload) {
        this._resetDraft();
        this._render();
        return;
      }
      if (!reset && (!this._dirty || this._needsReload)) return;
      this._saveError = "";
      const error = reset ? "" : this._validateDraft();
      if (error) {
        this._saveError = error;
        this._render();
        return;
      }
      const hass = this._hass;
      const entry = this.config.entry_id;
      const draft = this._draft;
      const payload = reset ? null : this._payload();
      let submitted = false;
      this._saving = true;
      this._render();
      try {
        if (payload) {
          await hass.callService(DOMAIN, "sync_field", payload);
          submitted = true;
          if (this._draft !== draft) return;
        }
        const snap = await hass.callWS({ type: `${DOMAIN}/get`, entry_id: entry });
        if (this._draft !== draft) return;
        if (!validConfigSnapshot(snap)) throw new Error("Invalid field settings snapshot");
        if (payload) {
          const actual = draftFromSnapshot(snap);
          const { entry_id, config_revision, ...expected } = payload;
          if (!Object.entries(expected).every(([key, value]) => JSON.stringify(actual[key]) === JSON.stringify(value))) {
            throw new Error("Field settings did not match the submitted draft");
          }
        }
        this._snapshot = snap;
        this._snapshotForEntry = entry;
        this._resetDraft();
      } catch (err) {
        if (this._draft !== draft) return;
        if (reset) {
          this._saveError = readFailure(err, "無法重新讀取場域設定；草案尚未丟棄。", hass.user?.is_admin);
        } else if (err?.code === "config_changed" || err?.message === "config_changed") {
          this._needsReload = true;
          this._saveError = "場域設定已變更。草案尚未儲存；請先重設為已儲存，再重新編輯。";
        } else if (submitted) {
          this._needsReload = true;
          this._saveError = "無法確認儲存結果。草案已保留；請先重設為已儲存。";
        } else {
          this._saveError = `同步失敗：${err?.message || String(err)}`;
        }
      } finally {
        this._saving = false;
        if (this.isConnected) this._render();
      }
    }

    _field(label) {
      const field = el("div", "field");
      field.append(el("label", "", label));
      return field;
    }

    _markDirty() {
      this._dirty = true;
      if (this._saveBtn) this._saveBtn.disabled = this._needsReload || this._saving;
    }

    _inputField(label, type, value, onChange, options = {}) {
      const field = this._field(label);
      const input = el("input");
      input.type = type;
      input.setAttribute("aria-label", label);
      if (options.min !== undefined) input.min = String(options.min);
      if (options.step !== undefined) input.step = String(options.step);
      if (options.max !== undefined) input.max = String(options.max);
      if (options.placeholder) input.placeholder = options.placeholder;
      input.value = value ?? "";
      input.addEventListener("input", () => { onChange(input.value); this._markDirty(); });
      field.append(input);
      return field;
    }

    // Human-readable conversion of a seconds value ("1 小時 30 分"). Purely a
    // display aid; the stored value stays in seconds.
    _fmtDuration(seconds) {
      const s = Math.max(0, Math.round(Number(seconds) || 0));
      if (s < 60) return `${s} 秒`;
      if (s < 3600) {
        const m = Math.floor(s / 60);
        const r = s % 60;
        return r ? `${m} 分 ${r} 秒` : `${m} 分`;
      }
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      return m ? `${h} 小時 ${m} 分` : `${h} 小時`;
    }

    _numberField(label, value, onChange, min = 0) {
      const field = this._field(label);
      const input = el("input");
      input.type = "number";
      input.min = String(min);
      input.step = "1";
      input.setAttribute("aria-label", label);
      input.value = String(value ?? 0);
      // Every _numberField in this editor is a duration in seconds.
      const hint = el("div", "helper", "");
      const update = () => { hint.textContent = `＝ ${this._fmtDuration(input.value)}`; };
      input.addEventListener("input", () => {
        const parsed = Number(input.value);
        onChange(Number.isFinite(parsed) ? Math.max(min, Math.round(parsed)) : min);
        update();
        this._markDirty();
      });
      update();
      field.append(input, hint);
      return field;
    }

    _selectField(label, options, current, onChange) {
      const field = this._field(label);
      const select = el("select");
      select.setAttribute("aria-label", label);
      for (const [value, text] of options) {
        const option = el("option", "", text);
        option.value = value;
        select.add(option);
      }
      select.value = current;
      select.addEventListener("change", () => { onChange(select.value); this._markDirty(); });
      field.append(select);
      return field;
    }

    _entityField(label, value, required, onChange) {
      const field = this._field(label);
      if (customElements.get("ha-entity-picker")) {
        const picker = document.createElement("ha-entity-picker");
        picker.hass = this._hass;
        picker.label = label;
        picker.required = required;
        picker.selector = { entity: { domain: "switch", multiple: false } };
        picker.value = value ?? undefined;
        picker.addEventListener("value-changed", (event) => { onChange(event.detail?.value ?? ""); this._markDirty(); });
        field.append(picker);
        (this._manageRefs = this._manageRefs || []).push(picker);
      } else {
        const input = el("input");
        input.type = "text";
        input.setAttribute("aria-label", label);
        input.placeholder = "switch.xxx";
        input.value = value ?? "";
        input.addEventListener("input", () => { onChange(input.value); this._markDirty(); });
        field.append(input);
      }
      return field;
    }

    _moveZone(from, to) {
      const zones = this._draft.zones;
      if (from === to || to < 0 || to >= zones.length) return;
      const [zone] = zones.splice(from, 1);
      zones.splice(to, 0, zone);
      this._markDirty();
      this._saveError = "";
      this._render();
    }

    _renderZone(zone, index) {
      const row = el("div", "zone-row");
      row.dataset.zoneId = zone.id;
      const head = el("div", "zone-head");
      head.append(el("strong", "", `區域 ${index + 1}：${zone.name || "（未命名）"}`));
      const tools = el("div", "zone-tools");
      const up = el("button", "", "↑");
      up.setAttribute("aria-label", "上移");
      up.disabled = index === 0;
      up.addEventListener("click", () => this._moveZone(index, index - 1));
      const down = el("button", "", "↓");
      down.setAttribute("aria-label", "下移");
      down.disabled = index === this._draft.zones.length - 1;
      down.addEventListener("click", () => this._moveZone(index, index + 1));
      const remove = el("button", "danger", "移除");
      remove.addEventListener("click", () => {
        this._draft.zones.splice(index, 1);
        this._markDirty();
        this._saveError = "";
        this._render();
      });
      tools.append(up, down, remove);
      head.append(tools);
      row.append(head);
      const nameSpec = this._schemaField("name", "zone_fields");
      const valveSpec = this._schemaField("valve", "zone_fields");
      const motorSpec = this._schemaField("motor", "zone_fields");
      const intervalSpec = this._schemaField("interval", "zone_fields");
      const durationSpec = this._schemaField("duration", "zone_fields");
      const grid = el("div", "zone-grid");
      grid.append(this._inputField(nameSpec.label, "text", zone.name, (v) => { zone.name = v; }));
      grid.append(this._entityField(valveSpec.label, zone.valve, valveSpec.required,
        (v) => { zone.valve = sanitize(v); }));
      grid.append(this._entityField(motorSpec.label, zone.motor, motorSpec.required,
        (v) => { zone.motor = sanitize(v) || null; }));
      grid.append(this._numberField(intervalSpec.label, zone.interval,
        (v) => { zone.interval = v; }, intervalSpec.min ?? 0));
      grid.append(this._numberField(durationSpec.label, zone.duration,
        (v) => { zone.duration = v; }, durationSpec.min ?? 0));
      row.append(grid);
      return row;
    }

    _renderManage(section) {
      const draft = this._draft;
      section.className = "zones-section";
      const head = el("div", "zones-head", "場域設定");
      section.append(head);
      const nameSpec = this._schemaField("name", "fields");
      section.append(this._inputField(nameSpec.label, "text", draft.name, (v) => { draft.name = v; }));
      const modeSpec = this._schemaField("mode", "fields");
      const modeLabels = modeSpec.option_labels
        || (this._schema && this._schema.mode_option_labels) || {};
      const modeSelect = this._selectField(modeSpec.label,
        (modeSpec.options || []).map((value) => [value, modeLabels[value] || value]),
        draft.mode, (next) => {
          draft.mode = next;
          this._markDirty();
          this._saveError = "";
          this._render();
        });
      section.append(modeSelect);
      if (draft.mode === "linked") {
        const intervalSpec = this._schemaField("shared_interval", "fields");
        const durationSpec = this._schemaField("shared_duration", "fields");
        const sharedWrap = el("div", "zone-grid");
        sharedWrap.append(this._numberField(intervalSpec.label, draft.shared_interval,
          (v) => { draft.shared_interval = v; }, intervalSpec.min ?? 0));
        sharedWrap.append(this._numberField(durationSpec.label, draft.shared_duration,
          (v) => { draft.shared_duration = v; }, durationSpec.min ?? 0));
        section.append(sharedWrap);
      }
      const zonesTitle = el("div", "helper", "區域（新增/編輯可為獨立模式儲存；連動模式共用計時由上方設定）");
      section.append(zonesTitle);
      const zonesWrap = el("div", "zones-list");
      if (!draft.zones.length) {
        zonesWrap.append(el("div", "empty", "尚未設定區域"));
      }
      draft.zones.forEach((zone, index) => zonesWrap.append(this._renderZone(zone, index)));
      section.append(zonesWrap);
      const add = el("button", "", "＋ 新增區域");
      add.addEventListener("click", () => {
        draft.zones.push({ id: newZoneId(), name: `區域 ${draft.zones.length + 1}`, valve: "", motor: null, interval: 3600, duration: 90 });
        this._markDirty();
        this._saveError = "";
        this._render();
      });
      section.append(add);
      const actions = el("div", "actions");
      const reset = el("button", "", "重設為已儲存");
      reset.addEventListener("click", () => { if (section.isConnected) this._save(true); });
      const save = el("button", "primary", this._saving ? "處理中…" : "套用場域設定");
      save.disabled = !this._dirty || this._needsReload || this._saving;
      this._saveBtn = save;
      save.addEventListener("click", () => { if (section.isConnected) this._save(); });
      actions.append(reset, save);
      section.append(actions);
      const testRow = el("div", "field");
      const testBtn = el("button", "", "發送測試通知");
      const testMsg = el("div", "helper", "");
      testBtn.addEventListener("click", async () => {
        if (testBtn.disabled) return;
        testBtn.disabled = true;
        testMsg.textContent = "發送中…";
        try {
          await this._hass.callService(DOMAIN, "test_fault_notification", { entry_id: this.config.entry_id });
          testMsg.textContent = "已發送測試通知——請查看通知與故障事件";
        } catch (err) {
          testMsg.textContent = `發送失敗：${err?.message || String(err)}`;
        } finally {
          testBtn.disabled = false;
        }
      });
      testRow.append(testBtn,
        el("div", "helper", "測試通知使用條目已儲存的故障通知設定（選項），而非目前草案。"),
        testMsg);
      section.append(testRow);
      if (this._saveError) {
        section.append(el("div", "error", this._saveError));
      }
      if (this._saving) {
        for (const control of section.querySelectorAll("button, input, select, ha-entity-picker")) control.disabled = true;
      }
      return section;
    }

    _render() {
      const current = this.config?.entry_id || "";
      const isAdmin = !!this._hass?.user?.is_admin;
      const choices = (this.entries ?? []).map(({ entry_id, name, loaded }) => ({
        value: entry_id, label: name + (loaded ? "" : "（未載入）"),
      }));
      const missing = current && !choices.some(({ value }) => value === current);
      const missingLabel = this.entriesLoaded ? "已儲存的場域不在目前清單中" : "保留已儲存的場域";
      const status = this._listError || (!this.entriesLoaded ? "正在讀取場域清單…"
        : choices.length ? "" : "尚無場域，請先在整合中建立。");
      const note = isAdmin
        ? "卡片的儲存只保留所選場域。下方名稱、模式、區域和計時須按「套用場域設定」才會生效，並影響所有使用此場域的卡片。關閉或取消卡片編輯不會撤銷已套用的變更；復原請使用整合的「重新設定」。"
        : "此處僅選擇卡片顯示的場域。場域、模式、區域與計時由管理員於「設定 → 裝置與服務 → UNiNUS Irrigation Control」管理。";
      const manage = this._manageEnabled();
      this._manageRefs = [];
      // Only static markup and escapeHTML()-escaped strings enter innerHTML;
      // every user-controlled value is assigned via DOM text/value properties.
      this.shadowRoot.innerHTML = `<style>${EDITOR_STYLES}</style><section class="editor">
        <h2>UNiNUS Irrigation 卡片</h2>
        <div class="notice">${note}</div>
        ${status ? `<div class="${this._listError ? "error" : "notice"}" role="status">${escapeHTML(status)}</div>` : ""}
        ${this._snapError ? `<div class="error" role="status">${escapeHTML(this._snapError)}</div>` : ""}
        <div class="field" id="field-entry"></div>
      </section>`;
      const field = this.shadowRoot.querySelector("#field-entry");
      if (choices.length && !missing && customElements.get("ha-selector")) {
        const picker = document.createElement("ha-selector");
        picker.hass = this._hass;
        picker.label = "場域";
        picker.placeholder = "請選擇場域";
        picker.required = false;
        picker.selector = { select: { options: choices, mode: "dropdown" } };
        picker.value = current || undefined;
        picker.addEventListener("value-changed", (event) => this._selectEntry(picker, event.detail?.value));
        this._picker = picker;
        field.append(picker);
      } else {
        const label = el("label", "", "場域");
        label.htmlFor = "field-entry-select";
        const picker = el("select");
        picker.id = "field-entry-select";
        picker.dataset.field = "entry_id";
        picker.disabled = !choices.length;
        picker.add(new Option("請選擇場域", ""));
        if (missing) {
          const saved = new Option(missingLabel, current);
          saved.disabled = true;
          picker.add(saved);
        }
        for (const { value, label: name } of choices) picker.add(new Option(name, value));
        picker.value = current;
        picker.addEventListener("change", () => this._selectEntry(picker, picker.value));
        this._picker = picker;
        field.append(label, picker);
      }
      if (manage) {
        const section = document.createElement("div");
        this.shadowRoot.querySelector(".editor").append(section);
        this._renderManage(section);
      }
    }
  }

  if (!customElements.get(TAG)) customElements.define(TAG, UninusIrrigationCard);
  if (!customElements.get(EDITOR_TAG)) customElements.define(EDITOR_TAG, IrrigationCardEditor);

  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === "uninus-irrigation-card")) {
    window.customCards.push({
      type: "uninus-irrigation-card",
      name: "UNiNUS Irrigation",
      description: "獨立/連動/連動-獨立計時模式的場域灑水控制：即時狀態、倒數、閥門/馬達徽章，可選擇要顯示的場域。",
      preview: false,
    });
  }
})();
