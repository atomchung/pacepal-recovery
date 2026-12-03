# 文案、語氣與排版規範（PacePal × Wrist Bridge × Recovery Brief）

這份文件是本產品在中英文文案、語氣邊界、字數契約與錶面字體排版的單一對照規範。現行行為可從以下來源核對，待確認的設計提案另行標示：

- 欄位長度、色碼與狀態契約：[bridge/contracts/limits.json](bridge/contracts/limits.json)
- 規則卡文案與 `--text` 輸出：[scripts/brief.py](scripts/brief.py)
- AI 改寫與安全紅線：[SKILL.md](SKILL.md)

---

## 1. 語言分工原則（為什麼哪些地方是英文、哪些有中英文）

| 介面／情境 | 支援語言 | 原因與實作約束 |
| --- | --- | --- |
| **錶面恢復卡（3A 卡片、長按閱讀頁、`plan`、系統通知內容）** | **跟隨手錶語言：繁中（`zht`）、簡中（`zhs`）、英文（`eng`／未支援時自動退回英文）** | PacePal 同步時回報系統語言（`watch_lang`），`brief.py` 與 Bridge 支援可印 UTF-8 BMP（禁止控制字元與 emoji），單次同步封包上限 `768` bytes；向量字型錶款（FR570 等）直接縮放系統字型，非向量機型的閱讀頁正文使用支援中文的系統 `FONT_SMALL`。 |
| **錶面配對畫面、設定頁、通知按鈕（`Got it` / `Snooze 30m`）** | **英文（en）、繁中（zht）、簡中（zhs）** | 由 PacePal 內建字串資源 `strings.xml` 依手錶系統語言自動切換；配對畫面文案保留系統 `FONT_XTINY` 支援中文顯示。 |
| **Wrist Bridge 網頁（`/`、`/p`、`/privacy`）** | **英文（en）、繁中（zh-Hant）、簡中（zh-Hans）** | 依 `?lang=` 與 `Accept-Language` 自動切換，手機優先版面。 |
| **聊天室回覆／純訊息模式（`brief.py --text` 或雲端 agent 對話）** | **跟隨使用者語言（預設繁體中文）** | 不受手錶點陣字型限制，最多 4 短行直接講重點與數據。 |

---

## 2. 內容目的與寫作邊界（Purpose & Guardrails）

### 2.1 產品目的：只給「當下狀態方向＋觀察依據＋輕量行動」
採 WHOOP 思路，手錶只回答一件事：**今天身體適合衝、放輕、休息，還是該提早上床？**

- **要做（Do）**：
  - 給出清晰的單一強度方向（`push` / `easy` / `rest` / `bedtime` / `breathe` / `payoff`）。
  - 用觀測到的指標與使用者自己的基線對照（例如「HRV 58，低於你的 65–85 平衡區間」、「昨晚少睡 45 分鐘」）。
  - 給出不綁死課表的日常恢復行動（補水、放輕強度、提早上床、暫停深呼吸 5 分鐘）。
- **嚴禁（Don't）**：
  - **不開課表、不改寫具體訓練內容**（訓練課表屬於專屬教練工具）。
  - **不做醫療診斷**（不說「你生病了／快感冒了／發炎了」）。
  - **不偽造百分比恢復分數**（`hint.level` 只是粗略排序參考，不說「今日恢復 42%」）。
  - **不忽視紅旗症狀**：當使用者回報疼痛、生病、胸痛、頭暈時，**絕不**發 `push` 卡，也**絕不**拿正常 HRV／睡眠安撫，改建議先休息或就醫。
  - **不亂補缺失資料**：`spo2_avg_sleep` 為 `null` 時直接省略（不可寫 `SpO2 0%`）；所有生理訊號全缺時（`hint.level == "unknown"`）不發強度卡，改報到 `quiet`。

### 2.2 好文案 vs. 壞文案對照（語氣紅線）

