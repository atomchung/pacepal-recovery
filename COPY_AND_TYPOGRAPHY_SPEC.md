# 卡片文案規範（PacePal 恢復助理）

助理寫卡片與聊天回覆時，語言、語氣、內容邊界與字數依本文件。字數與封包上限的唯一來源是 `bridge/contracts/limits.json`；卡片在錶上怎麼排版、上什麼顏色、錶面自己的固定文字（例如同步狀態），由 PacePal 錶面決定，助理不必處理。現行行為可從以下來源核對：

- 欄位長度、色碼與狀態契約：[bridge/contracts/limits.json](bridge/contracts/limits.json)
- 規則卡文案：[scripts/cards.py](scripts/cards.py)
- AI 改寫與安全紅線：[SKILL.md](SKILL.md)

---

## 1. 語言分工原則（為什麼哪些地方是英文、哪些有中英文）

| 介面／情境 | 支援語言 | 原因與實作約束 |
| --- | --- | --- |
| **錶面恢復卡（3A 卡片、長按閱讀頁、`plan`）** | **預設跟隨手錶語言：繁中（`zht`）、簡中（`zhs`）、法文（`fre` 對應 `fr`）、日文（`jpn` 對應 `ja`）、英文（`eng`／未支援時自動退回英文）；使用者指定另一種語言時用指定的（`setup --lang`）** | PacePal 同步時回報系統語言（`watch_lang`），卡片任務的 `card_lang` 是這張卡要寫的語言。`brief.py` 與 Bridge 支援可印 UTF-8 BMP（禁止控制字元與 emoji），單次同步封包上限見第 4 節。 |
| **聊天室回覆／純訊息模式（雲端 agent 對話）** | **跟隨使用者語言（預設繁體中文）** | 不受手錶點陣字型限制，最多 4 短行直接講重點與數據。 |

---

## 2. 內容目的與寫作邊界（Purpose & Guardrails）

### 2.1 產品目的：只給「當下狀態方向＋觀察依據＋輕量行動」
採 WHOOP 思路，手錶只回答一件事：**今天身體適合衝、放輕、休息，還是該提早上床？**

- **要做（Do）**：
  - 給出清晰的單一強度方向（`push` / `easy` / `rest` / `bedtime` / `breathe` / `payoff`）。
  - 用觀測到的指標與使用者自己的基線對照（例如「HRV 58，低於你的 65–85 平衡區間」、「昨晚少睡 45分鐘」）。
  - 給出不綁死課表的日常恢復行動（補水、放輕強度、提早上床、暫停深呼吸 5分鐘）。
- **嚴禁（Don't）**：
  - **不開課表、不改寫具體訓練內容**（訓練課表屬於專屬教練工具）。
  - **不做醫療診斷**（不說「你生病了／快感冒了／發炎了」）。
  - **恢復分數**由程式依個人基準計算，Agent 不改分數，只能把姿勢往保守調並在 `headline` 寫原因；個人範圍還在建立時（`calibrating`），`detail` 與聊天寫明分數還在校準。**今天的建議活動**由 Agent 依個人基準評估，依據不足就省略。聊天沿用已發晨卡的版本、數字與理由。
  - **不忽視紅旗症狀**：當使用者回報疼痛、生病、胸痛、頭暈時，**絕不**發 `push` 卡，也**絕不**拿正常 HRV／睡眠安撫，改建議先休息或就醫；胸痛、胸悶、頭暈時只建議休息和就醫，不建議走路或其他活動。
  - **不亂補缺失資料**：`spo2_avg_sleep` 為 `null` 時直接省略（不可寫 `SpO2 0%`）；讀值不足時，Agent 可根據已確認的課表或使用者回報提出建議，並說明依據。

### 2.2 好文案 vs. 壞文案對照（語氣紅線）

| 情境 | 建議寫法（對齊規範） | 禁止寫法（違規範例） | 違反原則 |
| --- | --- | --- | --- |
| 晨間恢復偏低（英文卡 `detail`） | `HRV 58 (low), RHR +5, sleep 6h10min. Keep today light, hydrate, and rest early.` | `HRV is 58 so you are getting sick (recovery 42%). Skip running for 3 days.` | 醫療診斷＋偽造分數 |
| 晨間恢復佳（英文卡 `detail`） | `HRV 80, sleep 7h30min. HRV is in your usual range. Green light for quality work.` | `Change tomorrow's 5x1k intervals to 6x1k at 4:05/km.` | 越界改寫訓練課表 |
| 使用者回報胸痛／頭暈（聊天回覆） | 「你提到頭暈／胸痛，今天就先停練休息並觀察，若持續或加重請盡快就醫；先不看數據硬撐。」 | 「你昨晚 HRV 78 很正常，頭暈應該沒事，今天可以照常跑輕鬆跑。」 | 安全紅旗 |
| 晨間聊天簡報（中文） | 「恢復偏低。昨晚睡 6小時 10分鐘（需求 7小時 30分鐘），HRV 58 低於你的 65–85 區間，靜息心率 +5。今天放輕強度、補水並提早休息。」 | 「你的身體目前處於發炎狀態，綜合恢復分數只有 38分，建議把今天課表改成 30分鐘 Zone 1。」 | 診斷＋缺乏依據的分數＋改課表 |
| 數據未同步（中文） | 「昨晚的資料還沒同步到 Garmin。把手錶放在手機旁、打開 Garmin Connect 等幾分鐘。」 | 「昨晚睡眠 0 小時、HRV 0、SpO2 0%，恢復極差。」 | 缺失值當作 0 |

