# 自播回声误唤醒诊断与恢复

2026-11-27，Asia/Shanghai；当前分支 `feature/tivoo-control-center`，源码基线 `4c9d161`。

## 当前结论与交付边界

用户描述的故障类别是**自唤醒（self-wake）导致误打断（false barge-in）**。历史记录能证明自我介绍播报被新会话取代；缺少当时的原始麦克风/参考/增强音频及 WakeNet 完整状态序列，不能唯一确定是残余回声、算法长运行状态，还是检测状态问题。

**本轮恢复了原正常固件并确认系统健康，但未完成永久根因修复。没有保留或宣称通过的功能性修复。** 两种 FD 尝试均因实机退化被否决，相关生产源码及测试改动已全部撤销。瓦力人格、原唤醒词和真人唤醒打断能力保留。NAS 现启动一次有界的被动事件采集，为再次发生时留证。

最初串口接入时观察到 `USB_UART_CHIP_RESET`；原设备状态因此未完整保留。原固件重启后，现场故障没有再复现。这是本轮不能证明永久修复的重要限制。后续采集改用不显式设置串口参数或 DTR/RTS 的只读文件描述符；其启用后已观察到原运行采样轴持续推进。

## 证据与排除项

- 13:16:12、13:16:22 的两轮“你是机器人吗”，HA 均记录 `interrupted`；新会话在 TTS 播放中取代旧会话。Qwen 历史中的完整回复均为“我是瓦力，你的家庭智能语音助手。”。
- 实际生产链为双麦 `MMNR`、`wn9_hiwalle_tts2`、`AEC(SR_HIGH_PERF, NLP_OFF)`；AEC 已开启，参考延迟 800@16k=50ms，编译 O2。
- 相同 Qwen 音频、不同发音及完整“嗨，瓦力”的受控自播均未触发唤醒。用户确认听到播放；原始麦克风峰值从安静时约30升至播报时约1800，参考信号有效。负样本不是静音假通过，但也不是原故障的成功复现。
- 22:05～22:06 原固件真人“你是谁/你是机器人吗”多轮完整成功。用户确认音量和物理位置未改变。
- 用户后续确认：安静时只说“瓦力”不会唤醒，完整“嗨，瓦力”才会。因此不能直接认定模型把任意裸名字当作唤醒词，也没有据此盲调阈值。
- 源码独立复核未发现正常 TTS 会切断参考的阶段逻辑。普通播放与诊断播放使用相同 TX EOF 参考、同相抽取及播放缓冲；本地唤醒模式不运行 HA 的旁路远程 KWS。
- `candidate` 跨 neutral 结果保留曾被列为待查点，但实机合法序列本来就是 `DETECTED → NO_DETECT → CHANNEL_VERIFIED`，故没有清空它或强加未经验证的超时。

## FD 对照及回退理由

| 候选 | 播放连续性 | 真人命令验收 | 处理 |
| --- | --- | --- | --- |
| 原 SR HIGH_PERF / NLP_OFF | 受控短播放无欠载/掉帧；自播负样本未触发 | 重启后多轮完整问答 | 最终恢复此配置 |
| FD HIGH_PERF / NLP_AGGR | 三段分别183/202/184次 underrun，capture_overruns累计10，AFE reset累计2 | 不进入交付验收 | 否决 |
| FD LOW_COST / NLP_AGGR | 三段短播放及30.24秒、1,935,342B连续播放均零 underrun/missing_samples/rebuffer；无增长的 capture_overruns/reset | 用户明确反馈“唤醒后不太听命令，要么很久以后才回复”；日志有speech_timeout、迟到/不完整识别 | 否决并回退 |

FD LOW_COST 的启动日志确实显示 `AEC(FD_LOW_COST, NLP_AGGRESSIVE)`；host 配置测试 RED→GREEN、168项ESP32测试及30秒数字/声学播放通过，都没有代替真人验收。当前证据不能区分 FD 的近端抑制、VAD结束行为、门控时序等具体退化机制，故未继续叠加 VAD、偏移或唤醒阈值调整。