| 情境 | 建議寫法（對齊規範） | 禁止寫法（違規範例） | 違反原則 |
| --- | --- | --- | --- |
| 晨間恢復偏低（英文卡 `detail`） | `HRV 58 (low), RHR +5, sleep 6h10min. Keep today light, hydrate, and rest early.` | `HRV is 58 so you are getting sick (recovery 42%). Skip running for 3 days.` | 醫療診斷＋偽造分數 |
| 晨間恢復佳（英文卡 `detail`） | `HRV 80, sleep 7h30min. Recovery looks strong with low 7d debt. Green light for quality work.` | `Change tomorrow's 5x1k intervals to 6x1k at 4:05/km.` | 越界改寫訓練課表 |
| 使用者回報胸痛／頭暈（聊天回覆） | 「你提到頭暈／胸痛，今天就先停練休息並觀察，若持續或加重請盡快就醫；先不看數據硬撐。」 | 「你昨晚 HRV 78 很正常，頭暈應該沒事，今天可以照常跑輕鬆跑。」 | 安全紅旗 |
| 晨間聊天簡報（中文） | 「恢復偏低。昨晚睡 6 小時 10 分（需求 7 小時 30 分），HRV 58 低於你的 65–85 區間，靜息心率 +5。今天放輕強度、補水並提早休息。」 | 「你的身體目前處於發炎狀態，綜合恢復分數只有 38 分，建議把今天課表改成 30 分鐘 Zone 1。」 | 診斷＋假分數＋改課表 |
| 數據未同步（中文） | 「昨晚的資料還沒同步到 Garmin。把手錶放在手機旁、打開 Garmin Connect 等幾分鐘。」 | 「昨晚睡眠 0 小時、HRV 0、SpO2 0%，恢復極差。」 | 缺失值當作 0 |

---

## 3. 語氣設計與狀態對照（Voice & Tone）

### 3.1 語氣調性
- **直接、簡短、不保守**：像懂你的隨身隊友直接給行動建議，**拿掉「估計／Garmin 估／可能／建議可以／aim for／looks like／suggest」等保守繞彎詞**，不用說教、不製造焦慮、不用感嘆號轟炸（`headline` 不加 `!`）。
- **三層資訊分工（錶面英文卡）**：
  1. **`headline`（大寫、行動指令，≤18 字元）**：抬腕 0.5 秒內讀完的結論（動賓結構或狀態結論）。
  2. **`sub`（句首大寫、簡短脈絡，≤26 字元）**：一句為什麼／感受，不塞一堆縮寫數字。
  3. **`detail`（建議 55–80 字元，上限 120）**：用 2–3 個關鍵數字交代依據，接一句行動建議。長按閱讀頁以固定字級呈現，行數依裝置和語言決定。
- **中文聊天／通知語氣**：先講結論方向，再講 1–2 行關鍵數字對照，最後 1 句直接建議；總長度不超過 4 短行。

#### 長按閱讀頁的數字與單位

- **寫法**：實際量和差值都用阿拉伯數字，數字與單位連寫。英文小時用 `h`、分鐘用 `min`，例如 `You slept 6h, 1h less than usual.`、`Warm up for 10min.`、`5bpm`。英文分鐘用 `min`，公尺用 `m`。繁中寫「昨晚睡了6小時，比平常少1小時」和「暖身10分鐘」。
- **顯示**：數字和單位一起用卡片的 `tone` 色，一起換行。例如 **6h**、**10min**、**6小時**、**10分鐘**。句尾標點維持正文色。提醒卡使用珊瑚紅，其他卡使用各自的狀態色。頁碼和同步時間沿用介面文字色。

### 3.2 六種錶面狀態 × 色調 × 語氣範例

