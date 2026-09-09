# DiCAR LAB 开发设计与实施计划（迭代 A→C，2026-09-09）

- 依据：`docs/PROJECT_REVIEW_2026-09-09.md` §4 / §5 / §6
- 基线：v1.14.0，分支 `codex/ikun-migration`，186 项测试全绿（1 跳过）
- 目标版本：v1.15.0
- 路线约束：不做云协作、不做跨平台发布；AI 调参走外接 DeepSeek API（用户自带 Key，密钥不入库），本地规则引擎为离线回退。

## 0. 总体顺序与验收门槛

| 迭代 | 内容 | 验收 |
|---|---|---|
| A 收尾 | 确定性小缺陷、依赖/文档漂移、工程门槛（ruff/CI/pre-commit/锁定）、主线合并 | 测试全绿；`ruff check` 零报错；`main` 包含产品分支且未强推 |
| B 闭环仿真 | 速度/航向/自定义环改为真实被控对象；指标算法加固；三关卡「初始必不过、目标必过」回归 | 仿真离屏实验：Kp=1.6 超调 ≥15%，Kp=0.35 上升 >0.8s；metrics/corner_analyzer/sweep 有直接测试 |
| C AI 调参 | 系统辨识 + 经典整定；DeepSeek 调参助手（结构化 JSON、本地校验、只建议不下发）；建议-验证链入档 | fake client 全流程测试；无 Key/离线回退规则引擎；实车下发必须经 HardwareOperationGuard |
| 收官 | CHANGELOG v1.15.0、版本号、审阅与修复、合并主线 | 全部测试通过；对抗式代码审阅无未处理的确认问题 |

迭代 D（协议 v1.4 时戳/序号/HELLO、低带宽遥测、CAN 桥）涉及固件，本轮不做，留待下一计划。

## 1. 迭代 A：收尾

### A1 传输层确定性缺陷（`CAR_LAB/core/transport.py`）
- 新增 `reset_param_state()`：清空 `param_cache`、`_param_set_pending`、`_param_set_order`、`_param_get_pending`、`_param_get_set`、`_param_inflight`、`_param_backoff_until`。`disconnect()` 调用它；主窗口 `_vehicle_changed` 在切换车型时也调用（即使未连接）。
- TCP：`_poll()` 中 `recv()` 返回空字节 → 视为对端关闭，调用 `disconnect()` 并 `bus.connection.emit(False, "TCP 对端已关闭")`；`send_obj()` 的 TCP 分支捕获 `BlockingIOError`/`OSError` 转为 `bus.tx_error`，不再抛到 GUI 线程。
- 测试：`tests/test_transport_param_state.py`（切车型/断开后队列为空、旧 SET 不会在新连接下发）、`tests/test_tcp_transport.py`（本地 socketpair/回环服务器：对端关闭后 `connected=False`；发送阻塞时产生 `tx_error` 而非异常）。

### A2 小修与文档
- `ui/ai_tuner.py:21` `setReadOnly=True` → `setReadOnly(True)`。
- `CAR_LAB/requirements.txt` 显式加 `numpy>=1.26`。
- `README.md:100`、`docs/STM32F103_HC05_接入说明.md:23`：9600 → 115200（STM32F103 巡线车），MSPM0 仍为 9600 的说明保留。
- `README_开发者.txt`：小白路径改为 exe，`DiCAR_Launcher.py` 标为开发者备用。
- `.gitignore` 增加 `.claude_tasks/`、`.rivet/`、`.planning/`。

### A3 工程门槛
- `pyproject.toml`：`[tool.ruff]` 目标 py312，`src = ["CAR_LAB", "tests"]`，line-length 120；规则先选 `E9,F63,F7,F82,F401,F841,B`（含 B010 抓属性赋值类错误），`E701/E702`（分号连写）暂列 ignore 并注明后续放开；`[tool.coverage.run] source = ["CAR_LAB/core"]`。
- 修掉 ruff 在选定规则下的全部报错（不做大规模重排）。
- `.pre-commit-config.yaml`：ruff + ruff-format（format 仅对 `core/` 与 `tests/` 生效，避免一次性 UI 大 diff）。
- `requirements-dev.txt`：ruff、coverage。`requirements.lock`：由 venv `pip freeze` 生成（带版本钉死；无哈希，注明生成命令）。
- CI：`build` job 前加 `ruff check`；新增 `test-linux` job（ubuntu-latest，`QT_QPA_PLATFORM=offscreen`，安装 `libegl1 libgl1 libxkbcommon0` 等 Qt 运行库后跑 unittest，不产出发布物）。

