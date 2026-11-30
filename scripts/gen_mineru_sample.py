"""生成一份带标题/列表/表格的多页测试 PDF，用于 MinerU 解析性能与质量对照。

不引入项目依赖：直接用 .mineru-env 里已有的 reportlab（MinerU 的传递依赖）。

注意：reportlab 默认 Helvetica **不含中文字形**，不显式注册中文字体时
中文会被渲染成方块（■），OCR 出来自然全是方块——第一版就踩了这个坑。
这里显式注册 Windows 自带字体，保证 PDF 里是真字形。
"""
import os

from reportlab.lib import colors
from reportlab.lib.fonts import addMapping
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (PageBreak, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

OUT = "docs/assets/mineru-sample.pdf"

# 优先用系统 TTF（微软雅黑），失败退回 reportlab 内置的 CID 字体 STSong-Light。
FONT = "MSYH"
try:
    pdfmetrics.registerFont(TTFont(FONT, r"C:\Windows\Fonts\msyh.ttc", subfontIndex=0))
except Exception:
    FONT = "STSong-Light"
    pdfmetrics.registerFont(UnicodeCIDFont(FONT))
addMapping(FONT, 0, 0, FONT)
addMapping(FONT, 0, 1, FONT)
addMapping(FONT, 1, 0, FONT)
addMapping(FONT, 1, 1, FONT)

styles = getSampleStyleSheet()
h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontName=FONT, fontSize=18, spaceAfter=10)
h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontName=FONT, fontSize=13, spaceAfter=6)
body = ParagraphStyle("body", parent=styles["BodyText"], fontName=FONT, fontSize=10, leading=15)

doc = SimpleDocTemplate(OUT, pagesize=A4,
                        leftMargin=20 * mm, rightMargin=20 * mm,
                        topMargin=20 * mm, bottomMargin=20 * mm)

story = []

# 第一页：标题 + 段落 + 编号列表
story.append(Paragraph("KX-2400 工业网关技术规范（Rev.B）", h1))
story.append(Paragraph(
    "本规范适用于 KX-2400 系列工业网关的选型、部署与验收。"
    "所有参数以本文件为准；与旧版 Rev.A 冲突时，以本版为准。", body))
story.append(Spacer(1, 8))

story.append(Paragraph("1. 环境要求", h2))
for line in [
    "工作温度：-20 ℃ 至 55 ℃，超出范围需加装温控机柜。",
    "存储湿度：5% 至 95%，无凝露。",
    "防护等级：IP54，可用于室内车间环境，不可长期室外裸露。",
    "海拔：不超过 2000 m，超过后需按每 100 m 降额 1% 使用。",
]:
    story.append(Paragraph(f"• {line}", body))

story.append(Spacer(1, 10))
story.append(Paragraph("2. 电气参数", h2))
story.append(Paragraph(
    "额定功率 850 W，输入 220 VAC 50/60 Hz。浪涌电流不超过 12 A，"
    "建议前端配置 C16 断路器。", body))

story.append(PageBreak())

# 第二页：表格
story.append(Paragraph("3. 接口定义", h2))
story.append(Paragraph(
    "下表列出全部对外接口。未列出的引脚保留，不得接线。", body))
story.append(Spacer(1, 8))

data = [
    ["编号", "接口", "类型", "速率", "说明"],
    ["J1", "电源输入", "端子", "—", "220 VAC，L/N/PE"],
    ["J2", "以太网上行", "RJ45", "10/100/1000", "接厂区交换机"],
    ["J3", "RS-485 A", "端子", "9600–115200", "Modbus RTU 主站"],
    ["J4", "RS-485 B", "端子", "9600–115200", "Modbus RTU 从站"],
    ["J5", "数字量输入", "端子", "—", "8 路干接点，隔离"],
    ["J6", "数字量输出", "端子", "—", "4 路继电器，2 A"],
    ["J7", "调试串口", "MicroUSB", "115200", "仅维护使用"],
]
table = Table(data, colWidths=[18 * mm, 32 * mm, 24 * mm, 30 * mm, 46 * mm])
table.setStyle(TableStyle([
    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF7")),
    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9AA7B8")),
    ("FONTNAME", (0, 0), (-1, -1), FONT),
    ("FONTSIZE", (0, 0), (-1, -1), 8.5),
    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ("ALIGN", (3, 0), (3, -1), "CENTER"),
]))
story.append(table)

story.append(PageBreak())

# 第三页：公式 + 长段落
story.append(Paragraph("4. 散热计算", h2))
story.append(Paragraph(
    "机柜内温升按下列经验公式估算，其中 P 为总功耗（W），A 为有效散热面积（m²）：", body))
story.append(Spacer(1, 6))
story.append(Paragraph("ΔT = P / (h × A)，其中 h 取 5.5 W/(m²·K)。", body))
story.append(Spacer(1, 10))
story.append(Paragraph(
    "以本机 850 W、机柜有效面积 2.4 m² 计算，温升约为 64 K，"
    "已超过多数元器件的降额区间，因此必须配置强制风冷或空调机柜。", body))
story.append(Spacer(1, 10))
story.append(Paragraph("5. 验收清单", h2))
for line in [
    "外观无变形、铭牌与订货型号一致。",
    "上电后 PWR 灯常亮，RUN 灯 1 Hz 闪烁。",
    "J2 口能获取 IP，且能 ping 通网关管理地址。",
    "连续运行 72 小时无重启、无丢包。",
]:
    story.append(Paragraph(f"• {line}", body))

doc.build(story)
print(f"written: {OUT} (font={FONT})")
