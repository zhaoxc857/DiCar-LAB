# CAN 接入指南（v1.16.0 实验功能）

当前已包含桌面端、可移植 C 桥和主机测试。板级 CAN 驱动、收发器与 USB-CAN 适配器仍需实物联调。此协议仅适用于已部署匹配桥的智能车。

## 目标

让带 CAN 总线的智能车（竞赛常见）也能用 DiCAR LAB 调参/看遥测，复用现有
TEL/SET/GET/CMD/ACK JSON 协议与全部上层页面。

## 方案：PC 侧 slcan 适配器 + MCU 侧 CAN↔串口桥

- PC 端通过 USB-CAN 适配器（Lawicel CAN-USB 及兼容，SLCAN ASCII 协议）收发 CAN 帧。
  `core/slcan.py` 负责帧 ⇄ ASCII 行的编解码，复用 pyserial 打开适配器串口。
- 桌面选择 CAN 和串口，分别设置适配器串口波特率和 CAN 总线速率。可选 125、250、500 或 1000 kbit/s。程序依次发送 `C`、`Sx`、`O` 并等待确认。握手限时 2 秒。串口打开不代表总线已经就绪。
- 车型 YAML 可使用 `transport: {type: can, port: COM3, baudrate: 115200, bitrate: 500000}`。标准数据帧 ID 固定为上位机发 `0x620`、车端回复 `0x621`。每条总线仅接一台采用此地址的车。
- MCU 端将 [可移植桥](../firmware/can_bridge/dctp_can.h) 接到板级驱动。对标准数据帧调用 `dctp_can_feed`，传入零初始化的持久状态和毫秒时钟。返回正数时把 `rx.line` 的对应字节数交给 JSON Lines 解析器。发送端调用 `dctp_can_send`，回调须复制每帧的数据并保序发送。此模块不提供芯片引脚初始化或电机控制。

## JSON over CAN 分帧规范

CAN 经典帧数据场最多 8 字节，JSON 行必须分帧：

- 字节 0（控制字节）：高 4 位 = 会话序号 seq（0~15 循环），低 4 位 = 分片索引 fragment。
- 首帧 fragment=0、DLC=3，字节 1 到 2 为消息总字节数，小端，包含末尾唯一的 LF。每条消息最多 1024 字节。
- 数据帧 fragment=1 至 15，每帧带 7 字节，最后一帧按实际长度发送。每满 105 字节如有剩余，先发 fragment=0、DLC=5 的续传头。字节 1 到 2 重复总长，字节 3 到 4 为本次块起始偏移量，小端。随后 fragment 从 1 重新计数，seq 保持不变。
- 新首帧取代未完整的旧消息。失序、长度或偏移不匹配、总耗时超过 500 ms 时丢弃本条。扩展帧、远程帧和无关 ID 忽略。

## 验证

仓库根目录执行 `python -B tools/run_tests.py -p test_can_transport.py`。模拟适配器覆盖异步打开、拒绝、超时、参数回读和遥测。安装 GCC 后还会编译 C 桥，与 Python 编解码交叉核对 7、105、106、324 和 1024 字节的消息及丢片恢复。

## 硬件阶段待办

- [ ] 接入目标 MCU 的板级驱动，核对过滤器、缓冲区和收发节拍
- [x] CAN 桥模拟器、TransportManager CAN 后端与契约测试
- [ ] USB-CAN 适配器实测（建议 Lawicel CAN-USB 或兼容 SLCAN 固件）
