# 我的第一個 PR 練習專案

一個簡單的 Python 計算機,用來練習 Git 與 GitHub Pull Request 流程。

## 功能

`calculator.py` 提供四個函式:`add`、`subtract`、`multiply`、`divide`。

## 執行測試

```bash
python -m unittest -v
```

每次 push 或開 PR 時,GitHub Actions 也會自動執行測試。

## 抹茶到貨監控

`matcha_monitor.py`：定期檢查丸久小山園抹茶是否有貨，到貨時用 LINE 推播通知。
設定與使用方式請看 [MATCHA_MONITOR.md](MATCHA_MONITOR.md)。
