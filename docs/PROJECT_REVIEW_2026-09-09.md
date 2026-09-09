# DiCAR LAB 全量审视与改进/拓展建议（2026-09-09）

- 审视版本：DiCAR LAB v1.14.0（分支 `codex/ikun-migration`，HEAD `2972213`）
- 审视方式：静态阅读 + 本地运行测试套件 + 仿真器离屏实验；未连接硬件、未打包
- 与 09-07 审计的关系：本文不重复已整改项，先核销上次整改，再给出新发现与拓展方向

## 1. 结论摘要

v1.14.0 把上次审计的 P0/P1 代码级问题基本收口了：硬件联锁、烧录预检、协议上限、SSE 队列、回放/录制/QC 缺陷、配置 fail-closed、CI 权限与 Action SHA 固定均已落地，186 项测试全绿（1 跳过）。

但有三类问题仍然突出，并且直接影响项目最看重的「AI 调参」方向：

1. **内置仿真器不是闭环系统**。PID 增益只改变一阶滞后的时间常数，任何 Kp/Ki 都不会产生超调，Ki 对被控量完全无效。这使得「仿真闯关·关卡 1 驯服超调」不成立、「自动扫参」和「AI 建议」在仿真下无法被真实验证，也让新用户在仿真里学不到 PID 的真实行为。main 分支上已有 585 行的闭环仿真设计与计划，本分支未实现。
2. **工程门槛仍为零**：没有 lint / 类型检查 / 覆盖率 / pre-commit；UI 层大量分号连写的单行代码；19 个 UI 模块与 metrics / corner_analyzer / history_store / ble_transport 无直接测试，而 metrics.py 是 AI 调参和闯关的评分核心。
3. **主线分叉未解决**：`origin/main` 停在 v1.10.0，与 HEAD 互不包含（7 vs 32 提交），本地 `main` 停在更早的文档提交。GitHub 首页默认源码不是产品源码。

建议下一阶段的重心是：闭环仿真器 → 指标算法与测试补强 → 引入 LLM（DeepSeek）调参助手，同时用一个小迭代把主线、lint、依赖锁定理顺。

## 2. 验证记录

| 项目 | 结果 |
|---|---|
| `python -m unittest discover -s tests` | Ran 186 tests in 17.4s，OK (skipped=1) |
| 仿真器阶跃实验（目标 500 RPM，4 组增益） | 超调 0.00%~0.71%，Ki 不改变响应形状（详见 §4.1） |
| 代码规模 | CAR_LAB 8,957 行 Python；`firmware_flash.py` 898 行、`transport.py` 664 行、`main_window.py` 529 行 |
| 仓库跟踪文件 | 223 个；最大二进制 `tools/stm32flash.exe` 192KB |
| 工具链 | Python 3.12.14；venv 内无 ruff / coverage / mypy |

## 3. 上次审计（09-07）整改核销

| 编号 | 状态 | 备注 |
|---|---|---|
| P0-1 MSPM0 空文件/格式 | 已修 | 只收非空 .bin、目标确认框 |
| P0-2 运动联锁 | 已修 | `ui/safety.py` HardwareOperationGuard；motor_lab / chassis_debug / chassis_motion / firmware_flash / protocol_monitor 实现 dispose/is_busy；主窗口切车型/断开/关窗统一 `_prepare_to_stop` |
| P1-1 SSE 队列 | 已修 | 改 `queue.Queue` |
| P1-2 烧录任务生命周期 | 已修 | dispose + errorOccurred |
| P1-3 协议上限 | 已修 | 8KB 帧长 + 非对象拒绝 |
| P1-4 固件 watchdog | 已修 | dctp_port 2s 静默复位 + host_test |
| P1-5 用户数据防误操作 | 已修 | 方案名清洗、删除确认 |
| **P1-6 main 与产品线分叉** | **未修** | `origin/main`=a788bf3(v1.10.0)，HEAD 32 提交独有、origin/main 7 提交独有；本地 main=5d99edc |
| P2-1~P2-4 | 已修 | 回放、录制、QC、配置校验 |
| §5.3 lint/coverage 门槛 | 未做 | 无任何配置 |
| §6 依赖锁定 / SBOM / 签名 | 未做 | requirements 仍只有下限 |
| §7 文档层级整理 | 部分 | 两张 TXT 速查卡已对齐 v1.14.0；`docs/superpowers` 1,145 行旧计划、10 份旧升级说明、README 9600 baud 漂移仍在 |
| §9 复杂度整理 | 未做 | Tkinter 启动器、stm32flash 展开源码 + tar.gz 双份、`firmware_flash.py` 未拆分 |

