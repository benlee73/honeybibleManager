import csv
import io
import re
import unicodedata

from app.date_parser import DATE_TIME_PATTERN, has_leading_tilde_catchup, parse_dates
from app.emoji import extract_trailing_emoji, is_emoji_component, normalize_emoji
from app.logger import get_logger
from app.schedule import (
    BIBLE_DATES,
    BIBLE_PART_DATES,
    NT_DATES,
    NT_PART_DATES,
    detect_schedule,
    get_schedule_start,
    resolve_part,
    without_future,
)

# 출력 함수를 output_builder에서 re-export (하위호환)
from app.output_builder import (  # noqa: F401
    apply_sheet_style as _apply_sheet_style,
    build_dual_preview_data,
    build_output_csv,
    build_output_xlsx,
    build_preview_data,
    sort_dates,
    _add_meta_sheet,
)
from app.style_constants import COL_PAD, ROW_PAD  # noqa: F401

logger = get_logger("analyzer")

MAX_DATES_PER_MESSAGE = 30
MAX_CATCHUP_DATES_PER_MESSAGE = 45

UNKNOWN_NAME = "(알수없음)"  # normalize_user_name 적용 후의 값


def resolve_unknown_users(rows):
    """(알 수 없음) 메시지를 이모티콘 기반으로 실제 사용자에 매칭하여 교체한다.

    프로필 변경으로 "(알 수 없음)"이 된 메시지의 이모티콘을 분석하여,
    같은 이모티콘을 사용하는 실제 사용자가 있으면 username을 교체한다.
    같은 이모티콘을 2명 이상 사용하면 모호하므로 교체하지 않는다.
    """
    unknown_exists = any(user == UNKNOWN_NAME for user, _ in rows)
    if not unknown_exists:
        return rows

    # 1단계: 실제 사용자별 emoji_key → 사용자 셋 구축
    emoji_to_users = {}
    for user, message in rows:
        if user == UNKNOWN_NAME:
            continue
        emoji = extract_trailing_emoji(message)
        if emoji and parse_dates(message):
            key = normalize_emoji(emoji)
            emoji_to_users.setdefault(key, set()).add(user)

    # 1:1 매핑만 유효 (같은 이모티콘을 2명 이상 사용하면 모호)
    unique_emoji_map = {
        key: next(iter(users))
        for key, users in emoji_to_users.items()
        if len(users) == 1
    }

    # 2단계: (알수없음) 메시지의 이모티콘으로 실제 사용자 매칭 및 교체
    resolved = {}
    new_rows = []
    for user, message in rows:
        if user == UNKNOWN_NAME:
            emoji = extract_trailing_emoji(message)
            if emoji:
                key = normalize_emoji(emoji)
                matched = unique_emoji_map.get(key)
                if matched:
                    resolved[key] = matched
                    new_rows.append((matched, message))
                    continue
        new_rows.append((user, message))

    if resolved:
        for key, matched in resolved.items():
            logger.info("(알 수 없음) 매칭: 이모티콘 %s → %s", key, matched)
    else:
        logger.info("(알 수 없음) 매칭 실패: 일치하는 이모티콘을 가진 사용자 없음")

    return new_rows

_STRIP_WORDS = ("맑은샘", "광천", "누나", "오빠", "언니", " 형")
_STRIP_SUFFIXES = ()


def normalize_user_name(name: str) -> str:
    """이름에서 숫자·이모티콘·영어·공백·특정 키워드를 제거하여 한글 이름만 남긴다."""
    result = name
    for word in _STRIP_WORDS:
        result = result.replace(word, "")
    for suffix in _STRIP_SUFFIXES:
        result = result.removesuffix(suffix)
    result = "".join(
        ch for ch in result
        if not is_emoji_component(ch)
        and not ch.isdigit()
        and not ch.isspace()
        and not ("A" <= ch <= "Z" or "a" <= ch <= "z")
    )
    # 닉네임을 "이창원님"처럼 지은 경우. 접미사로 무조건 떼면 "김하님" 같은 실명이
    # 깨지므로("형" 접미사 때 김도형이 깨진 전례) 3글자 이름 + 님인 4글자만 뗀다.
    if len(result) == 4 and result.endswith("님"):
        result = result[:-1]
    return result if result else name


