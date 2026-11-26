# Tivoo Control Center B10 验收

日期：2026-11-26。分支：`feature/tivoo-control-center`；功能基线：`06ac14b`；B10 起点：`3bd4b71`。

## 结论与边界

B1–B10 实现及验收工作收尾。Control Center 专项测试通过；103 条合同的实现/测试/静态检查映射见下表，硬架构、性能与主链隔离边界未发现未实现项。B10 只修复一个既有筛选遗漏、增加相关验收用例、更新文档，没有新增功能。

**不宣称全量测试全绿或浏览器视觉验收完成。** Tivoo 全量回归存在 33 个既有失败；与 B7 留存结果逐个 node ID 比较没有新增失败。另在独立临时目录解包 `main@06ac14b`，用同一 HA Python 环境再次运行基线回归，结果见验证记录。随后 `6a46cac` 已部署到 `192.168.3.94` 的 HA 2026.11.0；2026-11-26 22:34 又以生产运行数据复核两轮真实语音（Qwen 问答 + HA 本地动作）、JSONL 落盘、总耗时/分段及 LAN panel/static。浏览器视觉验收仍有 GAP；本次未合并或推送，也未刷写 ESP32。

## 验证记录

| 检查 | 命令 | 结果 |
|---|---|---|
| 初始专项 | `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_*.py -q` | 193 passed，26 upstream warnings，20.69 s |
| C38 修复前 | `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_storage.py -q -k conversation_filter` | 预期 RED：缺起点空轮进入 conversation 查询 |
| 最终专项 | `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo/test_control_center_*.py -q` | 195 passed，26 upstream warnings，19.25 s |
| 初始 Tivoo 全量 | `./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo -q` | 768 passed / 33 failed，205 warnings，144.05 s；失败集合与 B7 完全相同 |
| 最终 Tivoo 全量 | 同上，修复后重跑 | 770 passed / 33 failed，205 warnings，141.59 s；与同环境 main 基线失败集合完全相同，无新增失败 |
| 基线对照 | 临时解包 `06ac14b`，`PYTHON=<本仓库>/.venv/bin/python ./scripts/test-ha.sh tests/homeassistant/custom_components/tivoo -q` | 575 passed / 33 failed，188 warnings，117.37 s；33 个失败 node ID 与最终 B10 完全一致 |
| 仓库默认测试入口 | `./scripts/test-ha.sh` | 收集阶段 7 errors：HA venv 缺少 Sherpa 服务测试所需的 `sherpa_onnx` / `numpy`，未进入测试执行 |
| Python 语法 | `PYTHONPATH=homeassistant .venv/bin/python -m compileall -q homeassistant/custom_components/tivoo` | exit 0 |
| JS 语法 | `node --check homeassistant/custom_components/tivoo/control_center/frontend/tivoo-control-center.js` | exit 0 |
| 聚焦 lint | `.venv/bin/ruff check homeassistant/custom_components/tivoo/control_center tests/homeassistant/custom_components/tivoo/test_control_center_storage.py` | All checks passed |
| diff | `git diff --check` | exit 0 |

warnings 来自现有 HA/aiohttp/backoff 等依赖，不作为 Control Center 通过测试的替代证据。默认入口的收集失败模块：`tests/services/sherpa_wyoming/test_{models,runtime,server,stt,tts_nonstream,tts_stream,wake}.py`。没有修改依赖或顺手修复历史语音测试。

## 合同覆盖矩阵

下列测试文件均位于 `tests/homeassistant/custom_components/tivoo/`，以 `test_control_center_<模块>.py` 命名。测试栏省略 `test_` 前缀；“静态”表示对源码及相对 `06ac14b` 的 diff 复核，不冒充运行时性能测量。范围内每一个 ID 均按同一行证据核对。

