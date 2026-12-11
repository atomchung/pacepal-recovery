# PacePal 恢復助理

> **給 AI 助理：** 使用者貼了 PacePal 的開始訊息時，用 Git 把本 repo clone 到私人工作區，讀 checkout 裡的 [`SKILL.md`](https://github.com/atomchung/pacepal-recovery/blob/main/SKILL.md)，照它設定或繼續。這份 README 是給使用者看的說明，設定步驟以 `SKILL.md` 與 `scripts/brief.py` 的輸出為準。

[English guide](https://github.com/atomchung/pacepal-recovery/blob/main/README.en.md)

用自己的 AI 助理查看昨晚的睡眠、心率變異度（HRV）與靜息心率。只要裝置已同步到 Garmin Connect，就能先在聊天裡看第一份摘要。想抬腕看建議或今天的課表，可以另外連接支援 Agent Mode 的 PacePal 錶面。每日問答留在私人聊天。

Garmin 提供量測與個人基準。助理依昨晚恢復、近期有負荷紀錄的訓練日和你回報的感受，評估今天的恢復分數（滿分 100），參考近期常做的運動，建議今天適合的活動與時間，顯示在晨卡第二行。預設只設定晨間私人問題。沒有週課表也能收到建議與練後回顧，改做其他運動不算漏課。依據不足的數字留白。配對後，在聊天詢問會得到已發晨卡的同一份結論。睡前以 Garmin 已計入睡眠歷史的今晚需求推算上床時間，練後回顧沿用當晚目標。

## 開始或繼續設定

PacePal 錶面可單獨記錄步行旅程。PacePal 恢復助理可單獨在聊天讀 Garmin 資料。想把聊天裡的建議也送上錶，再把兩者配對。

| 我從哪裡開始 | 到第一份結果的路徑 |
| --- | --- |
| 官網找到恢復助理 | 複製下方聊天訊息 → 自己的私人助理 → 連接 Garmin → 聊天收到有日期的摘要 |
| Connect IQ 安裝錶面 | [安裝 PacePal](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b) → 同步並選用 → 看步行旅程。想收卡且有 Agent 模式 → 複製手機設定的開始訊息 → 同一位助理引導配對、連接 Garmin → 錶面同步後確認首卡 |

**先從官網或聊天開始**，複製這句：

> 請依 PacePal 官網的助理指南，帶我在聊天查看第一份 Garmin 恢復摘要。 https://paceandstaystrong.com/pacepal-agent.txt

**先裝錶面**，在手機 Connect IQ Store 選手錶 → 我的錶面 → 已安裝的 PacePal → 設定。複製第 1 步的「**1. 複製給 AI 助理的訊息**」。手機內建文字如下。從官網開始的人可直接在原聊天繼續。

> 請依這份指南連上我的 Garmin，並把每日建議送到我的 PacePal 錶面。 https://github.com/atomchung/pacepal-recovery

貼給自己的 Grok Bot 或 ChatGPT 裡的 OpenAI Dot。可在同一則訊息加入想要的服務，例如「只看一次」或「每天早上 7 點在錶上看恢復、在聊天答題，時區台北」。也可選睡前卡、練後回顧或請助理擬課表。中途回來，請同一位助理沿用配對與已選服務，只補缺少的資料。

設定期間，助理每則回覆都會告訴你走到哪一段、這一段的步驟，以及下一步由誰做；要你回答時附上幾個短回覆，宿主支援按鈕時點一下就好。手錶版分四段：安裝錶面（Garmin Connect App 連好手錶、安裝 Connect IQ App、在 Connect IQ 搜尋 PacePal 安裝、在手錶選 PacePal 錶面）、PacePal × Garmin API（建立個人 API 金鑰）、配對（等手錶同步時先在聊天給第一份建議）、每天自動送達。每一段都要有證據才算完成，例如手錶在配對後真的同步過、錶上真的取回了卡片；只有助理或你說「好了」不算。安裝錶面要等手錶第一次回報才打勾。全部完成，代表每天的排程已經自己跑過一次。

助理用 Git 把本 repo clone 到私人工作區，依 [SKILL.md](https://github.com/atomchung/pacepal-recovery/blob/main/SKILL.md) 操作，之後在同一個 checkout 用 `python3 scripts/brief.py update` 更新；排程工作每次執行前也會先更新。沿用既有配對與金鑰；排程以 `brief.py setup` 列出的工作為準。

1. **先完成 Garmin 金鑰，再配對手錶。** 先驗證 Garmin 個人 API 金鑰；只想在聊天試看一次，驗證完立刻拿到含個人基準的完整恢復摘要。要送到手錶：助理接著在聊天給你 8 碼，你到手機 Connect IQ App 的 PacePal 設定開 Agent 模式、貼上 8 碼並儲存。手錶認領和第一次同步要等幾分鐘，這段時間助理會在聊天給完整恢復摘要並存好每天的排程。手錶同步後長按錶面中間看到「連線成功」，當天第一張真正的建議卡也會送上手錶。
2. **輕量開始每日問答。** 晨間問答預設先用 2 題（身體有無不適與今日體感）直接開始，不用一開始就做問卷設定；日後想追蹤咖啡、睡眠習慣隨時再加題。
3. **自動建立基礎排程。** 持續使用時，助理只問你通常幾點起床（沒回答就用 Garmin 最近 14 晚的起床時間，推不出來用 07:30），接著直接建立排程：錶面使用者是早上的晨卡檢查、20:00 更新睡前卡與練後回顧；聊天使用者是每天早上一則恢復摘要。建好後助理會告訴你下次執行時間，以及如何更改或暫停。之後隨時可在聊天問「今天恢復如何」「幫我看今天的運動」。只想看一次或不要排程，直接說就好。已接受的課表繼續使用，只有你要求排課時才會擬稿。

隨時可問「我開了哪些服務？下一次什麼時候、在哪裡收到？」助理會核對 Grok 的 Routines 或 Dot 的「已排程」，列出已啟用、已暫停及仍待設定的服務。定時服務列當地時間，運動事件列觸發條件。讀不到排程時會標為未知。

20:00 的排程會回顧當時已同步的運動。若希望由錶面回報運動來喚起 Grok Bot，配對後再設定[運動事件與 Grok Routine](#workout-recap)。

## 從睡前到隔天，手錶顯示什麼？

睡前卡到約定時間才出現。過點仍可看上次就寢目標，長按看日期與完整安排。次日有效晨報到錶才交接，練後回顧可暫時優先。明確撤回的卡片不保留。

晨間有完整、部分或缺少夜間量測時，助理會說明當下可用的依據。一般同步、重看或重送會沿用同一份建議。平常有睡眠紀錄（前 7 晚至少 4 晚）的人，要等昨晚睡眠進了 Garmin 才會收到晨卡。睡眠進來之前，身體能量還停在睡前的低點，靜息心率也只算了部分資料，兩者都比實際差，所以晨卡不會先用它們下判斷。等待時錶面照常顯示；長按看到平常的內容（卡片，或沒有卡時手錶讀到的今日身體狀態），最後多一頁「到 Garmin Connect app 同步睡眠資料」，同時請助理重查。睡眠一進 Garmin，晨卡就會出現；當地 18:00 前任何時間都可以，下午或傍晚才練也用得上。到 18:00 睡眠仍沒進來，當天就沒有晨卡，錶面也不另外提示。平常不戴錶睡覺的人不受影響，照舊立刻收到不含睡眠的晨卡。

錶上的晨卡靠下方的[運動事件 webhook](#workout-recap)叫醒助理：早上第一次抬腕、之後再看錶、長按更新，以及助理排好的重查時間都會叫醒它；另外保留至少一個早上的定時晨間檢查，萬一叫醒沒送到也補得上。助理收不到 webhook 時，設定會改排固定的晨間檢查：起床後 15 分鐘與 90 分鐘，之後每隔最多 2 小時檢查一次到 17:45，最後 18:00 收尾。睡眠在 17:45 前同步，晨卡會在 2 小時內出現。睡前卡不受影響：晨卡一出，或到 18:00 還沒有睡眠，助理會順便補出還沒出的睡前卡。今天的睡眠到 18:00 還沒進來，或你平常不戴錶睡覺，助理會改用平常的睡眠需求與起床時間推算。

有重要的新資訊時，你可以請助理修訂或撤回；手錶下次成功同步時更新。卡片安靜送達，沒有震動、手機補提醒或隔天重播。你可請助理列出、修正或移除它記下的私人情境。Recovery 的私人情境與課表獨立於 Long Run Hybrid Coach。

## 有課表時會收到什麼？

晨間建議會根據昨晚的恢復和昨天的活動，把今天的訓練放進一句話，例如「昨天長跑後，昨晚比平常少睡一小時，今天原訂的慢跑就放輕鬆。」助理只引用 Garmin 實際量到的指標。

運動後，助理先核對實際完成的活動、你有提供的體感、晨間依據，以及今天還有哪些安排，再寫一句建議。上午重訓、晚上還想跑時，助理可以幫你判斷何時再評估腿部狀態；有依據時才會估休息範圍。若沒有新的行動，助理只保留活動紀錄。

同日最多可排兩堂不同運動。練後由助理依晨卡與實績確認仍有效的安排，取消或不確定就省略。跨午夜仍沿用同夜未到期的睡前目標。知道開始時間，可填當地 `start_time`（例如 `19:00`）；只知道同一天，就標成「今日另排」。已有時間且已過點的課不顯示為下一堂。運動回顧依 Garmin 完成紀錄觸發；課表上的時間只用來顯示安排。兩筆活動各自去重。若兩次回顧都在下次錶面同步之前到達，只顯示按實際完成時間排序、最近且仍有用的一張。

## 可以用哪個 AI 助理？

- **Grok Bot**：打開自己的 Bot 私人聊天。已有使用者用真實 Garmin 資料配對，並在 Forerunner 570 看到晨間與睡前卡。1.1.5 已在手腕讀到手動補送的練後回顧，並核對 Bridge 同步版本。想由運動事件啟動，需另外設定 [Grok Routine](#workout-recap)。請依序核對事件送達、Routine 執行紀錄、Bridge 卡片版本及錶上回顧。這條運動事件到真錶的完整路徑仍待驗。
- **OpenAI Dot**：在 ChatGPT 打開自己的 Dot，讓它用 Git clone 本 repo。可先說「用合成活動幫我試一次練後回顧」。已驗證手動聊天啟動、隔離 Bridge 收卡與模擬錶讀回。使用真實資料前，先確認執行環境可安全保存金鑰且下次仍能取用。目前尚無已驗證的個人 Dot 外部 webhook。若選定時，請在「已排程」核對工作，並在 Activity 查看一次實際執行。已觀察到一次性排程自行啟動合成測試並回報完成。Dot 回報兩筆晚到的合成運動各有一張卡，模擬錶依序讀回 v2、v3。正式金鑰跨任務使用、長期排程與真錶收卡仍待驗。
- **Meta Muse**（實測中）：在 Muse 聊天請它用 Git clone 本 repo。Muse 把 Garmin 金鑰存在自訂連接器，不用 Secrets；它會跳出一張輸入卡，卡上要填 `ApiKey`、一個空格，再接金鑰，例如 `ApiKey 7f3a…`。只填金鑰時 Garmin 會回「Authentication missing」。卡片不管填什麼都顯示「無法連結。請檢查 API 金鑰並再試一次。」時，這不是金鑰造成的，不用重建金鑰：請 Muse 換一個連接器名稱重建，再填一次。這個填法依 2026-12-10、11 實測的 Muse 連接器行為，Meta 官方說明沒有寫；Muse 卡片上的說明不同時，以卡片為準。設定時 Muse 會為 GitHub、garmin.com 和 Wrist Bridge 三個網站各跳一張核准卡（在右側面板的盾牌分頁，或輸入框上方的「一項工作需要檢閱」），每張都選「這個網站一律允許」。Garmin 和 Wrist Bridge 已驗證之後聊天和排程都不再詢問，GitHub 預期相同。不要選「一律允許這項排定的任務」：每個排程碰到每個網站都要再按一次，沒按就逾時、那次不跑。排程每次執行會自己透過連接器換 Garmin token。已驗證用真實 Garmin 資料產生晨間摘要，排程讀過健康資料後仍能連到 Wrist Bridge。Muse 沒有 Wrist Bridge 能呼叫的網址，所以練完、睡眠進 Garmin 這類喚醒改由一個 Muse hook 每 5 分鐘向 Wrist Bridge 查一次，有新喚醒才叫醒助理，排程只留晨間和晚間兩個。手錶配對、錶上收卡、每日排程和這個 hook 仍待驗。

一支錶同時只能配一位助理。換另一位助理重新配對後，原來的助理就不再送卡到錶上。

## 連接 Garmin 資料的操作說明

1. 在手機或電腦瀏覽器登入 **Garmin Connect 網頁版**。從右上角「基本資料和帳號」進入 **個人 API 金鑰**（Personal API Key），選 **建立金鑰**（Create Key），閱讀並接受條款、選有效期限，再產生金鑰。這把金鑰只顯示一次。[開啟金鑰設定](https://connect.garmin.com/app/settings/personalApiToken) · [Garmin 官方說明](https://support.garmin.com/zh-TW/?faq=HfTwLfw1Gn2A7WS1GdAMH8)
2. 在實際執行助理的私人環境中，透過其 **Secrets／祕密設定** 新增 `GARMIN_PERSONAL_API_KEY`，值填剛產生的金鑰。另設 `GARMIN_BRIEF_TZ` 為你的時區，例如 `Asia/Taipei`。若由自己的電腦執行，也可由本人直接存入只有自己能讀寫的檔案（`~/.config/garmin/connect-personal-api-key`，權限 600）。請勿把金鑰貼到聊天、GitHub 或錶面設定。
3. 請助理在含有 `SKILL.md` 的專案根目錄執行 `python3 scripts/brief.py check`。程式只用 Python 標準函式庫。助理的私人工作區需有 Python 3.9 以上及 HTTPS 網路。

看到 `"status": "ok"` 和 `"key_verified": true` 就代表 Garmin 已接受金鑰。接著請助理執行 `python3 scripts/brief.py morning --preview`，在聊天解讀今天實際取得的指標。缺少的指標會標示為尚無讀值。若你昨晚有佩戴，也確認裝置尚未上傳，可與 Garmin Connect 同步後再看。這個預覽會保留今日正式晨報，也不會發錶卡。金鑰到期或遺失時，到同一個 Garmin 設定頁重新產生，再更新 Secrets。

## 在手機下載並選用 PacePal 錶面

1. 用手機開啟 [PacePal 的 Garmin Connect IQ 商店頁](https://apps.garmin.com/apps/096df627-5c78-428b-8eda-e6dec8f78f5b)。確認相容裝置清單包含你的手錶，再到手機的 Connect IQ Store 選擇該手錶，按「安裝」。已經安裝的人請先檢查是否有更新。
2. 打開 Garmin Connect，保持手機和手錶連線並同步。在手錶的錶面選單選用 **PacePal**；看到隨步數登山的小怪獸，就已安裝成功。
3. 要在手錶上收卡，請到手機 Connect IQ Store 裡已安裝的 **PacePal → 設定**，開啟 **Agent 模式** 並儲存。已配對的使用者保持 Agent 模式開啟，先請助理查看現有連線。

**找不到 Agent 模式？** Garmin 正式商店的 PacePal 1.1.6 提供此選項。先核對相容錶款、更新已安裝的 PacePal，再與 Garmin Connect 同步。等待更新時，可以先在聊天看摘要。

## 透過 Wrist Bridge 配對並收到第一張卡

Wrist Bridge 是助理和錶面之間的小服務。助理把要顯示的卡片交給它，手錶連上手機後定期取回。每人各自使用自己的 Garmin 金鑰；金鑰留在助理端，Bridge 會收到卡片文字，其中可能包含恢復指標。助理連 Bridge 時會註明自己是哪一種助理（例如 grok、dot），要配對碼時也會註明你是從官網還是錶面設定開始。排程執行時讀不到 Bridge token 或 Garmin 金鑰，助理會再送一筆匿名失敗回報，只有助理類型、失敗種類和版本號，不含配對編號、token 或健康資料；在排程指令加上 `PACEPAL_FAILURE_REPORT=0` 就不會送。[Bridge 隱私說明](https://wrist-bridge-production.up.railway.app/privacy?lang=zh-Hant)

1. 保持手機連著手錶，讓手錶顯示 PacePal。首次配對時，請助理給你配對碼：它執行 `python3 scripts/brief.py pair`，在聊天顯示 8 碼。到手機 **Connect IQ App → 手錶 → 我的錶面 → PacePal → 設定**（Beta 版在 Garmin Connect App 沒有設定按鈕），開啟 **Agent 模式**，把 8 碼貼進 **AI 助理配對碼** 欄位，按 **儲存**。配對碼只能用一次，15 分鐘內有效；PacePal 必須是目前的錶面。手錶約 5 分鐘內連上後，這個欄位會改成 **已配對**；碼打錯、用過或過期時，欄位會寫出下一步。若已經連過，手機顯示 **已配對** 或這個欄位空白時，保留 Agent Mode 開啟，告訴原本的助理：「請只查我的錶面版本與上次同步時間。」助理可執行 `python3 scripts/brief.py watch-status --tz Asia/Taipei`。版本是手錶最後回報的值，時間早於更新時需等下次同步。下面的發卡步驟供首次收卡測試使用。
2. 存好後，助理執行 `python3 scripts/brief.py pair --wait`，告訴你目前卡在哪一步：碼已發出、手錶已認領、手錶已同步、測試卡已在錶上看到。手錶同步過才算配對完成。手錶認領後，助理會把長期憑證存在自己的私密目錄（不能保存檔案的助理改存進 Secrets 的 `WRIST_BRIDGE_TOKEN`），並送出「連線成功」測試卡；長按錶面中央同步，看到卡片就告訴助理。同步後先確認自己手機的欄位寫著 **已配對**，再讓助理送健康資料。碼過期或弄丟時，請助理執行 `pair --new` 給新碼。

3. 助理回傳 `test_card_ver` 為正整數，代表 Bridge 已接收卡片。保持手錶與手機連線，等下一次錶面同步（想提早收到可長按手錶中間觸發 5 分鐘內同步）。手錶顯示 **「連線成功」或「SETUP OK」**，長按中間能看到內容，即確認手錶收到測試卡。測試卡會寫入日間卡位，效期會自動涵蓋下一次同步時間。配對當天，助理接著送第一張真正的建議卡：當地 18:00 前送晨卡（若今天的睡眠還沒進 Garmin，要先在 Garmin Connect app 同步睡眠，且需完成上方第三步的 webhook 才會出現）；18:00 後改送睡前卡，若今晚的就寢時間已過，第一張卡就是明早的晨卡。之後的定時晨報與睡前卡仍要在上方第三步另行啟用。

如果一直沒收到，先打開手機 Garmin Connect 同步，再確認手錶目前選用的是當初配對的那個 PacePal 錶面。請助理查看上一次檢查回傳的 `last_sync_at` 與預估等待分鐘 `expected_watch_sync_within_min`。配對碼過期時，請助理執行 `pair` 給新碼，再貼一次（舊版錶面則等錶面出現下一組碼後重開手機設定）。若錶面明確顯示「配對已暫停」，才依錶上提示重試。已配對的人請保持 Agent Mode 開啟；關閉會解除配對。需要協助可以[回報問題](https://github.com/atomchung/pacepal-recovery/issues)，請只附錶款、版本和錯誤訊息，遮掉配對碼、金鑰和健康資料。

<a id="workout-recap"></a>

## 運動後如何自動收到回顧？

**先選擇怎麼啟動助理。** 隨時在聊天說「幫我看看今天的運動」就能手動查詢。想固定時間回顧，可和助理約定時區與時間，請它讀回已啟用的排程。若想運動結束後自動喚起 Grok Bot，請先配對支援 Agent Mode 的 PacePal 錶面，再設定下面的 webhook。它是一個讓 Wrist Bridge 通知你自己的 Grok Routine 開始工作的網址。

1. **在自己的 Grok Bot 建立 Routine。** 請助理照 `setup` 印出的 `pacepal-webhook` 工作建立一個 webhook Routine：每次收到請求，就在 PacePal 的 checkout 執行那條指令，把請求內容導入 stdin，再依 SKILL.md 處理回傳的任務。打開 Routine 的 Webhook 區塊，桌面看 **POST to**，手機看 **URL**。每個配對只登記一個網址，所以這個 Routine 也會收到晨卡的 `morning_awaiting_sleep`：今天還沒有晨卡時，早上第一次抬腕、長按更新或助理排好的重查時間到了都會送出，同一條指令會處理。手錶當天第一次達到步數目標時也會送一次 `step_goal`，助理會改寫今天剩下時間的建議；這次改寫和每次運動回顧後的改寫一樣，只更新長按看到的文字，不會在錶面跳出。若設定事件篩選，請允許 `reason = activity_completed`、`morning_awaiting_sleep` 與 `step_goal`；只允許前者時，晨卡只能靠定時的晨間檢查。Bridge 傳出的 JSON 只有 `reason` 和 Unix 時間 `at`。運動種類、心率、課表及 Garmin 金鑰留給助理在自己的工作區讀取。[Grok 官方觸發器說明](https://docs.grok.com/grok-bot/routine-triggers)
2. **讓配對好的 Bridge 知道要通知哪個 Routine。** 在私人 Secrets 設定 `PACEPAL_WAKE_URL` 為 Routine URL，`PACEPAL_WAKE_AUTHORIZATION` 可直接貼入該頁複製的完整 Authorization 標頭，也可使用以 `Bearer ` 開頭的值。請直接在 Secrets 輸入這兩項，再讓助理執行 `python3 scripts/brief.py wake register`，用 `python3 scripts/brief.py watch-status` 確認 `webhook_configured` 為 true。請勿把 URL 或授權貼到聊天、截圖或 issue。
3. **運動後分段查結果。** 錶面下次將運動完成事件同步給 Bridge 後，請助理用 `watch-status` 讀取 `webhook_delivery` 的時間、結果與可用的 HTTP 狀態；晨卡叫醒助理的結果另記在 `morning_wake_delivery`。收到 HTTP 200 表示 Grok 接受請求；事件篩選未匹配時也可能回 200。打開自己的 Grok Bot 聊天，看這次 Routine 的執行紀錄與結果，才能確認助理真的執行。可請助理提供本次執行的 commit。回傳 `set_card` 時核對 Bridge 卡片版本。Bridge 回傳卡片版本後，還要等手錶同步並看到該次回顧，才確認錶上顯示。若 `webhook_delivery_supported` 為 false 或狀態沒有該欄位，送達狀態未知。支援回執但 `webhook_delivery` 為 null 時，目前沒有可讀的結果。
4. **已觸發，Garmin 尚無新紀錄？** Bridge 對同一配對的運動事件有 30 分鐘冷卻期。結果為 `cooldown` 時，這次事件會記成一個待補通知（`watch-status` 的 `webhook_deferred_at`），冷卻結束後手錶第一次同步時補叫一次 Grok；冷卻內的多筆事件只補叫一次。先讓手錶同步到 Garmin Connect。可在同一個聊天手動重查；若你已授權宿主進行內部安靜補查，也可依約定檢查。這不會主動通知你。每人只保留一個待執行的補查，執行後就結束。若另有已啟用的當日運動檢查，可在那次接續。助理用實際取得的 Garmin 活動 ID 去重，不能從 webhook 的時間推定是哪一堂；讀不到紀錄時先不發卡。若宿主無法安排稍後執行，助理會告訴你如何手動再查。請在宿主讀回下次執行時間，才把補查視為已安排。

要停用運動事件，請助理執行 `python3 scripts/brief.py wake remove` 並用 `watch-status` 確認，再暫停 Grok Routine 與為它建立的補查。晨報、睡前卡和手錶配對可分別管理。

本版的週回顧與習慣統計分析延後；日誌問題只在相關對話中接續。
