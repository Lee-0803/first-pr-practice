# 丸久小山園抹茶到貨監控 + LINE 推播

`matcha_monitor.py` 會定期檢查 [丸久小山園英文商店](https://www.marukyu-koyamaen.co.jp/english/shop/products/catalog/matcha)
的抹茶商品，**每個規格（20g 罐、40g 罐、100g 袋…）** 只要從「沒貨」變成「有貨」，就透過 LINE 推播通知你。

只用 Python 標準函式庫，不需要 `pip install` 任何東西（需要 Python 3.9 以上）。

> ⚠️ **重要：丸久小山園只對「已登入的會員」顯示庫存。**
> 沒登入時商品頁只會顯示「You must register and login to shop」，看不到有沒有貨。
> 所以程式需要你瀏覽器登入後的 Cookie（`MARUKYU_COOKIE`）。

---

## 1. 建立 LINE 推播機器人（LINE Messaging API）

> LINE Notify 已於 2025/3/31 停止服務，現在要用 **LINE Messaging API**。

1. 到 [LINE Developers](https://developers.line.biz/console/) 用你的 LINE 帳號登入。
2. 建立 Provider → 建立 **Messaging API** channel（依畫面指示會一併建立一個 LINE 官方帳號）。
3. 在 channel 的 **Messaging API** 分頁：
   - 用 QR code 把這個官方帳號**加為好友**（不加好友收不到推播）。
   - 最下方 **Channel access token (long-lived)** 按 Issue，複製起來 → 這是 `LINE_CHANNEL_ACCESS_TOKEN`。
4. 在 **Basic settings** 分頁最下方找到 **Your user ID**（`U` 開頭）→ 這是 `LINE_TO`。

免費方案每月可推播的則數有上限（約 200 則），本程式只在「到貨」時才發訊息，一般用量足夠。

## 2. 取得丸久小山園登入 Cookie

1. 用 Chrome 登入 <https://www.marukyu-koyamaen.co.jp/english/shop/account>。
2. 打開任一抹茶商品頁，按 `F12` → **Network** 分頁 → 重新整理頁面。
3. 點最上面那筆請求（商品頁本身）→ **Headers** → **Request Headers** → 複製 `cookie:` 後面整串文字
   → 這是 `MARUKYU_COOKIE`。

Cookie 等同你的登入狀態，**不要分享給別人、不要 commit 進 git**。
Cookie 過期時程式會在 log 顯示警告，並推一則「登入已失效」的 LINE 訊息提醒你更新。

## 3. 執行

先用 `--dry-run` 測試（只印結果、不發 LINE）：

**Windows (PowerShell)**

```powershell
$env:MARUKYU_COOKIE = "貼上 cookie"
$env:LINE_CHANNEL_ACCESS_TOKEN = "貼上 token"
$env:LINE_TO = "Uxxxxxxxxxxxxxxxx"
python matcha_monitor.py --once --dry-run --keyword Wako
```

**macOS / Linux**

```bash
export MARUKYU_COOKIE="貼上 cookie"
export LINE_CHANNEL_ACCESS_TOKEN="貼上 token"
export LINE_TO="Uxxxxxxxxxxxxxxxx"
python3 matcha_monitor.py --once --dry-run --keyword Wako
```

確認輸出每個規格都顯示 ✅ 有貨 / ❌ 缺貨（而不是 ❔ 未知）後，拿掉 `--once --dry-run` 讓它常駐執行：

```bash
python3 matcha_monitor.py --interval 300 --keyword Wako --keyword Kinrin --keyword Unkaku
```

| 參數 | 說明 |
| --- | --- |
| `--interval 300` | 每幾秒檢查一次（預設 300 = 5 分鐘，最低 120） |
| `--product 網址` | 直接監控某個商品頁，可重複；有給就不讀目錄頁、也不看 `--keyword` |
| `--keyword Wako` | 只監控名稱包含此字的商品，可重複；不給就監控全部（約 53 項，較慢） |
| `--delay 3` | 每個商品頁之間間隔幾秒，避免對網站造成負擔 |
| `--once` | 只檢查一次就結束（搭配排程器使用） |
| `--dry-run` | 不發 LINE，只印出會發的內容 |
| `--broadcast` | 群發給**所有加入官方帳號的好友**（不需要 `LINE_TO`），見下方說明 |
| `--country TW` | 同時檢查「Calculate Shipping & Handling Fee」選單裡有沒有這個國家（預設 TW = 台灣）；`--country ""` 關閉 |
| `--notify-without-shipping` | 台灣不開放時也照樣發到貨通知 |
| `--quiet-first-run` | 第一次執行時不通知「本來就有貨」的品項 |
| `--state` | 記錄上次庫存狀態的檔案（預設 `matcha_state.json`） |

### 台灣是否開放寄送

丸久小山園會不定期開關可寄送的國家，台灣有時不在「Calculate Shipping & Handling Fee」的國家選單裡。
程式每輪會順便檢查（不會多發請求），畫面會顯示 `🚚 寄送 TW：✅ 目前可以寄送 / ❌ 目前不開放`：

- **只在可以寄送台灣時才發 LINE**：
  - 台灣開放中、有規格到貨 → 發到貨通知。
  - 有規格到貨、但台灣不開放 → 不發，等台灣開放。
  - 台灣從「不開放」變成「可以寄送」，而且有商品有貨 → 發通知，列出目前所有有貨的規格。
  - 台灣開放、但沒有商品有貨 → 不發。
  - 讀不到國家選單時（例如網站改版）→ 照常發到貨通知，並註明「無法確認」，避免漏掉。
- 想恢復「不管能不能寄都通知」，執行時加上 `--notify-without-shipping`。
- 這個選單只有登入後才看得到，所以一樣需要 `MARUKYU_COOKIE`。

### 中文商品名稱

推播時會在英文名稱前加上中文名稱，例如「和光 Wako 20g can」。
對照表在 `matcha_monitor.py` 的 `CHINESE_NAMES`，可以自行新增：

```python
CHINESE_NAMES = {
    "unkaku": "雲鶴",
    "wako": "和光",
    "yugen": "又玄",
    "isuzu": "五十鈴",
    "aoarashi": "青嵐",
}
```

### 讓朋友也收到通知（群發）

1. 請朋友用 LINE 掃描官方帳號的 QR code（在 LINE Developers 的 **Messaging API** 分頁），加為好友。
2. 執行時加上 `--broadcast`：

```bash
python3 matcha_monitor.py --interval 300 --broadcast --keyword Unkaku --keyword Wako
```

- 群發模式不需要設定 `LINE_TO`。若有設定，「Cookie 失效」的提醒只會傳給你本人，不會發給朋友。
- **每個好友各算一則**：免費方案每月則數有限（約 200 則），5 位好友時，一次到貨通知就用掉 5 則。
  額度用完當月就發不出去，建議用 `--keyword` 只監控想買的商品。
- 朋友封鎖官方帳號後就不會再收到。

想開機自動跑，可以用 Windows「工作排程器」或 macOS/Linux 的 `cron`，每 10 分鐘執行一次
`python3 matcha_monitor.py --once`（記得在排程裡設定上面三個環境變數）。

## 注意事項

- **請在自己的電腦／家用網路執行。** 網站使用 Cloudflare 防護，雲端主機（含 GitHub Actions）的 IP
  常被擋下並顯示 “Just a moment...”，程式會在 log 中提示 `Cloudflare bot check`。
- 檢查間隔請不要設太短，對商店保持禮貌，也避免帳號或 IP 被封鎖。
- 若輸出全部是 **❔ 未知**，代表登入後頁面的「有貨/缺貨」標示與程式預期不同。
  請把一個「有貨」和一個「缺貨」商品頁存成 HTML（Ctrl+S）提供給開發者調整
  `IN_STOCK_MARKERS` / `OUT_OF_STOCK_MARKERS`。