| 合同 ID（含端点） | 实现批次 / 文件 | 主要验证证据 | 结论 |
|---|---|---|---|
| TCC-C01–C03 | B2/B8，集成初始化及 control_center | panel.integration_setup_unload_reload；静态：唯一 HA 后端、无业务 owner/容器控制 | PASS |
| TCC-C04 | B9 frontend | frontend.only_existing_read_commands_and_direct_services、js_controls_use_existing_typed_service_fields | PASS |
| TCC-C05–C06 | B2/B4/B7 接入 | satellite.legacy_wake_pipeline_is_not_enrolled_in_local_first_observation；静态 PCM/决策 diff；全量回归基线对照 | PASS（全量已有失败单列） |
| TCC-C07–C10 | B1/B2 observer/satellite | satellite.new_session_has_independent_turn_and_only_followup_has_parent、qwen_followup_reuses_parent_session_but_starts_independent_summary | PASS |
| TCC-C11–C12 | B1/B2/B4 observer | observer.followup_identity_and_late_events_stay_separate；qwen.retired_callbacks_do_not_modify_independent_followup；storage.runtime_frozen_once_nonblocking_and_close_drains | PASS |
| TCC-C13 | B2 satellite | observer.duplicate_marks_and_transcript_cannot_reset_clock_or_add_events；satellite.local_summary_waits_for_matching_completed | PASS |
| TCC-C14–C15 | B2 observer/satellite | satellite.local_miss_stays_active_until_qwen_playback；observer.main_timeline（query/sentence） | PASS |
| TCC-C16 | B4 observer | qwen.final_once_and_owner_milestones_are_auxiliary_and_allowlisted、callbacks_observe_only_tools_and_final_result_before_freeze | PASS |
| TCC-C17–C18 | B2/B3/B9 observer/frontend | observer.local_failure_not_overwritten_by_completed_feedback、failure_retains_only_bounded_category_and_summary；frontend.js_details_escape_content_and_separate_timing | PASS |
| TCC-C19–C20 | B3 service listener | local_tools.runtime_listener_exact_context_unload_and_fail_open、service_event_and_actual_route_share_turn | PASS |
| TCC-C21 | B3 tools | local_tools.large_unknown_service_data_is_not_retained | PASS |
| TCC-C22 | B3 tools/observer | local_tools.typed_results_keep_each_call_and_target_outcome、current_core_action_done_with_failed_targets_is_partial_turn | PASS，HA 成功不冒充物理回读 |
| TCC-C23–C24 | B3 tools | local_tools.sentence_service_start_is_unknown_and_stale_events_are_ignored | PASS，未知终态/耗时保持未知 |
| TCC-C25 | B2 satellite | observer.main_timeline；satellite.local_summary_waits_for_matching_completed；静态 local_route 返回打点位置 | PASS |
| TCC-C26–C27 | B4 tools/observer | qwen.lifecycle_aggregates_and_keeps_bounded_real_arguments、missing_terminal_or_start_does_not_invent_duration_or_span | PASS |
| TCC-C28 | B4 tools | qwen.invalid_gateway_duration_falls_back_to_monotonic、terminal_only_gateway_duration_is_authoritative | PASS |
| TCC-C29–C30 | B4 tools | qwen.lifecycle_aggregates_and_keeps_bounded_real_arguments、overlapping_tools_use_span_and_preserve_failure | PASS |
| TCC-C31 | B3/B4 tools | local_tools.friendly_mapping_requires_known_service_and_real_arguments；qwen.friendly_mapping_requires_known_name_and_real_arguments | PASS |
| TCC-C32 | B4 observer | qwen.overlapping_tools_use_span_and_preserve_failure | PASS |
| TCC-C33–C34 | B1/B2 observer/satellite | observer.main_timeline、invalid_terminal_time_cannot_produce_duration；静态统一 hass.loop.time() | PASS |
| TCC-C35 | B2 satellite | satellite.local_summary_waits_for_matching_completed、completed_before_qwen_return_keeps_physical_end_time | PASS |
| TCC-C36–C37 | B1/B2 observer/satellite | observer.explicit_termination_without_playback、main_timeline；satellite.retire_freezes_unfinished_turn | PASS |
| TCC-C38 | B1/B5/B8，B10 修复 storage | observer.no_speech_start_means_no_total_or_wallclock_guess；storage.conversation_filter_excludes_unstarted_turns_in_memory_and_on_disk | PASS，B10 RED→GREEN |
| TCC-C39 | B1/B9 models/frontend | observer.serialization_is_json_safe_utc_and_detached_from_frozen_record；frontend.js_details_escape_content_and_separate_timing | PASS |
| TCC-C40–C46 | B1/B2/B4 observer/satellite | observer.main_timeline（local action/query/sentence/Qwen）、missing_marker_keeps_total_without_inventing_segments、reverse_marker_is_not_a_negative_segment；satellite.local_miss_stays_active_until_qwen_playback | PASS |
| TCC-C47–C49 | B4 observer/satellite | qwen.final_once_and_owner_milestones_are_auxiliary_and_allowlisted、callbacks_observe_only_tools_and_final_result_before_freeze；静态复用 owner.timings | PASS |
| TCC-C50–C51 | B4/B9 observer/frontend | qwen.overlapping_tools_use_span_and_preserve_failure；frontend.js_details_escape_content_and_separate_timing、js_real_observer_milestones_have_readable_labels | PASS |
| TCC-C52 | B1/B2 observer/satellite | observer.completed_alone_cannot_claim_success、terminate_cannot_bypass_playback_success_gate；satellite.failed_pipeline_cannot_complete_successfully | PASS |
| TCC-C53–C55 | B1/B2 observer/satellite | observer.explicit_termination_without_playback；satellite.playback_failure_cannot_become_success、retire_freezes_unfinished_turn | PASS |
| TCC-C56 | B3 observer | local_tools.current_core_action_done_with_failed_targets_is_partial_turn；storage.filters_use_structured_facts_and_search_only_display_fields | PASS |
| TCC-C57 | B1 observer | observer.failure_retains_only_bounded_category_and_summary、failure_does_not_stringify_provider_payloads | PASS |
| TCC-C58 | B6 health | health.demand_only_and_runtime_binding | PASS |
| TCC-C59–C60 | B6 health | health.s3_uses_current_diagnostic_facts、spp_reports_capability_without_classic_heartbeat | PASS |
| TCC-C61 | B6 health | health.sherpa_probes_selected_device_asr、known_selected_provider_capability_mismatch_is_degraded | PASS |
| TCC-C62–C64 | B6 health | health.qwen_origin_token_and_independent_mcp | PASS |
| TCC-C65 | B6 health | 静态：只访问 /api/health、Wyoming Describe 与本地 runtime，无 Docker | PASS |
| TCC-C66–C67 | B6 health | health.success_failure_ttl_and_expiry_coalesce | PASS |
| TCC-C68 | B6 health | health.demand_only_and_runtime_binding；静态 async_start 无 timer/probe | PASS |
| TCC-C69 | B9 frontend | frontend.js_polling_pauses_throttles_and_cleans_up | PASS（Node 行为），视觉 GAP |
| TCC-C70 | B6 health | health.qwen_timeout_is_bounded_and_failure_cached、unload_cancels_probe_and_stops_future_requests；静态 3 s timeout | PASS |
| TCC-C71–C73 | B5 storage | storage.append_round_trip_utc_local_day_and_executor、runtime_frozen_once_nonblocking_and_close_drains | PASS |
| TCC-C74–C75 | B5 storage | storage.retention_local_calendar_and_cleanup_at_most_daily；静态普通 append，无 fsync/WAL | PASS |
| TCC-C76–C77 | B5 runtime/storage | storage.append_round_trip_utc_local_day_and_executor、io_failures_are_warnings_and_memory_remains_usable、failed_runtime_append_keeps_success_and_next_turn | PASS |
| TCC-C78–C79 | B5 storage | storage.recent_200_and_disk_pagination、corrupt_tail_skipped_and_later_append_survives、malformed_nested_row_does_not_hide_good_search_results | PASS |
| TCC-C80–C81 | B5/B8 storage/websocket | storage.recent_200_and_disk_pagination、filters_use_structured_facts_and_search_only_display_fields、disk_only_records_support_filters；websocket.history_limits_cursor_filters_and_detail | PASS |
| TCC-C82–C84 | B9 frontend | frontend.js_query_schema_pagination_and_stale_responses、js_details_escape_content_and_separate_timing、three_views_and_bounded_history | PASS（Node/静态），视觉 GAP |
| TCC-C85–C86 | B7 technical_log | technical_log.ring_overwrites_oldest_and_bounds_input、filters_timestamp_serialization_and_optional_turn、runtime_memory_only_reload_and_no_logger_handler | PASS |
| TCC-C87–C88 | B1–B7 observation | 静态：结构化生命周期为业务来源，技术 ring 无 root handler/SSH/容器 stdout 输入；technical_log.validated_redacted_transport_forwarding | PASS |
| TCC-C89–C90 | B8/B9 panel/frontend | panel.panel_static_served_and_registration_reused；frontend.safe_rendering_and_mobile_theme、three_views_and_bounded_history | 实现/HTTP/Node PASS；真实浏览器视觉 GAP |
| TCC-C91 | B8 websocket | websocket.auth_required（五个读取/订阅命令逐个拒绝未认证访问） | PASS |
| TCC-C92–C93 | B8 runtime | websocket.freeze_once_unsubscribe_disconnect_and_reload、no_subscriber_serialization_and_broken_client_isolation、notified_turn_is_queryable_when_history_is_busy | PASS |
| TCC-C94 | B9 frontend | frontend.js_controls_use_existing_typed_service_fields（全部七项服务、类型及错误） | PASS（Node）；设备控制未实发 |
| TCC-C95 | B9 frontend | 静态：常用七项控制，无额外低频服务铺开；合同允许低频功能折叠，并不要求新增入口 | PASS |
| TCC-C96–C97 | B1–B9 关键节点接入 | 静态 hot-path diff 及下文性能边界；observer 键更新、无历史扫描 | PASS（静态边界），未测真机延迟预算 |
| TCC-C98–C99 | B4/B5 observer/runtime | qwen.callbacks_observe_only_tools_and_final_result_before_freeze；storage.runtime_frozen_once_nonblocking_and_close_drains；静态无 delta 落盘 | PASS |
| TCC-C100 | B5 storage | storage.retention_local_calendar_and_cleanup_at_most_daily | PASS |
| TCC-C101 | B2–B9 各故障边界 | satellite.observer_failure_does_not_break_voice；local_tools.intent_observer_error_keeps_local_result；qwen.observation_failure_does_not_change_qwen_followup；storage.failed_runtime_append_keeps_success_and_next_turn；websocket.no_subscriber_serialization_and_broken_client_isolation；frontend.js_control_failure_survives_view_replacement | PASS |
| TCC-C102 | B6 health | 静态：只读 adapter states/device_status，无新设备 PING/GET_STATUS；health.s3_uses_current_diagnostic_facts | PASS |
| TCC-C103 | B2/B4 接入 | 静态不改变工具调度/音频并发、不等待额外终态；satellite.completed_before_qwen_return_keeps_physical_end_time；qwen.overlapping_tools_use_span_and_preserve_failure | PASS |

