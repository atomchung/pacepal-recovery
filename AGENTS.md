# PacePal 助理開發入口

1. 三個 PacePal repo 的分工、只用 `main`、審查級別與紀錄位置見 [Bridge repo 的 AGENTS.md](https://github.com/atomchung/garmin-watch-face-bridge/blob/main/AGENTS.md)（私有）。從最新 `origin/main` 開分支，PR 開到 `main`。
2. 助理的程式、`SKILL.md`、題庫、工作流程與指南頁只在本 repo 改。卡片文案遵循 [卡片文案規範](COPY_AND_TYPOGRAPHY_SPEC.md)。
3. `bridge/contracts/limits.json` 是 Bridge 契約的逐字副本：要改契約先改 garmin-watch-face-bridge 的 `bridge/contracts/limits.json`，同一組改動再複製過來；Bridge 的測試在兩份不同時失敗。
4. 跑 `python3 -m unittest discover -s tests`。改到出卡或同步時，再在 garmin-watch-face-bridge 跑 `cd bridge && .venv/bin/python -m pytest`，它會用本 checkout 的 `scripts/brief.py`。
5. 本 repo 公開，CI 跑 gitleaks，`tests/test_public_paths.py` 限定可追蹤的路徑：不要提交憑證、配對碼、個人健康資料或私有紀錄；驗收結果寫在對應 issue。
