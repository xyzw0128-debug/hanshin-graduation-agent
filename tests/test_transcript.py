"""성적확인서 읽기 시험. 가상 파일만 사용. 모델·키 사용 없음."""
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 상위 폴더의 코드를 불러옴
from openpyxl import Workbook, load_workbook
from data.make_transcripts import STUDENTS, OUT
from transcript import TranscriptError, read_transcript


def fails(path, text):
    try:
        read_transcript(path)
    except TranscriptError as e:
        assert text in str(e), str(e)
        return
    raise AssertionError(f"오류가 나야 함: {text}")


def main():
    for name, (major, year, gpa, mileage, double, n, done, doing) in STUDENTS.items():
        r = read_transcript(OUT / f"{name}.xlsx")
        assert (r["major"], r["admission_year"], r["gpa"], r["mileage"]) == (major, year, gpa, mileage)
        assert (r["semesters_done"], r["semesters_in_progress"]) == (n, 1)
        assert sum(r["credits_done"].values()) == sum(done.values())          # F·괄호 학점 제외
        assert sum(r["credits_in_progress"].values()) == sum(doing.values())
        assert r["credits_done"]["교양"] == done["교필"] + done["교선"] and r["excluded_credits"] == .5
        assert r["multi_majors"] == ([{"type": "복수전공", "name": double}] if double else [])
        assert not any(x in str(r) for x in ("가상학생", "0000.00.00"))        # 개인정보 칸이 결과에 없음
    src = OUT / "A_이수예정시충족.xlsx"
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "x.xlsx"

        def changed(cell, value):
            wb = load_workbook(src)
            wb.active[cell] = value
            wb.save(p)
            return p

        # 자격증 과목(KJ·KS)은 취득했을 때만 교양에서 뺌. 낙제한 과목은 빼지 않음
        wb = load_workbook(src)
        ws = wb.active
        row = next(r for r in range(7, ws.max_row + 1) if ws[f"A{r}"].value == "교선")
        ws[f"D{row}"], credit = "KJ0001 가상자격증", float(ws[f"O{row}"].value)
        wb.save(p)
        assert read_transcript(p)["license_credits"] == credit
        fail = next((a, b, r) for a, b in (("A", "D"), ("X", "AA")) for r in range(7, ws.max_row + 1)
                    if "가상낙제과목" in str(ws[f"{b}{r}"].value))
        ws[f"{fail[0]}{fail[2]}"], ws[f"{fail[1]}{fail[2]}"] = "교선", "KS0099 가상낙제과목"
        wb.save(p)
        assert read_transcript(p)["license_credits"] == credit

        fails(changed("O8", "9.0"), "합계가 다름")
        fails(changed("A8", "미상"), "처음 보는 이수구분")
        fails(changed("A1", "다른 문서"), "양식이 아님")
        fails(changed("O8", None), "읽지 못한")
        Workbook().save(p)
        fails(p, "양식이 아님")
        p.write_text("엑셀 아님")
        fails(p, "열 수 없음")
    print(f"PASS: 가상 성적확인서 {len(STUDENTS)}개 합산·수강 중·F·괄호 학점·자격증 과목·개인정보 제외, 잘못된 파일 6종 거절")


if __name__ == "__main__":
    main()