def _max_date(dates):
    best = None
    for d in dates:
        try:
            month, day = d.split("/")
            t = (int(month), int(day))
        except (ValueError, TypeError):
            continue
        if best is None or t > best:
            best = t
    return best


def decode_payload(payload):
    for encoding in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
        try:
            result = payload.decode(encoding)
            logger.info("인코딩 감지: %s (%d bytes → %d chars)", encoding, len(payload), len(result))
            return result
        except UnicodeDecodeError:
            continue
    logger.warning("인코딩 감지 실패 — utf-8 errors=replace로 폴백 (%d bytes)", len(payload))
    return payload.decode("utf-8", errors="replace")


# 하위호환 alias
decode_csv_payload = decode_payload


def iter_data_rows(reader):
    first_row = next(reader, None)
    if first_row is None:
        return
    if first_row and not DATE_TIME_PATTERN.match(first_row[0].strip()):
        pass
    else:
        yield first_row
    for row in reader:
        yield row


def choose_assigned_emoji(counts, order):
    if not counts:
        return ""
    max_count = max(counts.values())
    for emoji in order:
        if counts.get(emoji) == max_count:
            return emoji
    return next(iter(counts.keys()))


def message_contains_emoji(message, emoji_key, emoji_raw):
    if emoji_raw and emoji_raw in message:
        return True
    normalized_message = normalize_emoji(message)
    return emoji_key in normalized_message


def _is_too_many_dates(message, dates):
    limit = (
        MAX_CATCHUP_DATES_PER_MESSAGE
        if has_leading_tilde_catchup(message)
        else MAX_DATES_PER_MESSAGE
    )
    return len(dates) > limit


# 진도 공지 머리표. 방장이 매일 올리는 안내라 인증이 아니다.
_NOTICE_MARK = "\U0001F5D3"  # 🗓


# 규칙 안내 메시지. "예시: 2/12🐷" 줄이 멀티라인 분리 후 인증처럼 취급되어
# 방장의 대표 이모티콘이 예시 이모티콘으로 잡히는 문제가 있었다.
# 교육국이 연 방은 "꿀성경 규칙"으로 안내한다.
_ANNOUNCEMENT_MARKS = ("꿀성경 진행 방식 안내", "꿀성경 규칙")


def is_announcement(message):
    """방 규칙 안내 메시지인지."""
    return any(mark in (message or "") for mark in _ANNOUNCEMENT_MARKS)


def is_notice(message):
    """진도 공지 메시지인지. 방장이 인증도 하는 방에서 공지가 인증으로 잡히는 것을 막는다."""
    return (message or "").lstrip().startswith(_NOTICE_MARK)


# PART 3 투트랙 방은 두 트랙 모두 신약 책을 읽어 "신약1"(성경일독 트랙, 마태복음~)·
# "신약2"(신약일독 트랙, 빌립보서~)로 인증한다. "신약"만 보면 성경일독 트랙이 통째로 빠진다.
_NUMBERED_NT_TRACK = re.compile(r"신약([12])(?!\d)")


def extract_tracks(message):
    tracks = set()
    if "구약" in message:
        tracks.add("old")
    for number in _NUMBERED_NT_TRACK.findall(message):
        tracks.add("old" if number == "1" else "new")
    if "신약" in _NUMBERED_NT_TRACK.sub("", message):
        tracks.add("new")
    if not tracks:
        tracks = {"old", "new"}
    return tracks


def parse_csv_rows(csv_text):
    """CSV 텍스트를 파싱하여 (user, message) 튜플 리스트를 반환한다."""
    rows = []
    total_rows = 0
    skip_short = 0
    skip_empty = 0
    reader = csv.reader(io.StringIO(csv_text, newline=""))
    for row in iter_data_rows(reader):
        total_rows += 1
        if not row or len(row) < 3:
            skip_short += 1
            continue
        user = row[1].strip()
        message = row[2].strip()
        if not user or not message:
            skip_empty += 1
            continue
        rows.append((user, message))
    logger.info("CSV 파싱: 전체 %d행, 유효 %d행 (컬럼 부족 %d행, 빈 값 %d행 스킵)",
                total_rows, len(rows), skip_short, skip_empty)
    return rows