## 4. 新发现的问题（按影响排序）

### 4.1 仿真器是开环一阶滞后，不是 PID 闭环（高）

证据（`CAR_LAB/core/transport.py:521-531`）：

```python
drive = kp * speed_err + ki * speed_i
s["motor_pwm"] = clamp(drive / 8.0)             # 只用于显示
tau = max(0.06, 0.35 / max(0.2, kp))
s["actual_rpm"] += (target - actual) * dt / tau  # 被控量直接追踪目标，与 motor_pwm 无关
```

离屏实验（`_sim_tick` 直接驱动 200 步 = 4s）：

| Kp | Ki | 超调 | 上升时间 | 整定时间 |
|---|---|---|---|---|
| 0.35 | 0.05 | 0.00% | 2.02s | 2.70s |
| 0.8 | 0 | 0.71% | 0.90s | 1.24s |
| 1.6 | 0.12 | 0.35% | 0.44s | 0.62s |
| 5.0 | 1.0 | 0.13% | 0.12s | 0.18s |

影响：

- `core/missions.py` 关卡 1 设定「Kp=1.6 超调明显，请调低」，实际初始参数就满足超调 ≤15% 的过关条件，用户不改任何参数即可过关。
- 自动扫参在仿真下永远是「Kp 越大越好」，评分函数的超调/过零惩罚项从未被触发。
- AI 建议规则里「超调/反复过零」分支在仿真下不可达。
- 航向环与自定义环同样是「被控量直接一阶追踪目标」，情况相同。

建议：把 `motor_pwm` 真正作为被控对象的输入（例如二阶电机模型 + 摩擦 + 死区 + 输出饱和 + 编码器量化 + 传输延迟），让 Kp/Ki/Kd 产生真实的超调、振荡与稳态误差。main 分支 `docs/superpowers/plans/2026-08-14-simulator-pid-closed-loop.md` 已有设计，可直接沿用。完成后为三个关卡增加「初始参数必须不过关、目标参数必须过关」的回归测试。

### 4.2 `ai_tuner.py:21` 把方法赋值成了属性（低但确定）

`self.out.setReadOnly=True` 没有调用方法，结果框可被用户随意编辑。应改为 `self.out.setReadOnly(True)`。这类错误说明缺少静态检查（ruff 的 `B010` 或 mypy 都能抓到）。

### 4.3 切换车型不清理参数缓存与发送队列（中）

`param_cache`、`_param_set_pending`、`_param_set_order`、`_param_get_pending` 只在 `TransportManager.__init__`（`transport.py:149-155`）初始化；`disconnect()` 与主窗口 `_vehicle_changed` 都不清空。切换车型或换车后，上一辆车的参数值会作为「当前值」显示，未发完的 SET 会在下一次连接时下发到新车。建议在 `disconnect()` 或车型切换时提供 `reset_param_state()`，并加一条「切换车型后队列为空」的测试（上次审计 §5.2 第 5 条已提出，本次未落实）。

### 4.4 TCP 传输的两处确定性缺陷（中）

- `_poll()`（`transport.py:472-479`）：`recv()` 返回空字节表示对端关闭，代码只判断 `if data:`，因此对端断开后 UI 永远显示「已连接」。
- `send_obj()`：socket 已设为非阻塞，`sendall()` 在缓冲区满时会抛 `BlockingIOError`，异常直接冒到 GUI 线程；且发送发生在 GUI 线程。建议 TCP 与串口一样走工作线程，或至少捕获并转成 `tx_error`。

### 4.5 numpy 是隐式依赖（低）

`core/startup_check.py` 把 numpy 列为必需模块，但 `CAR_LAB/requirements.txt` 没有它，只是 pyqtgraph 顺带装了。应显式声明，并顺手做依赖锁定。

### 4.6 文档漂移（低）

- `README.md:100`「MCU 与 HC-05 使用 9600 baud」，而 `vehicles/stm32f103_line_car.yaml` 与 v1.8.0 起的固件是 115200；`docs/STM32F103_HC05_接入说明.md:23` 同样写 9600。
- `README_开发者.txt` 仍列出 `DiCAR_Launcher.py` 为「小白启动器」，但小白路径已是 exe。

### 4.7 指标算法（metrics.py）需要加固（中，影响 AI 调参质量）

