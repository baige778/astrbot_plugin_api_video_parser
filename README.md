# API 视频/图集解析插件

AstrBot v4 插件，调用外部解析 API 解析短视频/图集分享链接，自动获取直链并直接发送。支持 **28 个平台**，每个平台可独立开关；图集与长内容统一走「合并转发」，绕开各 CDN 的防盗链限制。

## 🤖 已测试的机器人适配器

本插件在 AstrBot 对接的机器人中，**仅在 QQ 官方机器人与 OneBot v11 上实测过**，其余适配器尚未验证：

| 适配器 | 状态 | 说明 |
|--------|------|------|
| **QQ 官方机器人**（`qq_official`） | ✅ 已实测 | 视频、图集、封面、合并转发按官方接口能力投递 |
| **OneBot v11**（`aiocqhttp`，NapCat / LLOveBot 等） | ✅ 已实测 | 当前主力使用场景，群聊黑白名单 Plugin Page 亦基于此 |
| Telegram、Discord、飞书、微信客服等其余适配器 | ❓ 未测试 | 链接识别与解析本身不依赖平台，可正常工作；富媒体（视频气泡、合并转发、文件节点）表现因平台而异，欢迎反馈 |

> 群聊黑白名单 Plugin Page 读取的是机器人加入的 **QQ 群**列表，因此该页面面向 QQ 系适配器；其它适配器不受该页面影响，仍按平台开关正常解析。

## ✨ 功能

- 🎬 **视频直链解析** — 发送任意支持平台的分享链接，自动获取视频直链并发送
- 📺 **微信视频号解析**（v0.3.33 新增） — 支持 `weixin.qq.com/sph/...` 分享短链与 `channels.weixin.qq.com` 预览链接，需后端先完成一次登录，详见下方「视频号使用要求」
- 🖼️ **图集/图文解析** — 图集逐张下载转 base64，以「合并转发（聊天记录）」一次发出，绕过抖音等 CDN 的 403 防盗链
- ⚡ **视频分片下载提速** — 文件 ≥4MB 且 CDN 支持 Range 时自动 2~8 路并发分片，不支持时回退单连接；封面与视频并行下载
- 🎞️ **视频合并发送** — 可开启把封面、标题作者、视频以「合并转发」合并为一条消息；**时长超过 14 分钟或体积超过 100MB 时自动改用「文件」节点**，规避 QQ 群视频约 15 分钟上限（超限的视频消息发得出但点开提示「资源已过期」）与 NapCat 转发视频 100MB 上传上限
- 🔍 **智能平台识别** — 一条综合正则匹配 28 个平台，无需手动指定
- 🔌 **平台独立开关** — 每个平台一个配置项，可按需关闭
- 🃏 **QQ 小程序卡片提取** — 自动从 QQ 小程序 / JSON 消息中提取隐藏的分享链接；卡片里的陌生短链会先跟随一次，落在受支持平台才解析
- 🖼️ **封面图发送** — 视频可附带封面缩略图（开关控制），自动带 Referer 处理防盗链
- ⚠️ **视频已删除检测** — 识别下架/删除/隐藏，发送自定义提示语
- 📦 **视频大小限制** — 超过上限自动跳过，避免大文件发送失败
- ✏️ **自定义提示语** — 处理中、发送中、已删除三类提示语均可自定义，且各有独立开关
- 🖼️ **图片容错** — base64 发送失败自动降级为 URL 直链
- 🔐 **群聊黑白名单** — Plugin Page 可视化配置 QQ 群黑名单/白名单，支持私聊单独开关
- 🔔 **登录态失效提醒** — 抖音登录态失效时提示重新发送 `/dy登陆` 扫码，而不是直接报错

## 📋 支持的平台（28 个）