def apply_message_corrections(rows, room_name, corrections):
    """설정에 등록된 오타 교정을 메시지에 적용한다.

    카톡방에서 이미 지나간 인증의 오타는 본인이 재인증하지 않으면 고칠 방법이
    없어서, 방·사람·문자열 3중으로 좁힌 교정 목록을 설정에 둔다.

    같은 사람이 같은 문자열을 여러 번 보냈고 그중 하나만 오타인 경우
    (예: 7/6에 올린 정상 인증과 7/7에 잘못 올린 "7/6🌱"), 규칙에 nth를 주면
    n번째로 일치하는 메시지에만 적용한다.
    """
    if not corrections:
        return rows

    room = unicodedata.normalize("NFC", room_name or "")
    applied = []
    corrected = []
    match_counts = {}
    for user, message in rows:
        for index, rule in enumerate(corrections):
            find = rule.get("find")
            if not find or find not in message:
                continue
            if rule.get("room") and unicodedata.normalize("NFC", rule["room"]) not in room:
                continue
            if rule.get("user") and rule["user"] not in user:
                continue
            seen = match_counts.get(index, 0) + 1
            match_counts[index] = seen
            nth = rule.get("nth")
            if nth is not None and seen != nth:
                continue
            message = message.replace(find, rule.get("replace", ""))
            applied.append((user, find, rule.get("replace", "")))
        corrected.append((user, message))

    for user, find, replace in applied:
        logger.info("메시지 교정: %s — %r → %r", user, find, replace)
    return corrected


