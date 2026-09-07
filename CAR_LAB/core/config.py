from pathlib import Path
import yaml

from core.paths import resource_root

VEHICLES = resource_root() / "vehicles"


def _vehicle_order(path):
    try:
        with Path(path).open("r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}
        return (int(cfg.get("vehicle", {}).get("order", 999)), str(cfg.get("vehicle", {}).get("display_name", path.stem)))
    except Exception:
        return (999, Path(path).stem)


def list_vehicle_files():
    """列出所有车型配置。

    同时支持两种布局，方便车型插件化：
    - 旧：``vehicles/<name>.yaml``（扁平文件，保持向后兼容）
    - 新：``vehicles/<name>/config.yaml``（每个车型一个文件夹，别人只需加一个目录）
    """
    flat = list(VEHICLES.glob("*.yaml"))
    plugins = list(VEHICLES.glob("*/config.yaml"))
    return sorted(flat + plugins, key=_vehicle_order)


def load_vehicle_config(path=None):
    if path is None:
        files = list_vehicle_files()
        if not files:
            raise FileNotFoundError("vehicles 目录中没有 YAML 车型配置")
        path = files[0]
    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    cfg["_path"] = str(path)
    return cfg


def validate_vehicle_config(cfg):
    issues = []
    params = cfg.get("parameters", []) or []
    defined = {}

    # -- P2-4：结构类型与安全关键枚举（fail-closed 基础） -------------
    # 结构损坏的配置会让页面在 item.get / obj["key"] 处直接崩溃，必须在
    # 运行前拦下；枚举类字段（芯片族/连接类型）决定了烧录与运动语义。
    if params and (not isinstance(params, list) or
                   not all(isinstance(x, dict) for x in params)):
        issues.append({"severity": "error", "message": "parameters 必须是对象列表"})
        params = []  # 结构错误后基于干净集合继续，避免下游二次崩溃
    for section in ("controls", "telemetry"):
        value = cfg.get(section)
        if value is not None and (not isinstance(value, list) or
                                  not all(isinstance(x, dict) for x in value)):
            issues.append({"severity": "error",
                           "message": f"{section} 必须是对象列表"})
    for section, field in (("chassis_debug", "motors"), ("chassis_motion", "axes")):
        node = cfg.get(section)
        if node is not None and not isinstance(node, dict):
            issues.append({"severity": "error", "message": f"{section} 必须是对象"})
            continue
        value = (node or {}).get(field)
        if value is not None and (not isinstance(value, list) or
                                  not all(isinstance(x, dict) for x in value)):
            issues.append({"severity": "error",
                           "message": f"{section}.{field} 必须是对象列表"})
    vehicle_id = str((cfg.get("vehicle") or {}).get("id", "")).strip()
    if not vehicle_id:
        issues.append({"severity": "error", "message": "vehicle.id 缺失或为空"})
    family = str((cfg.get("flash") or {}).get("family", "")).strip()
    if family and family not in ("STM32F1", "STM32F4", "MSPM0G3507"):
        issues.append({"severity": "error",
                       "message": f"flash.family 未知芯片族：{family}"})
    transport_type = str((cfg.get("transport") or {}).get("type", "")).strip().lower()
    if transport_type and transport_type not in (
        "sim", "serial", "bluetooth_serial", "ble", "tcp"
    ):
        issues.append({"severity": "error",
                       "message": f"transport.type 未知连接类型：{transport_type}"})

    for i, item in enumerate(params):
        key = str(item.get("key", "")).strip()
        if not key:
            issues.append({"severity":"error","message":f"parameters[{i}] 缺少 key"})
            continue
        if key in defined:
            issues.append({"severity":"error","message":f"参数 key 重复：{key}"})
        defined[key] = item
        default = item.get("default")
        if default is not None and not isinstance(default, (int, float)):
            issues.append({"severity": "error",
                           "message": f"参数 {key} 的 default 必须是数值"})

    refs = []
    speed = cfg.get("speed_lab", {}) or {}
    refs.extend(("Speed Lab", str(v)) for v in (speed.get("params", {}) or {}).values())
    heading = cfg.get("heading_lab", {}) or {}
    for group in ("outer_params","inner_params"):
        refs.extend((f"Heading Lab/{group}", str(v)) for v in (heading.get(group,{}) or {}).values())
    custom = cfg.get("custom_loop", {}) or {}
    for k in ("kp_key","ki_key","kd_key"):
        if custom.get(k):
            refs.append(("Custom Loop", str(custom[k])))
    motion = cfg.get("chassis_motion", {}) or {}
    motion_axes = motion.get("axes") if isinstance(motion, dict) else None
    if isinstance(motion_axes, list):
        for axis in motion_axes:
            if not isinstance(axis, dict):
                continue
            name = str(axis.get("label", axis.get("key", "轴")))
            refs.extend((f"底盘运动/{name}", str(v)) for v in (axis.get("params", {}) or {}).values())

    for where, key in refs:
        if key not in defined:
            issues.append({"severity":"warning","message":f"{where} 引用了未定义参数：{key}"})

    telemetry = {str(x.get("key","")).strip() for x in (cfg.get("telemetry",[]) or []) if x.get("key")}
    for key in sorted(set(defined) & telemetry):
        issues.append({"severity":"error","message":f"参数 key 与遥测 key 冲突：{key}"})

    controls = {str(x.get("key","")).strip() for x in (cfg.get("controls",[]) or []) if x.get("key")}
    for key in sorted(set(defined) & controls):
        issues.append({"severity":"warning","message":f"参数 key 与控制 key 重名：{key}"})

    command_keys = {
        str(speed.get("target_command_key","")).strip(),
        str(heading.get("target_command_key","")).strip(),
    }
    command_keys.discard("")
    for key in sorted(set(defined) & command_keys):
        issues.append({"severity":"warning","message":f"参数 key 与环目标 CMD key 重名：{key}"})

    debug_node = cfg.get("chassis_debug")
    debug_motors = (debug_node or {}).get("motors") if isinstance(debug_node, dict) else []
    if isinstance(debug_motors, list):
        for motor in debug_motors:
            if not isinstance(motor, dict):
                continue
            prefix = str(motor.get("pid_prefix", "")).strip()
            if prefix:
                for suffix in ("kp", "ki", "kd"):
                    key = f"{prefix}_{suffix}"
                    if key not in defined:
                        issues.append({"severity": "info", "message": f"电机 PID 参数未定义：{key}"})
    return issues
