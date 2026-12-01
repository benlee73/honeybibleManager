import csv
import datetime
import io
from unittest.mock import patch

import pytest

from app.analyzer import (
    analyze_chat,
    apply_message_corrections,
    build_dual_preview_data,
    build_output_csv,
    build_output_xlsx,
    build_preview_data,
    choose_assigned_emoji,
    decode_csv_payload,
    decode_payload,
    extract_tracks,
    iter_data_rows,
    message_contains_emoji,
    normalize_user_name,
    parse_csv_rows,
    resolve_unknown_users,
    sort_dates,
)
from app.schedule import BIBLE_PART_DATES, NT_PART_DATES


class TestDecodeCsvPayload:
    def test_decode_csv_payload__utf8_bom__decodes_correctly(self):
        text = "한글 텍스트"
        payload = b"\xef\xbb\xbf" + text.encode("utf-8")
        assert decode_csv_payload(payload) == text

    def test_decode_csv_payload__utf8__decodes_correctly(self):
        text = "hello world"
        payload = text.encode("utf-8")
        assert decode_csv_payload(payload) == text

    def test_decode_csv_payload__cp949__decodes_correctly(self):
        text = "한글 텍스트"
        payload = text.encode("cp949")
        assert decode_csv_payload(payload) == text

    def test_decode_csv_payload__invalid_bytes__replaces_errors(self):
        payload = b"\xff\xfe\xfd\x80\x81"
        result = decode_csv_payload(payload)
        assert isinstance(result, str)
        assert "\ufffd" in result


class TestIterDataRows:
    def test_iter_data_rows__with_header__skips_header(self):
        csv_text = "날짜,이름,메시지\n2024-01-01,user1,hello"
        reader = csv.reader(io.StringIO(csv_text, newline=""))
        rows = list(iter_data_rows(reader))
        assert len(rows) == 1
        assert rows[0][1] == "user1"

    def test_iter_data_rows__data_starts_with_date__yields_first_row(self):
        csv_text = "2024-01-01,user1,hello\n2024-01-02,user2,world"
        reader = csv.reader(io.StringIO(csv_text, newline=""))
        rows = list(iter_data_rows(reader))
        assert len(rows) == 2

    def test_iter_data_rows__empty_reader__yields_nothing(self):
        reader = csv.reader(io.StringIO("", newline=""))
        rows = list(iter_data_rows(reader))
        assert rows == []


class TestChooseAssignedEmoji:
    def test_choose_assigned_emoji__highest_count__returns_it(self):
        counts = {"😀": 3, "🔥": 1}
        order = ["😀", "🔥"]
        assert choose_assigned_emoji(counts, order) == "😀"

    def test_choose_assigned_emoji__tie__returns_first_in_order(self):
        counts = {"😀": 2, "🔥": 2}
        order = ["🔥", "😀"]
        assert choose_assigned_emoji(counts, order) == "🔥"

    def test_choose_assigned_emoji__empty_counts__returns_empty_string(self):
        assert choose_assigned_emoji({}, []) == ""

    def test_choose_assigned_emoji__max_not_in_order__returns_first_key(self):
        counts = {"😀": 3, "🔥": 1}
        order = ["🎉"]
        result = choose_assigned_emoji(counts, order)
        assert result == "😀"


class TestMessageContainsEmoji:
    def test_message_contains_emoji__raw_emoji_present__returns_true(self):
        assert message_contains_emoji("hello😀world", "😀", "😀") is True

    def test_message_contains_emoji__normalized_match__returns_true(self):
        assert message_contains_emoji("hello☀\uFE0Fworld", "☀", None) is True

    def test_message_contains_emoji__not_present__returns_false(self):
        assert message_contains_emoji("hello world", "😀", "😀") is False

    def test_message_contains_emoji__empty_raw__falls_through_to_normalized(self):
        assert message_contains_emoji("hello😀world", "😀", "") is True