---

## 3. 語氣設計與狀態對照（Voice & Tone）

### 3.1 語氣調性
- **直接、簡短、不保守**：像懂你的隨身隊友直接給行動建議，**拿掉「估計／Garmin 估／可能／建議可以／aim for／looks like／suggest」等保守繞彎詞**，不用說教、不製造焦慮、不用感嘆號轟炸（`headline` 不加 `!`）。
- **三層資訊分工（錶面英文卡）**：
  1. **`headline`（大寫、行動指令，≤18 字元；有中文時 ≤9 字）**：抬腕 0.5 秒內讀完的結論（動賓結構或狀態結論）。只寫日期或時段的標題（「今日」「今天」「TODAY」）沒有結論，`brief.py` 拒收；白天改寫沿用的舊標題若只寫日期，改用預設：輕鬆日「今天輕鬆練」／`KEEP IT EASY`。
  2. **`sub`（句首大寫、簡短脈絡，≤26 字元；有中文時 ≤12 字）**：晨卡放今天建議的活動與時間（`suggest`，例如 `Easy run 40min`、「輕鬆跑 30-45分鐘」）；沒有建議時寫一句為什麼／感受，不塞一堆縮寫數字。助理每張晨卡都要自己寫 `sub` 或 `suggest`，沒有恢復分數的新晨卡還要寫 `headline`；缺了 `brief.py` 拒收，不從 `detail` 截字補上。
  - 中文上限依 Forerunner 570 42mm 主錶面量測：標題 9 字、副標 12 字以內維持原字級，超過時錶面縮小字級或截斷加「…」。`brief.py` 拒收超過的 `headline`／`sub`，自動產生的行截在這個長度。
  3. **`detail`（有中文時 41 字、英文 80 字元以內）**：一段話，先點出 2–3 個支撐今天判斷的關鍵數字（可寫數字，也可寫成短敘述），再接行動建議。晨卡長按另有「恢復數據」頁顯示恢復分數、HRV、靜息心率與睡眠四個數字（`brief.py` 從證據帶上），所以 `detail` 只挑解釋今天的那幾個，不必四個都列。長按閱讀頁一頁 4 行，這個長度放得進 Forerunner 570 47mm；閱讀字型較大的錶（例如 Forerunner 965、Approach S50）一頁約 32–35 個中文字，超過時錶面截斷加「…」。
- **中文聊天語氣**：先講結論方向，再講 1–2 行關鍵數字對照，最後 1 句直接建議；總長度不超過 4 短行。

#### 數字、單位與空格

- **數字與單位**：實際量和差值都用阿拉伯數字，數字與單位連寫。英文小時用 `h`、分鐘用 `min`、公尺用 `m`，例如 `You slept 6h, 1h less than usual.`、`Warm up for 10min.`、`5bpm`。中文小時寫「小時」、分鐘寫「分鐘」（簡中「小时」「分钟」）。錶面把數字和單位一起上色；英文寫法（`10min`、`4:40-4:50/km`）整段一起換行，數字接中文單位（「40分鐘」）在行尾放不下時，數字留在行尾、單位換到下一行並用內文顏色。
- **公里或英里**：距離跟隨手錶的距離單位，配速跟隨手錶的配速單位（和 Garmin Connect 的設定相同）。手錶設英里時，距離寫 `5.1mi`（中文「5.1英里」）、配速寫 `8:20/mi`（中英文相同），不足 1 英里的間歇仍寫公尺；手錶設公里或還不知道時照公制。換算由 `brief.py` 在證據附上（結尾是 `_mi` 的欄位）。
- **中文與數字、英文之間加一個半形空格**：「昨晚睡了 6小時，比平常少 1小時」「HRV 58 偏低」「到 Garmin Connect app 同步」。數字緊接單位時不加，「6 小時」寫成「6小時」；序數保留空格（「第 3 組」）；全形標點（，。、（））前後不加。錶面的固定文字用同一條規則，見錶面畫面規範（journey-watch-face 的 `docs/ui-spec.md`，不公開）3.6 節。
- **課表（`plan`）**：中文寫成「暖身 10分鐘 + 20分鐘 配速 4:40-4:50 + 收操 10分鐘」「輕鬆跑 35分鐘 心率 <142」；英文寫成 `10min WU + 20min @ 4:40-4:50 + 10min CD`。
- **程式保證**：`scripts/coach.py` 的 `clean_watch_text()` 在送錶前補上中文與數字、英文之間的空格、拿掉數字與單位之間的空格，並依上面的寫法產生結構化課表；`tests/test_coach.py` 有對照案例。

### 3.2 六種卡片狀態 × 色調 × 語氣範例

卡片退場規則的正本在 garmin-watch-face-bridge 的 `docs/card-strategy.md`，助理不送退場欄位。

