# DiCAR LAB

> A unified desktop tuning workbench for smart cars (differential / Ackermann / four-wheel …).
> Real-time telemetry oscilloscope, online PID tuning, reliable parameter sync, track & corner analysis — with a built-in simulator so you can try everything without hardware.

**CAR LAB** 是一个通用智能车调车上位机（PySide6 桌面程序）。它把「实时示波器 + 在线 PID 调参 + 可靠参数同步 + 赛道/弯道分析」整合在一个界面里，通过统一的 JSON 串行协议与 MCU 通信，支持串口 / 蓝牙串口 / BLE / TCP，并**内置仿真车**——不接硬件也能完整体验全部功能。

![license](https://img.shields.io/badge/license-MIT-blue) ![python](https://img.shields.io/badge/python-3.10%2B-green) ![gui](https://img.shields.io/badge/GUI-PySide6-orange)

![DiCAR LAB v1.17.0 的内置仿真车总览，实线显示转速反馈，虚线显示目标转速](docs/overview-v1.17.png)

---

## 下载桌面版

Windows 10/11 x64 用户可从 [GitHub Releases](https://github.com/zhaoxc857/DiCar-LAB/releases) 下载已发布版本。以下文件名以 v1.17.0 为例，线上版本以发布页为准。桌面版已包含运行依赖。

- **单文件版** `DiCAR-LAB-v1.17.0-Windows-x64-onefile.exe` 双击即用，启动时会先自解压。
- **便携文件夹版** `DiCAR-LAB-v1.17.0-Windows-x64.zip` 完整解压后双击其中的 `DiCAR LAB.exe`。

第一次使用先在顶部把「连接方式」选为「仿真」，再点「连接」。确认界面与示波器正常后，再连接真实车辆。

按 **Ctrl+K** 搜索页面名称或说明，按回车打开匹配页，按 Esc 清空搜索。总览可切换通道和 5、10、30 秒时间窗，悬停查看采样值。实线为所选通道，虚线为对应的目标值或另一侧车轮。超过一秒没有更新的读数显示为 `--`。旧设备不带序号时，缺帧率也显示为 `--`。

打包版的用户数据（参数方案、实验历史、波形导出、自定义环、日志）统一保存在 `%LOCALAPPDATA%\DiCAR LAB\`，升级或更换程序位置不会丢失；启动检查中会显示该目录路径。

可在 Release 页同时下载对应 `SHA256SUMS-*.txt`，在 PowerShell 中校验文件：

```powershell
Get-FileHash .\DiCAR-LAB-v1.17.0-Windows-x64-onefile.exe -Algorithm SHA256
```

输出应与校验文件中对应记录一致。

## ✨ 功能特性

- **实时调试**
  - 总览可查看车速、转速、航向角、角速度、电池电压、转向输出和遥测状态。STM32F103 巡线车显示轮速计数、灰度、巡线误差和 PWM。
  - 中文示波器：中文曲线名 + 协议 key 辅助；工作组一键选通道（速度 / 航向 / 角速度 / 电源 / 电机 / 循迹）；A/B 双游标测 Δt、鼠标探针、冻结、时间窗、局部/全范围 Y 轴
  - Speed Lab / Heading Lab：速度环、航向外环 + 角速度内环在线整定，误差曲线单独放大
  - 自定义环：任意 PID 环字段映射，支持普通 / 专家两种模式
- **车辆实验**：阶跃分析 + 本地规则调参建议、自动扫参、系统辨识（FOPDT 拟合 → IMC / ZN 增益）、可选的 DeepSeek AI 调参助手（见「AI 调参助手与隐私」）、电源 ADC 监控、单电机实验、多电机一致性 / IMU 零偏检查
- **参数与赛道**：统一读写 MCU 参数、参数方案保存/恢复、赛道工程（圈速 + Corner Analyzer 入弯/出弯/弯道耗时分析）、实验档案与曲线比较
- **可靠参数同步** 支持连续修改合并、ACK 序号和回读校验、超时重试。进入「全部参数」可按名称或 key 搜索，勾选「仅看未确认」定位待处理项。双击数值编辑后，选中可见行下发。「读取全部」仍读取所有参数。断开已建立的连接会清空该会话的缓存和队列。
- **多种连接** 支持仿真、串口、蓝牙串口、BLE GATT、TCP 和实验性 [SLCAN 桥](docs/CAN_接入设计.md)。
- **工具**：系统诊断、协议监视器（TX/RX 原始报文）、MSP（MSPM0 / MSP430）接入帮助

## 🚗 支持的车型

车型由 `CAR_LAB/vehicles/` 下的 YAML 描述，切换车型自动重新加载字段映射与连接默认值：

通用两轮差速、通用四电机差速、Ackermann 舵机转向、**麦克纳姆轮全向车**、**两轮平衡车**、**舵机循迹车**、MSPM0 / MSP430 / STM32 双电机、ESP32 Wi‑Fi、BLE 无线车、双/四电机仿真车，以及**自定义车型模板**。

> **麦轮专属支持**：电机层 FL/FR/RL/RR（`fl_rpm`/`fr_rpm`/`rl_rpm`/`rr_rpm`）、底盘运动解算层 Vx/Vy/Wz（目标 + 实际，方便直接调底盘 PID）、示波器「麦轮运动」专属工作组。

**车型插件化**：既支持旧的扁平文件 `vehicles/<name>.yaml`，也支持插件目录 `vehicles/<name>/config.yaml`——**新增一个车型只需加一个文件夹**，不会因为加功能而丢车型。字段含义与贡献步骤见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 📦 环境要求

- 桌面版：Windows 10/11 x64，无需安装 Python
- 源码开发：Python **3.10+**（发布构建使用 3.12）
- 源码依赖：PySide6、pyqtgraph、PyYAML、pyserial、bleak（见 `CAR_LAB/requirements.txt`）

## 🚀 快速开始

### 方式 A：桌面便携版（Windows，推荐给使用者）

从 GitHub Releases 下载并解压便携包，双击 **`DiCAR LAB.exe`**。程序不写入系统目录，不需要安装器；整个目录可直接移动或删除。

### 方式 B：手动运行（推荐给开发者）

```bash
cd CAR_LAB
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
# source .venv/bin/activate

pip install -r requirements.txt
python main.py
```

### 第一次先跑仿真

启动后在顶部「连接方式」选择 **仿真**，点 **连接**。此时会有一台虚拟车持续回传遥测数据，你可以立即体验示波器、Speed/Heading Lab、参数同步等全部功能，无需任何硬件。

## 🔌 通信协议（概览）

上位机与 MCU 之间使用 **一行一条 JSON**（UTF-8，`\n` 分隔）：

| 方向 | 类型 | 示例 |
| --- | --- | --- |
| MCU → PC | `TEL` 遥测 | `{"type":"TEL","data":{"actual_rpm":812.3,"yaw":1.2}}` |
| PC → MCU | `SET` 写参数 | `{"type":"SET","key":"speed_kp","value":0.9,"seq":12}` |
| PC → MCU | `GET` 读参数 | `{"type":"GET","key":"speed_kp","seq":13}` |
| PC → MCU | `CMD` 指令 | `{"type":"CMD","key":"target_rpm","value":500}` |
| MCU → PC | `ACK` 确认 | `{"type":"ACK","key":"speed_kp","value":0.9,"seq":12,"ok":true}` |

连接后上位机发送一次 HELLO。设备支持 [DCTP v1.4](CAR_LAB/docs/DCTP_v1.4.md) 时，「系统诊断」可查看车型、固件、采样频率、丢帧、重复和乱序，并可导出默认使用仿真的 YAML 车型草稿。旧固件无需响应 HELLO，仍可使用 [v1.3.1 基础协议](CAR_LAB/docs/MCU_to_PC_通信协议与可靠参数同步开发手册_v1.3.1.md)。

### 实验档案

在「参数与赛道 → 实验档案」中按 Ctrl 多选记录，点击「导出所选 ZIP」，或用「导出全部 ZIP」备份所有页。ZIP 包含参数、指标、采样、时间和备注，分享前请检查内容。「导入 ZIP」只新增不同的记录，不下发参数。单条记录上限为 2 MiB，每个档案解压后上限为 128 MiB，超过时可分批导出。新建大样本会自动无损压缩，旧记录按原格式读取。旧版程序无法解码新压缩样本，降级前可先导出 CSV。

### STM32F103 + HC-05 快速连接

1. MCU 与 HC-05 使用 115200 baud 串口（STM32F103 巡线车自 v1.8.0 起固件与 `vehicles/stm32f103_line_car.yaml` 均为 115200-8N1），按上方 JSON Line 协议每行发送一条 UTF-8 JSON。
2. Windows 先配对 HC-05，记下系统分配的串口号。
3. 软件选择 `STM32F103 循迹车` 车型与「串口」连接方式，选择对应 COM 口后连接。
4. 先架空车轮并保持急停可用，再验证遥测、ACK 与参数回读；不要在未限幅、未配置通信超时停车时落地运行。

## 🗂️ 目录结构

```
DiCAR-LAB/
├── DiCAR_Launcher.py / .bat   # 图形化启动器（建虚拟环境 + 装依赖 + 启动）
├── dicar_lab.spec             # Windows 便携 ZIP 冻结配置
├── dicar_lab_onefile.spec     # Windows 单文件版冻结配置
├── build_portable_windows.bat # 生成便携 ZIP
├── build_onefile_windows.ps1  # 生成单文件 exe
├── CAR_LAB/
│   ├── main.py               # 程序入口
│   ├── core/                 # 数据总线、协议、传输(串口/BLE/TCP/仿真)、配置、分析
│   ├── ui/                   # 各功能页面（示波器、Speed/Heading Lab、赛道工程…）
│   ├── vehicles/             # 车型（扁平 *.yaml 或插件目录 <name>/config.yaml）
│   ├── docs/                 # 各版本说明与 MCU 通信协议手册
│   └── requirements.txt
├── LICENSE
├── THIRD-PARTY-NOTICES.md    # 第三方组件版权声明
├── CHANGELOG.md
└── README.md
```

## ⚠️ 安全提示

上位机**不是唯一安全层**。真实车辆的 MCU 必须独立实现：通信超时停车、输出限幅、异常保护和必要的物理急停。切勿仅依赖上位机保证安全。

### AI 调参助手与隐私

「AI 调参」页的 DeepSeek 助手是**可选功能，默认离线**：不配置 Key 时只使用本地规则，软件不会联网。

- **Key 来源与存储**：在页内输入并「保存 Key」后，Key 以明文保存在本机 QSettings（Windows 注册表 `HKCU\Software\DiCAR\DiCAR LAB`，键 `ai/deepseek_api_key`）；也可以改用环境变量 `DEEPSEEK_API_KEY`。点「清除」即从 QSettings 删除。Key 不会写入日志、实验档案或车型配置。
- **发送内容**：点击「请求 AI 建议」时，会通过 HTTPS 把当前车型显示名、速度环当前参数与范围、最近一次阶跃指标、最近 8 条阶跃实验的参数/指标、系统辨识模型（如有）发送到 `api.deepseek.com`。教学环境若不希望实验数据出境，请勿配置 Key。
- **建议不会自动生效**：返回的建议只展示在表格中，经过范围/幅度校验后仍需手动点「应用全部建议」；实车模式还要先架空并勾选安全确认，且会再次弹窗列出每个参数的当前值 → 建议值。请求前必须先在参数页「读取全部」，否则会拒绝请求。
- **评分权重**：阶跃评分可在车型 YAML 的 `speed_lab.score_weights` 里覆盖（键：`rmse_pct`、`steady_pct`、`overshoot_pct`、`rise_s`、`settling_s`、`crossings`）。

### 无限烧录路线图

v1.8.0 已接入真实无线烧录：固件烧录页通过内置 stm32flash 与 HC-05 蓝牙串口直接烧录 STM32 固件（自动断开车辆连接、实时日志、失败诊断）。使用前将车辆 BOOT0 跳线帽置于 1 并断电重启，烧录完成后拨回 0。

已支持芯片系列（按验证等级）：**STM32F1**（实车实测：F103 + HC-05 循迹车）、**STM32F4**（协议级支持，同一 AN3155 串口 bootloader，烧录页可切换芯片系列；F4 bootloader 以 USART1 PA9/PA10 为主接口、采用扇区擦除，耗时更长，个别型号高波特率握手受限时可降为 9600）、**TI MSPM0G3507**（软件已实现：内置 TI ROM BSL 驱动，按 SLAU887 走 9600-8N1、UART0 PA10/PA11，已通过协议仿真器的全流程测试，**未在实车验证**；蓝牙模块需配置为 9600-8N1（与 STM32 车不同），固件 ≤128KB，MSPM0G3519 为后续目标）。其他 STM32 系列理论上可按同一后端扩展，欢迎提交车型档案与实测反馈。

后续无限烧录将通过可替换后端扩展，并保留每次烧录前校验、写后验证、可取消、可审计日志和失败即停等约束。启用真实烧录前仍需针对具体芯片、探针、供电与恢复流程单独验证。

## 开发与构建

```powershell
# 在一次性目录中运行测试，结束后清理临时数据
.\CAR_LAB\.venv\Scripts\python.exe -B tools\run_tests.py -v
.\CAR_LAB\.venv\Scripts\ruff.exe check . --no-cache

# 生成 release\DiCAR-LAB-v1.17.0-Windows-x64.zip
.\build_portable_windows.bat

# 生成 release\DiCAR-LAB-v1.17.0-Windows-x64-onefile.exe（单文件版）
.\build_onefile_windows.ps1
```

测试入口隔离 Qt 设置、数据库、日志及编译输出。安装 GCC 后可执行 STM32 和 CAN 桥的 C 主机测试。设置 `DICAR_PACKAGE_TEST=1` 可在 Windows 上额外验证 PyInstaller 便携版，测试结束即清理打包目录。

GitHub Actions 会在 pull request 与 main 分支更新时执行测试和 Windows 构建。推送 `v*` 标签时会把便携 ZIP、单文件 exe 与各自的 `SHA256SUMS` 校验文件发布到 GitHub Releases。

## 🤝 贡献

欢迎 Issue 与 Pull Request。新增车型（v1.6.1 插件化后）只需在 `vehicles/` 下加一个目录即可；新增控制环可用「自定义环 + 专家模式」直接映射 MCU 字段。

## 📄 许可证

本项目采用 [MIT License](LICENSE) 开源，版权归 tluda. 所有。你可以自由使用、修改、分发与商用，仅需保留版权与许可声明。项目包含的第三方组件（IKUN CAR LAB 原始代码、stm32flash 工具）及其许可证见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
