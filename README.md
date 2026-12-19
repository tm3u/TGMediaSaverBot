<h1 align="center">
  <img src="docs/logo.svg" width="112" alt=""><br>
  TGMediaSaverBot
</h1>

<p align="center">
  把照片和影片存進「我的收藏」
</p>

<p align="center">
  <a href="#nas-安裝"><strong>NAS 安裝</strong></a> &nbsp;·&nbsp;
  <a href="#升級">升級</a> &nbsp;·&nbsp;
  <a href="#常見問題">常見問題</a> &nbsp;·&nbsp;
  <a href="CHANGELOG.md">v1.0.0</a>
</p>

## 收藏方式

在 Telegram 私訊機器人，傳送或轉傳照片、影片，也可以直接貼上訊息連結。

**相簿預設會存整組。** 三張照片加一部影片，會分成四則訊息。只想存其中一項，在連結後加上 `?single`。

| 範圍 | 連結範例 |
| --- | --- |
| 整組 | `t.me/trips/123` |
| 單項 | `t.me/trips/123?single` |

沒有連結或只想挑幾張時，傳送 `/browse`，選擇群組或頻道。按縮圖編號勾選，核對後按「存入我的收藏」。

<details>
<summary>一次貼多個連結、私人群組和討論主題</summary>

每行貼一個訊息連結。以下依序是公開貼文、私人群組和討論主題的網址範例。

```text
https://t.me/trips/123
https://t.me/c/1234567890/456
https://t.me/c/1234567890/15/789
```

同一則指令內的重複項目只存一次。網址已有 `?` 時，在末尾加上 `&single` 就能只存一項。

群組首頁和邀請連結無法指定貼文。直接傳送或轉傳圖片、影片時，助手只處理媒體本身，會略過說明裡的連結。

</details>

<details>
<summary>依日期、檔名或貼文內容搜尋，跨群組勾選</summary>

假設你想找四月上半月去花蓮拍的影片。

1. 傳送 `/menu`，按「瀏覽群組」。用「搜尋群組名稱」找到旅遊群組，選「影片」。
2. 按「日期搜尋」，輸入 `2026-04-01 2026-04-15`。日期以台灣時間（UTC+8）為準，包含起訖兩天。也可輸入單日，或選今天、昨天、近七天。
3. 按「關鍵字搜尋」，輸入 `花蓮`。助手會比對貼文說明和檔名，英文不分大小寫。還沒找到時，按「繼續搜尋較早的媒體」。
4. 點編號勾選，再點一次取消，或按「本頁全選」。翻頁、切換類型或群組都會保留勾選。
5. 按「檢視已選影片」核對，再按「存入我的收藏」。依勾選內容，按鈕也可能顯示「檢視已選圖片」或「檢視已選媒體」。

「最近圖片」和「最近影片」會回到上次瀏覽的群組。清單由新到舊，每頁最多四項。遇到劇透遮罩或讀不到縮圖時，仍可看文字挑選。

最近看過的結果和縮圖會在記憶體中保留 60 秒，最多 12 頁。按「重新整理」可讀取最新貼文。收藏前，助手會再核對你選的媒體。

</details>

<details>
<summary>查看進度、取消任務或只重試失敗的項目</summary>

傳送 `/menu`，選「我的任務」→「更新進度」。進度按項目數計算。10 項中處理了 4 項就會顯示 40%。單部影片要等傳完才算一項。成功、略過和失敗都算已處理，完成時會分開列出。

- `/cancel` 只清空還沒送出的勾選。
- 「取消任務」會移除排隊中或等候重試的任務。正在傳輸時，助手會處理完這一項再停，已存好的副本會保留。
- 「重試失敗項目」只重送那批沒完成的項目。每個機器人保留最近 20 批待重試紀錄。若原指令已刪除或修改，請重新傳送。

助手依序處理任務，每完成一項就記錄進度。暫時斷線時會依序等 2、4、8 秒，最多重試 3 次。若 Telegram 指定等待時間，就等時間到了再繼續。