## 关键路径与性能边界

- local action/query/sentence 与 Qwen 四种主时间线均由显式单调时间驱动测试；总耗时包含 speech_capture，结束匹配实际 playback completed。缺阶段保留 total 和 breakdown_partial，禁止相减补值。query/ACK/Qwen 的准备阶段与播放阶段不重叠。
- follow-up 同一 Qwen session/socket 下仍创建新 Context、新 summary；parent_turn_id 只观察，独立 wake 无父轮。迟到旧事件、无效 playback 与失败 pipeline 不会变成新轮成功。
- `git diff 06ac14b -- homeassistant/custom_components/tivoo/{qwen_realtime.py,qwen_audio.py,audio_session.py,audio_resource.py}` 为空；Qwen audio.delta 解码、SRC、HTTP PCM write 未被改动。
- `transport.py` 的 MIC PCM handler 未变；增加的 sink 仅在 validated/redacted LOG/ERROR 和连接生命周期调用。satellite 的 on_qwen_event 在 tool.call 类型检查之后才调用 observer，audio.delta 不打点。
- Control Center 唯一 JSON 编码在 storage._append 的 executor 中；observer freeze 后只调度一次异步 summary publication。tool received/running 只更新内存；无订阅者不构造 UI payload；存储写失败仍保留业务结果。
- health 只有 async_snapshot 请求才创建 probe；15 s TTL、并发共享 in-flight、3 s timeout。async_start 不创建 Control Center 探测 timer；前端唯一 timer 受状态页可见性/15 s 间隔控制，断开清理。
- retention 每日最多一次；内存 200 轮、ring 500 条、对话服务端每页 50（硬上限 100），均有测试。
- `rg 'subprocess|docker' homeassistant/custom_components/tivoo/control_center` 无匹配。未增加常驻容器、音频 consumer、数据库、逐 chunk 计时或设备轮询。