| 平台 | 域名 | 配置键 | 后端支持 |
|------|------|--------|----------|
| 抖音 | v.douyin.com, www.douyin.com | `platform_douyin` | ✅ |
| **视频号** | **weixin.qq.com, channels.weixin.qq.com** | **`platform_channels`** | ✅ |
| TikTok | vm.tiktok.com, www.tiktok.com | `platform_tiktok` | ❌ 暂不支持 |
| 快手 | v.kuaishou.com | `platform_kuaishou` | ✅ |
| B站 | bilibili.com, b23.tv, bili2233.cn | `platform_bilibili` | ✅ |
| 小红书 | xhslink.com, www.xiaohongshu.com | `platform_xiaohongshu` | ✅ |
| 微博 | weibo.com, weibo.cn | `platform_weibo` | ✅ |
| 西瓜视频 | v.ixigua.com | `platform_xigua` | ✅ |
| 微视 | isee.weishi.qq.com | `platform_weishi` | ✅ |
| 皮皮虾 | h5.pipix.com | `platform_pipixia` | ✅ |
| 皮皮搞笑 | h5.pipigx.com, share.xiaochuankeji.cn | `platform_pipigx` | ✅ |
| 火山小视频 | share.huoshan.com | `platform_huoshan` | ❌ 暂不支持 |
| 梨视频 | www.pearvideo.com | `platform_pear` | ✅ |
| 好看视频 | haokan.baidu.com | `platform_haokan` | ✅ |
| 虎牙 | v.huya.com | `platform_huya` | ✅ |
| AcFun | www.acfun.cn | `platform_acfun` | ✅ |
| 美拍 | meipai.com | `platform_meipai` | ✅ |
| 逗拍 | doupai.cc | `platform_doupai` | ✅ |
| 全民K歌 | kg.qq.com | `platform_quanminkge` | ✅ |
| 6间房 | 6.cn | `platform_sixroom` | ✅ |
| 新片场 | xinpianchang.com | `platform_xinpianchang` | ✅ |
| Twitter/X | x.com, twitter.com, t.co | `platform_twitter` | ✅ |
| 最右 | izuiyou.com | `platform_zuiyou` | ❌ 暂不支持 |
| 央视网 | tv.cctv.com, cctv.com | `platform_cctv` | ✅ |
| 搜狐视频 | tv.sohu.com | `platform_sohu` | ✅ |
| 腾讯视频 | v.qq.com | `platform_tencent_video` | ✅ |
| 绿洲 | weibo.cn | `platform_lvzhou` | ✅ |
| 度小视 | quanmin.baidu.com | `platform_duxiao` | ❌ 暂不支持 |

