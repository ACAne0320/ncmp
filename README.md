# ncmp

ncmp(NetEase Cloud Music Partner/网易云音乐合伙人)

基于 Python 的网易云音乐-音乐合伙人任务脚本，支持本地运行和 GitHub Actions 自动执行。

## 功能特点

- 每日按平台任务列表完成基础评定，默认将额外评定做到当天计分上限
- 核对受理回执、基础任务完成状态和本周积分，按账号和北京时间记录进度
- 自动汇总上一周结算，可选邮件周报，支持本地只读诊断和离线评估
- 便捷的部署方式
  - 支持本地手动运行
  - 支持 GitHub Actions 自动执行
- 每周使用现有 Cookie 请求续期，每天评分前检查登录状态
- 配置登录凭据后，Cookie 失效时可自动登录并继续当天评分
- 可选邮件通知，区分行为验证码、登录失败、接口异常和 GitHub 写入失败

## 使用前准备

如果你从来没有接触过GitHub Actions以及Cookies相关的网络知识，请戳[ncmp 使用指北](https://blog.nyaashino.com/post/ncmp_quickstart)。

### 获取网易云音乐 Cookie

1. 登录[网易云音乐网页版](https://music.163.com/)
2. 打开浏览器开发者工具（F12）
3. 切换到 Network（网络）选项卡
4. 刷新页面，在请求中找到 cookie 中的 `MUSIC_U` 和 `__csrf` 值

### Cookie 自动刷新配置（可选）

已有 `MUSIC_U` 和 `CSRF` 就可以运行 Auto Score。若希望自动续期和恢复登录，按下面的步骤配置。已经配置过自动刷新的仓库可以沿用原有 Secrets。

1. 在 [GitHub 令牌设置](https://github.com/settings/personal-access-tokens/new) 创建细粒度令牌，仅选择自己的 ncmp 仓库，授予仓库 **Secrets** 的 **Read and write** 权限。把令牌保存为仓库 Actions Secret `GH_TOKEN`。详见 [GitHub 的仓库 Secret 写入权限说明](https://docs.github.com/en/rest/actions/secrets#create-or-update-a-repository-secret)。
2. 如需在 Cookie 失效后自动登录，添加 `NETEASE_PHONE` 和以下两项中的一项。
   - `NETEASE_MD5_PASSWORD` 是密码的 MD5 摘要。两项同时存在时优先使用它。
   - `NETEASE_PASSWORD` 是明文密码，脚本在本地计算 MD5。摘要同样可以用于登录，两者均需保密。
3. 在 Actions 中启用 **Refresh Cookie** 和 **Auto Score**。可以手动运行 Refresh Cookie 验证配置，成功时可能更新仓库 Secrets。

#### 自动化如何工作

- **Refresh Cookie** 每周检查登录和音乐合伙人权限。登录有效时通过 [pyncm 的 LoginRefreshToken](https://github.com/lmc2007/pyncmfork/blob/cd2c4e52a76a02259d322c8bbd56d050510fdd88/pyncm/apis/login.py#L25-L32) 请求续期，不提交密码。Cookie 值未变化时不会写入，接口返回成功也不能证明延长了多久。未配置 `GH_TOKEN` 时仅检查有效的现有 Cookie。
- **Auto Score** 每日先用现有 Cookie 评分。只有 Cookie 缺失或账号接口明确返回未登录时，才启动带登录凭据的恢复步骤。恢复后直接使用新会话完成当天评分，无需再跑一次工作流。
- 两个工作流在确认需要登录后，每次运行最多提交一次密码。网络超时、异常响应及合伙人权限不足都会报告失败，保留原有 Secrets。
- 新 Cookie 必须通过账号和任务权限检查后才会写入。GitHub 分别保存两个 Secret，第二项失败时脚本会尝试恢复第一项。即使写入失败，每日任务仍会使用已经验证的会话评分，并以非零状态退出提醒检查。
- 如果网易云返回 `8821`，表示需要行为验证码。脚本会停止本次登录或续期，不重复提交密码。若现有 Cookie 仍能评分，可继续使用。若已失效，请在[网易云音乐网页版](https://music.163.com/)完成本人验证，按上文步骤更新同一会话的两项 Cookie。服务端要求人工验证时无法保证全程无人值守。

### 配置邮箱通知（可选）

支持所有提供 SMTP 服务的邮箱，以下是常见邮箱的配置示例：

1. Gmail (推荐)

   ```json
   {
     "notify_email": "your.email@gmail.com",
     "email_password": "YOUR_APP_SPECIFIC_PASSWORD",
     "smtp_server": "smtp.gmail.com",
     "smtp_port": 465
   }
   ```

   注意：Gmail 需要开启两步验证并使用应用专用密码

2. QQ邮箱

   ```json
   {
     "notify_email": "your_qq@qq.com",
     "email_password": "YOUR_AUTH_CODE",
     "smtp_server": "smtp.qq.com",
     "smtp_port": 465
   }
   ```

   注意：需要在QQ邮箱设置中开启SMTP服务并获取授权码

## 使用方法

### 方式一：本地手动执行

1. 克隆仓库到本地：

   ```bash
   git clone https://github.com/ACAne0320/ncmp.git
   cd ncmp
   ```

2. 安装依赖：

   ```bash
   pip install -r requirements.txt
   ```

3. 复制并编辑配置文件：

   ```bash
   cp config/setting.example.json config/setting.json
   ```

4. 编辑 `config/setting.json`，填写以下配置：

   ```json
   {
     "Cookie_MUSIC_U": "YOUR_MUSIC_U_COOKIE",
     "Cookie___csrf": "YOUR_CSRF_TOKEN",
     "notify_email": "your.email@gmail.com",
     "email_password": "YOUR_APP_SPECIFIC_PASSWORD",
     "smtp_server": "smtp.gmail.com",
     "smtp_port": 465,
     "wait_time_min": 15,
     "wait_time_max": 20,
     "full_extra_tasks": true,
     "weekly_report": false,
     "score_five_test": false,
     "score": 3
   }
   ```

5. 使用已有 Cookie 只读检查登录和任务数据。结果包含个人统计，请留在本机。

   ```bash
   python diagnose.py
   ```

6. 运行主程序：

   ```bash
   python main.py
   ```

### 方式二：GitHub Actions 自动执行

1. Fork 本仓库到你的 GitHub 账号

2. 配置 GitHub Secrets：
   在你 fork 的仓库中，进入 Settings -> Secrets and variables -> Actions，添加以下配置：
   - `MUSIC_U`：网易云音乐 MUSIC_U Cookie
   - `CSRF`：网易云音乐 CSRF Token
   - `NOTIFY_EMAIL`：邮箱地址（可选）
   - `EMAIL_PASSWORD`：邮箱密码（可选）
   - `SMTP_SERVER`：smtp.gmail.com（可选）
   - `SMTP_PORT`：465（可选）
   - `WAIT_TIME_MIN`：最小等待时间（可选，默认15）
   - `WAIT_TIME_MAX`：最大等待时间（可选，默认20）
   - `FULL_EXTRA_TASKS` 默认开启，按当日额外评定的计分上限执行。设为 `false` 时最多评 7 首额外任务
   - `SCORE` 留空或设为 `3` 时固定打 3 星，包括歌名或歌手名含英文字母的歌曲
   - `SCORE_FIVE_TEST` 默认关闭。设为 `true` 时用五档随机对照替代常规策略。仅在自己的仓库启用，Actions 还需配置 `GH_TOKEN` 保存分组进度
   - `GH_TOKEN` 用于跨运行保存私密进度，可复用自动刷新 Cookie 的令牌
   - `WEEKLY_REPORT` 可选，设为 `true` 时启用周报邮件，需配置进度保存和通知邮箱

3. 启用 GitHub Actions：
   - 进入仓库的 Actions 页面
   - 点击 "I understand my workflows, go ahead and enable them"
   - Actions 将会按照预设时间自动运行（默认北京时间1点）

## 进度和重跑

默认按平台当日规则计算额外任务目标。以 5 首基础评定得 8 分、额外每首 1 分且上限 15 分为例，完成 20 首可获得 23 分评定基础分。准确率和质量分由平台另行结算。已有配置显式指定 `full_extra_tasks: false` 或 `FULL_EXTRA_TASKS=false` 时仍保留原来的 7 首上限。

本地进度默认保存在已被 Git 忽略的 `.ncmp/progress.json`。可用 `NCMP_STATE_DIR` 指定独立目录。文件在本机以明文保存，请限制目录访问权限。不同账号请使用不同目录。同一账号请固定在一个环境执行，本地和 Actions 之间不会自动同步。

**Auto Score 只在仓库默认分支执行。** 已配置 `GH_TOKEN` 时，工作流自动创建或更新仓库 Secret `NCMP_PROGRESS`，无需手工填写。恢复和保存步骤使用已有的仓库 Secrets 读写权限，工作流自带的令牌仅增加 Actions 读取权限以核对排队时间。普通评分步骤不接收这两个令牌。登录恢复步骤仍需原有的 Cookie 写入权限。工作流不上传进度文件、缓存或统计报告。

进度保留最近 14 天的任务记录和至多 12 份周报。更早的五档对照只累计各组命中数、样本数，以及未凑齐配额或无法核对的数量。账号、任务和作品标识先加盐哈希，记录中不含原始 ID、歌名、歌手、Cookie 或密码。保存时用 Base64 编码，再用 GitHub 仓库公钥加密。运行失败也会尝试保存已完成和待确认的进度。运行器被强制终止或 GitHub 写入失败时，最新进度可能丢失。

- GitHub 在[工作流排队时读取仓库 Secrets](https://docs.github.com/en/actions/reference/security/secrets#when-github-actions-reads-secrets)。如果排队后进度已更新，任务会停止，避免旧副本覆盖新进度。请在 **Auto Score** 里选择 **Run workflow** 新建运行。
- 未配置 `GH_TOKEN` 且没有历史 Secret 时，进度只在本次运行内有效。首次部署或记录丢失时，如果当天基础任务已经完成且还有额外任务额度，脚本无法从当前列表推断全天完成数，会停止追加评分。次日可正常开始。
- 从旧版本迁移当天，若已有经核实的私密进度，可使用一次性的 `legacy-day` 记录。脚本逐项核对日期、周次、基础作品和星级、计分规则及本周积分，排除已评过的额外作品后才补缺。核对通过后自动绑定当前账号，次日不再使用迁移记录。单独填写已完成数量无法恢复任务。
- 只有评分返回 `evaluateRes=true` 才计入受理数。基础任务需重新查询确认完成。额外任务会参考当前列表已完成的作品、历史进度和回执中的当日累计数。平台未给出计分规则时沿用基础 8 分、额外每首 1 分、额外上限 15 分。若剩余列表不足以完成目标，会保留进度并以失败退出。
- 明确的频率拒绝最多重试一次，资源异常不计完成数。验证码、访问受限或结果不明时停止。提交超时后，重跑需在任务明细中确认原作品已完成，并核对相应积分，无法确认时不会重新提交。额外评分已受理但单首积分缺失或不符时，当天暂停后续评分。
- 脚本检查本周积分是否至少增加了本次应得分数。积分延迟会报告失败，稍后重跑可重新核对。手评或其他奖励也可能改变总分，仅凭总分无法证明每一笔的来源。

## 周报与离线评估

每日任务核对通过后，脚本检查上一周是否已结算，核对期号和周次后保存总评定数、精准判断数、评定基础分和质量分。只有整周评定数与记录完全一致，且所有命中都能按作品和星级唯一匹配时，才分星级、基础任务和额外任务统计。手机手评可能导致当周只能展示总数。

本地首次汇总时会显示周报。Actions 公开日志只记录处理状态。需要接收周报时，在本地将 `weekly_report` 设为 `true`，或在 GitHub 设置 `WEEKLY_REPORT=true`，并配置通知邮箱。发送成功后记录该周已通知。邮件发送失败可在下次运行重试。

```bash
# 只读查询最近结算结果，可选补查最多两个期号。需要本地有效 Cookie
python diagnose.py
python diagnose.py --period 12 --period 13

# 离线汇总本地保存的周报，或读取已有的周统计 CSV。无需登录
python evaluate.py
python evaluate.py --csv weekly.csv --json
```

CSV 使用 UTF-8 编码，每周一行，必需列为 `期,周,评定数,精准数,评定基础分,评定质量分`。可附加 `3星精准数,3星评定数,4星精准数,4星评定数,基础精准数,基础评定数,额外精准数,额外评定数` 等成对列。若提供分组，星级和任务类别两种分组都应分别与周总数相符。请把个人 CSV 留在仓库外。两个查询工具都禁止直接在 Actions 日志输出个人统计。

### 常规评分

**省略 `SCORE` 或设为 `3` 时固定打 3 星。** 以前策略 3 会给歌名或歌手名含英文字母的歌曲打 4 星，现在这类歌曲也打 3 星。策略 1、2 仍按上述条件分别在 1–2 星和 2–3 星间选择，策略 4 仍固定打 4 星。例如，歌手名为 Demo 的歌曲在策略 1、2、3、4 下分别得到 2、3、3、4 星。

评估按所有周的总命中数除以总评定数。离线试算保留 1–5 星的上下界，原评分相同的样本沿用真实结果，换星时仅在有可匹配均分的情况下按均分不变的假设试算。差值恰为 0.5、均分冲突或缺失时保留为未知。CSV 只有分组汇总时，仅能使用原评分相同的样本。试算不参与五档对照排名。

### 五档随机对照

**默认关闭。开启后运行评分程序会实际提交随机星级，可能降低准确率和质量分。** 自动化评分、无差别评分或低质量评分可能导致合伙人资格被取消。

- 本地配置使用 `"score_five_test": true`。环境变量 `SCORE_FIVE_TEST` 优先，设为 `false` 可停止新分组。Actions 使用自己仓库的同名 Secret，并通过 `GH_TOKEN` 保存私密进度。旧开关 `SCORE_AB_TEST` 不会开启五档试验。
- 开启时暂时忽略 `SCORE`。按北京时间每天独立分配，基础 5 首随机排列 1–5 星，额外 15 首每 5 首重新随机排列。完整日每档恰好 1 首基础、3 首额外。每首只评一次，不按曲名、语言或歌手分组。完整运行一周后，每档有 28 首。
- 只有已经受理的评分占名额。换批、重启或明确拒绝后的下一首沿用剩余名额。回执不明时先核对当日记录和积分。同一结算周内再次碰到已评或待确认的作品时，额外任务跳过，基础任务停止。关闭对照后，已分组的记录仍能结算。
- 五档对照每天最多评 5 首基础、15 首额外。若同时设了 `FULL_EXTRA_TASKS=false`，程序会在评分前提示配置冲突并停止。手评、当天中途启用或平台额度不足时，程序不会超额补评。只有完整满足各档配额的日期才参与排名，其他日期已受理的对照样本会单独列出。
- 每周用平台的精准判断清单核对已记录的作品和星级。质量分和精选歌曲的均分不计入命中数。手评、历史 3/4 对照、常规评分及旧 CSV 都不会补进试验。清单不全、重复或星级冲突时，相关样本标为无法核对，不按未命中处理。在上一周的明细补齐前，后续运行会重新核对该周。更新后的结果计入累计，已发送的周报不重复发送。
- 周报和本地 `python evaluate.py` 显示各档基础、额外和合计的命中数、样本数与准确率，列出当前最高档或全部并列者。跨周累计按命中数和样本数汇总。小样本领先可能是随机波动，程序不会自动切换策略。Actions 公开日志仅显示处理状态，需要查看结果可开启上文的私密邮件周报。
- `python evaluate.py --json` 中，`trial_days` 是可核对的完整对照日数，`trial_overall` 按星级列出 `[命中数, 样本数]`，`trial_rates` 为 0 到 1 的比例，`trial_leaders` 为领先星级列表。没有完整且可核对的对照日时，准确率为 `null`，领先列表为空。未凑齐配额和无法核对的数量分别保存在 `trial.partial` 和 `trial.unmatched`。

可以读取旧版进度。五档记录写入后请用本版本关闭开关，直接换回旧程序可能无法读取新进度。只想在本地验证分配和结算时，可运行 `python -m unittest tests.test_experiment tests.test_scoring tests.test_ci_progress`，这些测试使用模拟服务。

## 注意事项

- 目前仅对 Gmail/QQ邮箱 进行了验证，其他邮箱可能需要自行测试
- 邮箱密码为授权码，而非邮箱登录密码
- 任务提交默认间隔为 15–20 秒。请遵守音乐合伙人规则，自动化刷分或无差别打分可能导致资格被取消。
- Cookie 有效期由网易云决定，建议开启邮件通知。切勿在日志、截图或 Issue 中粘贴 Cookie、密码摘要或 Token。
- 本地运行 `python main.py` 只使用已有 Cookie。`python refresh_cookie.py` 和 `python main.py --recover` 在配置写入权限后可更新 GitHub Secrets，不会改写本地配置文件。

## 离线回归测试

安装现有依赖后执行 `python -m unittest discover -v`。测试使用模拟 HTTP 和邮件，不读取真实账号，不登录、不评分、不写入仓库。单独运行 `tests/test_auto_score.py` 和 `tests/test_pyncm_login.py` 则会访问真实服务。

## 声明

- 本项目仅供学习交流使用
- 不得用于商业用途
- 使用本脚本产生的一切后果由使用者自行承担

## 致谢

- [qinglong-sign](https://github.com/KotoriMinami/qinglong-sign)
- [CloudMusicBot](https://github.com/C20C01/CloudMusicBot)
- [NeteaseCloudMusicApi](https://github.com/Binaryify/NeteaseCloudMusicApi)
- [pyncm](https://github.com/mos9527/pyncm)

## 反馈

使用过程中如果有任何问题或者建议，欢迎在[Issues](https://github.com/ACAne0320/ncmp/issues)中提出，或者联系我

- 邮箱：[nyaashino@gmail.com](mailto:nyaashino@gmail.com)

如果觉得这个项目对你有帮助，欢迎给个 Star 支持一下~
