# TP-LINK 摄像机 SD 卡录像接口

## Linux 实机接口

验证设备为 `192.168.11.192`，型号 `TL-IPC45AW-DOUBLE-STREAM`，硬件 2.0，固件 1.0.5 Build 260305 Rel.59771n。Web 控制接口使用 TCP 80，录像下载使用 TCP 554。2026-12-03 00:05:59 至 00:06:13（北京时间）的通道 0 事件录像已从 SD 卡取回，文件 ID 为 `00010000300001`。封装后的 MP4 时长 14.720 秒，包含 210 帧 2880×1624 HEVC 视频和 8 kHz AAC 音频，经 FFmpeg 全片解码验证。

| 操作 | 实际请求 |
| --- | --- |
| 登录 | 读取设备表单提供的认证挑战，使用设备账号提交 `POST /`，得到本次会话的 `stok` |
| 确认 SD 卡状态 | 向 `POST /stok=<stok>/ds` 发送 `{"method":"get","harddisk_manage":{"table":"hd_info"}}` |
| 查录像日期 | 同一控制接口，`method=do`，`playback.search_year_utility`，传通道数组、起止日期（YYYYMMDD） |
| 取得录像查询 ID | 同一控制接口，`method=do`，`system.get_user_id` |
| 列出可下载文件 | 同一控制接口，`method=do`，`media.get_media_list`，传 `user_id`、通道数组、Unix 秒字符串起止时间、事件类型数组、媒体类型 `[0]` 和分页参数 |
| 下载 | 在 TCP 554 建立 RTSP Digest 会话，对 `rtsp://192.168.11.192/multitrans` 发 `MULTITRANS`，在同一录像查询 ID 下提交 `download`、文件 ID、通道和文件的准确起止时间。相机通过交错 RTP 返回 H.265 和 G.711 A-law，结束时通知 `stream_status=finished` |

从项目根目录运行以下命令。仅指定 IP 时会提示输入设备密码，`--project-channel rtsp-1` 可使用项目已为这台相机保存的账号。列表各列依次为文件 ID、开始时间、结束时间和设备报告的字节数。下载命令用 `--at` 定位指定文件所在的时间段，保存整个文件。输出路径须指向尚未存在的文件。

```bash
python3 scripts/tplink_sd.py --project-channel rtsp-1 list --date 2026-12-03 --limit 5
python3 scripts/tplink_sd.py --project-channel rtsp-1 download --at 2026-12-03T00:06:00 --file-id 00010000300001 --output ./sample.mp4
```

本机依赖为 Python 3（requests、cryptography）、FFmpeg/ffprobe 和 GStreamer 1.0（RTP、jitterbuffer、capssetter、A-law、Matroska 插件）。脚本针对这台相机已验证的通道 0 和 H.265/G.711 A-law 组合。MP4 保留原视频并将音频转成 AAC。SD 卡循环覆盖后需要重新查询文件 ID。

## Windows SDK 对照

依据 TP-LINK 设备能力开放 Windows C# SDK 2.0.5.0 的示例和 x64 版 `TPOpenSDK.dll` 核对。旧版「TP-LINK 安防系统」3.2.6.366 安装包的官方下载链接未能取得文件，尚未验证两个产品的实现是否相同。[官方 SDK 下载目录](https://media.tp-link.com.cn/tpp/sdk/sdk_download.json)

## Windows SDK 的调用顺序

示例入口为压缩包中示例项目的 `MainForm.cs`。各项操作使用已初始化并通过设备认证的设备句柄。

| 操作 | 函数 | 示例中的参数或结果 |
| --- | --- | --- |
| 检查录像下载能力 | `SDKDevIsSupportDownloadVideo` | 传设备句柄，示例在返回 0 时停止下载流程 |
| 查哪些日期有录像 | `SDKReqInquireCalendar` | 通道、开始时间、结束时间，示例按 Unix 秒传入 |
| 列出回放片段 | `SDKReqSearchVideo` | 通道、所选日期的时间戳，异步返回含起止时间的事件列表 |
| 开始回放 | `SDKReqGetClientID4Playback`、`SDKPlayerInitPlaybackPlayer`、`SDKPlayerStartPlayback` | 取得回放 client ID，创建并初始化播放器，然后传入设备句柄、通道、选中片段的起始时间等参数 |
| 列出可下载录像 | `SDKReqGetMediaCirculateList` | 通道、起止时间、事件类型列表，结果包含文件 ID、大小及起止时间 |
| 下载单个录像 | `SDKReqDownloadDevSingleVideo` | 传入传输实例、下载模式和所选文件的下载参数 |
| 按时间段下载 | `SDKReqCustomDownloadDevVideo` | 传入传输实例、下载模式、选段参数及前一步检索到的媒体列表 |

## Linux 对接所需的协议细节

Windows x64 DLL 中可定位到以下字符串。偏移为该文件的十六进制文件偏移，便于用 `strings -t x` 复核。文件 SHA-256 为 `ab5fbe40ab19d8945780f412f3f5e3664c7b6ada44c5e801acbb2f965341be70`。

| 用途 | 文件偏移 | 字符串 |
| --- | --- | --- |
| 回放流路径前缀 | `0x9a90c8` | `/stream/playback?client_id=` |
| 下载流路径前缀 | `0x9a9148` | `/stream/download?client_id=` |
| 录像检索相关名称 | `0x955e30`、`0x955e88` | `search_video_results`、`search_video_utility` |

2026-12-04 在这台相机上测试了一条索引时长 1111 秒、大小 268288024 字节的连续录像。在第 240 秒和第 480 秒，SDK 的 HTTP 回放路径均返回 404；已认证的 MULTITRANS `playback` 请求取得会话后均返回设备错误 -52448。对同一文件使用中间 8 秒的起止参数发起 `download`，相机提前关闭连接。Linux 客户端因此在用户确认后按索引给出的原文件边界下载，再从本机缓存按需生成可定位的两分钟 MP4。


## 大文件传输与时间轴

在该固件的长时间传输中，RTSP 确认响应可能插入另一条控制消息的 JSON 字符串中。接收器按各消息自己的 Content-Length 计数，分别处理插入的响应和 RTP 包，并确认相机报告的传输序号。未收到流结束通知的缓存不会发布为可下载文件。

全天索引每次最多请求 1024 条，按设备实际返回数量继续翻页。时间轴采用北京时间，按录像自身起点对齐 120 秒分段。已确认的源文件、同一时段的播放与下载复用缓存。