> **平台口径说明（v0.3.33）**：插件共 **28 个平台开关**，其中 **24 个**可由后端
> [parse-video-py](https://github.com/baige778/parse-video-py) **v0.0.18** 解析；另有 **4 个**
> （TikTok、火山小视频、最右、度小视）插件能识别链接，但后端暂无对应路由，发送后会提示不支持。
> 后端可解析平台共 **26 个**（含微信视频号），其域名已全部被本插件覆盖。
> 另需注意：后端 `platform_quanminkge` 对应全民K歌，`huoshan`/`duxiao`/`zuiyou` 与后端的
> 全民小视频（`xspshare.baidu.com`）、最右（`share.xiaochuankeji.cn`）域名并不重合，
> 因此这三个开关命中链接时不会进入后端解析。

## 🧪 平台测试状态

| 平台 | 内容类型 | 测试状态 |
|------|------|--------|----------|
| 抖音 | 视频、图集 | ✅ 已测试 |
| 快手 | 视频 | ✅ 已测试 |
| B站 | 视频 | ✅ 已测试 |
| Twitter/X | 图片 | ✅ 已测试 |
| 视频号 | 视频 | ✅ 已测试（需后端完成登录） |
| 其余 23 个平台 | — | ❓ 待测试 |

> 未测试不代表不可用：后端 API 原生支持这些平台的解析，只是尚未在本插件链路中逐一验证。

## 📺 视频号使用要求

微信视频号**没有稳定的免登录取流接口**，使用前需让后端完成一次登录，二选一：

| 方式 | 后端接口 | 说明 |
|------|------|--------|----------|
| **元宝扫码（推荐）** | `GET /yuanbao/login/qrcode` | 纯 HTTP 换取直链，登录态落盘 `data/yuanbao_cookies.txt`，重启不丢；也可用环境变量 `PARSE_VIDEO_PY_CHANNELS_YUANBAO_COOKIE` 直接提供 Cookie |
| 视频号网页端扫码 | `GET /channels/login/qrcode` | 常驻登录态浏览器兜底，profile 持久化复用 |

后端 Web 页面右上角的**账号中心**已内置三个扫码入口：🎵 抖音、📺 视频号、💰 元宝（抖音用抖音 App 扫码，视频号与元宝都用微信扫）。

未完成登录时，视频号链接只能取到封面与文案，插件会提示未获取到视频直链。视频号直链为分钟级有效，插件是先下载再本地发送，不受直链时效影响。

## ⚙️ 配置项

### 核心配置

| 配置项 | 类型 | 默认值 | 说明 |
|--------|------|--------|------|
| `parser_api_base_url` | string | `http://192.168.5.116:8000` | 解析 API 服务地址 |
| `video_max_size_mb` | int | `50` | 视频最大大小（MB），超过不发送 |
| `request_timeout_ms` | int | `15000` | API 请求与文件探测超时（毫秒） |
| `send_cover` | bool | `true` | 是否发送视频封面图 |
| `video_merge_message` | bool | `false` | 是否把封面/标题作者/视频以「合并转发」合并成一条消息（关闭则分开多条发送） |
| `send_processing_message` | bool | `true` | 是否发送解析前的处理中提示 |
| `processing_message` | string | `ikun解析bot正在处理中。。。` | 处理中提示语（可自定义） |
| `send_video_deleted_message` | bool | `true` | 是否发送视频已删除/下架提示 |
| `video_deleted_message` | string | `该视频已被邪恶势力处理！！！` | 视频已删除提示语（可自定义） |
| `send_video_sending_message` | bool | `true` | 是否发送视频发送中提示 |
| `video_sending_message` | string | `视频解析成功，正在发送视频...` | 视频发送中提示语（可自定义） |

### 平台开关（28 个）

配置键格式为 `platform_<key>`，类型 `bool`，默认均为 `true`，在 AstrBot 插件配置面板可直接勾选。视频号对应 `platform_channels`。

## 🚀 安装

1. AstrBot 插件市场搜索 `astrbot_plugin_api_video_parser` 安装
2. 部署视频解析 API 后端（见下方依赖；**解析视频号需后端 v0.0.18 及以上**）
3. 在插件配置中填入 API 地址
4. 需要视频号时，在后端账号中心完成元宝或视频号扫码登录
5. 重启插件即可使用

## 🔧 依赖

插件本身零第三方依赖（仅使用 Python 标准库），但需要自行部署解析 API 后端：

- [parse-video-py](https://github.com/baige778/parse-video-py) — 通过 HTTP 调用 `/video/share/url/parse`
  - **v0.0.17**：多线路地址、B站新短链域名、账号状态接口
  - **v0.0.18**：微信视频号解析与扫码登录接口（元宝 Cookie / 视频号网页端）
- Docker 部署：`git clone https://github.com/baige778/parse-video-py && cd parse-video-py && docker compose up -d`
- AstrBot v4.x+

## 📝 使用

在聊天中直接发送支持平台的分享链接：

```
https://v.douyin.com/xxxxx/
https://b23.tv/xxxxx
https://xhslink.com/xxxxx
https://weixin.qq.com/sph/xxxxxx
```

也支持 QQ 小程序卡片形式分享的链接。引用他人消息与整条合并转发记录不会被误解析。

### 命令

- `/dy登陆` — 抖音网页版扫码登录（登录态由后端保存，解决抖音风控）

### 群聊黑白名单（Plugin Page）

v0.3.22 起提供 AstrBot Plugin Page 自定义页面，在 WebUI 插件详情页打开「视频解析 · 群聊黑白名单」：

- **抖音登录状态** — 实时显示解析后端是否已登录抖音，未登录时提示发送 `/dy登陆`
- **群聊黑白名单** — 自动读取机器人加入的 QQ 群列表，可视化勾选
  - `启用群聊黑白名单`：总开关，关闭则所有会话均可解析
  - `过滤模式`：黑名单（勾选的群禁止解析）或白名单（仅勾选的群允许解析）
  - `私聊消息允许解析`：独立控制私聊是否可触发解析

配置保存后立即生效，无需重启。

### 处理流程

1. 收到消息 → 提取 URL → 匹配平台 → 检查平台开关
2. 发送处理中提示（如已开启）
3. 调用解析 API 获取视频/图集数据（小程序卡片先提取隐藏链接，陌生短链先跟随确认）
4. 图集：逐张下载转 base64，以「合并转发（聊天记录）」一次发出
5. 视频：探测大小 → 检查上限 → 封面与视频并行下载（大文件自动并发分片、失败换源、支持断点续传）→ 读取时长判断发送形态（>14 分钟或 >100MB 改用文件节点）→ 发送
6. 视频已删除：发送自定义提示语

## 📁 项目结构

```
astrbot_plugin_api_video_parser/
├── __init__.py            # 插件入口，导出 VideoParserPlugin
├── main.py                # 核心逻辑：平台正则、API 调用、图集/视频处理、黑白名单、Web API
├── download_core.py       # 下载内核：线路选择、防盗链、分片与断点续传、失败换源
├── douyin_native.py       # 抖音直连兜底解析（后端不可用时自行解析）
├── metadata.yaml          # 插件元数据（名称、版本、平台支持）
├── _conf_schema.json      # 配置项 Schema（AstrBot 配置面板使用）
├── pages/
│   └── group-filter/      # Plugin Page：群聊黑白名单 + 登录状态
│       └── index.html
├── CHANGELOG.md           # 更新日志
└── README.md
```

## 🔒 隐私说明

- 插件仅在收到分享链接时向配置的 API 后端发送请求
- 无任何遥测、埋点或数据上报
- 图片与视频内容由机器人所在主机直接从 CDN 拉取后投递，不经过第三方中转服务

## 🔄 更新日志

详见 [CHANGELOG.md](./CHANGELOG.md)。

## 📄 License

MIT