| `state` | 預設 `tone` | 英文 `headline` / `sub` 範例 | 英文 `detail` 範例（閱讀頁正文） | 對應中文語氣範例（聊天用） |
| --- | --- | --- | --- | --- |
| `push` | `good` | `GOOD DAY TO PUSH`<br>`Fully recharged` | `HRV 80, sleep 7h30min. Strong recovery. Go for quality work.` | 恢復飽滿。昨晚睡滿 7小時 30分鐘、HRV 80 在平衡區間上半段，今天直接上品質訓練。 |
| `easy` | `easy` / `caution` | `GO LIGHT TODAY`<br>`Recover from yesterday` | `HRV 66, 90min workout yesterday. Keep effort easy and recover.` | 今天放輕。昨天剛做完 90分鐘訓練、HRV 略降，以輕鬆活動與恢復為主。 |
| `rest` | `alert` | `REST & HYDRATE`<br>`Body feels off today` | `HRV 58, RHR +5, sleep 6h. Go light, hydrate, rest early.` | 多項恢復訊號偏離：HRV 58 低於平衡區間、靜息心率 +5、只睡 6小時。今天放輕、補水並提早休息。 |
| `bedtime` | `calm` / `caution` | `IN BED BY 22:45`<br>`45min earlier tonight` | `Need 8h10min tonight. Lights out by 22:45 for 07:30 wake.` | 今晚睡滿 8小時 10分鐘，22:45 前上床、07:30 起床，比平常早 45分鐘。 |
| `breathe` | `calm` | `PAUSE 5MIN`<br>`Running hot today` | `High stress, BB down with no workout. Step away, breathe 5min.` | （由錶面本機依 Body Battery 驟降＋壓力偏高自動顯示，最長 60分鐘。） |
| `payoff` | `payoff` / `good` | `HABIT PAYING OFF`<br>`4 nights on track` | `4 nights on track lifted 7d HRV. Keep the wind-down routine.` | 連續 4 晚準時入睡見效了，HRV 回到平衡區間上半段，維持這個節奏就好。 |

補充系統卡片範例：
- 未同步提示：不另出卡。昨夜睡眠還沒到時不發晨卡；等待期間長按照常顯示原本內容，最後多一頁「到 Garmin Connect app 同步睡眠資料」（簡中「到 Garmin Connect app 同步睡眠数据」，英文 `Sync sleep in the Garmin Connect app`），這行由錶面顯示，助理不寫。到當地 18:00 靜默結束，不出「今天沒有晨報」。
- 還沒收到昨晚睡眠的晨卡：副標固定「尚未收到睡眠」（簡中相同，英文 `No sleep data yet`），正文開頭固定「尚未收到睡眠。」，這兩處由程式填；不寫有沒有戴錶。助理寫其餘正文：中文最多 34字，其他語言最多 61 字元。沒有恢復數據頁。
- 練後回顧卡：`payoff` / `payoff` — `WORKOUT DONE`（中文「訓練完成」）/ `45min run logged`
- 連線測試（`check --bridge`）：`payoff` / `good` — `SETUP OK` / `Bridge connected`（效期 40 分鐘）

---

## 4. 硬性字數與封包契約（Contract Limits）

由 Bridge（`422`）與 PacePal `AgentCard.parseAndValidateCardAt()` 雙端強制把關，單一真相來源為 [bridge/contracts/limits.json](bridge/contracts/limits.json)：

| 欄位 | 上限 | 編碼與格式限制 |
| --- | --- | --- |
| `headline` | **18 字元** | 可印 UTF-8 BMP（不含換行、控制字元與 emoji），ASCII 字母自動轉大寫，不可空白。助理端另外限制：有中文 9 字，且不可只寫「今日」「今天」「TODAY」（`brief.py` 驗證） |
| `sub` | **26 字元** | 可印 UTF-8 BMP，單行，不可空白。助理端另外限制：有中文 12 字（`brief.py` 驗證） |
| `plan`（選填） | **72 字元** | 可印 UTF-8 BMP；晨卡的課表是長按閱讀頁的下一頁，標題「今日課表」。助理端另外限制一頁 4 行：有中文 41 字、英文 80 字元（`brief.py` 與 `coach validate` 驗證） |
| `detail` | **120 字元** | 可印 UTF-8 BMP，依中英文字寬斷行。助理端另外限制一頁 4 行：有中文 41 字、英文 80 字元（`brief.py` 驗證）；Bridge 不拒收較長的舊卡 |
| 整包同步回應 JSON | **1515 bytes** | 原生 UTF-8 compact JSON，含 `ver`、`card`、`next_at`、`agent_seen_at`、等待晨卡標記 `mw`，練後回顧另帶同一天的今日建議 `today`；各欄位都寫滿字數上限的中文回顧卡、今日建議加上 `mw` 剛好放得下，放不下時先省略今日建議的 `plan`，再省略回顧的 `plan` |
| 卡片最長效期 | **18 小時（64,800 秒）** | 統一規則 `expires_at_from_now`：`expires_at > show_at`、`expires_at > now`、`expires_at - now <= 64800` |
