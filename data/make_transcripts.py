"""가상 성적확인서 생성. 실존 인물·실제 성적이 아님. 실물 양식의 칸 배치를 따라 만듦.
실행: python data/make_transcripts.py
"""
from pathlib import Path
from openpyxl import Workbook

OUT = Path(__file__).resolve().parent / "transcripts"
ORDER = ["교필", "교선", "계공", "전선", "복수", "일선"]
PREFIX = {"교필": "KY", "교선": "KY", "계공": "AS", "전선": "AT", "복수": "BA", "일선": "SH"}
# 이름: (전공, 입학년도, 평점, 누적 마일리지, 복수전공, 완료 학기 수, 완료 학점, 이번 학기 수강 학점)
STUDENTS = {
    "A_이수예정시충족": ("경영학", 2023, 3.62, 320, "", 7, dict(교필=20, 교선=20, 계공=9, 전선=48, 일선=22), dict(전선=6, 일선=9)),
    "B_교양초과": ("AI·SW학", 2023, 3.41, 310, "", 7, dict(교필=20, 교선=28, 계공=36, 전선=20, 일선=11), dict(전선=6, 일선=9)),
    "C_비교과290": ("경영학", 2023, 3.88, 290, "", 7, dict(교필=20, 교선=22, 계공=9, 전선=47, 일선=18), dict(전선=6, 일선=9)),
    "C2_비교과300": ("경영학", 2023, 3.88, 300, "", 7, dict(교필=20, 교선=22, 계공=9, 전선=47, 일선=18), dict(전선=6, 일선=9)),
    "D_복수전공부족": ("AI·SW학", 2023, 3.15, 305, "경영학", 7, dict(교필=20, 교선=18, 계공=15, 전선=21, 복수=24, 일선=20), dict(전선=3, 복수=6, 일선=6)),
    "E_조기졸업희망": ("경영학", 2024, 4.0, 240, "", 5, dict(교필=20, 교선=16, 계공=9, 전선=39, 일선=16), dict(전선=6, 일선=6)),
    "F_다전공미신청": ("AI·SW학", 2025, 3.7, 120, "", 3, dict(교필=14, 교선=13, 계공=24, 전선=3, 일선=1), dict(교선=6, 계공=6, 전선=3)),
}


def courses(credits):
    """학점 합계를 가상 과목으로 나눔. 교필에는 0.5학점 채플 4과목을 포함."""
    out = []
    for kind in ORDER:
        left = credits.get(kind, 0)
        if kind == "교필" and left:
            out += [(kind, "KY0001 가상채플", ".5", "P")] * 4
            left -= 2
        i = 1
        while left:
            c = min(3, left)
            out.append((kind, f"{PREFIX[kind]}{i:04d} 가상{kind}{i:02d}", f"{c}.0", ["A+", "B+", "A0", "B0"][i % 4]))
            left -= c
            i += 1
    return out


def build(path, major, year, gpa, mileage, double, n_terms, done, doing):
    wb = Workbook()
    ws = wb.active
    for cell, value in {
        "A1": "학 업 성 적 확 인 서 (가상 예시)", "A2": "학 번", "H2": "가상", "Q2": "대 학", "X2": "가상대학",
        "AF2": "복수전공Ⅰ", "AM2": double, "AX2": "복수전공Ⅱ", "A3": "성 명", "H3": "가상학생", "Q3": "학과(부)", "X3": major,
        "AF3": "부전공Ⅰ", "AX3": "부전공Ⅱ", "A4": "생년월일", "H4": "0000.00.00", "Q4": "학 위", "AF4": "특화전공Ⅰ", "AX4": "특화전공Ⅱ",
        "A5": "입학일", "H5": f"{year}.03.02", "Q5": "졸업(제적)일", "AF5": "마이크로전공Ⅰ", "AX5": "마이크로전공Ⅱ",
    }.items():
        ws[cell] = value or None
    blocks = [("A", "D", "O", "V"), ("X", "AA", "AL", "AP")]
    for a, b, c, d in blocks + [("AR", "AX", "BH", "BL")]:
        ws[a+"6"], ws[b+"6"], ws[c+"6"], ws[d+"6"] = "이수\n구분", "교과목명", "학점", "성적"

    pos = {"block": 0, "row": 7}

    def put(*values, columns=None):
        if pos["row"] > 100:
            pos.update(block=1, row=7)
        for col, v in zip(columns or blocks[pos["block"]], values):
            ws[f"{col}{pos['row']}"] = v
        pos["row"] += 1

    items = courses(done)
    items.append(("교필", "KY0009 가상괄호학점", "( .5)", "P"))  # 졸업학점 제외 시험용
    items.append(("일선", "SH0099 가상낙제과목", "3.0", "F"))  # 취득학점 제외 시험용
    for t in range(n_terms):
        put(f"{year + t // 2}학년도{t % 2 + 1}학기")
        for item in items[t::n_terms]:
            put(*item)
    if pos["block"] == 0:
        pos.update(block=1, row=7)
    put("비교과 프로그램")
    put(None, f"마일리지 {mileage}")
    put(f"{year + n_terms // 2}학년도 {n_terms % 2 + 1}학기 수강신청")
    for kind, name, credit, _ in courses(doing):
        put(kind, name, credit)

    liberal = done.get("교필", 0) + done.get("교선", 0)
    for row, cells in {
        7: ("총 취득학점", f"{sum(done.values()):.1f}"), 9: ("평점평균", f"{gpa:.2f}/4.5"),
        17: ("교양:", f"{liberal:.1f}", "전공:", done.get("전선", 0), "계공:", done.get("계공", 0)),
        20: ("복수:", done.get("복수", 0), "연계/융합:", "0/0", "평생:", 0),
        24: ("부전공:", 0, "특화:", 0, "일선:", done.get("일선", 0)),
    }.items():
        for col, v in zip(("AR", "AU", "AX", "BB", "BD", "BH"), cells):
            ws[f"{col}{row}"] = v
    wb.save(path)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, spec in STUDENTS.items():
        build(OUT / f"{name}.xlsx", *spec)
    print(f"가상 성적확인서 {len(STUDENTS)}개: {OUT}")