厂商说明 SR 仅线性滤波，FD 增加非线性处理，并推荐 FD_LOW_COST 平衡资源开销；这支持将其列为实验候选，不证明它适合当前组装系统或解决了原故障。[Espressif AEC说明](https://docs.espressif.com/projects/esp-sr/en/latest/esp32/acoustic_echo_cancellation/README.html)。

## 最终部署与恢复验证

仅操作 S3 应用分区 `0x10000`，没有刷写 NVS、模型、分区表或经典 ESP32。完整原app回读备份及最终恢复文件：

- NAS：`/volume1/docker/tivoo-esptool/artifacts/self-wake-before-app-20261127.bin`
- 大小：3,145,728B（3MiB回读，含应用尾部原内容）
- SHA256：`41cb4cc1dbf186fff24aa045ea3e7898a7ff507f3ad7dd86b1472a306db52a7a`
- S3：MAC `b8:1f:3f:aa:82:e0`，`/dev/ttyACM1`。
- 最后写入原备份后，独立 `verify_flash` 匹配；启动为原 Nov25 15:13:16 应用、SR/NLP_OFF，AFE和Wi-Fi可用。观察期无增长的capture丢帧/reset。
- 最终HA集成loaded，HA/S3/SPP/Qwen/MCP/Sherpa均ready，控制中心HTTP 200。
- 未修改 HA/Qwen/Sherpa 的生产文件、人格、模型或配置。测试曾显式发送一次既有 `tivoo.set_audio_source(linein)`，没有调整音量。
- ESP32原基线168项通过；FD候选也曾168项通过（36条既有环境/依赖警告），但因真人退化仍全部撤销。不得把候选测试结果称作本故障已修复。

## 后续留证

NAS既有 `tivoo-esptool` 容器内执行 `/work/self-wake-watch.py`，一次运行24小时，约于 **2026-11-28 22:21:59** 自动结束。仅收集唤醒、AFE、提示音、播放状态/统计；不保存原始麦克风音频，不修改音频处理，不显式设置串口参数或 DTR/RTS。

- 宿主目录：`/volume1/docker/tivoo-esptool/artifacts/self-wake-watch-20261127/`
- `events.log`轮转最多4×2MiB=8MiB；`status.json`记录PID、状态和计数。
- `WAKE_DURING_PLAYBACK`包含真人有意打断，只表示需要核查，不能自动判为回声误唤醒，也不会触发自动重启或取消。
- 如需停止，只终止 `status.json` 中的采集PID；PID属于诊断采集进程，不是设备固件。以当前status为准。再次刷写或启动其它串口采集前先停止本采集，避免串口读写竞争。
- 再次发生时应先保留日志及故障状态，避免先重启；对齐同轮HA/Qwen session、播放和WakeNet序列，再决定是否需要在该状态下采集RAW/reference/fetch作声学对照。仅凭再次重启恢复不足以确定根因。

脱敏证据与实际采集脚本见 [evidence/2026-11-27-self-wake](evidence/2026-11-27-self-wake/)。这些结果是诊断、否决与恢复记录，不是永久修复验收报告。

## 后续补充：电视人声是未受控变量

用户随后确认：原 SR 固件在22:24～22:25失败时电视正在播人声，22:27成功时暂停了电视。原SR也存在相同speech_timeout，因此此前FD_LOW_COST现场“等待很久/不听命令”的原因不能唯一归给FD/NLP；当时没有控制电视状态。FD_HIGH_PERF的明确欠载/掉帧证据仍成立。FD_LOW_COST保持未通过验收及已回退状态，不凭这条补充重新部署。

电视场景的证据与后续诊断见 [电视人声诊断](2026-11-27-tv-speech-endpoint-investigation.md)。
