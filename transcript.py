"""학업성적확인서(xlsx) 읽기. 모델을 쓰지 않으며 학번·성명·생년월일은 결과에 담지 않음.
과목별 학점을 직접 합산한 뒤 확인서에 적힌 합계와 비교하고, 다르면 판정하지 않도록 오류를 냄.
"""
import re
from openpyxl import load_workbook

# 이수구분 → 합산 항목. "복수"·"부전"·"특화"는 실물에서 확인하지 못한 추정 표기
CATEGORY = {"교필": "교양", "교선": "교양", "계공": "계열공통", "전필": "전공", "전선": "전공",
            "일선": "일반선택", "복수": "복수전공", "부전": "부전공", "특화": "특화전공"}
SUMMARY = {"교양": "교양", "전공": "전공", "계공": "계열공통", "일선": "일반선택",
           "복수": "복수전공", "부전공": "부전공", "특화": "특화전공"}  # 확인서 오른쪽 합계표의 이름
MULTI = ("복수전공", "부전공", "특화전공", "마이크로전공")
CREDIT = re.compile(r"(\()?\s*(\d*\.\d+|\d+)\s*(\))?")
TERM = re.compile(r"(\d{4})학년도\s*(\S*학기)\s*(수강신청)?")
COURSE = re.compile(r"([A-Z]{2}\w{4,5})\s")


class TranscriptError(ValueError):
    """사용자에게 보여도 되는 오류. 파일의 개인정보를 메시지에 넣지 않음."""


def squeeze(text):
    return re.sub(r"\s+", "", text)


def number(text, what):
    m = re.match(r"\s*(\d*\.\d+|\d+)", text or "")
    if not m:
        raise TranscriptError(f"'{what}' 값을 읽지 못함")
    return float(m.group(1))


def read_transcript(path):
    # read_only: 실물 파일은 서식 정보에 오타(cumstomWidth)와 잘못된 범위(A1)가 있어 일반 방식으로 열리지 않음
    try:
        wb = load_workbook(path, data_only=True, read_only=True)
        ws = wb.worksheets[0]
        ws.reset_dimensions()
        rows = {r: [(c.column, str(c.value).strip()) for c in cells if c.value is not None and str(c.value).strip()]
                for r, cells in enumerate(ws.iter_rows(), 1)}
        wb.close()
    except Exception as e:  # 손상·다른 형식 등. 원인 종류만 남김
        raise TranscriptError(f"엑셀 파일을 열 수 없음 ({type(e).__name__})") from None
    flat = [(r, i, v) for r, cells in rows.items() for i, (_, v) in enumerate(cells)]
    if not any(squeeze(v).startswith("학업성적확인서") for _, _, v in flat):
        raise TranscriptError("학업성적확인서 양식이 아님")

    def after(label):
        """이름표 바로 오른쪽 칸의 값. 빈칸이라 다음 이름표가 오면 빈 문자열."""
        for r, i, v in flat:
            if squeeze(v) == label:
                nxt = rows[r][i+1][1] if i+1 < len(rows[r]) else ""
                is_label = re.search(r"[ⅠⅡ:]$", nxt) or squeeze(nxt) in ("학위", "졸업(제적)일")
                return "" if is_label else nxt
        raise TranscriptError(f"'{label}' 칸을 찾지 못함")

    head = next((r for r, cells in rows.items() if sum(squeeze(v) == "이수구분" for _, v in cells) >= 1), None)
    if head is None:
        raise TranscriptError("과목표를 찾지 못함")
    starts = [c for c, v in rows[head] if squeeze(v) == "이수구분"] + [10**6]

    done, doing, excluded, license_credits = {}, {}, 0.0, 0.0
    terms, term = {}, None
    for left, right in zip(starts, starts[1:]):  # 왼쪽 단 → 오른쪽 단 순서
        for r in range(head + 1, max(rows) + 1):
            cells = [v for c, v in rows.get(r, []) if left <= c < right]
            if not cells:
                continue
            if m := TERM.fullmatch(cells[0]):
                term = (m.group(1), m.group(2))
                terms[term] = bool(m.group(3))
                continue
            if not (len(cells) > 1 and COURSE.match(cells[1] + " ")) and not (
                    len(cells) > 2 and re.fullmatch(r"[가-힣]{2,3}", cells[0]) and CREDIT.fullmatch(cells[2])):
                if any(COURSE.match(v) for v in cells) and cells[0] not in CATEGORY:
                    if term and not any("프로그램" in v for v in cells) and any(CREDIT.fullmatch(v) for v in cells):
                        raise TranscriptError("읽지 못한 과목 행이 있음")
                continue
            if cells[0] not in CATEGORY:
                raise TranscriptError(f"처음 보는 이수구분 '{cells[0][:4]}'")
            m = CREDIT.fullmatch(cells[2]) if len(cells) > 2 else None
            if term is None or m is None:
                raise TranscriptError("학기 또는 학점을 읽지 못한 과목이 있음")
            credit, grade = float(m.group(2)), cells[3] if len(cells) > 3 else ""
            counted = not m.group(1) and (terms[term] or grade not in ("F", "NP"))  # 졸업학점에 들어가는 과목
            if m.group(1):  # 괄호 학점은 졸업학점에 포함되지 않음 (확인서 범례)
                excluded += credit
            elif terms[term]:
                doing[CATEGORY[cells[0]]] = doing.get(CATEGORY[cells[0]], 0) + credit
            elif counted:
                done[CATEGORY[cells[0]]] = done.get(CATEGORY[cells[0]], 0) + credit
            if counted and cells[1][:2] in ("KJ", "KS") and CATEGORY[cells[0]] == "교양":
                license_credits += credit
    if not terms:
        raise TranscriptError("학기를 찾지 못함")

    total = number(after("총취득학점"), "총 취득학점")
    checks = {"총 취득학점": (sum(done.values()), total)}
    for label, category in SUMMARY.items():
        checks[category] = (done.get(category, 0), number(after(label + ":"), label))
    wrong = [k for k, (a, b) in checks.items() if abs(a - b) > 0.01]
    if wrong:
        raise TranscriptError("과목별 합산과 확인서 합계가 다름: " + ", ".join(wrong))

    multi = [(kind, after(kind + n)) for kind in MULTI for n in "ⅠⅡ"]
    mileage = [float(m.group(1)) for _, _, v in flat if (m := re.fullmatch(r"마일리지\s*([\d.]+)", v))]
    return {
        "major": after("학과(부)"),
        "admission_year": int(number(after("입학일"), "입학일")),
        "semesters_done": sum(not now and t[1] in ("1학기", "2학기") for t, now in terms.items()),
        "semesters_in_progress": sum(now and t[1] in ("1학기", "2학기") for t, now in terms.items()),
        "gpa": number(after("평점평균"), "평점평균"),
        "credits_done": done, "credits_in_progress": doing,
        "excluded_credits": excluded,        # 괄호 학점
        "license_credits": license_credits,  # 교양으로 치지 않는 KJ·KS 과목 (별표 비고)
        "multi_majors": [{"type": k, "name": v} for k, v in multi if v],
        "mileage": max(mileage, default=None),  # 누적 점수. 기록이 없으면 None
    }