这些检查证明代码边界，不声称测得设备 CPU/端到端延迟分布。合同没有规定需新增真机压测门槛。

## setup / unload / reload

专项测试通过真实 HA setup/config entry、HTTP 静态模块及认证 WebSocket：

- panel.integration_setup_unload_reload：load 后 runtime/API/panel 存在，卸载清除 panel/subscribers，reload 再正常加载。
- panel.panel_static_served_and_registration_reused：重复 setup 与卸载后再加载只注册一次 static route，JS 可被 HA HTTP 实际读取。
- local_tools.runtime_listener_exact_context_unload_and_fail_open、listener_cleanup_after_failed_setup_retry_and_unload：精确 Context 关联；卸载/失败重试没有重复 service listener。
- websocket.freeze_once_unsubscribe_disconnect_and_reload：每轮最多一条通知、客户端取消/断开与集成卸载后订阅清除；handler 按请求解析当前 runtime。
- storage.entry_runtime_wires_store_and_drains_on_unload 与 health 的取消/卸载竞态用例：写入任务被 drain，未启动的 probe 也能取消，关闭后不再发起请求。

静态 route 和 WebSocket 命令是 HA 进程级注册，卸载后保留注册是设计行为；panel、runtime、listeners、subscribers 和 in-flight health 属于 entry 生命周期。

