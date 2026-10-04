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
    ws.freeze_panes = "D9"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.column_dimensions["A"].width = 3
    for col in range(2, 15):
        ws.column_dimensions[get_column_letter(col)].width = 17
    ws.column_dimensions["B"].width = 23
    ws.column_dimensions["M"].width = 23
    ws.column_dimensions["N"].width = 30

    def banner(row, text, size=12, color="D6E4F0"):
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=14)
        cell = ws.cell(row, 2, text)
        cell.font = Font(name="맑은 고딕", size=size, bold=True)
        cell.fill = PatternFill("solid", fgColor=color)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[row].height = 32 if size > 12 else 28

    banner(2, f"PART {previous_part} → PART {current_part} 비교", 20, "BDD7EE")
    note_rows = [
        "생성 시점 스냅샷입니다. 진도표를 수정한 뒤에는 비교 시트를 다시 생성해야 합니다.",
        "파트별 전체일수로 진행률을 계산합니다. 증감은 %p이며, 명단에 없는 사람을 0%로 취급하지 않습니다.",
        "명단 기준 집계에는 인증 0일도 포함됩니다. 중복 이름은 자동 연결하지 않으며 동일인 여부 확인이 필요합니다.",
        "공통 참여자는 양쪽 명단에 이름이 유일한 사람입니다. 자료 확인 필요 대상은 변화 통계에서 제외합니다.",
        *(notes or []),
    ]
    row = 4
    for note in note_rows:
        banner(row, note, color="FFF2CC")
        row += 1
    row += 1
    banner(row, "전체 결과 — 저장된 자료 기준 / 참여자 구성은 파트마다 다름")
    row += 1
    headers = ["그룹", "이전 인원", "현재 인원", "인원 증감", "이전 완독", "현재 완독",
               "이전 완독률", "현재 완독률", "완독률 증감(%p)", "이전 평균 진행률", "현재 평균 진행률"]
    values = []
    for s in result["summary"]:
        delta = None if s["previous_rate"] is None or s["current_rate"] is None else 100 * (s["current_rate"] - s["previous_rate"])
        values.append([s["group"], s["previous_count"], s["current_count"],
                       s["current_count"] - s["previous_count"], s["previous_complete"], s["current_complete"],
                       s["previous_rate"], s["current_rate"], delta, s["previous_progress"], s["current_progress"]])
    _style_table(ws, row, 2, headers, values, percent_cols={6, 7, 9, 10})
    for i in range(row + 1, row + 1 + len(values)):
        ws.cell(i, 10).number_format = '+0.0;-0.0;0.0'
    row += len(values) + 3
    banner(row, "공통 참여자 비교 — 자료 확인 필요·중복 이름 제외")
    row += 1
    cohort_rows = []
    pairs = result["pairs"]
    for label, cohort in [("공통 전체", pairs), ("동일 트랙", [p for p in pairs if not p["track_changed"]]),
                          ("트랙 변경", [p for p in pairs if p["track_changed"]])]:
        n = len(cohort)
        old_rate = mean(p["previous"].complete for p in cohort) if n else None
        new_rate = mean(p["current"].complete for p in cohort) if n else None
        cohort_rows.append([label, n, sum(p["previous"].complete for p in cohort),
                            sum(p["current"].complete for p in cohort), old_rate, new_rate,
                            100 * (new_rate - old_rate) if n else None,
                            mean(p["previous"].progress_rate for p in cohort) if n else None,
                            mean(p["current"].progress_rate for p in cohort) if n else None])
    _style_table(ws, row, 2, ["대상", "인원", "이전 완독", "현재 완독", "이전 완독률", "현재 완독률",
                              "증감(%p)", "이전 평균 진행률", "현재 평균 진행률"], cohort_rows, percent_cols={4, 5, 7, 8})
    for i in range(row + 1, row + 4):
        ws.cell(i, 8).number_format = '+0.0;-0.0;0.0'
    row += 6
    banner(row, "완독 여부 변화 및 명단 변화")
    row += 1
    changes = Counter(p["change"] for p in pairs)
    change_rows = [[label, changes[label]] for label in ["연속 완독", "미완독→완독", "완독→미완독", "연속 미완독"]]
    change_rows += [["현재 명단에만 있음", len(result["new_names"])], ["이전 명단에만 있음", len(result["previous_only"])],
                    ["중복 이름 확인", len(result["ambiguous_names"])], ["자료 확인 필요", len(result["uncertain_names"])]]
    _style_table(ws, row, 2, ["구분", "인원(이름 수)"], change_rows)
    chart = BarChart()
    chart.title = "공통 참여자의 완독 여부 변화"
    chart.add_data(Reference(ws, min_col=3, min_row=row, max_row=row + 4), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=2, min_row=row + 1, max_row=row + 4))
    chart.height, chart.width = 6, 22
    ws.add_chart(chart, f"E{row}")
    row += 14
    banner(row, "개인별 비교 — 이름 기준 연결 / 같은 이름의 복수 기록은 별도 확인")
    row += 1
    detail_start = row
    headers = ["이름", "이전 트랙", "현재 트랙", "이전 담당", "현재 담당", "이전 인증/전체", "현재 인증/전체",
               "이전 진행률", "현재 진행률", "증감(%p)", "이전 상태", "현재 상태", "비교 판정"]
    old_by_name, new_by_name = defaultdict(list), defaultdict(list)
    for r in previous:
        old_by_name[r.name].append(r)
    for r in current:
        new_by_name[r.name].append(r)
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
            verdict = pair["change"] + (" / 트랙 변경" if pair["track_changed"] else "")
        else:
            verdict = "현재 명단에만 있음" if new else "이전 명단에만 있음"
        join = lambda records, attr: " / ".join(str(getattr(r, attr)) for r in records) or "명단 없음"
        counts = lambda records: " / ".join(f"{r.read_count}/{r.expected_count}" for r in records) or None
        details.append([name, join(old, "group"), join(new, "group"), join(old, "leader"), join(new, "leader"),
                        counts(old), counts(new), old[0].progress_rate if len(old) == 1 else None,
                        new[0].progress_rate if len(new) == 1 else None, pair["delta"] * 100 if pair else None,
                        join(old, "status"), join(new, "status"), verdict])
    _style_table(ws, row, 2, headers, details, percent_cols={7, 8}, wrap_cols=set(range(13)))
    for i in range(row + 1, row + 1 + len(details)):
        ws.cell(i, 11).number_format = '+0.0;-0.0;0.0'
    ws.auto_filter.ref = f"B{detail_start}:N{row + len(details)}"
    row += len(details) + 3
    banner(row, "비교 원본 — Drive의 방별 저장본 / 파일명 날짜와 수정일은 다를 수 있음")
    row += 1
    for part, filename, modified, url, status in sources or []:
        ws.cell(row, 2, f"PART {part}")
        ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=10)
        cell = ws.cell(row, 3, filename)
        cell.hyperlink = url
        cell.style = "Hyperlink"
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.merge_cells(start_row=row, start_column=11, end_row=row, end_column=12)
        ws.cell(row, 11, modified).alignment = Alignment(wrap_text=True)
        ws.merge_cells(start_row=row, start_column=13, end_row=row, end_column=14)
        ws.cell(row, 13, status).alignment = Alignment(wrap_text=True)
        ws.row_dimensions[row].height = 32
        row += 1
    ws.print_area = f"B2:N{row}"
    return result
