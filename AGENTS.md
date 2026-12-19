# PacePal 助理開發入口

1. 三個 PacePal repo 的分工、只用 `main`、審查級別與紀錄位置見 [Bridge repo 的 AGENTS.md](https://github.com/atomchung/garmin-watch-face-bridge/blob/main/AGENTS.md)（私有）。從最新 `origin/main` 開分支，PR 開到 `main`。
2. 產品行為（什麼時候出什麼卡、身體不適那天怎麼寫、聊天與記憶）的正本是 Bridge repo 的[產品規格](https://github.com/atomchung/garmin-watch-face-bridge/blob/main/docs/product-spec.md)（私有），這一階段的優先順序在同一處的[路線圖](https://github.com/atomchung/garmin-watch-face-bridge/blob/main/docs/roadmap.md)。列拍板題之前先查規格的已定規則與待決問題：已定的規則適用於新出現的子情況，不重問。新的產品決定寫進規格，不寫在本 repo 的 issue 或文件。`SKILL.md` 與 `references/` 是宿主執行時讀的指令，照規格寫成助理該怎麼做，不連到私有檔案。
3. 助理的程式、`SKILL.md`、`references/`、題庫與指南頁只在本 repo 改。卡片文案遵循 [卡片文案規範](COPY_AND_TYPOGRAPHY_SPEC.md)。
4. `bridge/contracts/limits.json` 是 Bridge 契約的逐字副本：要改契約先改 garmin-watch-face-bridge 的 `bridge/contracts/limits.json`，同一組改動再複製過來；Bridge 的測試在兩份不同時失敗。
5. 跑 `python3 -m unittest discover -s tests`。改到出卡或同步時，先在本目錄執行 `export PACEPAL_ASSISTANT_DIR="$PWD"`，再到指定的 Bridge 目錄跑 `cd bridge && .venv/bin/python -m pytest`。改語言、單位或手錶文案時，依[五語驗收](evals/README.md#watch-language-acceptance)核對錶面與聊天副本。
6. 本 repo 公開，CI 跑 gitleaks，`tests/test_public_paths.py` 限定可追蹤的路徑：不要提交憑證、配對碼、個人健康資料或私有紀錄；驗收結果寫在對應 issue。
7. 改 `SKILL.md` 或 `references/` 時：
   - `SKILL.md` 只放每次執行都用得到的內容：PacePal 是什麼、任務怎麼交回、安全規則與判斷原則。某類工作才用到的細節放 `references/`，一個主題一個檔，從 `SKILL.md` 連過去。
   - 能寫成程式的流程（步驟順序、時間判斷、重試、後續步驟）寫進 `scripts/orchestrator.py`，任務與 `submit` 的格式在 `scripts/protocol.py`；`brief.py` 只是入口，透過任務的 `guide`、`input` 與 `submit` 交給助理，不寫成文字步驟。
   - 每件事只寫一次。欄位與長度上限由任務的 `input` 和 `bridge/contracts/limits.json` 提供，文件不重抄。
   - 寫要達成的結果，理由只在會改變做法時附上。禁止句只留有具體風險或評測重現過的失誤，不用大寫強調（MUST、NEVER）。
   - `tests/test_skill_docs.py` 檢查大小上限、連結、重複句子、強調字，以及文件裡的指令能否解析；超過上限時先刪內容，不調高上限。
   - 改到助理行為時，合併前跑單元測試，加上和改動直接相關的 `evals/` 情境。完整評測在打 `assistant-*` tag 前對 `main` 跑一次。
8. 改變 `setup` 印出的 host job（`services.run_command` 的命令或 `services.build_trigger_plan` 的排程）時，把 `services.JOBS_VERSION` 加一，並在 `services.JOBS_CHANGES` 寫使用者會注意到的改變。舊版號的 job 照常出卡：新參數要有預設值，舊命令少了它時用預設；助理在聊天告知一次改變並建議重新設定排程。
9. 發布 = 在 `main` 的某個 commit 上推 `assistant-YYYYMMDD.N` tag（同日第幾次 N）。使用者的 checkout 由 `brief.py update` 移到最新的這種 tag（版本排序最高者）；尚無 tag 時跟 `main`。合併到 `main` 要打了 tag 才會到使用者手上；測試安裝跟著 PR 分支，合併或刪除後回到最新 tag。
