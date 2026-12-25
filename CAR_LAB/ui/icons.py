"""Small stroke icons rendered at device-independent sizes, without a font pack."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_PATHS = {
    "总览": "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
    "示波器": "M2 12h4l3-9 5 18 3-9h5",
    "Speed Lab": "M3 18a10 10 0 1 1 18 0 M5 18h14 M12 14l5-6 M5 10l1.8 1 M12 5v2 M17 14h2",
    "Heading Lab": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M16.5 7.5l-3 6-6 3 3-6z",
    "自定义环": "M4 9a8 8 0 0 1 14-2l2 3 M20 5v5h-5 M20 15a8 8 0 0 1-14 2l-2-3 M4 19v-5h5",
    "复盘回放": "M3 12a9 9 0 1 0 3-6.7L3 8 M3 3v5h5 M12 7v5l3 2",
    "仿真闯关": "M7 3h10v6a5 5 0 0 1-10 0z M7 5H3v2q0 5 5 5 M17 5h4v2q0 5-5 5 M12 14v6 M8 21h8",
    "赛道分享": "M9 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M21 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M21 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M9 11l6-4 M9 13l6 4",
    "AI 调参": "M10 4q1 8 8 9-7 1-8 9-1-8-8-9 7-1 8-9z M18 2v6 M15 5h6",
    "电源监控": "M2 7h17v11H2z M22 11v3 M11 9l-3 4h5l-3 3",
    "单电机实验": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M8 15V9l4 4 4-4v6",
    "底盘调试": "M4 3h4v6H4z M16 3h4v6h-4z M4 15h4v6H4z M16 15h4v6h-4z M8 6h8 M8 18h8 M12 6v12",
    "麦轮运动": "M12 2v20 M2 12h20 M9 5l3-3 3 3 M9 19l3 3 3-3 M5 9l-3 3 3 3 M19 9l3 3-3 3",
    "下线检查": "M8 5H5v16h14V5h-3 M8 3h8v4H8z M8 13l3 3 5-5",
    "全部参数": "M3 6h5 M12 6h9 M3 12h11 M18 12h3 M3 18h4 M11 18h10 M8 4h4v4H8z M14 10h4v4h-4z M7 16h4v4H7z",
    "参数方案": "M3 5h7l2 3h9v12H3z M3 11h18",
    "赛道工程": "M5 20V3 M5 4c7-5 8 5 16 0v10c-8 5-9-5-16 0",
    "实验档案": "M3 4h18v5H3z M5 9v11h14V9 M10 13h4",
    "系统诊断": "M12 2l8 3v7q0 6-8 10-8-4-8-10V5z M8 12l3 3 5-6",
    "协议监视器": "M3 4h18v16H3z M7 9l3 3-3 3 M13 15h4",
    "MSP 适配": "M6 6h12v12H6z M9 3v3 M15 3v3 M9 18v3 M15 18v3 M3 9h3 M3 15h3 M18 9h3 M18 15h3 M10 10h4v4h-4z",
    "固件烧录": "M13 2L4 14h7l-1 8 10-13h-8z",
    "搜索": "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0 M15 15l6 6",
    "急停": "M8 2h8l6 6v8l-6 6H8l-6-6V8z M9 9h6v6H9z",
    "连接": "M8 3v5 M16 3v5 M5 8h14v3a7 7 0 0 1-14 0z M12 18v4",
    "引导": "M3 4q6-2 9 1 3-3 9-1v15q-6-2-9 1-3-3-9-1z M12 5v15",
    "外观": "M3 12a9 9 0 1 1 18 0q0 3-4 3h-3q-2 0-1 3 1 3-2 3a9 9 0 0 1-8-9z M7 11h.4 M10 7h.4 M15 7h.4 M17 11h.4",
    "信号": "M4 20v-3 M9 20v-7 M14 20V9 M19 20V4",
    "转速": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M12 3v6 M4 17l5-3 M20 17l-5-3",
    "航向": "M12 3l8 18-8-4-8 4z",
    "转向": "M3 15h14a4 4 0 0 0 0-8h-3 M8 10l-5 5 5 5",
    "展开": "M6 9l6 6 6-6",
    "收起": "M9 6l6 6-6 6",
}


def icon(name: str, color: str, size: int = 18) -> QIcon:
    if name == "DiCAR":
        art = ('<path fill="#508aff" d="M6 3h9a9 9 0 0 1 0 18H1l2-5h12a4 4 0 0 0 0-8H4z"/>'
               '<path fill="#70e3ed" d="M4 10h10l-2 4H2z"/>')
    else:
        art = (f'<path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.8" '
               'stroke-linecap="round" stroke-linejoin="round"/>')
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{art}</svg>'
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        QSvgRenderer(svg.encode()).render(painter)
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)
