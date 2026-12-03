# UNiNUS Irrigation Control

Home Assistant 灑水控制系統 — 自動化 + Lovelace 卡片。

> **目前狀態：骨架（skeleton）** — 整合的前端卡片已可安裝與顯示；實際的場域/區域狀態、開關、倒數、電磁閥/馬達綁定尚未接上 backend。

## 功能（骨架0.2.0）

- 場域（field）：每張卡片只包含一個場域，卡片建構時透過 `sync_field` service 註冊
- 每區（zone）：獨立/連動模式，狀態（文字 + 動畫圖示）、間隔/持續時間、電磁閥/馬達綁定
- 獨立模式：每區一個 `switch`；連動模式：場域一個 `switch`
- 安全順序：開 = 電磁閥確認後再開馬達；關 = 馬達確認關後再關電磁閥
- 設定頁：HA 原生面板設定頁（卡片編輯模式），原生表單（場域名稱/模式/共用時間）；區域清單由自訂編輯器編排（後續）

## 配置

```yaml
type: custom:uninus-irrigation-card
field_id: "field-abcd1234"      # stable id，由卡片自動產生
name: "第一場育苗區"
mode: "independent"             # independent | linked
zones:
  - id: "zone-a"
    name: "育苗區 A"
    valve: "switch.relay_c1_ou4_ou04"
    motor: "switch.relay_c1_ou5_ou05"   # 選填
    interval: 3600                # 秒，獨立模式
    duration: 90
  # zones 依陣列順序排列（連動模式依此順序澆灌）
shared_interval: 3600             # 秒，連動模式共用
shared_duration: 90
```

卡片設定由 HA 原生面板設定頁（卡片編輯模式）編輯；場域設定即儲存即寫入 HA 的 per-entry runtime。

## 安裝（開發版）

1. 將 `custom_components/uninus_irrigation_control/` 複製到 HA 的 `config/custom_components/`
2. 重啟 Home Assistant
3. 在 Lovelace 中加入卡片：`custom:uninus-irrigation-card`

## 結構與運作

```
card YAML → sync_field service → HA 建立 per-field config entry → switch platform 建立 switch entities → runtime 進行狀態機
```

- `field_runtime.py`：每個場域的狀態機（閥→馬達→澆灌→馬達關→電磁閥關→間隔），含重啟還原與 Store 持久化
- `switch/uninus_irrigation_control.py`：依模式產生區塊/場域 SwitchEntity（開關 + 狀態 attributes）
- `frontend/card.js`：自訂 Lovelace 卡（設定 + 渲染 placeholder，目前尚未接實際狀態）
- `zone.py`：zone/field 設定解析與驗證（含實體 ID 與時間單位檢查）

## 常用範例


```
custom_components/uninus_irrigation_control/
├── __init__.py      # async_setup，註冊卡片 resource
├── const.py         # DOMAIN, CARD_PATH, CARD_URL
├── manifest.json
├── frontend.py      # 靜態檔案服務 + Lovelace resource 管理
└── frontend/
    └── card.js      # 自訂 Lovelace 卡片
```

## 設計

卡片採用「Playful」設計（漸層 Hero + 卡片層級 + 活潑動畫），設定完全由 HA 原生面板設定頁（卡片編輯模式）完成，卡片內只顯示狀態。
