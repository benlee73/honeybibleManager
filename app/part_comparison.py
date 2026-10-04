"""파트별 분석 스냅샷 비교. 인증 분량을 비교하며 실제 활동 시점을 추정하지 않는다."""

from collections import Counter, defaultdict
from statistics import mean

from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.analytics import AnalysisRecord, GROUPS, GROUP_ALL, _style_table


def compare_parts(
    previous: list[AnalysisRecord], current: list[AnalysisRecord],
    uncertain_names: set[str] | None = None,
) -> dict:
    """중복 이름과 불완전 자료는 개인 간 변화 계산에서 제외한다."""
    old, new = defaultdict(list), defaultdict(list)
    for record in previous:
        old[record.name].append(record)
    for record in current:
        new[record.name].append(record)
    names = set(old) | set(new)
    ambiguous = {name for name in names if len(old.get(name, [])) > 1 or len(new.get(name, [])) > 1}
    uncertain = set(uncertain_names or ()) & names
    common = (set(old) & set(new)) - ambiguous - uncertain
    pairs = []
    for name in sorted(common):
        before, after = old[name][0], new[name][0]
        change = {
            (True, True): "연속 완독", (False, True): "미완독→완독",
            (True, False): "완독→미완독", (False, False): "연속 미완독",
        }[before.complete, after.complete]
        pairs.append({
            "name": name, "previous": before, "current": after,
            "change": change, "delta": after.progress_rate - before.progress_rate,
            "track_changed": before.group != after.group,
        })

    summary = []
    for group in GROUPS:
        before = [r for r in previous if group == GROUP_ALL or r.group == group]
        after = [r for r in current if group == GROUP_ALL or r.group == group]
        summary.append({
            "group": group, "previous_count": len(before), "current_count": len(after),
            "previous_complete": sum(r.complete for r in before),
            "current_complete": sum(r.complete for r in after),
            "previous_rate": mean(r.complete for r in before) if before else None,
            "current_rate": mean(r.complete for r in after) if after else None,
            "previous_progress": mean(r.progress_rate for r in before) if before else None,
            "current_progress": mean(r.progress_rate for r in after) if after else None,
        })
    return {
        "summary": summary, "pairs": pairs,
        "new_names": sorted(set(new) - set(old) - ambiguous - uncertain),
        "previous_only": sorted(set(old) - set(new) - ambiguous - uncertain),
        "ambiguous_names": sorted(ambiguous), "uncertain_names": sorted(uncertain),
    }