def analyze_chat(csv_text=None, track_mode="single", rows=None, part=None):
    if rows is None:
        rows = parse_csv_rows(csv_text or "")

    # 사용자 이름 정규화
    rows = [(normalize_user_name(user), message) for user, message in rows]

    # (알 수 없음) 사용자 이모티콘 기반 매칭
    rows = resolve_unknown_users(rows)

    # 규칙 안내는 멀티라인 분리 전에 걸러야 한다 (분리 후에는 표식이 사라진다)
    rows = [(user, message) for user, message in rows if not is_announcement(message)]

    # 멀티라인 메시지를 줄별로 분리 (각 줄이 독립적인 날짜+트랙 인증인 경우 대응)
    # 전체 메시지에 이모지가 있으면 이모지 없는 줄에도 붙여준다
    expanded_rows = []
    for user, message in rows:
        lines = message.split("\n")
        if len(lines) > 1:
            msg_emoji = extract_trailing_emoji(message)
            for line in lines:
                line = line.strip()
                if line:
                    if msg_emoji and not extract_trailing_emoji(line):
                        line = line + " " + msg_emoji
                    expanded_rows.append((user, line))
        else:
            expanded_rows.append((user, message))
    before_count = len(rows)
    rows = expanded_rows
    if len(rows) != before_count:
        logger.info("멀티라인 분리: %d행 → %d행", before_count, len(rows))

    logger.info("파싱된 메시지 수: %d, 트랙 모드: %s", len(rows), track_mode)
    if not rows:
        logger.warning("파싱된 메시지가 0건 — 파일 형식이나 인코딩을 확인하세요")
        return {}

    unique_users = {user for user, _ in rows}
    logger.info("메시지 발신자 수: %d명 (%s)", len(unique_users),
                ", ".join(sorted(unique_users)[:10]) + ("..." if len(unique_users) > 10 else ""))

    emoji_counts = {}
    emoji_order = {}
    emoji_raw = {}

    skip_no_date = 0
    skip_too_many_dates = 0
    skip_no_emoji = 0

    for user, message in rows:
        if is_notice(message):
            continue
        dates = parse_dates(message)
        if not dates:
            skip_no_date += 1
            continue
        if _is_too_many_dates(message, dates):
            skip_too_many_dates += 1
            continue
        trailing_emoji = extract_trailing_emoji(message)
        if not trailing_emoji:
            skip_no_emoji += 1
            continue
        emoji_key = normalize_emoji(trailing_emoji)
        counts = emoji_counts.setdefault(user, {})
        counts[emoji_key] = counts.get(emoji_key, 0) + 1
        order = emoji_order.setdefault(user, [])
        if emoji_key not in order:
            order.append(emoji_key)
        raw_map = emoji_raw.setdefault(user, {})
        if emoji_key not in raw_map:
            raw_map[emoji_key] = trailing_emoji

    logger.info(
        "이모지 감지 단계 — 날짜 없음: %d건, 날짜 과다(일반 >%d, catch-up >%d): %d건, 이모지 없음: %d건",
        skip_no_date, MAX_DATES_PER_MESSAGE, MAX_CATCHUP_DATES_PER_MESSAGE,
        skip_too_many_dates, skip_no_emoji,
    )

    user_emojis = {}
    for user, counts in emoji_counts.items():
        order = emoji_order.get(user, [])
        emoji_key = choose_assigned_emoji(counts, order)
        if not emoji_key:
            continue
        emoji_value = emoji_raw.get(user, {}).get(emoji_key, emoji_key)
        # 모든 이모지를 저장하여 이모지 변경 사용자도 인식
        all_keys = list(counts.keys())
        all_raw = emoji_raw.get(user, {})
        user_emojis[user] = {
            "emoji_key": emoji_key,
            "emoji": emoji_value,
            "all_keys": all_keys,
            "all_raw": all_raw,
        }

    logger.info("이모지 할당된 사용자: %d명", len(user_emojis))
    if not user_emojis:
        logger.warning(
            "이모지 할당된 사용자가 0명 — 메시지에 날짜+이모지 조합이 없습니다. "
            "샘플 메시지(처음 5건): %s",
            [msg[:80] for _, msg in rows[:5]],
        )
        return {}
    for user, info in sorted(user_emojis.items()):
        logger.debug("  %s → %s", user, info["emoji"])

    if track_mode == "dual":
        part = resolve_part(part)
        schedule_old = BIBLE_PART_DATES[part - 1]
        schedule_new = NT_PART_DATES[part - 1]
        schedule_start_old = get_schedule_start(schedule_old)
        schedule_start_new = get_schedule_start(schedule_new)
        # 시작일 조회는 원본 진도표로 끝났으므로 이후 판정은 미래 날짜를 뺀 집합으로 한다
        schedule_old = without_future(schedule_old)
        schedule_new = without_future(schedule_new)
        logger.info(
            "듀얼 모드 — PART %d (구약 %d개, 신약 %d개)",
            part, len(schedule_old), len(schedule_new),
        )
    else:
        schedule = detect_schedule(rows, part=part)
        schedule_start = get_schedule_start(schedule) if schedule is not None else None
        # 시작일 조회는 원본 진도표로 끝났으므로 이후 판정은 미래 날짜를 뺀 집합으로 한다
        schedule = without_future(schedule)
        if schedule is not None:
            logger.info("싱글 모드 — 진도표 감지됨 (유효 날짜 %d개)", len(schedule))
        else:
            logger.info("싱글 모드 — 진도표 미감지 (날짜 필터 미적용)")

    users = {}
    user_last_date = {}
    skip_no_assigned = 0
    skip_emoji_mismatch = 0
    skip_no_dates_2 = 0
    skip_too_many_dates_2 = 0
    skip_schedule_filter = 0
    skip_no_track = 0
    prev_matched_user = None

    for user, message in rows:
        if is_notice(message):
            prev_matched_user = None
            continue
        assigned = user_emojis.get(user)
        if not assigned:
            skip_no_assigned += 1
            prev_matched_user = None
            continue
        has_emoji = any(
            message_contains_emoji(message, k, assigned["all_raw"].get(k))
            for k in assigned["all_keys"]
        )
        if not has_emoji:
            # 같은 사용자가 연속으로 보낸 메시지이고 날짜가 있으면 허용
            if user == prev_matched_user and parse_dates(message):
                logger.debug("연속 메시지 이모지 생략 허용: %s → %s", user, message[:40])
            else:
                skip_emoji_mismatch += 1
                prev_matched_user = None
                continue
        else:
            prev_matched_user = user

        if track_mode == "dual":
            tracks = extract_tracks(message)
            if not tracks:
                skip_no_track += 1
                continue
            last_old = user_last_date.get((user, "old"))
            last_new = user_last_date.get((user, "new"))
            if tracks == {"old"}:
                last_date = last_old
            elif tracks == {"new"}:
                last_date = last_new
            else:
                if last_old is not None and last_new is not None:
                    last_date = min(last_old, last_new)
                else:
                    last_date = last_old or last_new
            entry = users.get(user)
            if entry:
                if tracks == {"old"}:
                    user_dates = entry.get("dates_old", set())
                elif tracks == {"new"}:
                    user_dates = entry.get("dates_new", set())
                else:
                    user_dates = entry.get("dates_old", set()) | entry.get("dates_new", set())
            else:
                user_dates = None
            if tracks == {"new"}:
                track_start = schedule_start_new
            else:
                track_start = schedule_start_old
            dates = parse_dates(
                message,
                last_date=last_date,
                user_dates=user_dates,
                schedule_start=track_start,
            )
        else:
            last_date = user_last_date.get(user)
            entry = users.get(user)
            user_dates = entry.get("dates") if entry else None
            dates = parse_dates(
                message,
                last_date=last_date,
                user_dates=user_dates,
                schedule_start=schedule_start,
            )

        if not dates:
            skip_no_dates_2 += 1
            continue
        if (
            not has_leading_tilde_catchup(message)
            and len(dates) > MAX_DATES_PER_MESSAGE
        ):
            skip_too_many_dates_2 += 1
            continue
        if track_mode == "dual":
            dates_old = [d for d in dates if d in schedule_old] if "old" in tracks else []
            dates_new = [d for d in dates if d in schedule_new] if "new" in tracks else []
            if not dates_old and not dates_new:
                skip_schedule_filter += 1
                continue
            if _is_too_many_dates(message, list(set(dates_old) | set(dates_new))):
                skip_too_many_dates_2 += 1
                continue
            entry = users.setdefault(
                user,
                {"dates_old": set(), "dates_new": set(), "emoji": assigned["emoji"]},
            )
            for date_value in dates_old:
                entry["dates_old"].add(date_value)
            for date_value in dates_new:
                entry["dates_new"].add(date_value)
            if dates_old:
                md = _max_date(dates_old)
                if md:
                    prev = user_last_date.get((user, "old"))
                    if prev is None or md > prev:
                        user_last_date[(user, "old")] = md
            if dates_new:
                md = _max_date(dates_new)
                if md:
                    prev = user_last_date.get((user, "new"))
                    if prev is None or md > prev:
                        user_last_date[(user, "new")] = md
        else:
            if schedule is not None:
                filtered_dates = [d for d in dates if d in schedule]
                if not filtered_dates and dates:
                    skip_schedule_filter += 1
                dates = filtered_dates
            if not dates:
                continue
            if _is_too_many_dates(message, dates):
                skip_too_many_dates_2 += 1
                continue
            entry = users.setdefault(
                user,
                {"dates": set(), "emoji": assigned["emoji"]},
            )
            for date_value in dates:
                entry["dates"].add(date_value)
            md = _max_date(dates)
            if md:
                prev = user_last_date.get(user)
                if prev is None or md > prev:
                    user_last_date[user] = md

    logger.info(
        "날짜 수집 단계 — 이모지 미할당: %d건, 이모지 불일치: %d건, "
        "날짜 없음: %d건, 날짜 과다: %d건, 진도표 필터링: %d건%s",
        skip_no_assigned, skip_emoji_mismatch,
        skip_no_dates_2, skip_too_many_dates_2, skip_schedule_filter,
        f", 트랙 미지정(구약/신약): {skip_no_track}건" if track_mode == "dual" else "",
    )
    logger.info("최종 분석 결과: %d명", len(users))
    if not users:
        logger.warning(
            "분석 결과 0명 — 이모지 할당자 %d명 중 유효 날짜를 가진 사용자가 없습니다",
            len(user_emojis),
        )

    return users