### A4 主线合并（本地）
- `git checkout main && git merge --no-ff codex/ikun-migration`；冲突按产品分支解决；合并后 `git diff codex/ikun-migration main` 必须为空树差异。不推送（推送由用户执行）。

## 2. 迭代 B：闭环仿真与指标加固

### B1 仿真被控对象（新 `CAR_LAB/core/sim_plant.py`）
纯 Python、无 Qt、确定性（不使用 `time.monotonic()`，噪声由仿真时钟驱动的确定性函数产生）。

- `PidController(kp, ki, kd, out_min, out_max, dt, d_filter_tau, i_limit)`：P 作用于误差；I 带条件抗饱和（输出饱和且误差同向时冻结积分）与硬限幅；D 作用于测量值并一阶低通（避免 derivative kick）；`reset()`。
- `MotorPlant`（速度环）：PWM(%) → 电流/转矩一阶滞后（τ_e）→ 转速一阶惯性（τ_m），含库仑摩擦死区、输出饱和、执行延迟（FIFO 若干采样）、编码器量化（可配 PPR）与小幅确定性纹波。参数集中在 `SPEED_PLANT_DEFAULTS`。
- `YawPlant`（航向环）：外环航向 PID → 目标角速度；内环角速度 PID → 转向输出；被控对象为二阶（转向输出→角加速度，含阻尼、执行延迟、陀螺量化）。
- `GenericPlant`（自定义环）：可配二阶惯性 + 延迟。
- `simulate_step(plant_factory, gains, target, duration_s, dt)` 离线工具，供测试与关卡标定用。

### B2 接入 `TransportManager._sim_tick`
- 速度/航向/自定义三段逻辑替换为 plant 对象；遥测字段名与现有完全一致（`motor_pwm` 现在真正是被控对象输入）。麦轮四轴与赛道部分保持不变。
- `_new_sim_state()` 增加 `"t": 0.0` 仿真时钟；`connect_sim()` 重建 plant；`emergency_stop` 复位控制器与积分。
- 新增 `TransportManager.sim_plant_config`（dict）留给后续「延迟/量化/饱和」滑块。

### B3 关卡标定与回归
- 标定 plant 常量，使 `core/missions.py` 三关卡满足：初始参数必不过关；文档化的「参考解」必过关（关卡 1：降 Kp 到约 0.6~0.8；关卡 2：升 Kp 到约 1.0~1.2；关卡 3：heading_kp≈2.4）。必要时微调关卡 `param_setup` 与阈值，但 brief 文案必须与实际行为一致。
- `tests/test_sim_closed_loop.py`：直接驱动 `_sim_tick` 离屏采样，锁定上述「必不过/必过」与「Ki 消除稳态误差」「Kd 抑制超调」「大 Kp 振荡过零 ≥3」等性质。

### B4 指标算法加固（`core/metrics.py`）
- 整定时间改为 O(n) 反向扫描；上升时间以「连续 ≥2 个样本越过阈值」确认；稳态误差窗口取最后 20% 且至少 0.3s；新增 `peak_time_s`。
- `score_speed_metrics(m, weights=None)`：RMSE/稳态误差按 |target| 归一化为百分比，权重字典可由车型 YAML `speed_lab.score_weights` 覆盖，默认权重保证与旧排序在典型用例一致。
- 直接测试：`tests/test_metrics.py`（含 3000 样本性能上限断言 <50ms）、`tests/test_corner_analyzer.py`。

## 3. 迭代 C：AI 调参

### C1 系统辨识与经典整定（新 `core/sysid.py`，纯函数）
- `fit_fopdt(samples, u_key="output", y_key="actual", t_key="t")`：对 PWM→转速做离散一阶 + 纯滞后最小二乘拟合（滞后在 0..N 采样内网格搜索），返回 `{"K","tau","delay","fit_r2"}`；样本不足/激励不足返回 None 并给出原因。
- `tune_from_fopdt(model, method="imc"|"zn"|"cc", output_scale=1.0)` → `{"kp","ki","kd","note"}`；IMC 的 λ 默认 = max(τ/2, 2·delay)。
- 测试：用 B1 的 plant 生成开环阶跃，验证拟合误差 <15%，且 IMC 增益在闭环仿真中超调 <20%。