class TestAnalyzeChat:
    def _make_csv(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow(row)
        return output.getvalue()

    def test_analyze_chat__normal_csv__assigns_emoji_and_collects_dates(self):
        # 3/16, 3/17은 PART1 평일이라 진도표 통과
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/16😀"],
            ["2024-01-02", "user1", "3/17😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "😀" == result["user1"]["emoji"]
        assert "3/16" in result["user1"]["dates"]
        assert "3/17" in result["user1"]["dates"]

    def test_analyze_chat__user_without_emoji__excluded(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/15"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" not in result

    def test_analyze_chat__empty_csv__returns_empty(self):
        result = analyze_chat("", part=1)
        assert result == {}

    def test_analyze_chat__message_without_dates__not_counted(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "안녕하세요😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" not in result

    def test_analyze_chat__날짜_수_상한_초과_메시지__스킵(self):
        # 1/1~2/28 범위는 59개 날짜로 확장되어 상한(30) 초과 → 스킵
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/16😀"],
            ["2024-01-02", "user1", "1/1~2/28😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        # 상한 초과 메시지의 날짜는 포함되지 않아야 함
        assert result["user1"]["dates"] == {"3/16"}

    def test_analyze_chat__날짜_수_상한_이하_메시지__정상_처리(self):
        # 2/2~2/20 범위는 19개 날짜로 상한(30) 이하 → 정상 처리
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2~2/20😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "2/2" in result["user1"]["dates"]
        assert "2/10" in result["user1"]["dates"]

    def test_analyze_chat__같은_날짜_여러_메시지__1회로_카운팅(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/16😀"],
            ["2024-01-02", "user1", "3/16😀"],
            ["2024-01-03", "user1", "3/16😀"],
            ["2024-01-04", "user1", "3/17😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"3/16", "3/17"}
        assert len(result["user1"]["dates"]) == 2


class TestSortDates:
    def test_sort_dates__unordered__sorts_by_month_then_day(self):
        dates = ["3/15", "1/5", "3/1", "2/28"]
        assert sort_dates(dates) == ["1/5", "2/28", "3/1", "3/15"]

    def test_sort_dates__empty__returns_empty(self):
        assert sort_dates([]) == []

    def test_sort_dates__single_element__returns_same(self):
        assert sort_dates(["5/10"]) == ["5/10"]


class TestBuildOutputCsv:
    def test_build_output_csv__normal_users__produces_valid_csv(self):
        users = {
            "user1": {"dates": {"3/15", "3/16"}, "emoji": "😀"},
            "user2": {"dates": {"1/5"}, "emoji": "🔥"},
        }
        output = build_output_csv(users)
        assert output[:3] == b"\xef\xbb\xbf"
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        header = rows[0]
        assert header[0] == "이름"
        assert header[1] == "이모티콘"
        assert header[2:] == ["1/5", "3/15", "3/16"]
        assert len(rows) == 3

    def test_build_output_csv__date_columns_marked_with_o(self):
        users = {
            "user1": {"dates": {"2/2", "2/3", "2/5"}, "emoji": "😀"},
            "user2": {"dates": {"2/2", "2/4"}, "emoji": "🔥"},
        }
        output = build_output_csv(users)
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        header = rows[0]
        assert header[2:] == ["2/2", "2/3", "2/4", "2/5"]
        # user1: 2/2 O, 2/3 O, 2/4 빈칸, 2/5 O
        user1_row = rows[1]
        assert user1_row[0] == "user1"
        assert user1_row[2:] == ["O", "O", "", "O"]
        # user2: 2/2 O, 2/3 빈칸, 2/4 O, 2/5 빈칸
        user2_row = rows[2]
        assert user2_row[0] == "user2"
        assert user2_row[2:] == ["O", "", "O", ""]

    def test_build_output_csv__user_with_no_dates__빈_행으로_포함(self):
        users = {
            "user1": {"dates": set(), "emoji": "😀"},
            "user2": {"dates": {"3/15"}, "emoji": "🔥"},
        }
        output = build_output_csv(users)
        text = output.decode("utf-8-sig")
        assert "user1" in text
        assert "user2" in text

    def test_build_output_csv__bom_encoding__present(self):
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        output = build_output_csv(users)
        assert output.startswith(b"\xef\xbb\xbf")

    def test_build_output_csv__empty_users__header_only(self):
        output = build_output_csv({})
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        assert len(rows) == 1
        assert rows[0][0] == "이름"


class TestExtractTracks:
    def test_extract_tracks__구약만__old_반환(self):
        assert extract_tracks("2/2 구약 🐷") == {"old"}

    def test_extract_tracks__신약만__new_반환(self):
        assert extract_tracks("2/2 신약 🐷") == {"new"}

    def test_extract_tracks__둘_다__old_new_반환(self):
        assert extract_tracks("2/2 구약 신약 🐷") == {"old", "new"}

    def test_extract_tracks__키워드_없음__양쪽_트랙_반환(self):
        assert extract_tracks("2/2 🐷") == {"old", "new"}

    # PART 3 투트랙 방은 두 트랙 모두 신약 책을 읽어 "신약1"(성경일독 트랙,
    # 마태복음~)·"신약2"(신약일독 트랙, 빌립보서~)로 인증한다.
    def test_extract_tracks__신약1_신약2__old_new_반환(self):
        assert extract_tracks("10/5 신약1 신약2 ✨️") == {"old", "new"}

    def test_extract_tracks__신약1만__old_반환(self):
        # 토요일은 성경일독 트랙만 읽는다
        assert extract_tracks("10/10 신약1 ⭐️") == {"old"}

    def test_extract_tracks__신약2만__new_반환(self):
        assert extract_tracks("10/9 신약2 ⭐️") == {"new"}


class TestAnalyzeChatDual:
    def _make_csv(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow(row)
        return output.getvalue()

    def test_analyze_chat_dual__구약_신약_날짜_분리(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-02", "user1", "2/3 신약 😀"],
            ["2024-01-03", "user1", "2/4 구약 신약 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        assert result["user1"]["dates_old"] == {"2/2", "2/4"}
        assert result["user1"]["dates_new"] == {"2/3", "2/4"}

    def test_analyze_chat_dual__파트3_신약1_신약2_트랙_분리(self):
        # 신약1=성경일독 트랙(월~토), 신약2=신약일독 트랙(월~금)
        rows = [
            ("user1", "10/9 신약1 신약2 ⭐️"),
            ("user1", "10/10 신약1 ⭐️"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=3)
        assert result["user1"]["dates_old"] == {"10/9", "10/10"}
        assert result["user1"]["dates_new"] == {"10/9"}

    def test_analyze_chat_dual__키워드_없는_메시지_양쪽_트랙_체크(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-02", "user1", "2/3 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        assert result["user1"]["dates_old"] == {"2/2", "2/3"}
        assert result["user1"]["dates_new"] == {"2/3"}

    def test_analyze_chat_dual__키워드_없는_범위_메시지_양쪽_트랙_체크(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-02", "user1", "~2/4 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        # ~2/4는 구약 last_old=2/2 기준으로 2/3,2/4 확장, 신약은 last_new=None이므로 2/4만
        assert "2/3" in result["user1"]["dates_old"]
        assert "2/4" in result["user1"]["dates_old"]
        assert "2/4" in result["user1"]["dates_new"]

    def test_analyze_chat_dual__키워드_있는_메시지와_없는_메시지_혼합(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-01", "user1", "2/2 신약 😀"],
            ["2024-01-02", "user1", "2/3 😀"],
            ["2024-01-03", "user1", "2/4 구약 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        # 2/3은 키워드 없으므로 양쪽에 체크
        assert result["user1"]["dates_old"] == {"2/2", "2/3", "2/4"}
        assert result["user1"]["dates_new"] == {"2/2", "2/3"}

    def test_analyze_chat_dual__여러_사용자(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-01", "user2", "2/2 신약 🔥"],
            ["2024-01-02", "user2", "2/3 구약 신약 🔥"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert result["user1"]["dates_old"] == {"2/2"}
        assert result["user1"]["dates_new"] == set()
        assert result["user2"]["dates_old"] == {"2/3"}
        assert result["user2"]["dates_new"] == {"2/2", "2/3"}

    def test_analyze_chat_dual__날짜_수_상한_초과_메시지__스킵(self):
        # 1/1~2/28 범위는 59개 날짜로 확장되어 상한(30) 초과 → 스킵
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/14 구약 😀"],
            ["2024-01-02", "user1", "1/1~2/28 구약 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        # 상한 초과 메시지의 날짜는 포함되지 않아야 함
        assert result["user1"]["dates_old"] == {"3/14"}

    def test_analyze_chat_dual__같은_날짜_여러_메시지__1회로_카운팅(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-02", "user1", "2/2 구약 😀"],
            ["2024-01-03", "user1", "2/3 신약 😀"],
            ["2024-01-04", "user1", "2/3 신약 😀"],
            ["2024-01-05", "user1", "2/4 구약 신약 😀"],
            ["2024-01-06", "user1", "2/4 구약 신약 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        assert result["user1"]["dates_old"] == {"2/2", "2/4"}
        assert result["user1"]["dates_new"] == {"2/3", "2/4"}
        assert len(result["user1"]["dates_old"]) == 2
        assert len(result["user1"]["dates_new"]) == 2

    def test_analyze_chat_dual__텍스트_이모티콘_사용자__정상_분석(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "광천 강창우", "2/2 구약 신약 (무표정)"],
            ["2024-01-02", "광천 강창우", "2/4 구약 신약 (무표정)"],
            ["2024-01-03", "광천 김형은", "2/2~3 구약 신약(연필)"],
            ["2024-01-04", "광천 김형은", "2/3~6 구약 신약(연필)"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        # "광천 강창우" → 정규화 → "강창우"
        assert "강창우" in result
        assert result["강창우"]["emoji"] == "(무표정)"
        assert result["강창우"]["dates_old"] == {"2/2", "2/4"}
        assert result["강창우"]["dates_new"] == {"2/2", "2/4"}

        # "광천 김형은" → 정규화 → "김형은"
        assert "김형은" in result
        assert result["김형은"]["emoji"] == "(연필)"
        assert result["김형은"]["dates_old"] == {"2/2", "2/3", "2/4", "2/5", "2/6"}
        assert result["김형은"]["dates_new"] == {"2/2", "2/3", "2/4", "2/5", "2/6"}

    def test_analyze_chat_single__기존_동작_유지(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2😀"],
        ])
        result = analyze_chat(csv_text, track_mode="single", part=1)
        assert "dates" in result["user1"]
        assert result["user1"]["dates"] == {"2/2"}


class TestBuildOutputCsvDual:
    def test_build_output_csv_dual__트랙_컬럼_포함(self):
        users = {
            "user1": {"dates_old": {"2/2", "2/4"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        output = build_output_csv(users, track_mode="dual")
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        header = rows[0]
        assert header[0] == "이름"
        assert header[1] == "이모티콘"
        assert header[2] == "트랙"

    def test_build_output_csv_dual__사용자별_구약_신약_묶음(self):
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
            "user2": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "🔥"},
        }
        output = build_output_csv(users, track_mode="dual")
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        # 헤더 + user1구약 + user1신약 + user2구약 + user2신약 = 5행
        assert len(rows) == 5
        assert rows[1][0] == "user1"
        assert rows[1][2] == "구약"
        assert rows[2][0] == "user1"
        assert rows[2][2] == "신약"
        assert rows[3][0] == "user2"
        assert rows[3][2] == "구약"
        assert rows[4][0] == "user2"
        assert rows[4][2] == "신약"

    def test_build_output_csv_dual__빈_트랙_사용자_생략(self):
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": set(), "emoji": "😀"},
            "user2": {"dates_old": set(), "dates_new": {"2/3"}, "emoji": "🔥"},
        }
        output = build_output_csv(users, track_mode="dual")
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        # 헤더 + user1구약 + user2신약 = 3행
        assert len(rows) == 3
        assert rows[1][0] == "user1"
        assert rows[1][2] == "구약"
        assert rows[2][0] == "user2"
        assert rows[2][2] == "신약"

    def test_build_output_csv_dual__날짜_마킹_정확(self):
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        output = build_output_csv(users, track_mode="dual")
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        header = rows[0]
        date_cols = header[3:]
        assert date_cols == ["2/2", "2/3"]
        # 구약 행: 2/2=O, 2/3=빈칸
        old_row = rows[1]
        assert old_row[3:] == ["O", ""]
        # 신약 행: 2/2=빈칸, 2/3=O
        new_row = rows[2]
        assert new_row[3:] == ["", "O"]

    def test_build_output_csv_dual__빈_사용자__헤더만(self):
        output = build_output_csv({}, track_mode="dual")
        text = output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        rows = list(reader)
        assert len(rows) == 1
        assert rows[0][:3] == ["이름", "이모티콘", "트랙"]


class TestBuildPreviewData:
    def test_build_preview_data__single__헤더와_행_구조(self):
        users = {
            "user1": {"dates": {"3/15", "3/16"}, "emoji": "😀"},
            "user2": {"dates": {"1/5"}, "emoji": "🔥"},
        }
        headers, rows = build_preview_data(users)
        assert headers[0] == "이름"
        assert headers[1] == "이모티콘"
        assert headers[2:] == ["1/5", "3/15", "3/16"]
        assert len(rows) == 2

    def test_build_preview_data__dual__트랙_컬럼_포함(self):
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        headers, rows = build_preview_data(users, track_mode="dual")
        assert headers[:3] == ["이름", "이모티콘", "트랙"]
        assert len(rows) == 2
        assert rows[0][2] == "구약"
        assert rows[1][2] == "신약"

    def test_build_preview_data__빈_사용자__행_없음(self):
        headers, rows = build_preview_data({})
        assert headers == ["이름", "이모티콘"]
        assert rows == []

    def test_build_preview_data__빈_날짜_사용자_포함(self):
        users = {
            "user1": {"dates": set(), "emoji": "😀"},
            "user2": {"dates": {"3/15"}, "emoji": "🔥"},
        }
        headers, rows = build_preview_data(users)
        assert len(rows) == 2
        user_names = [r[0] for r in rows]
        assert "user1" in user_names
        assert "user2" in user_names

    def test_build_preview_data__O_마크_정확(self):
        users = {
            "user1": {"dates": {"2/2", "2/4"}, "emoji": "😀"},
        }
        headers, rows = build_preview_data(users)
        assert headers[2:] == ["2/2", "2/4"]
        assert rows[0][2:] == ["O", "O"]

    def test_build_preview_data__csv와_동일_데이터_single(self):
        users = {
            "user1": {"dates": {"3/15", "3/16"}, "emoji": "😀"},
            "user2": {"dates": {"1/5"}, "emoji": "🔥"},
        }
        headers, rows = build_preview_data(users)
        csv_output = build_output_csv(users)
        csv_text = csv_output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(csv_text, newline=""))
        csv_rows = list(reader)
        assert headers == csv_rows[0]
        assert rows == csv_rows[1:]

    def test_build_preview_data__csv와_동일_데이터_dual(self):
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        headers, rows = build_preview_data(users, track_mode="dual")
        csv_output = build_output_csv(users, track_mode="dual")
        csv_text = csv_output.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(csv_text, newline=""))
        csv_rows = list(reader)
        assert headers == csv_rows[0]
        assert rows == csv_rows[1:]


class TestBuildOutputXlsx:
    def test_build_output_xlsx__반환값이_bytes(self):
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users)
        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_build_output_xlsx__유효한_xlsx_파일(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        assert ws.title == "꿀성경 진도표"

    def test_build_output_xlsx__헤더_행_내용(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates": {"2/2", "2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        assert ws.cell(2, 2).value == "이름"
        assert ws.cell(2, 3).value == "이모티콘"
        assert ws.cell(2, 4).value == "2/2"
        assert ws.cell(2, 5).value == "2/3"

    def test_build_output_xlsx__데이터_행_O_마크(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates": {"2/2"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        assert ws.cell(3, 2).value == "user1"
        assert ws.cell(3, 3).value == "😀"
        assert ws.cell(3, 4).value == "O"

    def test_build_output_xlsx__헤더_스타일(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        cell = ws.cell(2, 2)
        assert cell.fill.start_color.rgb == "00D6E4F0"

    def test_build_output_xlsx__O_마크_폰트_스타일(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        mark_cell = ws.cell(3, 4)
        assert mark_cell.value == "O"

    def test_build_output_xlsx__고정_틀(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        assert ws.freeze_panes == "B3"

    def test_build_output_xlsx__dual_모드__시트_4개_생성(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        assert len(wb.sheetnames) == 5

    def test_build_output_xlsx__dual_모드__시트_이름(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        assert wb.sheetnames == ["구약 진도표", "신약 진도표", "완독자", "_분석계산", "분석결과"]

    def test_build_output_xlsx__dual_모드__트랙_컬럼_없음(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        ws_old = wb["구약 진도표"]
        ws_new = wb["신약 진도표"]
        # 헤더에 "트랙" 컬럼이 없어야 함
        old_headers = [ws_old.cell(2, c).value for c in range(2, ws_old.max_column + 1)]
        new_headers = [ws_new.cell(2, c).value for c in range(2, ws_new.max_column + 1)]
        assert "트랙" not in old_headers
        assert "트랙" not in new_headers

    def test_build_output_xlsx__dual_모드__구약_시트_데이터(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        ws_old = wb["구약 진도표"]
        assert ws_old.cell(2, 2).value == "이름"
        assert ws_old.cell(2, 3).value == "이모티콘"
        assert ws_old.cell(2, 4).value == "2/2"
        assert ws_old.cell(3, 2).value == "user1"
        assert ws_old.cell(3, 4).value == "O"

    def test_build_output_xlsx__dual_모드__신약_시트_데이터(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        ws_new = wb["신약 진도표"]
        assert ws_new.cell(2, 2).value == "이름"
        assert ws_new.cell(2, 3).value == "이모티콘"
        assert ws_new.cell(2, 4).value == "2/3"
        assert ws_new.cell(3, 2).value == "user1"
        assert ws_new.cell(3, 4).value == "O"

    def test_build_output_xlsx__dual_모드__한쪽_트랙만_있는_사용자(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": set(), "emoji": "😀"},
            "user2": {"dates_old": set(), "dates_new": {"2/3"}, "emoji": "🔥"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        ws_old = wb["구약 진도표"]
        ws_new = wb["신약 진도표"]
        # 구약 시트에는 user1만
        assert ws_old.cell(3, 2).value == "user1"
        assert ws_old.cell(4, 2).value is None
        # 신약 시트에는 user2만
        assert ws_new.cell(3, 2).value == "user2"
        assert ws_new.cell(4, 2).value is None

    def test_build_output_xlsx__dual_모드__각_시트_스타일_적용(self):
        from openpyxl import load_workbook
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        for sheet_name in ["구약 진도표", "신약 진도표"]:
            ws = wb[sheet_name]
            # 헤더 스타일
            assert ws.cell(2, 2).fill.start_color.rgb == "00D6E4F0"
            # O 마크 스타일
            assert ws.cell(3, 4).value == "O"
            # 고정 틀
            assert ws.freeze_panes == "B3"

    def test_build_output_xlsx__dual_모드__각_시트_날짜_독립(self):
        from openpyxl import load_workbook
        users = {
            "user1": {
                "dates_old": {"2/2", "2/4"},
                "dates_new": {"2/3", "2/5"},
                "emoji": "😀",
            },
        }
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        ws_old = wb["구약 진도표"]
        ws_new = wb["신약 진도표"]
        # 구약 시트 날짜 컬럼: 2/2, 2/4만
        old_dates = [ws_old.cell(2, c).value for c in range(4, ws_old.max_column + 1)]
        assert old_dates == ["2/2", "2/4"]
        # 신약 시트 날짜 컬럼: 2/3, 2/5만
        new_dates = [ws_new.cell(2, c).value for c in range(4, ws_new.max_column + 1)]
        assert new_dates == ["2/3", "2/5"]

    def test_build_output_xlsx__빈_사용자__헤더만(self):
        from openpyxl import load_workbook
        result = build_output_xlsx({})
        wb = load_workbook(io.BytesIO(result))
        ws = wb.active
        assert ws.cell(2, 2).value == "이름"
        assert ws.cell(3, 2).value is None

    def test_build_output_xlsx__완독자_시트와_행_강조(self):
        from openpyxl import load_workbook
        users = {
            "complete": {"dates": set(BIBLE_PART_DATES[0]), "emoji": "😀"},
            "partial": {"dates": {"2/2"}, "emoji": "🔥"},
        }
        meta = {"schedule_type": "bible", "part": 1}

        result = build_output_xlsx(users, meta=meta)
        wb = load_workbook(io.BytesIO(result))

        ws = wb["꿀성경 진도표"]
        assert ws.cell(3, 2).value == "complete"
        assert ws.cell(3, 2).fill.start_color.rgb == "00CFE2F3"
        assert ws.cell(3, 3).fill.start_color.rgb == "00CFE2F3"
        assert ws.cell(3, 4).fill.start_color.rgb == "00CFE2F3"
        assert ws.cell(4, 2).value == "partial"
        assert ws.cell(4, 2).fill.start_color.rgb == "00EBF1F8"
        assert ws.cell(4, 3).fill.start_color.rgb == "00000000"

        ws_complete = wb["완독자"]
        assert ws_complete.cell(2, 2).value == "트랙"
        assert ws_complete.cell(2, 5).value is None
        assert ws_complete.cell(3, 2).value == "성경일독"
        assert ws_complete.cell(3, 3).value == "complete"
        assert ws_complete.cell(3, 2).fill.start_color.rgb == "00000000"
        assert ws_complete.cell(3, 3).fill.start_color.rgb == "00CFE2F3"
        assert ws_complete.cell(3, 4).fill.start_color.rgb == "00000000"

        ws_analysis = wb["분석결과"]
        assert ws_analysis.cell(2, 2).value == "분석결과"
        assert ws_analysis.cell(6, 3).value.startswith("=COUNTA(")
        assert ws_analysis.cell(14, 2).value == "0~10%"
        assert ws_analysis.cell(23, 2).value == "90~99%"
        assert ws_analysis.cell(24, 2).value == "100%"
        assert ws_analysis.cell(25, 2).value == "합"
        assert ws_analysis.cell(25, 3).value == "=SUM(C14:C24)"
        assert ws_analysis.cell(29, 2).value == "주차"
        assert ws_analysis.cell(29, 3).value == "마지막 인증 분량 주"
        assert ws_analysis.cell(29, 4).value == "진행 위치"
        assert ws_analysis.cell(29, 5).value == "성경일독"
        assert ws_analysis.cell(29, 6).value == "신약일독"
        assert ws_analysis.cell(29, 7).value == "투트랙"
        assert ws_analysis.cell(29, 8).value == "합"
        assert "마지막 인증일" not in [ws_analysis.cell(29, col).value for col in range(2, 9)]
        assert ws_analysis.cell(30, 2).value == "1주차"
        assert ws_analysis.cell(30, 3).value == "=M30"
        assert ws_analysis.cell(30, 4).value == "=N30"
        assert ws_analysis.cell(30, 5).value == "=O30"
        assert ws_analysis.cell(30, 6).value == "=P30"
        assert ws_analysis.cell(30, 7).value == "=Q30"
        assert ws_analysis.cell(30, 8).value == "=R30"
        assert ws_analysis.cell(38, 2).value == "9주차"
        assert ws_analysis.cell(47, 2).value == "합"
        assert ws_analysis.cell(47, 5).value == "=SUM(E30:E46)"
        assert ws_analysis.cell(47, 8).value == "=SUM(H30:H46)"
        assert ws_analysis.cell(30, 13).value == "2/2~2/8"
        assert ws_analysis.cell(31, 13).value == "2/9~2/15"
        assert ws_analysis.cell(38, 13).value == "3/30~4/5"
        assert "SPLIT(TEXTJOIN" in ws_analysis.cell(30, 14).value
        assert "$V$2:$V$3" in ws_analysis.cell(30, 14).value
        assert ws_analysis.cell(30, 15).value.startswith("=SUMPRODUCT(")
        assert "$U$2:$U$3" in ws_analysis.cell(30, 15).value
        assert "$T$2:$T$3" not in ws_analysis.cell(30, 15).value
        assert ws_analysis.cell(30, 18).value == "=SUM(O30:Q30)"
        assert ws_analysis.column_dimensions["M"].hidden is True
        assert ws_analysis.column_dimensions["R"].hidden is True
        assert len(ws_analysis._charts) >= 3
        assert type(ws_analysis._charts[0]).__name__ == "LineChart"
        assert len(ws_analysis._charts[0].series) == 3
        assert ws_analysis._charts[0].anchor._from.col == 9
        assert ws_analysis._charts[1].anchor._from.col == 9

        ws_helper = wb["_분석계산"]
        assert ws_helper.sheet_state == "hidden"
        assert ws_helper.cell(2, 6).value.startswith("=COUNTIF('꿀성경 진도표'!")
        assert "LOOKUP(" not in ws_helper.cell(2, 14).value
        assert "MAX(FILTER(COLUMN('꿀성경 진도표'!" in ws_helper.cell(2, 14).value
        assert ws_helper.cell(2, 10).value == "=N2"
        assert ws_helper.cell(2, 13).value == '=IF(H2,"완독",IF(F2=0,"미시작","미완독"))'
        assert ws_helper.cell(2, 20).value.startswith("=IF(U2=0")
        assert "K2" not in ws_helper.cell(2, 20).value
        assert ws_helper.cell(2, 21).value == "=MAX(O2,R2)"
        assert ws_helper.cell(2, 22).value == '=SUBSTITUTE(SUBSTITUTE(L2," 부근",""),"부근","")'

    def test_build_output_xlsx__dual_완독자_시트와_트랙별_강조(self):
        from openpyxl import load_workbook
        users = {
            "both": {
                "dates_old": set(BIBLE_PART_DATES[0]),
                "dates_new": set(NT_PART_DATES[0]),
                "emoji": "😀",
            },
            "old_only": {
                "dates_old": set(BIBLE_PART_DATES[0]),
                "dates_new": {"2/2"},
                "emoji": "🔥",
            },
        }
        meta = {"schedule_type": "dual", "track_mode": "dual", "part": 1}

        result = build_output_xlsx(users, track_mode="dual", meta=meta)
        wb = load_workbook(io.BytesIO(result))

        ws_old = wb["구약 진도표"]
        ws_new = wb["신약 진도표"]
        assert ws_old.cell(3, 2).fill.start_color.rgb == "00CFE2F3"
        assert ws_old.cell(3, 3).fill.start_color.rgb == "00CFE2F3"
        assert ws_old.cell(3, 4).fill.start_color.rgb == "00CFE2F3"
        assert ws_old.cell(4, 2).fill.start_color.rgb == "00CFE2F3"
        assert ws_new.cell(3, 2).fill.start_color.rgb == "00CFE2F3"
        assert ws_new.cell(4, 2).fill.start_color.rgb == "00EBF1F8"
        assert ws_new.cell(4, 3).fill.start_color.rgb == "00000000"

        ws_complete = wb["완독자"]
        assert ws_complete.cell(2, 5).value is None
        assert ws_complete.cell(3, 2).fill.start_color.rgb == "00000000"
        assert ws_complete.cell(3, 3).fill.start_color.rgb == "00CFE2F3"
        assert ws_complete.cell(3, 4).fill.start_color.rgb == "00000000"
        completion_pairs = {
            (ws_complete.cell(row, 2).value, ws_complete.cell(row, 3).value)
            for row in range(3, ws_complete.max_row + 1)
        }
        assert ("투트랙", "both") in completion_pairs
        assert ("구약", "both") not in completion_pairs
        assert ("신약", "both") not in completion_pairs
        assert ("둘 다", "both") not in completion_pairs
        assert ("투트랙", "old_only") not in completion_pairs
        assert ("구약", "old_only") not in completion_pairs
        assert ("신약", "old_only") not in completion_pairs

        ws_analysis = wb["분석결과"]
        assert ws_analysis.cell(6, 3).value.startswith("=COUNTA(")
        ws_helper = wb["_분석계산"]
        assert ws_helper.sheet_state == "hidden"
        assert "COUNTIF('구약 진도표'!" in ws_helper.cell(2, 6).value
        assert "COUNTIF('신약 진도표'!" in ws_helper.cell(2, 6).value
        assert ws_helper.cell(2, 11).value.startswith("=IF(AND(O2=0,R2=0)")
        assert ws_helper.cell(2, 22).value.startswith('=IF(J2="","미시작"')
        assert '"구약: "' not in ws_helper.cell(2, 22).value
        assert '"신약: "' not in ws_helper.cell(2, 22).value


class TestMetaSheet:
    def test_meta_시트_생성_및_숨김(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        meta = {"room_name": "테스트방", "track_mode": "single", "schedule_type": "bible", "leader": "방장"}
        result = build_output_xlsx(users, meta=meta)
        wb = load_workbook(io.BytesIO(result))
        assert "_메타" in wb.sheetnames
        ws = wb["_메타"]
        assert ws.sheet_state == "hidden"

    def test_meta_시트_내용(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        meta = {"room_name": "꿀성경 교육국", "track_mode": "single", "schedule_type": "education", "leader": "길동"}
        result = build_output_xlsx(users, meta=meta)
        wb = load_workbook(io.BytesIO(result))
        ws = wb["_메타"]
        meta_dict = {}
        for row in ws.iter_rows(min_col=1, max_col=2, values_only=True):
            if row[0] is not None:
                meta_dict[row[0]] = row[1]
        assert meta_dict["room_name"] == "꿀성경 교육국"
        assert meta_dict["track_mode"] == "single"
        assert meta_dict["schedule_type"] == "education"
        assert meta_dict["leader"] == "길동"

    def test_meta_None__메타_시트_없음(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users)
        wb = load_workbook(io.BytesIO(result))
        assert "_메타" not in wb.sheetnames

    def test_meta_빈_dict__메타_시트_없음(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates": {"3/15"}, "emoji": "😀"}}
        result = build_output_xlsx(users, meta={})
        wb = load_workbook(io.BytesIO(result))
        assert "_메타" not in wb.sheetnames

    def test_meta_dual_모드__메타_시트_포함(self):
        from openpyxl import load_workbook
        users = {"user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"}}
        meta = {"room_name": "투트랙방", "track_mode": "dual", "schedule_type": "dual", "leader": "방장"}
        result = build_output_xlsx(users, track_mode="dual", meta=meta)
        wb = load_workbook(io.BytesIO(result))
        assert "_메타" in wb.sheetnames
        assert "구약 진도표" in wb.sheetnames
        assert "신약 진도표" in wb.sheetnames


class TestAnalyzeChatLeadingTildeCatchup:
    def _make_csv(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow(row)
        return output.getvalue()

    def test_single_모드_캐치업__이전_인증_후_선행_틸드(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/4😀"],
            ["2024-01-02", "user1", "~2/7😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"2/4", "2/5", "2/6", "2/7"}

    def test_첫_메시지_선행_틸드__schedule_start로_채움(self):
        # 첫 메시지 ~2/7은 진도표 시작일(2/2)부터 채워진다 (일요일 2/8 미포함)
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "~2/7😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"2/2", "2/3", "2/4", "2/5", "2/6", "2/7"}

    def test_일반_범위_30일_상한_초과__스킵(self):
        # 선행 틸드 catch-up이 아닌 일반 긴 범위는 공지 오탐 방지를 위해 스킵
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2😀"],
            ["2024-01-02", "user1", "3/1~4/15😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        # 3/1~4/15는 30일 초과로 스킵 → 첫 메시지의 2/2만 남음
        assert result["user1"]["dates"] == {"2/2"}

    def test_dual_모드__트랙별_last_date_독립_추적(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2 구약 😀"],
            ["2024-01-02", "user1", "2/4 신약 😀"],
            ["2024-01-03", "user1", "~2/5 구약 😀"],
            ["2024-01-04", "user1", "~2/6 신약 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        # 구약 last_date=(2,2) → ~2/5 → 2/3,2/4,2/5
        assert result["user1"]["dates_old"] == {"2/2", "2/3", "2/4", "2/5"}
        # 신약 last_date=(2,4) → ~2/6 → 2/5,2/6
        assert result["user1"]["dates_new"] == {"2/4", "2/5", "2/6"}

    def test_연속_캐치업(self):
        # 2/1은 일요일이라 P1 진도표에서 제외됨, 2/2부터 채워짐
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2😀"],
            ["2024-01-02", "user1", "~2/3😀"],
            ["2024-01-03", "user1", "~2/5😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"2/2", "2/3", "2/4", "2/5"}

    def test_single_모드_캐치업__반복_선행_틸드(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/19😀"],
            ["2024-01-02", "user1", "~~4/27😀"],
        ])
        expected = {"3/19"} | {
            d for d in BIBLE_PART_DATES[0]
            if (3, 20) <= tuple(map(int, d.split("/"))) <= (4, 27)
        }

        result = analyze_chat(csv_text, part=1)

        assert "user1" in result
        assert result["user1"]["dates"] == expected
        assert "3/22" not in result["user1"]["dates"]
        assert "4/27" in result["user1"]["dates"]

    def test_긴_캐치업_상한_초과__스킵(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/2😀"],
            ["2024-01-02", "user1", "~5/30😀"],
        ])

        result = analyze_chat(csv_text, part=1)

        assert "user1" in result
        assert result["user1"]["dates"] == {"2/2"}


class TestAnalyzeChatScheduleFilter:
    def _make_csv(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow(row)
        return output.getvalue()

    def test_single_성경일독_키워드__일요일_날짜_제외(self):
        # 2/8 = 일요일 → 진도표에 없으므로 제외
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "창세기 1장 2/7😀"],
            ["2024-01-02", "user1", "출애굽기 2장 2/8😀"],
            ["2024-01-03", "user1", "2/9😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "2/7" in result["user1"]["dates"]
        assert "2/8" not in result["user1"]["dates"]
        assert "2/9" in result["user1"]["dates"]

    def test_single_키워드_없음_날짜만__날짜로_파트_감지하여_필터_적용(self):
        # 키워드 없어도 날짜로 PART1 자동 감지 → 일요일 2/8은 제외
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "2/7😀"],
            ["2024-01-02", "user1", "2/8😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "2/7" in result["user1"]["dates"]
        assert "2/8" not in result["user1"]["dates"]

    def test_dual_모드__트랙별_진도표_적용(self):
        # dual 모드: 구약 → BIBLE_DATES, 신약 → NT_DATES
        # 5/30: 성경일독O, 신약일독X
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "5/30 구약 😀"],
            ["2024-01-02", "user1", "5/30 신약 😀"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        assert "5/30" in result["user1"]["dates_old"]
        assert "5/30" not in result["user1"]["dates_new"]

    def test_선행_틸드_확장_후_필터_적용(self):
        # 2/7 토→2/9 월, 2/8=일요일 제외
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "창세기 2/7😀"],
            ["2024-01-02", "user1", "출애굽기 ~2/9😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "2/7" in result["user1"]["dates"]
        assert "2/8" not in result["user1"]["dates"]
        assert "2/9" in result["user1"]["dates"]

    def test_진도표_외_날짜만_포함된_메시지__해당_메시지_날짜_없음(self):
        # 일요일 날짜만 있는 메시지 → 필터 후 빈 리스트 → skip
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "창세기 2/2😀"],
            ["2024-01-02", "user1", "출애굽기 2/3😀"],
            ["2024-01-03", "user1", "2/8😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "2/2" in result["user1"]["dates"]
        assert "2/3" in result["user1"]["dates"]
        assert "2/8" not in result["user1"]["dates"]


class TestParseCsvRows:
    def _make_csv(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow(row)
        return output.getvalue()

    def test_parse_csv_rows__헤더_스킵_후_데이터_반환(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "hello"],
        ])
        rows = parse_csv_rows(csv_text)
        assert len(rows) == 1
        assert rows[0] == ("user1", "hello")

    def test_parse_csv_rows__빈_입력__빈_리스트(self):
        assert parse_csv_rows("") == []

    def test_parse_csv_rows__짧은_행_스킵(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1"],
        ])
        rows = parse_csv_rows(csv_text)
        assert rows == []


class TestDecodePayloadAlias:
    def test_decode_payload__동일_결과(self):
        payload = "한글".encode("utf-8")
        assert decode_payload(payload) == decode_csv_payload(payload)


class TestAnalyzeChatWithRows:
    def test_rows_파라미터_직접_전달(self):
        rows = [
            ("user1", "3/16😀"),
            ("user1", "3/17😀"),
        ]
        result = analyze_chat(rows=rows, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"3/16", "3/17"}

    def test_rows_파라미터_dual_모드(self):
        rows = [
            ("user1", "2/2 구약 😀"),
            ("user1", "2/3 신약 😀"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "user1" in result
        assert result["user1"]["dates_old"] == {"2/2"}
        assert result["user1"]["dates_new"] == {"2/3"}

    def test_csv_text와_rows_동시_전달시_rows_우선(self):
        rows = [("user1", "3/16😀")]
        result = analyze_chat(csv_text="invalid", rows=rows, part=1)
        assert "user1" in result


class TestBuildDualPreviewData:
    def test_구약_신약_분리된_헤더와_행(self):
        users = {
            "user1": {"dates_old": {"2/2", "2/4"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        old_h, old_r, new_h, new_r = build_dual_preview_data(users)
        assert old_h[:2] == ["이름", "이모티콘"]
        assert "2/2" in old_h
        assert "2/4" in old_h
        assert len(old_r) == 1
        assert old_r[0][0] == "user1"

        assert new_h[:2] == ["이름", "이모티콘"]
        assert "2/3" in new_h
        assert len(new_r) == 1

    def test_한쪽_트랙만_있는_사용자(self):
        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": set(), "emoji": "😀"},
            "user2": {"dates_old": set(), "dates_new": {"2/3"}, "emoji": "🔥"},
        }
        old_h, old_r, new_h, new_r = build_dual_preview_data(users)
        assert len(old_r) == 1
        assert old_r[0][0] == "user1"
        assert len(new_r) == 1
        assert new_r[0][0] == "user2"

    def test_빈_사용자(self):
        old_h, old_r, new_h, new_r = build_dual_preview_data({})
        assert old_h == ["이름", "이모티콘"]
        assert old_r == []
        assert new_h == ["이름", "이모티콘"]
        assert new_r == []

    def test_xlsx와_동일_데이터(self):
        from openpyxl import load_workbook

        users = {
            "user1": {"dates_old": {"2/2"}, "dates_new": {"2/3"}, "emoji": "😀"},
        }
        old_h, old_r, new_h, new_r = build_dual_preview_data(users)
        result = build_output_xlsx(users, track_mode="dual")
        wb = load_workbook(io.BytesIO(result))
        ws_old = wb["구약 진도표"]
        ws_new = wb["신약 진도표"]

        # 구약 헤더 일치
        xlsx_old_h = [ws_old.cell(2, c).value for c in range(2, ws_old.max_column + 1)]
        assert old_h == xlsx_old_h

        # 신약 헤더 일치
        xlsx_new_h = [ws_new.cell(2, c).value for c in range(2, ws_new.max_column + 1)]
        assert new_h == xlsx_new_h


class TestAnalyzeChatMultilineMessage:
    """멀티라인 메시지를 줄별로 분리하여 처리하는 테스트."""

    def test_멀티라인_선행_틸드__줄별_트랙_분리_dual(self):
        """서조은 케이스: ~ 2/25 구약 🍚 / ~ 3/2 신약 🍚"""
        rows = [
            ("user1", "2/20 구약 신약 🍚"),
            ("user1", "~ 2/25 구약 🍚\n~ 3/2 신약 🍚"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "user1" in result
        # 구약: 2/20 + 2/21~2/25
        assert "2/20" in result["user1"]["dates_old"]
        assert "2/25" in result["user1"]["dates_old"]
        # 신약: 2/20 + 2/21~3/2
        assert "2/20" in result["user1"]["dates_new"]
        assert "3/2" in result["user1"]["dates_new"]

    def test_멀티라인_날짜별_트랙_분리_dual(self):
        """2/26 구약 🍚 / 3/3 신약 🍚"""
        rows = [
            ("user1", "2/26 구약 🍚\n3/3 신약 🍚"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "user1" in result
        assert "2/26" in result["user1"]["dates_old"]
        assert "2/26" not in result["user1"]["dates_new"]
        assert "3/3" in result["user1"]["dates_new"]
        assert "3/3" not in result["user1"]["dates_old"]

    def test_멀티라인_single_모드(self):
        rows = [
            ("user1", "3/6 😀\n3/7 😀"),
        ]
        result = analyze_chat(rows=rows, track_mode="single", part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates"]
        assert "3/7" in result["user1"]["dates"]

    def test_단일라인__변경_없음(self):
        rows = [
            ("user1", "3/6 구약 신약 😀"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates_old"]
        assert "3/6" in result["user1"]["dates_new"]

    def test_멀티라인_빈줄_포함(self):
        """2/28 구약 신약 (무표정) / / 3/2 구약 신약 (무표정)"""
        rows = [
            ("광천 강창우", "2/28 구약 신약  (무표정)\n\n3/2 구약 신약  (무표정)"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "강창우" in result
        assert "2/28" in result["강창우"]["dates_old"]
        assert "3/2" in result["강창우"]["dates_old"]

    def test_멀티라인_마지막줄만_이모지__전체_적용(self):
        """이민재 케이스: 2/27 구약신약 / 2/28 구약 / 3/2 구약 신약 🍇"""
        rows = [
            ("user1", "2/26 구약 신약 🍇"),
            ("user1", "2/27 구약신약\n2/28 구약 \n3/2 구약 신약 🍇"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "user1" in result
        assert "2/27" in result["user1"]["dates_old"]
        assert "2/27" in result["user1"]["dates_new"]
        assert "2/28" in result["user1"]["dates_old"]
        assert "3/2" in result["user1"]["dates_old"]
        assert "3/2" in result["user1"]["dates_new"]

    def test_멀티라인_첫줄만_이모지__전체_적용(self):
        rows = [
            ("user1", "3/6 😀\n3/7"),
        ]
        result = analyze_chat(rows=rows, part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates"]
        assert "3/7" in result["user1"]["dates"]


class TestAnalyzeChatEmojiChange:
    """사용자가 이모지를 변경한 경우 양쪽 모두 인식하는 테스트."""

    def test_이모지_변경__양쪽_카운트(self):
        """이창원 케이스: 🍯 → ⭐️ 변경 후에도 양쪽 다 인식."""
        rows = [
            ("user1", "2/2 구약 신약 🍯"),
            ("user1", "2/3 구약 신약 🍯"),
            ("user1", "2/4 구약 신약 ⭐️"),
            ("user1", "2/5 구약 신약 ⭐️"),
        ]
        result = analyze_chat(rows=rows, track_mode="dual", part=1)
        assert "user1" in result
        assert result["user1"]["dates_old"] == {"2/2", "2/3", "2/4", "2/5"}
        assert result["user1"]["dates_new"] == {"2/2", "2/3", "2/4", "2/5"}

    def test_이모지_변경__대표_이모지는_최다(self):
        """대표 이모지는 가장 많이 사용한 것."""
        rows = [
            ("user1", "2/2 😀"),
            ("user1", "2/3 😀"),
            ("user1", "2/4 😀"),
            ("user1", "2/5 🔥"),
        ]
        result = analyze_chat(rows=rows, part=1)
        assert result["user1"]["emoji"] == "😀"

    def test_이모지_변경__single_모드(self):
        rows = [
            ("user1", "3/6 😀"),
            ("user1", "3/7 🔥"),
        ]
        result = analyze_chat(rows=rows, part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates"]
        assert "3/7" in result["user1"]["dates"]


class TestAnalyzeChatConsecutiveMessageWithoutEmoji:
    """같은 사용자가 연속으로 보낸 메시지에서 이모지 생략 시 허용 테스트."""

    def _make_csv(self, rows):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        for row in rows:
            writer.writerow(row)
        return output.getvalue()

    def test_연속_메시지_이모지_생략__날짜_카운트(self):
        """강창우 케이스: 이모지 포함 메시지 직후 이모지 없는 메시지도 카운트."""
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/6 구약 신약 😀"],
            ["2024-01-01", "user1", "3/7 구약"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates"]
        assert "3/7" in result["user1"]["dates"]

    def test_비연속_메시지_이모지_생략__카운트_안됨(self):
        """다른 사용자 메시지가 사이에 있으면 이모지 없는 메시지는 무시."""
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/6 구약 신약 😀"],
            ["2024-01-01", "user2", "3/6 구약 🔥"],
            ["2024-01-01", "user1", "3/7 구약"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates"]
        assert "3/7" not in result["user1"]["dates"]

    def test_연속_메시지_이모지_생략__dual_모드(self):
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/6 구약 신약 😀"],
            ["2024-01-01", "user1", "3/7 구약"],
        ])
        result = analyze_chat(csv_text, track_mode="dual", part=1)
        assert "user1" in result
        assert "3/6" in result["user1"]["dates_old"]
        assert "3/6" in result["user1"]["dates_new"]
        assert "3/7" in result["user1"]["dates_old"]

    def test_이모지_없고_날짜도_없는_메시지__무시(self):
        """날짜 없는 메시지는 연속이더라도 무시."""
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/6 구약 신약 😀"],
            ["2024-01-01", "user1", "안녕하세요"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"3/6"}

    def test_연속_이모지_생략_후_다시_이모지_포함(self):
        """이모지 생략 메시지 후 다시 이모지 포함 메시지가 오는 경우."""
        csv_text = self._make_csv([
            ["날짜", "이름", "메시지"],
            ["2024-01-01", "user1", "3/6 구약 신약 😀"],
            ["2024-01-01", "user1", "3/7 구약"],
            ["2024-01-02", "user1", "3/9 구약 신약 😀"],
        ])
        result = analyze_chat(csv_text, part=1)
        assert "user1" in result
        assert result["user1"]["dates"] == {"3/6", "3/7", "3/9"}


class TestNormalizeUserName:
    def test_숫자_제거(self):
        assert normalize_user_name("김신영99") == "김신영"

    def test_영어_제거(self):
        assert normalize_user_name("홍길동ABC") == "홍길동"

    def test_공백_제거(self):
        assert normalize_user_name("홍 길 동") == "홍길동"

    def test_이모지_제거(self):
        assert normalize_user_name("🍯김신영") == "김신영"

    def test_키워드_제거__광천(self):
        assert normalize_user_name("광천유영훈") == "유영훈"

    def test_키워드_제거__누나(self):
        assert normalize_user_name("예슬누나") == "예슬"

    def test_키워드_제거__오빠(self):
        assert normalize_user_name("철수오빠") == "철수"

    def test_키워드_제거__언니(self):
        assert normalize_user_name("영희언니") == "영희"

    def test_복합__이모지_숫자_영어_공백_키워드(self):
        assert normalize_user_name("🍯 광천 유영훈 99 ABC") == "유영훈"

    def test_모두_제거되면__원본_반환(self):
        assert normalize_user_name("ABC 123") == "ABC 123"

    def test_형_공백포함_제거(self):
        assert normalize_user_name("철수 형") == "철수"

    def test_형_붙어있으면_유지(self):
        assert normalize_user_name("철수형") == "철수형"

    def test_이름에_형_포함__유지(self):
        assert normalize_user_name("김도형") == "김도형"

    def test_한글만__그대로(self):
        assert normalize_user_name("김철수") == "김철수"

    def test_님_붙은_4글자__님_제거(self):
        # 닉네임 자체를 "광천 98 이창원님"으로 지은 경우
        assert normalize_user_name("광천 98 이창원님") == "이창원"

    def test_님_붙은_3글자__유지(self):
        assert normalize_user_name("김하님") == "김하님"

    def test_님으로_안_끝나는_4글자__유지(self):
        assert normalize_user_name("남궁민수") == "남궁민수"


class TestResolveUnknownUsers:
    def test_기본_매칭__이모티콘으로_실제_사용자_식별(self):
        rows = [
            ("(알수없음)", "2/2 구약 신약 🌗"),
            ("(알수없음)", "2/3 구약 신약🌗"),
            ("조예진", "4/3 구약 신약🌗"),
        ]
        result = resolve_unknown_users(rows)
        assert result[0] == ("조예진", "2/2 구약 신약 🌗")
        assert result[1] == ("조예진", "2/3 구약 신약🌗")
        assert result[2] == ("조예진", "4/3 구약 신약🌗")

    def test_다중_매칭__서로_다른_이모티콘_각각_다른_사용자(self):
        rows = [
            ("(알수없음)", "2/2 🌗"),
            ("(알수없음)", "2/3 🔥"),
            ("조예진", "4/3 🌗"),
            ("김철수", "4/3 🔥"),
        ]
        result = resolve_unknown_users(rows)
        assert result[0] == ("조예진", "2/2 🌗")
        assert result[1] == ("김철수", "2/3 🔥")

    def test_모호한_경우__같은_이모티콘_2명이면_교체하지_않음(self):
        rows = [
            ("(알수없음)", "2/2 🌗"),
            ("조예진", "4/3 🌗"),
            ("김철수", "4/4 🌗"),
        ]
        result = resolve_unknown_users(rows)
        assert result[0] == ("(알수없음)", "2/2 🌗")

    def test_매칭_실패__이모티콘_없는_메시지는_그대로_유지(self):
        rows = [
            ("(알수없음)", "사진을 보냈습니다."),
            ("조예진", "4/3 🌗"),
        ]
        result = resolve_unknown_users(rows)
        assert result[0] == ("(알수없음)", "사진을 보냈습니다.")

    def test_알수없음_없으면_변경_없음(self):
        rows = [
            ("조예진", "4/3 🌗"),
            ("김철수", "4/3 🔥"),
        ]
        result = resolve_unknown_users(rows)
        assert result == rows

    def test_매칭되지_않는_이모티콘은_그대로_유지(self):
        rows = [
            ("(알수없음)", "2/2 🎈"),
            ("조예진", "4/3 🌗"),
        ]
        result = resolve_unknown_users(rows)
        assert result[0] == ("(알수없음)", "2/2 🎈")


class TestApplyMessageCorrections:
    """설정 기반 메시지 오타 교정."""

    _RULE = {
        "room": "🍯 2026 성경일독 PART 2",
        "user": "유재희",
        "find": "9/11-13",
        "replace": "6/11-13",
    }

    def test_방_사람_문자열_모두_일치__교정_적용(self):
        rows = [("96 유재희", "9/11-13 🍚")]

        result = apply_message_corrections(rows, "🍯 2026 성경일독 PART 2", [self._RULE])

        assert result == [("96 유재희", "6/11-13 🍚")]

    def test_다른_방__교정_미적용(self):
        rows = [("96 유재희", "9/11-13 🍚")]

        result = apply_message_corrections(rows, "🍯 2026 성경일독 행정국", [self._RULE])

        assert result == rows

    def test_다른_사람__교정_미적용(self):
        rows = [("95 전주호", "9/11-13 🍚")]

        result = apply_message_corrections(rows, "🍯 2026 성경일독 PART 2", [self._RULE])

        assert result == rows

    def test_다른_메시지__교정_미적용(self):
        rows = [("96 유재희", "9/4 🍚")]

        result = apply_message_corrections(rows, "🍯 2026 성경일독 PART 2", [self._RULE])

        assert result == rows

    def test_교정_목록_비어있음__원본_그대로(self):
        rows = [("96 유재희", "9/11-13 🍚")]

        assert apply_message_corrections(rows, "아무방", []) is rows


class TestAnalyzeChatFutureDates:
    """오늘 이후 날짜는 오타로 보고 집계에서 제외한다."""

    def _analyze_on(self, rows, today):
        with patch("app.schedule.today_kst", return_value=today):
            return analyze_chat(rows=rows, part=2)

    def test_미래_날짜__집계_제외(self):
        rows = [("u", "6/8 🍚"), ("u", "9/11 🍚")]

        result = self._analyze_on(rows, datetime.date(2026, 9, 5))

        assert result["u"]["dates"] == {"6/8"}

    def test_오늘_날짜__집계_포함(self):
        rows = [("u", "9/5 🍚")]

        result = self._analyze_on(rows, datetime.date(2026, 9, 5))

        assert result["u"]["dates"] == {"9/5"}

    def test_과거_날짜만__전부_집계(self):
        rows = [("u", "6/8 🍚"), ("u", "6/9 🍚")]

        result = self._analyze_on(rows, datetime.date(2026, 9, 5))

        assert result["u"]["dates"] == {"6/8", "6/9"}


class TestNoticeNotCountedAsCertification:
    """방장의 진도 공지는 본인 인증으로 집계하지 않는다."""

    def test_본인_인증_직후_공지__인증으로_집계되지_않음(self):
        # 연속 메시지 이모티콘 생략 허용 규칙에 공지가 걸리던 버그
        rows = [
            ("방장", "6/8 🥑"),
            ("방장", "🗓️ 6/9\n예레미야 1-5"),
        ]

        result = analyze_chat(rows=rows, part=2)

        assert result["방장"]["dates"] == {"6/8"}

    def test_공지_끝의_이모지가_줄마다_붙어도__집계되지_않음(self):
        # 멀티라인 분리 시 끝 이모지가 공지 줄에 전파되던 버그
        rows = [
            ("방장", "6/8 🙌"),
            ("방장", "🗓️ 6/9\n예레미야 1-5\n\n다들 화이팅! 🙌"),
        ]

        result = analyze_chat(rows=rows, part=2)

        assert result["방장"]["dates"] == {"6/8"}

    def test_공지가_아닌_일반_인증은_그대로_집계(self):
        rows = [("참여자", "6/8 🍉"), ("참여자", "6/9 🍉")]

        result = analyze_chat(rows=rows, part=2)

        assert result["참여자"]["dates"] == {"6/8", "6/9"}

    def test_책_이름이_들어간_인증__집계됨(self):
        # 공지 머리표가 없으면 책 이름이 있어도 인증이다
        rows = [("홍지혜", "6/8 야고보서 1💌"), ("홍지혜", "6/9 야고보서 2💌")]

        result = analyze_chat(rows=rows, part=2)

        assert result["홍지혜"]["dates"] == {"6/8", "6/9"}

    def test_이모지가_첫줄에만_있는_멀티라인_인증__두_줄_모두_집계(self):
        rows = [("이준명", "6/8 구약 신약 🦭\n6/9 구약")]

        result = analyze_chat(rows=rows, track_mode="dual", part=2)

        assert result["이준명"]["dates_old"] == {"6/8", "6/9"}


class TestMessageCorrectionNth:
    """같은 문자열이 여러 번 나올 때 n번째만 교정한다."""

    _RULE = {
        "room": "신약일독 파트 2",
        "user": "강진서",
        "find": "7/6🌱",
        "replace": "7/7🌱",
        "nth": 2,
    }

    def test_두번째_일치만_교정(self):
        rows = [
            ("강진서", "7/6🌱"),
            ("박다균", "7/6🧋"),
            ("강진서", "7/6🌱"),
        ]

        result = apply_message_corrections(rows, "신약일독 파트 2", [self._RULE])

        assert result == [("강진서", "7/6🌱"), ("박다균", "7/6🧋"), ("강진서", "7/7🌱")]

    def test_일치가_한_번뿐이면__교정_안_함(self):
        rows = [("강진서", "7/6🌱")]

        result = apply_message_corrections(rows, "신약일독 파트 2", [self._RULE])

        assert result == rows

    def test_nth_없으면__모든_일치_교정(self):
        rule = {k: v for k, v in self._RULE.items() if k != "nth"}
        rows = [("강진서", "7/6🌱"), ("강진서", "7/6🌱")]

        result = apply_message_corrections(rows, "신약일독 파트 2", [rule])

        assert result == [("강진서", "7/7🌱"), ("강진서", "7/7🌱")]

    def test_다른_사람_메시지는_순번에_포함되지_않음(self):
        rows = [
            ("박다균", "7/6🌱"),
            ("강진서", "7/6🌱"),
            ("강진서", "7/6🌱"),
        ]

        result = apply_message_corrections(rows, "신약일독 파트 2", [self._RULE])

        assert result[0] == ("박다균", "7/6🌱")
        assert result[2] == ("강진서", "7/7🌱")


class TestAnnouncementNotUsedForEmoji:
    """규칙 안내의 예시 이모티콘이 대표 이모티콘으로 잡히지 않는다."""

    _ANNOUNCEMENT = (
        "✔️ 2026 꿀성경 진행 방식 안내\n"
        "① 매일 인증 방법\n"
        "- 타인과 중복되지 않는 이모티콘을 지정하여 사용\n"
        "- 예시: 2/12🐷"
    )

    def test_안내의_예시_이모티콘은_후보에서_제외(self):
        # 실제 인증이 적은 방장이 예시 이모티콘을 배정받던 버그
        rows = [
            ("방장", self._ANNOUNCEMENT),
            ("방장", self._ANNOUNCEMENT),
            ("방장", "6/8-9 🫧"),
            ("방장", "6/10 🫧"),
        ]

        result = analyze_chat(rows=rows, part=2)

        assert result["방장"]["emoji"] == "🫧"
        assert result["방장"]["dates"] == {"6/8", "6/9", "6/10"}

    def test_안내_메시지의_날짜는_집계되지_않음(self):
        rows = [("방장", self._ANNOUNCEMENT), ("방장", "6/8 🫧")]

        result = analyze_chat(rows=rows, part=2)

        assert result["방장"]["dates"] == {"6/8"}

    def test_안내가_없으면_기존과_동일(self):
        rows = [("참여자", "6/8 🍉"), ("참여자", "6/9 🍉")]

        result = analyze_chat(rows=rows, part=2)

        assert result["참여자"]["emoji"] == "🍉"

    def test_꿀성경_규칙_안내의_예시도_인증이_아님(self):
        # 교육국이 연 방은 "꿀성경 진행 방식 안내" 대신 "꿀성경 규칙"으로 안내한다
        rules = (
            "안녕하세요 교육국입니다 !\n"
            "✔️ 꿀성경 규칙\n"
            "① 매일 인증 방법\n"
            "- 예시: 10/12🐷"
        )
        rows = [("방장", rules), ("참여자", "10/12 🍉")]

        result = analyze_chat(rows=rows, part=3)

        assert "방장" not in result
        assert result["참여자"]["dates"] == {"10/12"}