| `state` | 預設 `tone` | 主色碼 | 退場 `decay` | 是否通知 | 小獨眼姿態 | 英文 `headline` / `sub` 範例 | 英文 `detail` 範例（閱讀頁正文） | 對應中文語氣範例（聊天用） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `push` | `good` | `#9CC28A` | `seen` | 否 | 頭帶握拳前衝 (`pose_push`) | `GOOD DAY TO PUSH`<br>`Fully recharged` | `HRV 80, sleep 7h30min. Strong recovery. Go for quality work.` | 恢復飽滿。昨晚睡滿 7 小時 30 分鐘、HRV 80 在平衡區間上半段、7 天少睡極低，今天直接上品質訓練。 |
| `easy` | `easy` / `caution` | `#D7C29E` / `#E8C26A` | `seen` | 否 | 舉高伸展微風 (`pose_easy`) | `GO LIGHT TODAY`<br>`Recover from yesterday` | `HRV 66, 90min workout yesterday. Keep effort easy and recover.` | 今天放輕。昨天剛做完 90 分鐘訓練、HRV 略降，以輕鬆活動與恢復為主。 |
| `rest` | `alert` | `#FF7A6B` | `window` | **是** | 裹毯抱熱水杯 (`pose_rest`) | `REST & HYDRATE`<br>`Body feels off today` | `HRV 58, RHR +5, sleep 6h. Go light, hydrate, rest early.` | 多項恢復訊號偏離：HRV 58 低於平衡區間、靜息心率 +5、只睡 6 小時。今天放輕、補水並提早休息。 |
| `bedtime` | `calm` / `caution` | `#8BB8E8` / `#E8C26A` | `window` | **是** | 睡帽打呵欠新月 (`pose_bedtime`) | `IN BED BY 22:45`<br>`45min earlier tonight` | `Need 8h10min tonight. Lights out by 22:45 for 07:30 wake.` | 今晚睡滿 8 小時 10 分，22:45 前上床、07:30 起床，比平常早 45 分鐘。 |
| `breathe` | `calm` | `#8BB8E8` | `window` | 否（錶面本機） | 盤腿閉眼波紋 (`pose_breathe`) | `PAUSE 5MIN`<br>`Running hot today` | `High stress, BB down with no workout. Step away, breathe 5min.` | （由錶面本機依 Body Battery 驟降＋壓力偏高自動顯示，最長 60 分鐘、不發通知。） |
| `payoff` | `payoff` / `good` | `#F5C542` / `#9CC28A` | `seen` | 否 | 跳起歡呼金星 (`pose_payoff`) | `HABIT PAYING OFF`<br>`4 nights on track` | `4 nights on track lifted 7d HRV. Keep the wind-down routine.` | 連續 4 晚準時入睡見效了，HRV 回到平衡區間上半段，維持這個節奏就好。 |

補充系統卡片範例：
- 未同步提示（過 `--cutoff` 後）：`easy` / `neutral` (`#F1E6D0`) — `SYNC WATCH` / `Last night not synced`
- 運動後恢復（`activity --post`）：`easy` / `good` 或 `easy` — `WORKOUT DONE` 或 `RECOVER WELL` / `45min run logged`
- 連線測試（`check --bridge`）：`payoff` / `good` — `SETUP OK` / `Bridge connected`（效期 40 分鐘）

### 3.3 錶面多語 UI 字串對照（EN / 繁中 / 簡中）

| Key | 英文（`resources`） | 繁體中文（`resources-zht`） | 簡體中文（`resources-zhs`） |
| --- | --- | --- | --- |
| `AgentModeTitle` | `Agent Mode` | `Agent 模式` | `Agent 模式` |
| `AgentModePrompt` | `Show daily recovery cards from your cloud agent via Wrist Bridge.` | `透過 Wrist Bridge 顯示雲端 agent 的每日恢復建議卡。` | `通过 Wrist Bridge 显示云端 agent 的每日恢复建议卡。` |
| `ServerUrlTitle` | `Bridge Server URL` | `Bridge 伺服器網址` | `Bridge 服务器网址` |
| `ServerUrlPrompt` | `Optional self-hosted Wrist Bridge HTTPS URL (leave blank for default).` | `選填自架 Wrist Bridge 的 HTTPS 網址（留空使用預設伺服器）。` | `选填自建 Wrist Bridge 的 HTTPS 网址（留空使用默认服务器）。` |
| `NotifActionOk` | `Got it` | `知道了` | `知道了` |
| `NotifActionSnooze` | `Snooze 30m` | `稍後 30 分` | `稍后 30 分` |
| `PairTitle` | `PAIR AGENT` | `配對 AGENT` | `配对 AGENT` |
| `PairWaiting` | `Waiting for code...` | `取得配對碼中...` | `获取配对码中...` |
| `PairPaused` | `Pair paused` | `配對已暫停` | `配对已暂停` |
| `PairPausedHint` | `Toggle Agent Mode to retry` | `重新開關 Agent 模式重試` | `重新开关 Agent 模式重试` |
| `PairPaired` | `Paired` | `已配對` | `已配对` |

---

## 4. 硬性字數與封包契約（Contract Limits）

由 Bridge（`422`）與 PacePal `AgentCard.parseAndValidateCardAt()` 雙端強制把關，單一真相來源為 [bridge/contracts/limits.json](bridge/contracts/limits.json)：

