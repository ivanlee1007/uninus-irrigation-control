# UNiNUS Irrigation Control

Home Assistant 灑水控制系統 — 自動化 + Lovelace 卡片，適用於獨立模式與連動模式的場域（field）。

- 場域（field）：每張卡片只包含一個場域；卡片設定透過 HA 原生面板設定頁（卡片編輯模式）
- 每區（zone）：電磁閥（必填）+ 馬達（選填）綁定、間隔/持續時間
- 獨立模式：每區一個 `switch` 開關；連動模式：每場域一個 `switch` 開關
- 安全順序：開 = 電磁閥確認開啟後再開馬達；關 = 馬達確認關閉後再關電磁閥
- 卡片即時狀態：狀態文字、倒數、電磁閥/馬達徽章、dip 開關

## 設定

在 Lovelace 中加入卡片 `custom:uninus-irrigation-card`，在面板設定頁編輯：

```yaml
type: custom:uninus-irrigation-card
field_id: "field-abcd1234"   # 穩定 ID，由卡片自動產生
name: "第一場育苗區"
mode: "independent"          # independent | linked
zones:
  - id: "zone-a"
    name: "育苗區 A"
    valve: "switch.relay_c1_ou4_ou04"
    motor: "switch.relay_c1_ou5_ou05"  # 選填
    interval: 3600              # 秒，獨立模式
    duration: 90
shared_interval: 3600           # 秒，連動模式共用
shared_duration: 90
```

`zones` 依陣列順序由前往後依序澆灌（連動模式）。場域設定即儲存即寫入 HA 的 per-entry runtime。

<!-- ha-marketplace:exclude-start -->

## Installation

HACS / Marketplace 安裝後，HA 會自動註冊卡片 resource（`/uninus-irrigation-control/card.js?v=<version>`）。

<!-- ha-marketplace:exclude-end -->

## 開發

```
card YAML → uninus_irrigation_control.sync_field → per-field config entry → switch platform 建立 switch entities → runtime 狀態機
```

- `frontend/card.js`：自訂 Lovelace 卡（Playful 設計，設定由 HA 原生面板設定頁完成）
- `frontend.py`：靜態檔案服務 + Lovelace resource 自動註冊
- `zone.py`：zone/field 設定解析與驗證
- `field_runtime.py`：安全順序的狀態機，含 Store 持久化與重啟還原
- `switch/uninus_irrigation_control.py`：依模式產生 per-zone / per-field SwitchEntity

<!-- ha-marketplace:exclude-start -->

## 設計

卡片採用「Playful」設計（漸層 Hero + 卡片層級 + 活潑動畫）。設定完全由 HA 原生面板設定頁完成，卡片內只顯示狀態。

## 授權

未指定授權 — 僅限使用者自用。

<!-- ha-marketplace:exclude-end -->