## B10 修复与复核裁定

1. **C38 筛选修复**：`kind=conversation` 查询未排除 `started_at=None` 的 wake timeout 空轮；UI 传 since 时碰巧隐藏，API 本身不满足合同。新增真实 store 内存/落盘重载测试，先 RED 再 GREEN；storage.matches 显式排除缺起点轮。异常查询与按 ID 详情仍保留该记录。
2. **时间戳疑点不成立**：独立 reviewer 提出 naive timestamp 会污染历史排序；实际 `TurnSummary.__post_init__` 已拒绝无时区时间，_rows 逐行捕获 ValueError。新增该损坏数据用例在修改实现前即 PASS，并保留为验收覆盖。裁定不添加重复校验；若判断错误的代价是历史查询失效，但真实解码/重载测试已验证有效邻行保留。
3. **全量回归门禁裁定**：只修复 Control Center 引入的回归；既有 33 个失败和 Sherpa 测试环境缺依赖明确保留，不扩张 B10 修改旧语音业务或环境。代价是仓库全绿仍不可宣称，合并者需看到这些已有失败。逐项列表及同环境基线对照如下。

独立 review 为只读；本批对其具体疑点作复现核实。没有新增 Critical/Important 待修事项。

## 生产实机复核（2026-11-26 22:34）

证据文件：`evidence/2026-11-26-tivoo-control-center-live-runtime.json`。目标为 `192.168.3.94` 上实际运行的 HA 2026.11.0；未修改 Qwen/Sherpa/ESP32 固件。

- LAN `/tivoo-control-center` 返回 200 / 9063 bytes；静态 JS 返回 200 / 24055 bytes，SHA-256 与仓库 `d2eb3bf...7f3dea2` 完全一致。
- `/config/tivoo/control-center/turns-2026-11-26.jsonl` 已有 2 条真实终止轮，逐行均可解析，无坏行：一轮 `你是谁` 走 Qwen，成功、`total_ms=7530`；一轮 `关闭饮水机` 走 HA local，成功、`total_ms=3302`。
- 两轮均形成完整五段主时间线，`breakdown_partial=false`；分段各自取整后与 total 只差 1 ms，符合“可近似相加”合同。Qwen 轮为 `1149 + 132 + 451 + 2427 + 3372 = 7531 ms`；local 轮为 `1920 + 218 + 160 + 28 + 975 = 3301 ms`。
- Qwen 最终文本事件 offset 为 7535 ms，比真实物理播放终点 total 晚约 5 ms。根因是 Qwen 协议 final 可在设备 `AUDIO_STATE=completed` 后稍晚返回；当前 `_complete_response()` 明确保存更早的 `playback_completed_mono` 作为总耗时终点，正是 C35 / `completed_before_qwen_return_keeps_physical_end_time` 的预期行为，不改 total 去迎合协议完成时刻。
- local 动作捕获到 `homeassistant.turn_off` 与 `switch.turn_off` 两个 exact-Context service fact，二者均由真实 `EVENT_CALL_SERVICE` 产生，随后由同一真实 IntentResponse 写入“饮水机 插座: 成功”；不是根据 transcript 猜出的工具，也没有新增物理状态二次回读，符合 C19–C24。
- HA 重启后的日志未发现 Control Center traceback、history append/read 错误。另观察到 22:19:33 一条已有 Tivoo `spp_not_connected: UART session unavailable`，不归类为 Control Center 错误；本轮未据此改代码。
- 本次没有额外主动发起设备控制；复核使用生产历史中已经发生的真实 local action。部署时的已认证 WebSocket `status/turns/logs` 证据仍见 `2026-11-26-tivoo-control-center-deployment.json`；本次 fresh WebSocket 重跑因远程凭据读取保护进入人工审核，不把它冒充为已重新执行。

