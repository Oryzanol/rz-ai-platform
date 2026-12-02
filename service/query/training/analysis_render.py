"""Training report with a wide history table and clickable PDF navigation."""
from datetime import datetime, timedelta
from html import escape
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A3, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import BaseDocTemplate, Frame, LongTable, NextPageTemplate, PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.platypus.tableofcontents import TableOfContents

from .analysis import analyze
from .summary import reporting_week

BLUE = colors.HexColor('#134b70')
TINT = colors.HexColor('#e9f3fa')
LINE = colors.HexColor('#d9e7f0')
MUTED = colors.HexColor('#71859a')


class TrainingDocument(BaseDocTemplate):
    def beforeDocument(self):
        self.navigation = []
        self.canv.showOutline()

    def afterFlowable(self, flowable):
        key = getattr(flowable, '_training_anchor', None)
        if key:
            title = flowable.getPlainText()
            level = getattr(flowable, '_training_level', 0)
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(title, key, level=level, closed=False)
            self.notify('TOCEntry', (level, title, self.page, key))
            self.navigation.append({'title': title, 'page': self.page, 'anchor': key, 'level': level})


def render_pdf(snapshot, target: Path, font: str, scope: str):
    snapshot = reporting_week(snapshot)
    a = analyze(snapshot)
    o = a['overview']
    first, retake = a['by_type']
    if 'RzTraining' not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont('RzTraining', font))
    body = ParagraphStyle('Body', fontName='RzTraining', fontSize=9, leading=15,
                          wordWrap='CJK', spaceAfter=8, textColor=colors.HexColor('#22303f'))
    small = ParagraphStyle('Small', parent=body, fontSize=8, leading=12, spaceAfter=0)
    heading = ParagraphStyle('Heading', parent=body, fontSize=14, leading=22,
                             textColor=BLUE, spaceAfter=12, spaceBefore=8)
    subheading = ParagraphStyle('Subheading', parent=heading, fontSize=11, leading=18, spaceBefore=14)
    title = ParagraphStyle('Title', parent=heading, fontSize=21, leading=30, spaceBefore=18, spaceAfter=14)
    meta = ParagraphStyle('Meta', parent=body, fontSize=8, leading=14, textColor=MUTED)
    toc_style = ParagraphStyle('Toc', parent=body, fontSize=10, leading=20, textColor=BLUE, spaceBefore=4)
    toc_sub = ParagraphStyle('TocSub', parent=toc_style, leftIndent=14, fontSize=9, leading=17)

    def p(text, style=body):
        return Paragraph(escape(str(text if text is not None else '未提供')).replace('\n', '<br/>'), style)

    def pct(value):
        return f'{value:.2%}' if value is not None else '—'

    def section(text, anchor, *, level=0):
        flow = p(text, heading if level == 0 else subheading)
        flow._training_anchor = anchor
        flow._training_level = level
        return flow

    def table(headers, rows, widths):
        if not rows:
            return p('本期无对应记录。')
        t = LongTable([[p(h, small) for h in headers]] + [[p(c, small) for c in row] for row in rows],
                      colWidths=widths, repeatRows=1, hAlign='LEFT')
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), TINT), ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 5), ('RIGHTPADDING', (0, 0), (-1, -1), 5),
            ('TOPPADDING', (0, 0), (-1, -1), 7), ('BOTTOMPADDING', (0, 0), (-1, -1), 7),
            ('LINEBELOW', (0, 0), (-1, 0), .6, colors.HexColor('#7ba7cf')),
            ('LINEBELOW', (0, 1), (-1, -1), .25, LINE),
        ]))
        return t

    end_date = datetime.fromisoformat(snapshot['end_exclusive']).date() - timedelta(days=1)
    period = f"{snapshot['start'][:10]} ~ {end_date}"
    captured = snapshot['snapshot_at'][:16].replace('T', ' ')
    toc = TableOfContents()
    toc.levelStyles = [toc_style, toc_sub]
    toc.dotsMinLevel = 0
    story = [p('培训数据分析周报', title), p(scope, heading),
             p(f'{captured}　报告周期：{period}　培训活动：{o["activities"]} 项', meta),
             Spacer(1, 18), p('目录', heading), toc, PageBreak(),
             section('1. 培训发布概览', 'training-1')]

    if snapshot.get('no_plan_departments'):
        story.append(p('没有培训计划：' + '、'.join(snapshot['no_plan_departments']) + '。'))
    if snapshot.get('park_overview'):
        story.append(table(['园区', '培训活动数', '参训人次', '合格人次', '未合格人次', '合格率'],
                           [[r['park'], r['activities'], r['person_records'], r['learning_complete'], r['learning_incomplete'], pct(r['learning_complete']/r['person_records']) if r['person_records'] else '—'] for r in snapshot['park_overview']],
                           [85, 85, 85, 85, 85, 85]))
    cards = []
    for label, value in [('培训活动总数', o['activities']), ('首考培训活动', first['activities']),
                         ('补考培训活动', retake['activities']), ('培训合格率', pct(o['pass_rate']))]:
        cards.append(Paragraph(f'<font color="#71859a" size="8">{escape(label)}</font><br/>'
                               f'<font color="#134b70" size="18">{escape(str(value))}</font>',
                               ParagraphStyle('Card', parent=body, leading=25, alignment=1)))
    card_table = Table([cards], colWidths=[127.5]*4)
    card_table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), TINT),
                                   ('TOPPADDING', (0, 0), (-1, -1), 12), ('BOTTOMPADDING', (0, 0), (-1, -1), 12)]))
    story += [card_table, Spacer(1, 16),
              p(f"本期培训活动 {o['activities']} 项，应参训 {o['total']} 人次，已合格 {o['passed']} 人次，不合格 {o['pending']} 人次，培训合格率 {pct(o['pass_rate'])}。"),
              p(f"参训人数为 {o['people']} 人。同一人参加多项培训时，参训人数只计一次，参训人次按每项培训分别累计。"),
              table(['培训类型', '培训活动数', '参训人次', '合格人次', '不合格人次', '合格率'],
                    [[x['type'], x['activities'], x['total'], x['passed'], x['pending'], pct(x['pass_rate'])] for x in a['by_type']],
                    [80, 80, 90, 85, 90, 85]),
              p('创建人分布', subheading),
              table(['创建人', '培训活动数'], [[x['name'], x['activities']] for x in a['creators']], [255, 255]),
              PageBreak(), section('2. 培训合格与到期情况', 'training-2'),
              p('时间状态按取数时的开始、结束时间判定；全员合格按该项培训全部人员考试合格状态判定。'),
              table(['时间状态', '培训活动数', '参训人次', '合格人次', '不合格人次', '合格率'],
                    [[x['phase'], x['activities'], x['total'], x['passed'], x['pending'], pct(x['pass_rate'])]
                     for x in a['by_phase'] if x['phase'] in ('已到期', '进行中')], [80, 80, 90, 85, 90, 85])]
    for kind, anchor in [('首考', 'training-first'), ('补考', 'training-retake')]:
        story.append(section(f'{kind}培训清单', anchor, level=1))
        rows = [x for x in a['activities'] if x['type'] == kind]
        detail_rows = [[x['name'], x['start'], x['end'], x['total'], x['passed'], x['pending'], pct(x['pass_rate'])] for x in rows]
        story.append(table(['培训名称', '开始时间', '结束时间', '参训人次', '合格人次', '不合格人次', '合格率'],
                           detail_rows or [[f'本期无{kind}培训活动', '—', '—', '—', '—', '—', '—']],
                           [180, 75, 75, 45, 45, 45, 45]))

    story += [NextPageTemplate('portrait'), PageBreak(), section('3. 不合格人员清单', 'training-3'),
              p(f"本期不合格 {o['pending']} 人次，涉及 {o['pending_people']} 人，其中未观看 {o['unwatched']} 人次。"),
              p('未观看名单依据接口无学习记录判定。不合格人员列示已有观看记录但培训考试状态尚未合格的人员；两列不重复。已有观看记录不等同于已完成视频或已参加考试。'),
              table(['部门', '培训名称', '创建人', '开始时间', '结束时间', '未观看名单', '不合格人员'],
                    [[x['dept'], x['activity'], x['creator'], x['start'], x['end'],
                      '、'.join(x['unwatched']) or '—', '、'.join(x['unqualified']) or '—'] for x in a['exception_rows']],
                    [70, 135, 45, 65, 65, 65, 65])]

    history = a.get('retake_history')
    from .retake_history import tracking_table, unresolved_history
    tracking = tracking_table(unresolved_history(history or {}))
    # Keep four retake groups per horizontal panel rather than shrinking the text.
    base_widths = [82, 170, 50, 76, 76, 100, 108]
    round_widths = [110, 76, 76]
    page_width = max(landscape(A3)[0], 84 + sum(base_widths) + min(4, len(tracking['rounds'])) * sum(round_widths))
    history_size = (page_width, landscape(A3)[1]) if tracking['rows'] else A4
    story += [NextPageTemplate('history'), PageBreak(), section('4. 培训遗留问题汇总', 'training-4')]
    unavailable = sum(r.get('history_unavailable', False) for r in (history or {}).get('records', []))
    if unavailable:
        story.append(p(f'有 {unavailable} 项历史培训缺少课程，无法确认相关人员连续三次未通过，需核对。', meta))
    if history is None:
        story.append(p('补考历史尚未采集。'))
    elif not tracking['rows']:
        story.append(p('本期无截至本次补考连续三次未通过的培训遗留问题。'))
    else:
        story.append(p(f"名单状态截至 {history['snapshot_at'][:16].replace('T', ' ')}。", meta))
        numbers = tracking['rounds']
        for offset in range(0, len(numbers), 4):
            panel = numbers[offset:offset+4]
            if offset:
                story += [PageBreak(), p('培训遗留问题汇总（续表）', heading)]
            base_headers = ['部门', '培训名称', '创建人', '开始时间', '结束时间', '未观看名单', '不合格人员']
            top, lower = list(base_headers), [''] * 7
            spans = [('SPAN', (i, 0), (i, 1)) for i in range(7)]
            for number in panel:
                numeral = {1:'一', 2:'二', 3:'三', 4:'四', 5:'五', 6:'六', 7:'七', 8:'八', 9:'九', 10:'十'}.get(number, str(number))
                col = len(top)
                top += [f'第{numeral}次补考', '', '']
                lower += ['不合格人员', '开始时间', '结束时间']
                spans.append(('SPAN', (col, 0), (col+2, 0)))
            rows = []
            for row in tracking['rows']:
                values = [row[k] for k in ('department', 'training', 'creator', 'start', 'end', 'unwatched', 'unqualified')]
                for number in panel:
                    attempt = row['retakes'].get(number, {})
                    values += [attempt.get(k, '—') for k in ('unqualified', 'start', 'end')]
                rows.append(values)
            widths = base_widths + round_widths * len(panel)
            widths[1] += page_width - 84 - sum(widths)
            t = LongTable([[p(c, small) for c in row] for row in [top, lower] + rows],
                          colWidths=widths, repeatRows=2, hAlign='LEFT')
            t.setStyle(TableStyle(spans + [
                ('BACKGROUND', (0, 0), (-1, 1), colors.HexColor('#91abd8')),
                ('GRID', (0, 0), (-1, -1), .4, colors.HexColor('#6f86aa')),
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('VALIGN', (0, 0), (-1, 1), 'MIDDLE'),
                ('ALIGN', (0, 0), (-1, 1), 'CENTER'),
                ('LEFTPADDING', (0, 0), (-1, -1), 6), ('RIGHTPADDING', (0, 0), (-1, -1), 6),
                ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                ('ROWBACKGROUNDS', (0, 2), (-1, -1), [colors.white, TINT]),
            ]))
            story.append(t)

    story += [NextPageTemplate('portrait'),              PageBreak(), section('5. 跟进建议与统计说明', 'training-5')]
    if o['unwatched']:
        story.append(p(f"建议对应部门跟进未观看的 {o['unwatched']} 人次，先完成视频学习，再按培训要求参加考试。"))
    if o['pending'] > o['unwatched']:
        story.append(p(f"另有 {o['pending'] - o['unwatched']} 人次需核对视频完成情况、考试结果或状态同步情况，按清单逐项跟进。"))
    if not o['pending'] and not o['unknown']:
        story.append(p('本期参训名单已全部合格，保留本期记录，按下周培训安排继续跟进。'))
    story += [p('统计说明', subheading),
              p(f'主统计时间范围：培训的创建、开始、结束时间均在 {period} 内，区间为上周一 00:00 至本周一 00:00，不含本周一。第四章仅以同一统计周内发布并结束的补考追溯连续三次未通过人员的历史，历史记录不计入主统计总量。'),
              p('人数与人次：参训人数按人员 ID 计算，同一个人只计一次；参训人次按每项培训分别计数。'),
              p('合格口径：按业务确认，培训合格等于考试合格，以平台完成状态统计。合格率为合格人次除以应参训人次。'),
              p('观看口径：观看次数和学习时长均为 0，且首次学习时间为空，列为未观看；观看状态缺少依据时标注待核对。'),
              p(f'数据状态：主统计合格结果为 {captured} 的系统快照；第四章名单状态的取数时间在表前单独注明。完整培训记录及计算结果可在报告详情下载。')]

    timing = snapshot.get('publication_timing')
    if timing is not None:
        from .plan_timing import conclusion
        items = [section('上周发布培训与上周培训计划核对', 'training-plan-timing', level=1),
                 p(conclusion(timing)),
                 p('仅核对对应培训类的首考发布周，以创建时间确定发布周，与年度计划安排周比较；本节不按培训结束时间筛选，不检查对象覆盖、漏发或补考。'),
                 p(f"核对首考培训活动 {timing['total']} 项：符合 {timing['matched']} 项，不符合 {timing['mismatched']} 项，待确认 {timing['unconfirmed']} 项。"),
                 table(['培训类', '首考培训活动数', '发布周', '年度计划安排周', '结果'],
                       [[g['project'], g['count'], g['published_week'], '、'.join(g['planned_weeks']) or '未确认', g['status']] for g in timing['groups']],
                       [140, 80, 70, 160, 60])]
        mismatches = [r for r in timing['details'] if r['status'] == '不符合']
        if mismatches:
            items += [section('不符合年度计划的培训明细', 'training-plan-mismatches', level=1),
                      table(['部门', '培训名称', '发布人', '发布时间', '计划安排周', '不符合原因'],
                            [[r.get('department', '未提供'), r['training_name'], r.get('creator', '未提供'),
                              r['published_at'], '\n'.join(r['planned_weeks']), r['reason']] for r in mismatches],
                            [45, 140, 40, 70, 90, 125])]
        if timing['unconfirmed']:
            items.append(p('待确认表示主题或计划周安排尚不能确定，不认定为发布时间不符合。'))
        index = next(i for i, flow in enumerate(story) if getattr(flow, '_training_anchor', None) == 'training-2')
        story[index-1:index-1] = items

    def decorate(canvas, doc):
        canvas.setFont('RzTraining', 7)
        canvas.setFillColor(MUTED)
        width, height = doc.pageTemplate.pagesize
        canvas.drawString(42, height-24, captured)
        canvas.drawRightString(width-42, height-24, '培训数据分析周报')
        canvas.drawString(42, 22, period)
        canvas.drawRightString(width-42, 22, str(doc.page))
    doc = TrainingDocument(str(target), pagesize=A4, leftMargin=42, rightMargin=42,
                           topMargin=42, bottomMargin=42, title='培训数据分析周报', author='智能运维平台')
    def page_template(name, size):
        width, height = size
        frame = Frame(42, 42, width-84, height-84, id=name, leftPadding=0, rightPadding=0,
                      topPadding=0, bottomPadding=0)
        return PageTemplate(id=name, frames=[frame], onPage=decorate, pagesize=size)
    doc.addPageTemplates([page_template('portrait', A4), page_template('history', history_size)])
    doc.multiBuild(story)
    return doc.navigation