</details>

## NAS 安裝

需要一台裝有 **Container Manager** 的 Synology NAS（64 位元 x86 或 ARM），以及已在手機登入的 Telegram 帳號。NAS 能連上 Telegram 並下載套件和映像檔即可，不必開放連接埠，也不用設定 Cloudflare、Web Station 或 SSH。

這是個人用的機器人，只有你能透過私訊和選單操作。助手用你的 Telegram 帳號讀取群組，機器人不用加入。

### 1. 準備登入資料

- 登入 [my.telegram.org](https://my.telegram.org)，在 API development tools [建立應用程式](https://core.telegram.org/api/obtaining_api_id)，取得 **API ID** 和 **API Hash**。已有應用程式可沿用。
- 私訊 [@BotFather](https://t.me/BotFather)，傳送 `/newbot` 建立專用機器人，取得 **Bot Token**（機器人權杖）。

這三項資料稍後在 NAS 終端機輸入。部署前不用改 YAML，也不用建立 `.env`。

### 2. 建立專案

[下載 v1.0.0 ZIP](https://github.com/tm3u/TGMediaSaverBot/archive/refs/tags/v1.0.0.zip)，用 File Station 解壓到 `/docker/tg-saver/`。若解壓後多了一層資料夾，請選擇能同時看到 [docker-compose.yml](docker-compose.yml) 和 [app/](app/) 的那一層作為專案路徑。保留 `app/` 裡的所有檔案，包括隱藏檔。

```text
/docker/tg-saver/
├── docker-compose.yml
└── app/
    ├── .dockerignore
    ├── Dockerfile
    ├── requirements.txt
    └── …
```

1. 在 **Container Manager → 專案 → 新增**，名稱填 `tg-saver`，路徑選上面的資料夾。
2. 選「使用現有的 docker-compose.yml」，略過「網頁入口設定」。
3. 勾選「建立專案後立即啟動」，按「完成」。等容器顯示「執行中」。

### 3. 登入個人帳號和 tdl

透過 HTTPS 登入 DSM。在 **Container Manager → 容器** 選擇剛建立的容器，開啟終端機並新增 `bash`。如果畫面已經在問 API ID，直接輸入即可。若只看到命令提示字元，執行下列指令。

```sh
python /app/login.py
```

1. 依序輸入 API ID、API Hash、Bot Token。隱藏欄位貼上後直接按 Enter。核對機器人帳號，若不符請按 Ctrl+C。
2. 按 Enter 顯示 QR Code。在手機 Telegram 開啟「設定 → 裝置 → 連結桌面裝置」掃描。
3. 再登入 [tdl](https://github.com/iyear/tdl)（媒體傳輸工具）。**用同一個 Telegram 個人帳號掃描第二個 QR Code。** 若中途斷線，重新執行上方指令即可繼續。

掃不到 QR Code 時，重新執行登入指令，選 `2` 改用手機驗證。請輸入含國碼的手機號碼、驗證碼和兩步驟驗證密碼（若有設定）。

> 登入畫面可能顯示手機號碼和驗證碼。請勿分享終端機截圖、QR Code、權杖、密碼或原始日誌。

### 4. 試存一張照片

終端機顯示「設定完成」後，等日誌出現「已就緒」，再私訊機器人傳送 `/start`。即使之前按過「開始」，也請再傳一次。助手只會讀取設定完成後的新指令。

選單出現「最近圖片」和「最近影片」後，傳一張自己的照片。打開 [Telegram「我的收藏」](https://core.telegram.org/api/saved-messages) 確認照片已存入。之後只要 NAS 開著，電腦就可以關機。

## 升級

> **保留原專案名稱、路徑和 `tg-state` 資料卷。** 資料卷存有登入資料和任務進度，請勿按「清除」或「刪除」。

1. 等任務執行完畢，停止原專案。若自行改過檔案，先備份修改內容。
2. 在原資料夾覆蓋同名檔案。若專案的「YAML 設定」與 [docker-compose.yml](docker-compose.yml) 不同，請同步更新。
3. 在 [Container Manager](https://kb.synology.com/zh-tw/DSM/help/ContainerManager/docker_project?version=7) 選取原專案，依序按「動作 → 建立」和「動作 → 啟動」。只重啟舊容器不會載入新版程式。
4. 向機器人傳送 `/menu`，選「我的任務」確認進度。

只要個人帳號和 tdl 的登入都還有效，就能繼續使用。若系統要求重新輸入 API ID，先核對專案名稱和資料卷。若只缺 tdl 授權，執行 `python /app/login.py` 即可補上。

## 更換機器人

先完成或取消尚未結束的任務。在容器的 Bash 終端機執行 `python /app/login.py`，輸入 `BOT`。貼上新權杖，核對機器人帳號，再輸入 `YES`。直接按 Enter 會取消，驗證失敗也會保留原設定。

**重新啟動容器**，等日誌顯示正確的機器人帳號，再向它傳送 `/start`。請保留手機「設定 → 裝置」裡的兩個登入。

<details>
<summary>更新權杖、重設 tdl 或更換個人帳號</summary>

| 輸入 | 會改動哪些設定 |
| --- | --- |
| `BOT` | 保留個人帳號與 tdl 登入。只換同一個機器人的權杖會保留讀取進度。換成另一個機器人時會略過切換前的訊息，待重試紀錄留在原機器人。 |
| `TDL` | 只用原個人帳號重新授權 tdl，保留助手和機器人的設定。 |
| `RESET` | 重新輸入 API ID、API Hash 和 Bot Token，並重新登入個人帳號和 tdl。 |
| Enter | 保留設定並離開。 |

使用 `TDL` 或 `RESET` 前，在手機 Telegram 的「設定 → 裝置」依名稱、時間和來源 IP 辨識「TG Saver NAS」與 tdl。只終止確定要替換的舊登入。重設完成後重新啟動容器。

</details>

## 常見問題

<details>
<summary>原貼文刪除後，收藏的照片和影片還在嗎？</summary>

還在。助手會把照片和影片另存一份到「我的收藏」，不附原貼文說明。機器人私訊裡仍可能留有你傳送的訊息、群組名稱、貼文說明和縮圖。

</details>

<details>
<summary>同一個連結貼兩次，會重複收藏嗎？</summary>

助手會記下成功收藏的媒體編號和收藏訊息編號。再次遇到同一個媒體時，會核對副本。副本還在就略過，已刪除或替換就能再存。只要沿用個人帳號和資料卷，更換機器人或重啟容器後仍可比對。

助手只比對自己存過的項目。你手動收藏的內容，或重新上傳後取得新編號的同一份檔案，仍可能再次收藏。

</details>

<details>
<summary>哪些群組和媒體可以收藏？</summary>

個人帳號必須能開啟原訊息。請遵守群規，只收藏有權保存的內容。[Telegram 內容保護](https://core.telegram.org/api/content-protection) 可能限制儲存。若 Telegram 拒絕傳輸，請向發文者索取原檔。

助手不處理付費或限時媒體、閱後即焚訊息、貼圖、自訂表情符號和網頁預覽圖。

</details>

<details>
<summary>會壓縮照片或把影片轉檔嗎？</summary>

- **照片和圖片檔**沿用 Telegram 提供的版本。需要重傳時，以檔案傳送，避免再壓縮一次。縮圖只供預覽。照片先前若已被壓縮，助手無法還原原圖。
- **Telegram 影片**優先沿用原影片。即使 tdl 需要暫存後重新上傳，也不會重新編碼。
- **以檔案傳送的影片**若是可串流的相容 MP4，直接沿用原檔。其他相容編碼只重新封裝（更換影片容器格式，保留原影像）。音軌不相容時才轉 AAC，影像必要時才轉 H.264，可能損失畫質。重新封裝或轉檔會保留第一條主要影像和所有音軌，不含獨立字幕與附件。

</details>

<details>
<summary>NAS 會留下哪些資料？要預留多少空間？</summary>

照片和影片只存進 Telegram。NAS 會保留設定、登入資料和任務紀錄。

- `/data` 掛載 `tg-state`，保存兩個登入、機器人設定、對話識別資料、任務進度和 `saved-*.sqlite3` 收藏索引。重啟後會繼續處理已送出的任務，未送出的勾選和搜尋條件會清空。
- `/work` 用於傳輸和轉檔。任務成功或失敗都會清理暫存檔。強制關機後若有殘留，下次啟動時會清除。

重新上傳圖片或影片時，建議預留原檔大小再加 64 MiB。影片轉檔至少預留原檔兩倍大小再加 64 MiB，實際用量視輸出而定。

請限制 DSM 和 Docker 的管理權限，勿公開資料卷、[Telegram 登入資料](https://docs.telethon.dev/en/stable/concepts/sessions.html) 或 [Bot Token](https://core.telegram.org/bots/features#botfather)。

</details>

<details>
<summary>容器顯示 unhealthy、沒有日誌，或機器人沒回覆</summary>

首次登入前可能顯示 `unhealthy`。開啟 Bash 確認是否還在等你登入。完成後，核對日誌裡的機器人帳號，用登入的個人帳號傳送 `/start`。若仍無回覆，檢查 NAS 時間、DNS、網路和機器人封鎖狀態。

[容器健康檢查](https://docs.docker.com/reference/compose-file/services/#healthcheck) 每 30 秒檢查一次本機訊號，涵蓋 Telegram 連線、按鈕收訊和私訊讀取。可在容器終端機執行 `python /app/health.py`，正常時沒有文字輸出。檢查不會自動重設登入或重啟容器。

</details>

<details>
<summary>按鈕沒反應，或日誌出現「按鈕收訊衝突」</summary>

傳送 `/menu` 取得新選單。若仍有衝突，確認只有一個容器使用這個機器人，且沒有其他服務設定 Webhook（Telegram 主動傳送更新的網址）。

</details>

<details>
<summary>建置失敗或傳輸中斷，該從哪裡查？</summary>

**建置失敗**時，確認專案資料夾裡有 `app/Dockerfile`，從建置日誌中的第一個錯誤查起。

**傳輸中斷或未收到通知**時，先查看「我的收藏」再決定是否重送。重新上傳仍受個人帳號的檔案大小限制。

</details>

<details>
<summary>權杖或登入資料外洩，怎麼處理？</summary>

立即在 [@BotFather](https://t.me/BotFather) 撤銷外洩的權杖，或在 Telegram「設定 → 裝置」終止受影響的登入，再依照[更換機器人](#更換機器人)的步驟重新設定。

</details>

## 開發與測試

在 [TGMediaSaverBot](https://github.com/tm3u/TGMediaSaverBot) 根目錄執行。建議使用 Python 3.12 虛擬環境，並安裝 `ffmpeg`、`ffprobe` 和 [tdl 0.20.4](https://github.com/iyear/tdl/releases/tag/v0.20.4)。

```sh
python -m pip install -r app/requirements.txt
python -m unittest discover -s tests -v
docker compose config --quiet
```

測試會模擬 Telegram 收送，不需要真實帳號。缺少外部執行檔時，部分測試會顯示 `skipped`。最後一行需要 Docker Compose，只檢查部署設定，不會啟動容器。

<details>
<summary>從原始碼製作 NAS 部署包</summary>

若只要部署，可複製 `docker-compose.yml` 和完整的 `app/` 到 NAS。要從 Git 打包，先確認修改已提交，再執行下列指令。ZIP 只包含目前提交的指定檔案。

```sh
git archive --format=zip --output=../TGMediaSaverBot.zip HEAD docker-compose.yml app tests docs/logo.svg README.md CHANGELOG.md LICENSE
```

</details>