def add_part_comparison_sheet(
    wb, previous: list[AnalysisRecord], current: list[AnalysisRecord],
    previous_part: int = 1, current_part: int = 2,
    uncertain_names: set[str] | None = None, notes: list[str] | None = None,
    sources: list[tuple] | None = None,
) -> dict:
    """기존 통합파일에 생성 시점 기준 비교 시트 한 개를 추가한다."""
    result = compare_parts(previous, current, uncertain_names)
    ws = wb.create_sheet("파트 비교")
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = None
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.column_dimensions["A"].width = 3
    widths = [17, 19, 19, 16, 16, 17, 16, 20, 25]
    for col, width in enumerate(widths, 2):
        ws.column_dimensions[get_column_letter(col)].width = width

    def band(row, text, size=12, color="D6E4F0", height=28):
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=10)
        cell = ws.cell(row, 2, text)
        cell.font = Font(name="맑은 고딕", size=size, bold=size > 11, color="183247")
        cell.fill = PatternFill("solid", fgColor=color)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[row].height = height

    def table(row, headers, values, percent_cols=()):
        _style_table(ws, row, 2, headers, values, percent_cols=set(percent_cols), wrap_cols=set(range(len(headers))))
        ws.row_dimensions[row].height = 34
        for i in range(row + 1, row + len(values) + 1):
            ws.row_dimensions[i].height = 32

    pairs = result["pairs"]
    changes = Counter(p["change"] for p in pairs)
    old_rate = mean(p["previous"].complete for p in pairs) if pairs else None
    new_rate = mean(p["current"].complete for p in pairs) if pairs else None
    band(2, f"PART {previous_part} → PART {current_part}", 22, "BDD7EE", 44)
    band(3, "같은 사람의 완독 결과가 어떻게 달라졌나요?", 12, "FFFFFF")
    band(5, "공통 참여자 기준 · 자료 확인 필요 대상과 중복 이름 제외", 11, "FFF2CC")
    cards = [(2, 4, "비교 대상", f"{len(pairs)}명"),
             (5, 7, "완독률 변화", f"{old_rate:.1%} → {new_rate:.1%}" if pairs else "비교 대상 없음"),
             (8, 10, "완독률 증감", f"{100 * (new_rate - old_rate):+.1f}%p" if pairs else "—")]
    for left, right, label, value in cards:
        for row, text, size in [(7, label, 11), (8, value, 22)]:
            ws.merge_cells(start_row=row, start_column=left, end_row=row, end_column=right)
            cell = ws.cell(row, left, text)
            cell.font = Font(name="맑은 고딕", size=size, bold=row == 8, color="183247")
            cell.fill = PatternFill("solid", fgColor="EBF1F8")
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[8].height = 42
    band(10, "완독 여부 변화", 13)
    change_rows = [[label, changes[label]] for label in ["연속 완독", "미완독→완독", "완독→미완독", "연속 미완독"]]
    table(11, ["변화", "인원"], change_rows)
    chart = BarChart()
    chart.type = "bar"
    chart.title = "공통 참여자 완독 변화"
    chart.legend = None
    chart.add_data(Reference(ws, min_col=3, min_row=11, max_row=15), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=2, min_row=12, max_row=15))
    chart.height, chart.width = 6, 20
    ws.add_chart(chart, "E11")
    for i in range(16, 22):
        ws.row_dimensions[i].height = 22
    band(22, "전체 현황 · 저장된 자료 기준 잠정 비교", 13)
    table(23, ["그룹", "PART 1 명단", "PART 2 명단", "PART 1 완독", "PART 2 완독", "PART 1 완독률", "PART 2 완독률"],
          [[s["group"], s["previous_count"], s["current_count"], s["previous_complete"], s["current_complete"],
            s["previous_rate"], s["current_rate"]] for s in result["summary"]], {5, 6})
    band(29, "주의: PART 1 일부 방과 PART 2 교육국 자료가 불완전합니다. 전체 수치만으로 개선·하락을 판단하지 마세요.", 11, "FFF2CC", 34)
    band(31, "공통 참여자 세부 비교", 13)
    cohort_rows = []
    for label, cohort in [("동일 트랙", [p for p in pairs if not p["track_changed"]]),
                          ("트랙 변경", [p for p in pairs if p["track_changed"]])]:
        cohort_rows.append([label, len(cohort), sum(p["previous"].complete for p in cohort),
                            sum(p["current"].complete for p in cohort),
                            mean(p["previous"].progress_rate for p in cohort) if cohort else None,
                            mean(p["current"].progress_rate for p in cohort) if cohort else None])
    table(32, ["대상", "인원", "PART 1 완독", "PART 2 완독", "PART 1 평균 진도", "PART 2 평균 진도"], cohort_rows, {4, 5})
    band(36, f"명단 변화  |  현재에만 {len(result['new_names'])}명 · 이전에만 {len(result['previous_only'])}명 · 자료 확인 {len(result['uncertain_names'])}명 · 중복 이름 {len(result['ambiguous_names'])}개", 11, "EBF1F8")
    band(38, "개인별 비교 · 필터로 이름이나 결과를 찾아보세요", 13)
    old_by_name, new_by_name = defaultdict(list), defaultdict(list)
    for record in previous:
        old_by_name[record.name].append(record)
    for record in current:
        new_by_name[record.name].append(record)
    pairs_by_name = {p["name"]: p for p in pairs}
    details = []
    for name in sorted(set(old_by_name) | set(new_by_name)):
        old, new = old_by_name[name], new_by_name[name]
        pair = pairs_by_name.get(name)
        if name in result["ambiguous_names"]:
            verdict = "중복 이름 확인"
        elif name in result["uncertain_names"]:
            verdict = "자료 확인 필요"
        elif pair:
            verdict = pair["change"]
        else:
            verdict = "현재 명단에만 있음" if new else "이전 명단에만 있음"
        groups = lambda records: " / ".join(r.group for r in records) or "—"
        states = lambda records: " / ".join(r.status for r in records) or "명단 없음"
        details.append([name, groups(old), groups(new),
                        old[0].progress_rate if len(old) == 1 else None,
                        new[0].progress_rate if len(new) == 1 else None,
                        pair["delta"] * 100 if pair else None, states(old), states(new), verdict])
    table(39, ["이름", "PART 1 트랙", "PART 2 트랙", "PART 1 진도", "PART 2 진도", "증감(%p)",
               "PART 1 상태", "PART 2 상태", "비교 결과"], details, {3, 4})
    for i, values in enumerate(details, 40):
        ws.cell(i, 7).number_format = '+0.0;-0.0;0.0'
        if values[-1] in ("중복 이름 확인", "자료 확인 필요"):
            ws.cell(i, 10).fill = PatternFill("solid", fgColor="FFF2CC")
    ws.auto_filter.ref = f"B39:J{39 + len(details)}"
    row = 42 + len(details)
    band(row, "비교 기준 · 필요한 경우에만 확인하세요", 13)
    note_rows = [
        "생성 시점 스냅샷입니다. 진도표를 수정한 뒤에는 비교 시트를 다시 생성해야 합니다.",
        "진도는 파트별 전체일수 대비 비율입니다. 증감은 %p이며, 명단이 없는 경우는 0%와 구분합니다.",
        "명단 인원에는 인증 0일도 포함됩니다. 공통 참여자는 양쪽에 이름이 유일한 사람만 비교합니다.",
        *(notes or []),
    ]
    for note in note_rows:
        row += 1
        band(row, note, 11, "F4F7FA", 42)
    row += 2
    band(row, "사용한 원본 · 파일명을 누르면 Drive에서 열립니다", 13)
    for part, filename, modified, url, status in sources or []:
        row += 1
        ws.cell(row, 2, f"PART {part}")
        ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=7)
        cell = ws.cell(row, 3, filename)
        cell.hyperlink = url
        cell.style = "Hyperlink"
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.cell(row, 8, modified[:10])
        ws.merge_cells(start_row=row, start_column=9, end_row=row, end_column=10)
        ws.cell(row, 9, status).alignment = Alignment(wrap_text=True)
        ws.row_dimensions[row].height = 42
    ws.print_area = f"B2:J{row}"
    return result
