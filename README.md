# UNiNUS Irrigation Control

Home Assistant 灑水控制系統 — 自動化 + Lovelace 卡片，適用於獨立、連動與連動-獨立計時三種模式的場域（field）。

- 場域（field）：每張卡片只包含一個場域；卡片設定透過 HA 原生面板設定頁（卡片編輯模式）
- 每區（zone）：電磁閥（必填）+ 馬達（選填）綁定、間隔/持續時間
- 獨立模式：每區一個 `switch` 開關；連動模式：每場域一個 `switch` 開關（依序澆灌、共用間隔/持續）；連動-獨立計時：每場域一個 `switch` 開關（依序澆灌，但每區使用自己的間隔/持續時間）
- 安全順序：開 = 電磁閥確認開啟後再開馬達；關 = 馬達確認關閉後再關電磁閥
- `lovelace` card resource 自動註冊/移除：安裝時自動註冊目前版本的 module resource；整合移除後（最後一個條目被刪除）自動移除，避免同一份 script 載入兩次
- 卡片採 Playful Wave 灑水流程布局：連動模式放大目前區域、灑水／間隔倒數與本輪完成進度；窄卡直向排列，寬卡依可用空間自動換欄。獨立模式仍保留每區時間、回報與各自的開關。

## 設定

在 Lovelace 中加入卡片 `custom:uninus-irrigation-card`，在面板設定頁編輯：

```yaml
type: custom:uninus-irrigation-card
entry_id: "01M8YCG4NAYX2Q9X6MSTS5AY2A"   # 條目 ID，見下方建立流程
name: "第一場育苗區"
mode: "independent"                  # independent | linked | linked_independent
# zones 由條目管理（後續版本加入區域編輯器；目前 zones 可透過 sync_field service 設定）
shared_interval: 3600                # 秒，連動模式共用
shared_duration: 90
```

`entry_id` 取自「設定 → 裝置與服務 → UNiNUS Irrigation Control → <場域> → 右上選單 → 複製條目 ID」。

**建立場域流程**：設定 → 裝置與服務 → UNiNUS Irrigation Control →「增加條目」（會建立一個 per-field config entry 並啟用 runtime）。卡片會自動 sync 名稱 / 模式 / 共用時間至該條目；zones 由條目持久化管理。

`zones` 依陣列順序由前往後依序澆灌（連動模式）。

<!-- ha-marketplace:exclude-start -->

## Installation

HACS / Marketplace 安裝後，HA 會自動註冊卡片 resource（`/uninus-irrigation-control/card.js?v=<version>`）。

<!-- ha-marketplace:exclude-end -->

## 開發

```
card YAML → uninus_irrigation_control.sync_field (service) → entry update → switch platform 建立 switch entities → runtime 狀態機
card → uninus_irrigation_control.get (websocket) → per-zone snapshot → 渲染中
```

- `frontend/card.js`：自訂 Lovelace 卡（Playful 設計；即時狀態由 websocket 查詢，zones 接 LocalStorage 持久化的 card config）
- `frontend.py`：靜態檔案服務 + Lovelace resource 自動註冊
- `websocket.py`：`uninus_irrigation_control/get` — 回傳一個場域的 runtime 快照（zones、phase、enabled、remaining）
- `zone.py`：zone/field 設定解析與驗證
- `field_runtime.py`：安全順序的狀態機，含 Store 持久化與重啟還原
- `switch.py`：依模式產生 per-zone / per-field SwitchEntity

## 已知限制

- 場域設定（zones、interval、duration、motor 綁定）目前透過 `sync_field` service 寫入條目資料；卡片的 Zones 編輯器將在後續版本加入。
- `sync_field` 的 REST API 在測試 HA 上回傳 500（websocket 路徑正常，frontend 使用 websocket）— REST 驗證為非主路徑。
- `entry_id` 目前需手動在場域右上選單中複製（尚無原生選單下拉選擇器）。

<!-- ha-marketplace:exclude-start -->

## 設計

卡片採用「Playful」設計（漸層 Hero + 卡片層級 + 活潑動畫）。設定完全由 HA 原生面板設定頁完成，卡片內只顯示狀態。

## 授權

未指定授權 — 僅限使用者自用。

<!-- ha-marketplace:exclude-end -->