### C2 DeepSeek 调参助手（新 `core/llm_tuner.py`）
- `TuningContext`：当前参数、指标、最近 N 次实验（参数→指标）、环定义与限幅（来自车型 YAML `parameters` 的 min/max，缺失时用 `[0, 5×当前值]`）、辨识模型（可选）。
- `build_messages(ctx)`：system prompt 要求只返回 JSON `{"suggestions":[{"key","value","reason"}],"risk":"...","confidence":0-1}`。
- `DeepSeekClient(api_key, base_url="https://api.deepseek.com", model="deepseek-chat", timeout=30)`：`urllib` 调 `/chat/completions`，`response_format={"type":"json_object"}`；错误映射为 `LlmError`。
- `validate_suggestions(suggestions, ctx, max_change_ratio=0.5)`：限幅、单次改动幅度上限、未知 key 拒绝、非有限数拒绝；返回已裁剪结果与警告。
- `FakeLlmClient` 供测试；`api_key` 来自 QSettings `ai/deepseek_api_key`（UI 保存）或环境变量 `DEEPSEEK_API_KEY`；日志与档案里不得出现 Key。
- 离线回退：无 Key 或请求失败时返回现有规则引擎的建议（从 `ui/ai_tuner.py` 抽到 `core/llm_tuner.rule_based_suggestions(metrics)`）。

### C3 UI 接入（`ui/ai_tuner.py`）
- 新增分组「AI 调参助手（DeepSeek）」：Key 输入（密码回显、保存到 QSettings）、「系统辨识」按钮（显示 K/τ/延迟与 IMC/ZN 初值）、「请求 AI 建议」按钮（QThread 内请求，不阻塞 GUI）、建议表（key/当前/建议/理由）、「应用建议」按钮。
- 应用建议：仿真直接 `set_param`；实车需勾选现有安全确认（复用 `HardwareOperationGuard` 语义），且只经 `set_param` 走 ACK 回读。
- 每条建议连同随后一次阶跃指标写入 `HistoryStore`（kind `llm_suggestion`），形成建议-验证链。
- 页面 docstring「never calls a cloud model」改为准确描述。

## 4. 收官
- `CHANGELOG.md` 新增 v1.15.0；`CAR_LAB/core/version.py`、`VERSION.txt` 及相关发布测试同步。
- 对抗式代码审阅（正确性 / 安全 / 回归三视角）→ 修复确认项 → 全量测试 + ruff。
- 合并 `main`（A4）。

## 5. 风险与对策
- 闭环仿真改变了仿真车行为，示波器/速度实验页的默认体验会变：默认增益（0.85/0.10/0.01）必须在新 plant 下表现良好（超调 <10%、上升 <0.6s），并写入测试。
- 指标算法改动可能影响扫参排序：用旧函数对固定样本集生成基线，新函数排序须一致。
- DeepSeek 网络不可用：所有网络调用带超时且在线程内，UI 不阻塞；测试全部使用 fake client。

## 6. 执行记录（2026-09-09）

| 阶段 | 提交 | 结果 |
|---|---|---|
| 迭代 A | `397babf` | 传输层 reset_param_state / TCP 对端关闭与发送错误、文档漂移、ruff+pyproject+pre-commit+lock、CI ruff 步骤与 ubuntu offscreen job；测试 186→190 |
| 迭代 B | `9473b13` | `core/sim_plant.py` 闭环被控对象接入 `_sim_tick`；metrics O(n) 整定/去抖上升/归一化评分；三关卡参考解与星级梯度；测试 190→239 |
| 迭代 C | `46f4fea` | `core/sysid.py` FOPDT 辨识 + IMC/ZN/CC；`core/llm_tuner.py` DeepSeek 助手（Key 不入库、只建议不下发）；AI 调参页接入；测试 239→281 |
| 收官 | 本提交 | 三视角对抗审阅 19 条发现，双人核实后确认 17 条并修复（TCP 异常断开状态、LLM worker 生命周期、参数缓存为空时拒绝请求、HTTPS/重定向限制、模型文本清洗、航向环 D 项跨 ±180° 冲击、自定义环默认增益、metrics 近零幅值保护、急停清零目标等）；v1.15.0 元数据；测试 281→299 |

未完成 / 待下一计划：迭代 D（协议 v1.4 时戳/序号/HELLO、低带宽遥测、CAN 桥）；未用真实 DeepSeek Key 联网验证；未在真实 GUI 手动验证新面板布局；`main` 合并见 git 记录。
