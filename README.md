# PacePal 恢復助理

> **給 AI 助理：** 使用者貼了 PacePal 的開始訊息時，用 Git 把本 repo clone 到私人工作區，讀 checkout 裡的 [`SKILL.md`](https://github.com/atomchung/pacepal-recovery/blob/main/SKILL.md)，照它設定或繼續。設定步驟以 `SKILL.md` 與 `scripts/brief.py` 的輸出為準。

[English](https://github.com/atomchung/pacepal-recovery/blob/main/README.en.md)

PacePal 恢復助理在你自己的 AI 助理裡執行，例如 Grok Bot、ChatGPT 裡的 OpenAI Dot 或 Meta Muse。它用你自己的 Garmin 個人 API 金鑰讀昨晚的睡眠、心率變異度（HRV）與靜息心率，在聊天給恢復建議。配對 [PacePal 錶面](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b)後，同一份建議也會顯示在手錶上。

## 怎麼開始

設定步驟只寫在官網一處：[PacePal 使用說明](https://paceandstaystrong.com/zh/pacepal.html#paths)（[English](https://paceandstaystrong.com/pacepal.html#paths)）。

在手機 Connect IQ App 的 PacePal 設定複製第 1 步的開始訊息，貼給自己的助理。助理會一步步帶你完成 PacePal × Garmin API 金鑰、手錶配對和每天的排程。

## 匯入其他服務的紀錄

可請助理「把昨天的重訓存到 PacePal，和上次比較」。助理從你已授權的服務讀取一筆紀錄，也能使用[指定格式的 JSON](references/records.md)。支援活動、實睡時間與重訓逐組紀錄。副本留在助理的私人工作區，可請它列出或移除。比較結果只供私人聊天參考，不會加進 Garmin 總量或寫到手錶。

## 隱私與條款

- Garmin 金鑰留在助理的私密設定，不要貼到聊天。Wrist Bridge 存什麼、怎麼刪除，見 [Wrist Bridge 隱私說明](https://wrist-bridge-production.up.railway.app/privacy?lang=zh-Hant)。
- 排程讀不到 Bridge token 或 Garmin 金鑰時，助理會送一筆匿名失敗回報，只有助理類型、失敗種類和版本號；在排程指令加上 `PACEPAL_FAILURE_REPORT=0` 就不送。
- 條款見 [服務條款第 13 條](https://paceandstaystrong.com/zh/terms.html#pacepal-terms)。

## 回報問題

[開 issue](https://github.com/atomchung/pacepal-recovery/issues) 時附上錶款、錶面版本和錯誤訊息，遮掉配對碼、金鑰和健康資料。
