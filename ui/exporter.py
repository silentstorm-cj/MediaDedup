"""批量处理辅助：重复清单导出（Excel / TXT）。

Excel 依赖 openpyxl；若未安装则自动降级仅支持 TXT 导出。
"""

import os

from core.scanner import format_size
from core.deduplicator import LABELS


def export_txt(result, filepath: str):
    """导出重复清单为 TXT。"""
    lines = []
    lines.append("=" * 60)
    lines.append("本地媒体查重 —— 重复清单")
    lines.append("=" * 60)
    lines.append(f"媒体文件总数：{result.total_media}")
    lines.append(f"完全重复文件数：{result.exact_dup_count}")
    lines.append(f"相似视频数：{result.similar_video_count}"
                 f"（其中「含相同片段」分组 {result.segment_group_count} 个）")
    if getattr(result, "image_similar_count", 0):
        lines.append(f"相似图片数（不可删，仅提示）：{result.image_similar_count}")
    if getattr(result, "failed_items", 0):
        lines.append(f"无法读取/解码而跳过的文件：{result.failed_items}")
    lines.append(f"可释放磁盘空间：{format_size(result.wasted_bytes)}"
                 f"（仅统计互为副本的分组）")
    lines.append("")

    for gi, g in enumerate(result.groups, 1):
        lines.append("-" * 60)
        lines.append(f"分组 {gi}  [{g.label}]  共 {len(g.files)} 个文件")
        if g.detail:
            lines.append(f"  说明：{g.detail}"
                         + ("" if g.deletable else "（片段关系，非副本，勿删）"))
        for i, f in enumerate(g.files, 1):
            lines.append(f"  [{i}] {f.path}")
            lines.append(f"      大小：{f.size_str}  修改：{f.mtime_str}  MD5：{f.md5}")
        lines.append("")

    with open(filepath, "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines))


def export_excel(result, filepath: str):
    """导出重复清单为 Excel（.xlsx）。需要 openpyxl。"""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "重复清单"

    # 汇总区
    ws.append(["媒体文件总数", result.total_media])
    ws.append(["完全重复文件数", result.exact_dup_count])
    ws.append(["相似视频数", result.similar_video_count])
    if getattr(result, "image_similar_count", 0):
        ws.append(["相似图片数（不可删，仅提示）", result.image_similar_count])
    if getattr(result, "failed_items", 0):
        ws.append(["无法读取/解码而跳过", result.failed_items])
    ws.append(["含相同片段分组数", result.segment_group_count])
    ws.append(["可释放磁盘空间", format_size(result.wasted_bytes)])
    ws.append([])

    # 表头
    header = ["分组编号", "重复类型", "组内序号", "文件路径",
              "文件大小", "修改时间", "MD5", "说明"]
    ws.append(header)
    header_row = ws.max_row
    bold = Font(bold=True)
    fill = PatternFill("solid", fgColor="D9E1F2")
    for col in range(1, len(header) + 1):
        c = ws.cell(row=header_row, column=col)
        c.font = bold
        c.fill = fill

    for gi, g in enumerate(result.groups, 1):
        note = g.detail if g.detail else ""
        if note and not g.deletable:
            note += "（片段关系，非副本）"
        for i, f in enumerate(g.files, 1):
            ws.append([gi, g.label, i, f.path, f.size_str, f.mtime_str,
                       f.md5, note])

    # 列宽自适应（简单估算）
    widths = [10, 18, 8, 60, 12, 20, 34, 34]
    for idx, w in enumerate(widths, 1):
        ws.column_dimensions[chr(64 + idx)].width = w

    wb.save(filepath)