- 整定时间用「从 i 起所有后续点都在 ±5% 内」的全后缀检查，O(n²)；3000 样本时每次分析要做上百万次比较。
- 上升时间取「第一次穿越 10%/90%」，对噪声与蓝牙抖动敏感；应先做轻量滤波或用最小连续样本数确认。
- 稳态误差取最后 20% 平均，采集时长不足时会把过渡过程算进去。
- `score_speed_metrics` 权重硬编码且量纲不统一（RMSE 单位 RPM 与超调百分比直接相加），不同目标幅值下评分不可比。建议按目标幅值归一化，并让权重可由车型 YAML 配置。
- 整个模块没有直接单元测试。

### 4.8 遥测缺少 MCU 侧时间戳与序号（中）

所有时间轴都以 PC 收到帧的 `time.monotonic()` 为准。蓝牙 SPP 的抖动会直接进入示波器 Δt、上升时间、弯道耗时等计算；也无法统计丢帧。协议手册 v1.3.1 里 TEL 没有 `ts`/`n` 字段。建议协议 v1.4：TEL 可选携带毫秒时戳与递增序号，上位机优先用 MCU 时戳、缺失时回退。

### 4.9 测试盲区（中）

无直接测试的模块：`ui/ai_tuner`、`speed_lab`、`heading_lab`、`custom_loop`、`replay`、`share`、`track_lab`、`overview`、`parameters`、`diagnostics`、`missions`、`onboarding`、`ble_dialog`、`appearance_dialog`、`plot_cursor`、`wallpaper`、`widgets`、`msp_assistant`；`core/metrics`、`corner_analyzer`、`history_store`、`ble_transport`、`fw_version`、`ports`、`startup_check`。其中 metrics 与 corner_analyzer 是纯函数，补测试成本很低。

### 4.10 工程质量门槛（中）

- 无 ruff / mypy / coverage / pre-commit / pyproject.toml。
- 53 处 `except Exception`，其中不少吞掉了根因。
- 25 行超过 200 字符；`theme.py`、`scope.py`、`custom_loop.py`、`main_window.py` 分号连写密集，diff 与 review 困难。
- 类型标注只在 27 个文件里零星出现。

### 4.11 实验档案会无限膨胀（低）

`HistoryStore.add` 把每次阶跃的全部样本（最多 3000 点）作为 JSON 写入 SQLite，没有清理策略、导出或压缩。长期使用后数据库会到几百 MB。建议样本单独存 JSONL/Parquet 并按配额清理，或提供「归档/导出」入口。

### 4.12 可靠参数同步的吞吐（低）

单 inflight 串行 + 0.6s 超时 × 3 次重试，一次「加载并下发」几十个参数在 9600 蓝牙上要好几秒，且 UI 没有整体进度。可考虑批量 SET（一帧多 key）作为协议扩展，或至少在参数页显示「N/M 已确认」。

### 4.13 仓库整理（低）

- `docs/superpowers/` 1,145 行已完成的计划/规格；10 份 v1.0~v1.5 升级说明与 CHANGELOG 重复。
- `tools/stm32flash/` 同时保存展开源码与 `stm32flash-src.tar.gz`，GPL 文本两份。
- Tkinter 启动器 `DiCAR_Launcher.py` 与 PyInstaller 打包并存，前者已无必要。
- `.claude_tasks/`、`.rivet/`、`.planning/` 等会话目录混在仓库根（已 untracked，但建议加入 .gitignore）。

## 5. 可进一步完善与拓展的方向

按与既定路线图（无云协作、AI 调参优先、DeepSeek API 外接）的契合度排序。

### 5.1 闭环仿真器（AI 调参的地基）

实现 4.1 的建议。附带价值：

- 三个闯关关卡真正可玩，并可扩展到「抗扰动」「负载突变」「传感器噪声」关卡。
- 扫参与 LLM 建议可以在仿真里做回归测试，不依赖实车。
- 可加入「延迟」「量化」「饱和」滑块，让用户理解为什么实车和仿真不同。

### 5.2 LLM 调参助手（DeepSeek，用户自带 Key）

- 输入：阶跃指标（metrics）、当前参数、最近 N 次实验的参数-指标对、车型 YAML 中的环定义与限幅。
- 输出：结构化 JSON（建议参数、改动幅度、理由、风险提示），由本地校验（限幅、单次改动上限、必须在 ACK 回读后才算生效）。
- 安全：建议只生成，不自动下发；实车必须经现有 HardwareOperationGuard 解锁；无网络或 Key 缺失时回退到现有规则引擎。
- Key 存 QSettings/系统凭据库，绝不入库；测试用 fake client。
- 与实验档案打通：每条 LLM 建议与随后的实测结果一起入库，形成可复盘的「建议-验证」链。