## GAP 与已知限制

- **UI smoke GAP**：B9 已记录浏览器禁用；B10 再调用 CUA `getState()` 探测超时并重置。未完成真实 HA 登录态下窄屏三页、筛选、控制的视觉/交互 smoke；HA HTTP/WebSocket 及 Node VM 测试不能替代真实浏览器布局验收。
- **全量环境/基线 GAP**：Tivoo 全量 33 个既有失败，默认全仓测试 7 个 Sherpa 收集错误。未标记 PASS，未因此扩大修复范围。
- **B9 deferred minor**：技术日志停留在后续页时，刷新后 ring 筛选结果缩短，可能暂时显示空页；上一页可恢复，数据未丢失。本批不增加功能或顺手修饰。
- 生产安装、真实语音/Qwen/local action 观察与持久化已在 `192.168.3.94` 核验；本次复核没有额外主动操作设备，也没有刷写 ESP32。仍未完成的是登录态窄屏浏览器视觉/交互 smoke，以及本次会话中的 fresh 已认证 WebSocket 重跑（凭据访问保护待人工审核）。

## 全量失败 node IDs（不得视为通过）

```text
FAILED tests/homeassistant/custom_components/tivoo/test_assist_satellite.py::test_p68_local_ready_only_on_pull_and_tail_eof
FAILED tests/homeassistant/custom_components/tivoo/test_diagnostics.py::test_codec_exposes_all_p6_message_types
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_followup_wait_only_at_gate_and_terminal_removes_speaking
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_local_mood_is_speaking_content_not_independent_intent[before]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_local_mood_is_speaking_content_not_independent_intent[during]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_local_mood_is_speaking_content_not_independent_intent[none]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_local_mood_requires_valid_stt_reply
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_local_off_survives_wake_replacement_reconnect_and_expiry
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_local_playing_mood_is_retired_by_new_wake
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_mood_is_not_accepted_after_physical_reply_terminal
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_physical_wake_listen_endpoint_and_stt[ ]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_physical_wake_listen_endpoint_and_stt[command]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_display.py::test_tool_phase_ends_at_intent_end_and_old_context_cannot_change_winner
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_failed_cleanup_rejects_replacement
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_grant_timeout_and_late_start[False]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_grant_timeout_and_late_start[True]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_requires_normal_run_return[False-action_done-False-False]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_requires_normal_run_return[None-action_done-False-False]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_requires_normal_run_return[True-action_done-False-True]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_requires_normal_run_return[True-action_done-True-False]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_requires_normal_run_return[True-error-False-False]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_followup_requires_normal_run_return[true-action_done-False-False]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_local_grant_waits_for_both_playback_and_run[completed_first]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_local_grant_waits_for_both_playback_and_run[run_first]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_local_grant_waits_for_both_playback_and_run[terminal_lost]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_repeated_wake_serializes_public_caller
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_retirement_metrics_once_for_captured_turn
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_true_wake_retires_each_local_phase[before_ready]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_true_wake_retires_each_local_phase[followup]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_true_wake_retires_each_local_phase[intent]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_true_wake_retires_each_local_phase[playing]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_true_wake_retires_each_local_phase[stt]
FAILED tests/homeassistant/custom_components/tivoo/test_p68_lifecycle.py::test_true_wake_retires_each_local_phase[synthesis]
```