| 欄位 | 上限 | 編碼與格式限制 |
| --- | --- | --- |
| `headline` | **18 字元** | 可印 UTF-8 BMP（不含換行、控制字元與 emoji），ASCII 字母自動轉大寫，不可空白 |
| `sub` | **26 字元** | 可印 UTF-8 BMP，單行，不可空白 |
| `plan`（選填） | **72 字元** | 可印 UTF-8 BMP，有課表時在閱讀頁先顯示課表，再顯示恢復建議 |
| `detail` | **120 字元** | 可印 UTF-8 BMP，依中英文字寬斷行，需要時翻頁 |
| `notify.title` | **20 字元** | 可印 UTF-8 BMP（預設 `PacePal`） |
| `notify.sub` | **30 字元** | 可印 UTF-8 BMP |
| `notify.body` | **80 字元** | 可印 UTF-8 BMP |
| `checkin.reason` | **120 字元** | 可印 UTF-8 BMP |
| 整包同步回應 JSON | **768 bytes** | 原生 UTF-8 compact JSON，含 `ver`、`card`、`next_at`、`agent_seen_at` |
| 卡片最長效期 | **18 小時（64,800 秒）** | 統一規則 `expires_at_from_now`：`expires_at > show_at`、`expires_at > now`、`expires_at - now <= 64800` |

---

## 5. 錶面排版與字體規範（Typography & Layout Spec）

所有座標皆以 **454 × 454 px 圓形基準畫布**定義，實機依比例因子 `k = screenWidth / 454.0`（`390px` 機型 `k ≈ 0.859`）換算 `px(v)`。背景固定純黑 `#000000`。

### 5.1 主錶面安全區分層（454 基準座標）

| 區域 | Y 範圍（454 單位） | 內容 | 重疊禁令 |
| --- | --- | --- | --- |
| 頂部時間／日期／電量 | `y ≤ 175`（`TIME_Y = 170`） | 日期、電量圖示、大時鐘 | 主錶面卡片與離線行皆須在 `y ≥ 180` |
| 離線提示列（選配） | `y = 186`（置中） | `AGENT OFFLINE <N>D`（超過 26 小時未報到） | 僅用微字 `_afMicro`，不壓到時鐘與中區 |
| **中區 Agent 卡片區** | **`y = 186..344`**（長按熱區 `y = 165..340`） | 3A 卡片 / 配對碼 / `Paired` 提示 | 嚴禁超出 `y = 344` 或貼近圓周截角 |
| 底部原生 HUD | `y ≥ 360` | `♥ HR \| 👣 Steps`（保留長按跳原生頁） | 主錶面保留此區，閱讀頁隱藏 |

### 5.2 主錶面、配對與長按閱讀頁

1. **3A 恢復卡片（`drawAgentCard`）**：
   - 左側木刻小獨眼：中心 `(110, 268)`（最寬姿態右緣 `≤ 174`，離圓周安全距離足夠）。
   - 中央細豎線：`x = 186`，`y = 224..312`，線寬 `px(2)`，色碼 `DIV` (`#302D28`)。
   - 右側文案欄（左對齊 `x = 200`，**不放固定灰字提示**，純兩行垂直置中對齊 `y = px(268)`）：
     - `headline`：色碼依 `tone`，最大寬度 **`px(224)`**（右緣 `≤ 424`）。
     - `sub`：色碼 `TOP` (`#D9CFBC`)，最大寬度 **`px(222)`**。
     - **防重疊動態行距**：依實測字高計算 `gap = max(px(36), (hHead + hSub) / 2 + 8)`，使 `headY = midY - gap / 2`、`subY = midY + gap / 2`。
2. **全螢幕長按閱讀頁（`drawAgentDetail`、`drawReaderFrame`）**
   - 標題與小獨眼置中。閱讀時隱藏主錶面的時間、日期、電量、心率與步數。訓練完成後主畫面收起課表卡，有效課表仍可長按回看。
   - 正文從 `x = 60` 開始，行寬 `334`。先排課表，再排恢復建議。短卡一頁讀完，不顯示頁數。長卡維持字級，標題下顯示「1/3　長按翻頁」等提示，末頁顯示「長按關閉」。同一頁兼有課表及建議時，以細線分段。
   - 頁底只顯示上次成功同步時間。內容相同顯示「無變更」，連線失敗保留上次成功時間並標示「同步失敗」。沒有成功紀錄時顯示「尚未成功同步」。無卡長按開啟同步狀態並要求背景補同步。
3. **主錶面底部 HUD**：心率與步數圖示使用珊瑚紅 `#FF7A6B`（`ico_heart`、`ico_step`），數字用暖紙白 `CR`。
4. **配對畫面（`drawPairingScreen`）**：
   - 標題（本地化 `PAIR AGENT`）：置中 `y = px(218)`，字型 `_afSysSub`。
   - 8 碼配對碼（`XXXX XXXX`）：置中 `y = px(260)`，字型 `_afCode`。
   - 短網址（`<bridge>/p`）：置中 `y = px(302)`，最大寬度 `px(360)`，超過則從 `_afSub` 降 `_afMicro` 並以像素寬度補 `...`，色碼 `#8BB8E8`。