### 5.3 系统辨识 + 经典自整定

比穷举扫参更省时的路线：从一次阶跃或继电反馈实验估 FOPDT 模型（增益、时间常数、纯滞后），再用 IMC / Ziegler-Nichols / Cohen-Coon 给出初值，扫参只在初值附近做细化。全部为纯函数，易测。

### 5.4 多维扫参与安全预算

当前扫参只扫单参数一维。可扩展为 Kp×Kd 网格或简单贝叶斯优化，并加「安全预算」：任一档超调/电流/电压越过阈值立即归零终止，结果标红。

### 5.5 协议 v1.4：时间戳、序号、自描述握手

- TEL 加 `ts`（ms）与 `n`（序号）→ 丢帧率、真实 Δt。
- 连接时 `HELLO`：协议版本、车型 id、固件版本、参数清单（key/label/min/max/default）→ 上位机可自动生成车型 YAML 草稿，减少手写映射错误。
- 参考固件 `dctp_port` 同步实现，并给 F4 / MSPM0 各一份参考移植。

### 5.6 低带宽遥测

9600 蓝牙下 JSON 很奢侈（`tests/test_firmware_bandwidth.py` 已在关注）。可选方案：key 短码字典（连接时协商）、或 TEL 使用 CBOR/MessagePack 二进制帧但保留 JSON 控制面。

### 5.7 CAN 传输落地

`core/slcan.py` 编解码与《CAN 接入设计》已就绪，缺 MCU 桥接固件与 `connect_can()`。可先写 CAN 桥模拟器（仿 `tests/bsl_simulator.py`）把上位机侧做完并测试，再等硬件。

### 5.8 赛道工程增强

已有轨迹重建与弯道分析，可加：圈间叠加对比与差值曲线、按位置的速度热力图、「最优段拼接」理论最快圈、弯道事件与示波器时间轴联动跳转。

### 5.9 数据资产与协作（本地）

- 实验档案导入/导出（zip，含样本），车队之间分享调参卡片已有，可扩展成整套。
- 参数方案 diff 视图与版本回滚。
- QC 报告与实验报告支持 PDF。

### 5.10 插件化页面

车型已插件化，页面仍硬编码在 `main_window.page_specs`。用 entry-point 或目录扫描方式注册页面，社区可加自己的分析页而不改核心。

### 5.11 工程基础设施

- `pyproject.toml` + ruff（format/lint/isort）+ mypy（先只对 `core/`）+ coverage 基线 + pre-commit。
- 依赖锁定（`uv lock` 或 pip-tools 生成带哈希的 requirements.lock），CI 用锁文件安装。
- CI 增加 ubuntu 离屏测试 job（几乎零成本，尽早发现路径/大小写/平台问题；不承诺发布）。
- 固件：CI 用 gcc 编译 `host_test`，把 watchdog 测试跑起来。
- 发布：SBOM、artifact attestation；条件允许时 Authenticode 签名。

### 5.12 国际化

0 处 `tr()`，全中文硬编码。若有英文用户需求，需要先把字符串收敛到 `self.tr()`，工作量大但机械；可先从 README/协议手册双语开始。

## 6. 建议的执行顺序

1. **迭代 A（1 周内，收尾型）**：修 4.2 / 4.3 / 4.4 / 4.5 / 4.6；合并主线（把 `codex/ikun-migration` 正常合并到 `main`，禁止强推）；加 `pyproject.toml` + ruff + coverage 基线 + pre-commit；requirements 锁定；.gitignore 补会话目录。
2. **迭代 B（闭环仿真）**：实现 5.1；补 metrics / corner_analyzer / missions 端到端测试；修 4.7 的算法问题并让评分可配置。
3. **迭代 C（AI 调参）**：5.3 系统辨识 → 5.2 LLM 助手 → 5.4 多维扫参；每一步都先在闭环仿真里做回归。
4. **迭代 D（协议与数据）**：5.5 协议 v1.4 + 参考固件；4.8 / 4.11 / 4.12；5.9 导入导出。
5. **持续**：4.13 仓库整理、`firmware_flash.py` 拆分、UI 长行重排（可借 ruff format 一次性完成）。

## 7. 未验证项

- 未连接真实车辆，未验证 BLE / 串口在 v1.14.0 下的行为。
- 未执行 PyInstaller 打包。
- 未联网核对 GitHub Release 与 `origin/main` 的最新状态（分支关系来自本地远端引用）。
