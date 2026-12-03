# UNiNUS Irrigation Control

Home Assistant 灑水控制系統 — 自動化 + Lovelace 卡片。

> **目前狀態：骨架（skeleton）** — 整合的前端卡片已可安裝與顯示；實際的場域/區域狀態、開關、倒數、電磁閥/馬達綁定尚未接上 backend。

## 功能（規劃中，依需求書）

- 場域（field）：任意數量，每張卡片只包含一個場域
- 每區（zone）：獨立/連動模式，狀態（文字 + 動畫圖示）、間隔/持續時間、電磁閥/馬達綁定
- 獨立模式：每區一個 `switch`；連動模式：場域一個 `switch`
- 安全順序：開 = 電磁閥確認後再開馬達；關 = 馬達確認關後再關電磁閥
- 設定頁：HA 原生面板設定頁（卡片編輯模式），原生表單 + 自訂順序編排器

## 安裝（開發版）

1. 將 `custom_components/uninus_irrigation_control/` 複製到 HA 的 `config/custom_components/`
2. 重啟 Home Assistant
3. 在 Lovelace 中加入卡片：`custom:uninus-irrigation-card`

## 結構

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