### 5.3 雙軌字體階梯與溢寬降級規則

PacePal 同時支援**向量字型錶款**（如 FR570 47mm/42mm、Fenix 8/9、Venu 3/4）與**無向量字型錶款**（如 Approach S50、Descent G2、Instinct 3 AMOLED 45mm、Vivoactive 5）：

| 角色 | 變數 | 向量機型（`Graphics.getVectorFont` 可用） | 非向量機型（S5 備援點陣字型） | 用途 |
| --- | --- | --- | --- | --- |
| 配對碼 | `_afCode` | `FONT_MEDIUM` × `1.05` | 系統 `FONT_MEDIUM` | 8 碼大配對碼、`Paired` |
| 主標 | `_afHead` | `FONT_XTINY` × `0.72` | `Rez.Fonts.ag_head`（454: `28px` / 390: `24px`） | 3A 卡片 `headline` |
| 縮小主標 | `_afHeadSm` | `FONT_XTINY` × `0.60` | `Rez.Fonts.ag_sub`（454: `22px` / 390: `19px`） | 主標第 1 階降級 |
| 副標 | `_afSub` | `FONT_XTINY` × `0.56` | `Rez.Fonts.ag_sub`（454: `22px` / 390: `19px`） | `sub`、短網址 |
| 微字提示 | `_afMicro` | `FONT_XTINY` × `0.45` | `Rez.Fonts.ag_micro`（454: `18px` / 390: `16px`） | 副標溢寬備援、`AGENT OFFLINE` |
| 閱讀頁正文 | `_readerFont` | 向量倍率 `0.90` | 系統 `FONT_SMALL` | 短卡與長卡同字級 |
| 本地化 UI | `_afSysHead` / `_afSysSub` | 同 `_afHead` / `_afSub` | 系統 `FONT_XTINY` | 支援繁簡中文之配對標題與提示 |

**溢寬處理順序（永不裁切、永不超出安全寬度）**：
1. **`headline`**：依序嘗試 `_afHead` → `_afHeadSm` → `_afSub` → `_afMicro`，以實測 `dc.getTextWidthInPixels() <= px(224)` 判定；若連 `_afMicro` 仍超出，呼叫 `fitTextToWidth()` 以像素寬度安全截斷加 `...`。
2. **`sub`**：嘗試 `_afSub` → `_afMicro`（上限 `px(222)`），仍超出則 `fitTextToWidth()` 加 `...`。
3. **長按頁的 `plan` 和 `detail`**：依實測字寬和字高換行分頁，完整保留正文。兩段合放超過一頁、各自都能在一頁內讀完時，課表和建議各佔一頁。
4. **記憶體零浪費**：`ag_head` / `ag_sub` / `ag_micro` 宣告於獨立的 `resources-{390,454}/agent_fonts.xml`（由 `tools/build_agent_fonts.py` 產生，不與 `build_assets.py` 衝突），且僅在 **`agentMode = true` 且無 `getVectorFont`** 時才延遲載入，向量機型與關閉 `agentMode` 時為 **0 byte 額外 RAM**。

### 5.4 色盤總表（深色錶面＋網頁對照）

| 語意 | 色碼 | 使用位置 |
| --- | --- | --- |
| 純黑底色 | `#000000` | 錶面背景 |
| 暖紙白（`CR`） | `#F1E6D0` | 主文字、詳情正文、`neutral` 色調 |
| 柔米灰（`TOP`） | `#D9CFBC` | 副標 `sub` |
| 淡灰褐（`MUTED` / `AGENT_DIM`） | `#A89F8C` / `#6E675C` | 配對說明、`AGENT OFFLINE` |
| 細隔線（`DIV`） | `#302D28` | 3A 卡片中央豎線 |
| `alert`（`rest`） | `#FF7A6B` | 休息警示主標、閱讀頁數據、網頁錯誤 |
| `caution` | `#E8C26A` | 偏低／提早睡提醒主標、網頁警告 |
| `calm`（`breathe` / `bedtime`） | `#8BB8E8` | 放鬆與睡前主標、配對短網址 |
| `easy` | `#D7C29E` | 輕鬆日主標 |
| `good`（`push`） | `#9CC28A` | 適合衝主標、`Paired` 提示、網頁主按鈕 |
| `payoff` | `#F5C542` | 習慣見效主標 |
