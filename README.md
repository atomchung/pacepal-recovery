# PacePal 恢復助理

早上看看昨晚的睡眠與恢復狀況，晚上收到適合自己的就寢提醒。你自己的 AI 助理讀取你的 Garmin 資料，可以在聊天裡送來摘要，也可以透過 Wrist Bridge 把一張簡短的卡片送到 PacePal 錶面。日誌問答只出現在聊天。

**第一次使用**，準備已同步到 Garmin Connect 的手錶，以及可執行 Python 3.9 以上、可連網、能保存祕密與執行排程的個人助理。只想先收到聊天摘要，可以直接請助理帶你連接 Garmin。想在手錶上收卡，請先確認下載的是支援 Agent Mode 的版本。你可以複製本專案，在自己的環境用自己的 Garmin 資料執行。

[複製專案](https://github.com/atomchung/pacepal-recovery) · [直接下載 ZIP](https://github.com/atomchung/pacepal-recovery/archive/refs/heads/main.zip)

## 開始／繼續設定

在自己的私人助理聊天貼這一段。已安裝或配對過，也用同一句接續。

> 請從 https://github.com/atomchung/pacepal-recovery 開始或繼續設定我的 PacePal。先檢查已有的連線，再帶我完成配對、連接 Garmin、選每日問答與服務。我確認安排後才啟用。

<details><summary>English start message</summary>

> Start or resume my PacePal setup from https://github.com/atomchung/pacepal-recovery. Check existing connections, then guide me through pairing, connecting Garmin, daily questions and services. Activate my choices after I confirm.

</details>

助理會先確認能否在私人工作區安裝或開啟這個專案，再依序帶你完成三件事。

1. **連接我的助理。** 請助理先讀專案的 `SKILL.md`，確認有可用的執行環境。要收錶卡時，已有配對先查狀態，首次配對才開啟 Agent Mode 取碼。接著依助理指引，把 Garmin Personal API Key 存在祕密設定並驗證連線。配對成功、Garmin 資料連通、手錶收到首卡各自確認。
2. **建立我的每日問答組。** 和助理選想記錄的生活習慣，確認題目與選項。預設每天五題，包含身體有沒有不舒服。之後在聊天裡回答，助理會將答案存進個人紀錄。
3. **確認我的課表與服務。** 可以只收恢復建議、沿用自己的課表，或請助理擬一份。看過並同意安排後，請助理說明會收到什麼、從何時開始，以及如何調整或暫停。想自動收卡，請它核對實際排程。

試用期間，助理需要已獲授權的專案副本；若它打不開上面的私有 repo，可把試用包解壓到它的私人工作區後，請它從同一份指南接續。

## 可以用哪個 AI 助理？

Grok Bot 已在 Garmin FR570 上完成配對並收到恢復卡。你也可以選擇自己的 coding agent：它需要能在私人工作空間執行 Python 3.9 以上、透過 HTTPS 連網，並安全保存金鑰。先請它執行下方的連線檢查。想每天自動收卡，再確認它能在你離開聊天後定時執行。

## 連接 Garmin 資料的操作說明

1. 在手機或電腦瀏覽器登入 **Garmin Connect 網頁版**。從個人帳戶的設定進入 **Personal API Key**，選擇 **Create Key**，閱讀並接受條款、選有效期限，再產生金鑰。這把金鑰只顯示一次。[開啟金鑰設定](https://connect.garmin.com/app/settings/personalApiToken) · [Garmin 官方說明](https://support.garmin.com/zh-TW/?faq=HfTwLfw1Gn2A7WS1GdAMH8)
2. 在自己助理的 **Secrets／祕密設定** 新增 `GARMIN_PERSONAL_API_KEY`，值填剛產生的金鑰。另設 `GARMIN_BRIEF_TZ` 為你的時區，例如 `Asia/Taipei`。金鑰留在這裡，請勿貼到聊天、GitHub 或錶面設定。
3. 請助理在含有 `SKILL.md` 的專案根目錄執行 `python3 scripts/brief.py check`。程式只用 Python 標準函式庫。

看到 `"status": "ok"` 和 `"key_verified": true` 就代表 Garmin 已接受金鑰。你可以直接告訴助理「請幫我在聊天設定晨間恢復摘要和睡前提醒」。金鑰到期或遺失時，到同一個 Garmin 設定頁重新產生，再更新 Secrets。

## 在手機下載並選用 PacePal 錶面

1. 用手機開啟 [PacePal 的 Garmin Connect IQ 商店頁](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b)。確認相容裝置清單包含你的手錶，再到手機的 Connect IQ Store 選擇該手錶，按「安裝」。已經安裝的人請先檢查是否有更新。
2. 打開 Garmin Connect，保持手機和手錶連線並同步。在手錶的錶面選單選用 **PacePal**；看到隨步數登山的小怪獸，就已安裝成功。
3. 要在手錶上收卡，請到手機 Connect IQ Store 裡已安裝的 **PacePal → 設定**，開啟 **Agent Mode** 並儲存。已由試用團隊協助安裝的使用者，請開 **PacePal Beta** 的設定。

**找不到 Agent Mode？** 旅程錶面 1.0.0 只有步行畫面。請先檢查商店是否已為你的裝置提供含 Agent Mode 的新版。若仍只有 1.0.0，你可以先連接 Garmin，在聊天中收摘要，等手錶收到更新再配對。[查詢版本或回報安裝問題](https://github.com/atomchung/pacepal-recovery/issues)

## 透過 Wrist Bridge 配對並收到第一張卡

Wrist Bridge 是助理和錶面之間的小服務。助理把要顯示的卡片交給它，手錶連上手機後定期取回。每人各自使用自己的 Garmin 金鑰；金鑰留在助理端，Bridge 會收到卡片文字，其中可能包含恢復指標。[Bridge 隱私說明](https://wrist-bridge-production.up.railway.app/privacy?lang=zh-Hant)

1. 保持手機連著手錶，讓手錶顯示 PacePal。若手機設定有 **AI 助理配對碼**，關閉再重開同一個設定頁即可查看。若你的版本只有 Agent Mode 開關（例如 Beta 1.1.1），直接看錶面上的同一組碼。配對碼只能用一次，15 分鐘內有效。若已經連過，手機顯示 **已配對** 或這個欄位空白時，保留 Agent Mode 開啟，告訴原本的助理：「請只查我的錶面版本與上次同步時間。」助理可執行 `python3 scripts/brief.py watch-status --tz Asia/Taipei`。版本是手錶最後回報的值，時間早於更新時需等下次同步。下面的發卡步驟供首次收卡測試使用。
2. 首次配對時，在同一個私人助理聊天提供 8 碼，請它執行 `python3 scripts/brief.py pair --code <8碼>`，把長期憑證存在自己的私密目錄。要驗收首卡，再請它執行 `python3 scripts/brief.py check --bridge`。

   如果助理只能保存環境變數，改在手機開啟 [Wrist Bridge 配對頁](https://wrist-bridge-production.up.railway.app/p?lang=zh-Hant)，輸入同一組碼。把頁面顯示的 `WRIST_BRIDGE_TOKEN` 與 `WRIST_BRIDGE_URL` 存進助理的 Secrets，再請助理執行 `python3 scripts/brief.py check --bridge`。兩種方式選一種即可。
3. 助理回傳 `test_card_ver` 有值，代表 Bridge 已接收卡片。保持手錶與手機連線，等下一次錶面同步。手錶顯示 **「連線成功」或「SETUP OK」**，長按中間能看到內容，就完成了。接著告訴助理「請依 SKILL.md 幫我設定錶面晨間卡與睡前提醒」。

如果一直沒收到，先打開手機 Garmin Connect 同步，再確認手錶目前選用的是當初配對的那個 PacePal 錶面。請助理查看上一次檢查回傳的 `last_sync_at` 與預估等待分鐘 `expected_watch_sync_within_min`。配對碼過期時，保持連線，等錶面出現下一組碼後重開手機設定。若錶面明確顯示「配對已暫停」，才依錶上提示重試。已配對的人請保持 Agent Mode 開啟；關閉會解除配對。需要協助可以[回報問題](https://github.com/atomchung/pacepal-recovery/issues)，請只附錶款、版本和錯誤訊息，遮掉配對碼、金鑰和健康資料。
