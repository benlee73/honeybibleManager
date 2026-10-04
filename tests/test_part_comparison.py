from openpyxl import Workbook

from app.analytics import build_merged_analysis_records
from app.part_comparison import compare_parts, add_part_comparison_sheet
from app.schedule import get_part_schedule


def records(part, bible=None, nt=None):
    return build_merged_analysis_records(bible or {}, nt or {}, part=part)


def user(dates):
    return {"dates": set(dates), "emoji": "", "leader": "담당"}


def test_기간이_다른_완독자와_신규_명단을_구분():
    old = records(1, {"공통": user(get_part_schedule("bible", 1)), "이전": user({"2/2"})})
    new = records(2, {"공통": user(get_part_schedule("bible", 2)), "신규": user({"6/8"})})
    result = compare_parts(old, new)
    common = result["pairs"][0]
    assert common["change"] == "연속 완독"
    assert common["delta"] == 0
    assert result["new_names"] == ["신규"]
    assert result["previous_only"] == ["이전"]
    assert result["summary"][0]["previous_count"] == 2


def test_트랙변경과_불완전자료와_동명이인을_분리():
    old = records(1, {"변경": user({"2/2"}), "불완전": user({"2/2"}), "중복": user({"2/2"})},
                  {"중복": user({"2/2"})})
    new = records(2, {"불완전": user({"6/8"}), "중복": user({"6/8"})},
                  {"변경": user(get_part_schedule("nt", 2))})
    result = compare_parts(old, new, uncertain_names={"불완전"})
    assert [p["name"] for p in result["pairs"]] == ["변경"]
    assert result["pairs"][0]["track_changed"] is True
    assert result["pairs"][0]["change"] == "미완독→완독"
    assert result["ambiguous_names"] == ["중복"]
    assert result["uncertain_names"] == ["불완전"]
    assert result["new_names"] == []
    assert result["previous_only"] == []


def test_시트에_출처와_비교기준을_기록하고_기존시트는_유지():
    wb = Workbook()
    wb.active["A1"] = "기존 진도"
    old = records(1, {"공통": user({"2/2"})})
    new = records(2, {"공통": user({"6/8"})})
    add_part_comparison_sheet(wb, old, new, notes=["교육국 자료는 9/5 기준"],
                              sources=[(1, "원본.xlsx", "2026-06-01", "https://example.test/file", "확인")])
    assert wb.active["A1"].value == "기존 진도"
    ws = wb["파트 비교"]
    text = " ".join(str(c.value) for row in ws for c in row if c.value is not None)
    assert "공통 참여자" in text
    assert "동일 트랙" in text
    assert "교육국 자료는 9/5 기준" in text
    assert "원본.xlsx" in text
    assert "스냅샷" in text
