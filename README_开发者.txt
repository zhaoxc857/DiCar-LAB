DiCAR LAB · 开发者速查卡
（完整开发/贡献说明见 README.md 与 CONTRIBUTING.md）

发布结构：
  CAR_LAB\                    软件本体（入口 CAR_LAB\main.py）
  DiCAR_Launcher.py            开发者备用启动器（小白路径是打包 exe，见 build_portable_windows.ps1 / release）
  build_portable_windows.bat  Windows 便携版打包脚本
  dicar_lab.spec              PyInstaller 一目录配置
  logs\                       启动/错误日志

从源码运行（开发）：
  cd CAR_LAB
  python -m venv .venv
  .venv\Scripts\activate          （macOS/Linux: source .venv/bin/activate）
  pip install -r requirements.txt
  python main.py

运行测试：
  CAR_LAB\.venv\Scripts\python.exe -B tools\run_tests.py -v
  此命令隔离测试数据，退出时清理本轮临时文件。GCC 可用时自动验证参考固件和 CAN 桥。

Windows 打包桌面版：
  双击 build_portable_windows.bat
  生成 release\DiCAR-LAB-v1.17.0-Windows-x64.zip 与 SHA256SUMS-v1.17.0.txt

发布给普通用户时只需：
  发布 ZIP 与 SHA256SUMS.txt；用户解压后运行 DiCAR LAB.exe。

新增车型 / 提交贡献：
  见 CONTRIBUTING.md（vehicles\<name>\config.yaml，加一个文件夹即一个车型）。

固件烧录现状（v1.14.0）：
  工具页「固件烧录」已支持 STM32F1/F4 经内置 stm32flash 的真实无线烧录；
  TI MSPM0G3507 走内置 TI ROM BSL 驱动，但尚未实车验证——烧录前会弹
  出目标确认（车型/芯片/端口/固件摘要），且只接受非空 .bin。
  连续烧录、按芯片/探针可替换后端仍在规划中，开放前需补齐目标校验、
  写后验证、取消与失败恢复的完整测试。
