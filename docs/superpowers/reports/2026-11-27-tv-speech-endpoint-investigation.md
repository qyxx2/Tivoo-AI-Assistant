# 电视人声下的命令收音与断句诊断

2026-11-27，Asia/Shanghai；分支 `feature/tivoo-control-center`。沿用原生产SR固件；本轮没有调整AEC、VAD阈值、超时或刷写设备。

## 已确认的故障环节

用户报告电视播人声时唤醒正常，但命令几乎没有回应。用户明确确认：22:24～22:25失败时电视播放人声；22:27成功时暂停了电视。

| 原SR固件同一运行期 | 结果 |
| --- | --- |
| 22:24:42，session `f3f4d6e0-3207-4883-8d33-31a8ca593433` | 约15秒后speech_timeout，无最终转录 |
| 22:25:01，session `35f8647e-2677-4b2f-b528-a22555a6c800` | 约15秒后speech_timeout，无最终转录 |
| 22:27:09，session `d071c361-4e9b-40a9-a6da-5a4254a19476` | “你是谁”完整转录，收音1171ms、识别177ms，正常回答 |
| 22:27:47，session `bfb471c5-7702-438a-a9a2-4e12a62ed792` | 同一命令完整成功，收音1767ms、识别274ms |

两次失败的设备ready_latency为36/22ms，send_failures为0。观察窗口feed/fetch errors均0，rx_gaps仅启动时的1、resets=0、capture_overruns=0且未增长，不支持设备掉帧或网络上传持续堵塞是本轮主因。

`p68_afe_flow.c` 只有在增强帧的speech变为false时发布TIVOO_AFE_END；`p68_local_turn.c` 在speaking持续且未ended超过15秒时主动abort为speech_timeout。Sherpa非流式STT在AudioStop后完成识别。证据表明失败至少卡在收音结束/断句阶段，不能表述为LLM已经拿到正确命令却不理解。

**当前最符合对照的机制：电视人声残留进入命令音频，VAD持续认为有人说话，无法按用户说完的时间断句，最终收音超时。** 尚未采集这一状态下的RAW/reference/fetch对照，不能由此量化双麦分离效果，或排除混合语音同时损害识别质量。

## 现有能力与物理条件

AEC参考来自Tivoo自身TX，不含外部电视声；BSS才是双麦处理竞争声源的相关环节。普通NS主要针对非人声噪声，不能保证分离两个人声。[Espressif AFE说明](https://docs.espressif.com/projects/esp-sr/en/latest/esp32s3/audio_front_end/README.html)。

用户描述两麦间距约6～7cm、都朝前，但未完全固定齐平，电视声来自上方。厂商建议双麦水平布置、间距4～6.5cm，并要求同型号、幅度和相位一致。[麦克风设计指南](https://docs.espressif.com/projects/esp-sr/en/latest/esp32s3/audio_front_end/Espressif_Microphone_Design_Guidelines.html)。

若原阵列主要水平而用户与电视声源主要差在高度，其投影到阵列轴的时差可能接近，这是几何推测，尚非实测结论。曾提出将两麦临时改为竖直、保持孔面朝前齐平，作为声源方向影响的A/B实验；用户当前不方便调整，实验未执行。竖直排列不是厂商长期水平安装建议的替代验收结论。

厂商库未提供完整2mic源码；REA打开当前Xtensa ELF返回unsupported ELF architecture。普通工具链只读查看确认了厂商库符号，未得到可用于确定内部通道选择行为的反编译证据。因此没有盲改fixed_first_channel/fixed_output_channel。

## 后续方案边界

- 不以延长15秒超时冒充修复；它可能只延长等待。
- 不先改VAD阈值或固定裁短命令；它们可能损失轻声或长命令，且尚未证明能分离电视与用户。
- 保留现有被动事件采集、正常SR固件与原交互。

脱敏会话及设备证据见 [evidence/2026-11-27-tv-speech](evidence/2026-11-27-tv-speech/)。
