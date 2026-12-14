# ncmp

ncmp(NetEase Cloud Music Partner/网易云音乐合伙人)

基于 Python 的网易云音乐-音乐合伙人任务脚本，支持本地运行和 GitHub Actions 自动执行。

## 功能特点

- 全自动完成音乐合伙人日常任务
  - 完成每日5个基础任务
  - 完成每日7个额外评分任务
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
     "full_extra_tasks": false,  // 完成所有的额外任务，而不是只完成固定加分的7个
     "score": 3  // 评分策略：1=1-2分，2=2-3分，3=3-4分（默认），4=固定4分
   }
   ```

5. 运行测试脚本确认配置正确：

   ```bash
   python tests/test_auto_score.py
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
   - `FULL_EXTRA_TASKS`: 是否完成所有的额外任务 (可选，默认False)
   - `SCORE`：评分策略（可选，默认3）

3. 启用 GitHub Actions：
   - 进入仓库的 Actions 页面
   - 点击 "I understand my workflows, go ahead and enable them"
   - Actions 将会按照预设时间自动运行（默认北京时间1点）

## 注意事项

- 目前仅对 Gmail/QQ邮箱 进行了验证，其他邮箱可能需要自行测试
- 邮箱密码为授权码，而非邮箱登录密码
- 任务提交默认添加了 15-20 秒的等待时间，避免被检测异常
- 建议使用 GitHub Actions 的定时任务功能，避免遗漏每日任务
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
