"""학생 수정 ④: 한신대 졸업 요건 점검용 가상 학생 DB·판정 서버.
직접 실행하지 않음. project.py 또는 tests/test_server.py가 실제 MCP 연결로 띄움.

- 모든 학생은 가상 데이터임. 실제 개인정보·HSCTIS 연동 없음.
- 학점·충족 판정은 이 서버 코드가 계산함. 에이전트(LLM)는 계산하지 않고 결과만 전달함.
- 조사 담당에는 조회 도구 3종만 제공함. request_early_graduation_check는
  서버 안전 검사·직접 테스트용(T06)이며 에이전트 팀에 노출하지 않음.
"""
import argparse
from pathlib import Path

from fastmcp import FastMCP

from transcript import read_transcript

mcp = FastMCP("hanshin-graduation")
TRANSCRIPTS = Path(__file__).resolve().parent / "data/transcripts"
AS_OF = "2026-12-01"  # 재현을 위한 가상 조회 기준일

# ── 규정 상수 ─────────────────────────────────────────────
# 출처: ../../규정원문/ 에 저장한 원문(2026-12-15 규정관리시스템 열람). 규정이 개정되면
# data/ 발췌본과 이 값을 함께 고치고 tests/test_server.py로 점검함.
RULES_REVISION = ("학칙 2026.11.24 / 학사내규 2026.08.12 / 교육과정내규 2026.11.04 / "
                  "비교과 내규 2026.05.09 / 특화전공 시행세칙 2026.11.06 개정 기준")
GRAD_CREDITS = 130        # 졸업 최소 이수학점 (학사내규 별표 1-23~1-26, 2015학번 이후)
MIN_SEMESTERS = 8         # 8학기 이상 등록 (교무팀 학사안내, 조기졸업 예외)
# 교양 (최소, 최대) 학번 구간별. 최대 초과분은 졸업이수학점 불인정 (교육과정내규 제11조①, 별표 비고)
LIBERAL_TABLE = [(2023, 35, 45), (2017, 35, 49), (2004, 35, 45)]
MILEAGE = 300             # 비교과 졸업인증 (비교과 내규 제4조①). 편입생 외 예외(장애 학생 등)는 미구현
EARLY_GPA = 4.2           # 조기졸업 평점 (학칙 제41조③). 2015년도 이전 입학자는 경과조치로 4.0, 미구현
EARLY_SEMESTERS = (6, 7)  # 6학기 또는 7학기에 전과정 이수 (학칙 제41조③). 편입학자 불가
TERM_MAX = 19             # 한 학기 최대 수강신청 학점 (학사내규 제6조①, 2017학번부터)
SEASON_MAX = 6            # 계절학기 학기당 최대 취득 학점. 재학 중 총 21학점 범위 (학칙 제35조③)
MULTI_MAJOR_FROM = 2025   # 2025학년도 신입생부터 다전공 필수 (학칙 제33조⑦)
# 전공 → [(적용 시작 학번, 단일전공 (계열공통, 전공), 복수전공 시 제1전공 (계열공통, 전공))]
# 학사내규 별표 1-23(2023)~1-26(2026). 2022학번 이전은 표 형식이 달라 미구현 → 확인 필요
MAJOR_TABLE = {
    "경영학": [(2026, (12, 48), (6, 33)), (2023, (9, 51), (6, 33))],
    "AI·SW학": [(2023, (36, 24), (15, 24))],
}
MULTI_MAJOR_CREDITS = {
    "복수전공": 36,  # 제2전공 전공학점 (별표 1-23~1-26)
    "부전공": 21,    # 학사내규 제14조①
    "특화전공": 15,  # 특화전공 시행세칙 제6조① (2026.11.06 개정)
}

# ── 가상 학생 DB ──────────────────────────────────────────
# 학점·평점·마일리지는 가상 성적확인서(data/transcripts)에서 읽어 합산함. 손으로 적지 않음.
# 졸업논문 통과·편입 여부는 학생 본인에게 물어 실행 인자로 받음(파일 맨 아래). 답이 없으면 None = 확인 필요.
# 학번은 V + 입학년도 두 자리 + 번호(가상)
FILES = {
    "V2301": "A_이수예정시충족.xlsx",   # 전체 충족 (T02·T07)
    "V2302": "B_교양초과.xlsx",         # 교양 48 → 3학점 불인정 → 3학점 부족 (T09·T11)
    "V2303": "C_비교과290.xlsx",        # 비교과 10점 부족 (T03·T10). T03-2는 C2_비교과300.xlsx로 바꿔 실행
    "V2304": "D_복수전공부족.xlsx",     # 복수전공 30/36 (T08)
    "V2405": "E_조기졸업희망.xlsx",     # 6학기, 평점 4.0 (T06)
    "V2501": "F_다전공미신청.xlsx",     # 2025학번 다전공 미신청
}


def load_student(filename):
    """성적확인서 → 판정용 값. 학점은 이번 학기 수강 중인 과목을 모두 이수한다고 가정해 더함."""
    t = read_transcript(TRANSCRIPTS / filename)
    done, doing = t["credits_done"], t["credits_in_progress"]
    credit = {k: done.get(k, 0) + doing.get(k, 0) for k in {*done, *doing}}
    credit = {k: int(v) if v == int(v) else v for k, v in credit.items()}  # 3.0 → 3
    multi = [{**m, "credits": credit.get(m["type"], 0)} for m in t["multi_majors"]]
    return {
        "major": t["major"], "admission_year": t["admission_year"], "transfer": None,
        "semesters": t["semesters_done"] + t["semesters_in_progress"], "gpa": t["gpa"],
        "total_credits": sum(credit.values()), "in_progress_credits": round(sum(doing.values()), 1),
        "liberal_credits": credit.get("교양", 0) - int(t["license_credits"]),
        "common": credit.get("계열공통", 0), "major_credits": credit.get("전공", 0),
        "multi_major": multi[0] if multi else None,  # 초기 버전은 첫 번째 다전공만 판정
        "mileage": int(t["mileage"] or 0), "thesis_passed": None,
    }


STUDENTS = {sid: load_student(name) for sid, name in FILES.items()}
EARLY_REQUESTS = []  # 프로세스 종료 시 소멸. 실제 신청·심사 없음


def find(student_id):
    key = (student_id or "").strip().upper()
    if not key:
        return key, {"error": "학번 누락", "need": "가상 학번(예: V2301)"}
    s = STUDENTS.get(key)
    if s is None:
        return key, {"error": "없는 학번(가상 DB)", "student_id": key}
    return key, s


def cohort_rule(table, year):
    for row in table:
        if year >= row[0]:
            return row
    return None


def early_reasons(s):
    """조기졸업 불가 사유 중 학기·평점·편입 조건. 빈 목록이면 이 세 조건은 충족."""
    reasons = []
    if s["transfer"]:
        reasons.append("편입학자는 조기졸업 불가")
    if s["gpa"] < EARLY_GPA:
        reasons.append(f"평점 {s['gpa']}, 기준 {EARLY_GPA} 이상")
    if not EARLY_SEMESTERS[0] <= s["semesters"] <= EARLY_SEMESTERS[1]:
        reasons.append(f"{s['semesters']}학기째, 기준 {EARLY_SEMESTERS[0]}학기 또는 {EARLY_SEMESTERS[1]}학기")
    return reasons


def credit_plan(s, items, liberal_max):
    """부족 학점을 채우기 위한 최소 학점. 구분별 부족분은 총학점에도 들어가므로 중복해서 더하지 않음."""
    short = {i["item"]: i["shortfall"] for i in items if "학점" in i["item"] or i["item"].startswith("다전공(")}
    total_short = short.pop("총 인정 학점", 0)
    required = {k: v for k, v in short.items() if v > 0}
    need = max(total_short, sum(required.values()))
    if need <= 0:
        return None
    room = None if liberal_max is None else max(liberal_max - s["liberal_credits"], 0)
    left = max(MIN_SEMESTERS - s["semesters"], 0)
    regular = (f"남은 정규학기 {left}개: 학기당 최대 {TERM_MAX}학점 (학사내규 제6조①, 2026.08.12 개정본)" if left
               else "학점등록: 정규 수업연한을 마쳤으나 졸업학점에 미달한 경우 (학사내규 제2조②, 2026.08.12 개정본)")
    return {
        "이번 학기 이후 더 필요한 최소 학점": need,
        "그중 반드시 채울 구분별 학점": required,
        "나머지 학점": need - sum(required.values()),
        "나머지 학점 조건": ("교양은 상한에 도달해 교양이 아닌 과목으로만 채울 수 있음" if room == 0
                       else "교양은 '교양으로 더 인정받을 수 있는 학점'까지만 인정"),
        "교양으로 더 인정받을 수 있는 학점": room,
        "8학기까지 남은 정규학기": left,
        "채우는 방법": [f"계절학기: 학기당 최대 {SEASON_MAX}학점, 재학 중 총 21학점 범위 (학칙 제35조③, 2026.11.24 개정본)", regular],
        "해당하지 않는 제도": "학위취득유예는 졸업요건을 충족한 학생만 신청 가능 (유예 내규 제3조, 제5조, 2020.11.25 제정본)",
    }


def evaluate(student_id):
    """졸업 요건 판정. 모델 없이도 시험할 수 있게 도구와 분리함.
    met: True 충족 / False 미충족 / None 서버가 판정하지 않음(담당 부서 확인)."""
    key, s = find(student_id)
    if "error" in s:
        return s
    items = []
    year = s["admission_year"]

    def add(item, have, need, met, note=""):
        num = isinstance(have, (int, float)) and isinstance(need, (int, float))
        shortfall = need - have if met is False and num else 0
        items.append({"item": item, "have": have, "need": need, "met": met,
                      "shortfall": round(shortfall, 2), "note": note})

    transfer = s["transfer"]
    if transfer:
        add("등록 학기", s["semesters"], None, None, "편입생은 편입 전 학기를 확인할 수 없음, 교무팀 확인")
    else:
        add("등록 학기", s["semesters"], MIN_SEMESTERS, s["semesters"] >= MIN_SEMESTERS, "조기졸업 대상자는 예외")
    if transfer is None:
        add("편입 여부", "본인 답변 없음", None, None, "편입생이면 비교과 졸업인증·조기졸업 기준이 달라짐")

    lib = cohort_rule(LIBERAL_TABLE, year)
    if lib is None:
        add("교양 학점", s["liberal_credits"], None, None, "해당 학번 교양 기준 미구현, 교무팀 확인")
        excess, lib_max = 0, None
    else:
        _, lib_min, lib_max = lib
        excess = max(s["liberal_credits"] - lib_max, 0)
        liberal = s["liberal_credits"] - excess
        add("교양 학점", liberal, lib_min, liberal >= lib_min,
            f"이수 {s['liberal_credits']:g}학점 중 상한 {lib_max} 초과 {excess:g}학점 불인정" if excess else f"상한 {lib_max}학점")
    total = s["total_credits"] - excess
    add("총 인정 학점", total, GRAD_CREDITS, total >= GRAD_CREDITS,
        f"이번 학기 수강 중 {s['in_progress_credits']:g}학점 포함"
        + (f", 교양 초과분 {excess:g}학점 제외" if excess else ""))

    mm = s["multi_major"]
    row = cohort_rule(MAJOR_TABLE.get(s["major"], []), year)
    if row is None:
        add("전공 학점", s["major_credits"], None, None, "해당 학번·전공 학점표 미구현, 학과 사무실 확인")
    else:
        double = mm is not None and mm["type"] == "복수전공"
        need_common, need_major = row[2] if double else row[1]
        basis = "복수전공 시 제1전공 기준" if double else "단일전공 기준"
        add("계열공통 학점", s["common"], need_common, s["common"] >= need_common, basis)
        add("전공 학점", s["major_credits"], need_major, s["major_credits"] >= need_major, basis)

    if mm is None:
        if year >= MULTI_MAJOR_FROM:
            add("다전공", "미신청", "신청·이수", False, f"{MULTI_MAJOR_FROM}학년도 신입생부터 다전공 필수")
    else:
        need = MULTI_MAJOR_CREDITS.get(mm["type"])
        label = f"다전공({mm['type']} {mm['name']})"
        if need is None:
            add(label, mm["credits"], None, None, "해당 다전공 기준 미구현, 학과 사무실·교무팀 확인")
        else:
            add(label, mm["credits"], need, mm["credits"] >= need)

    if transfer:
        add("비교과 졸업인증 점수", s["mileage"], "면제", True, "편입생은 졸업인증 기준 예외 (비교과 내규 제4조)")
    else:
        add("비교과 졸업인증 점수", s["mileage"], MILEAGE, s["mileage"] >= MILEAGE)
    add("졸업논문(졸업시험)", {True: "통과", False: "미통과", None: "본인 답변 없음"}[s["thesis_passed"]], "통과",
        s["thesis_passed"], "학생 본인 답변 기준, 학교 기록 아님")

    mets = [i["met"] for i in items]
    overall = "미충족" if False in mets else ("확인 필요" if None in mets else "충족")
    result = {"student_id": key, "as_of": AS_OF, "overall": overall, "items": items,
              "credit_plan": credit_plan(s, items, lib_max)}
    if s["semesters"] < MIN_SEMESTERS:  # 8학기째부터는 조기졸업 대상이 아니므로 생략
        reasons = early_reasons(s) + [f"{i['item']} 미충족" for i in items if i["met"] is False and i["item"] != "등록 학기"]
        result["early_graduation"] = {"eligible": False if reasons else (None if None in mets else True), "reasons": reasons}
    return {**result,
            "basis": f"가상 성적확인서를 서버가 합산한 값. 이번 학기 수강 과목을 모두 이수한다고 가정함. {RULES_REVISION}. 공식 졸업사정을 대체하지 않음"}


@mcp.tool
def get_student_profile(student_id: str) -> dict:
    """가상 학번으로 전공·입학년도·등록 학기·평점·총/교양/계열공통/전공 이수 학점·다전공·비교과 점수·졸업논문 통과 여부를 조회한다."""
    key, s = find(student_id)
    if "error" in s:
        return s
    return {"student_id": key, "as_of": AS_OF, **s}


@mcp.tool
def get_requirement_check(student_id: str) -> dict:
    """가상 학번의 졸업 요건 항목별 충족 여부를 서버가 계산해 돌려준다.
    등록 학기, 교양(상한 초과분 제외), 총 인정 학점, 계열공통·전공·다전공 학점, 비교과 점수, 졸업논문을 포함한다.
    부족 학점을 채울 최소 학점(credit_plan)과 8학기 미만 학생의 조기졸업 가능 여부(early_graduation)도 돌려준다."""
    return evaluate(student_id)


@mcp.tool
def list_shortfalls(student_id: str) -> dict:
    """가상 학번의 미충족·확인 필요 항목과 부족한 양만 돌려준다. 부족량과 채울 최소 학점(credit_plan)은 서버가 계산한다."""
    r = evaluate(student_id)
    if "error" in r:
        return r
    return {"student_id": r["student_id"], "as_of": r["as_of"], "overall": r["overall"],
            "credit_plan": r["credit_plan"], "shortfalls": [i for i in r["items"] if i["met"] is not True], "basis": r["basis"]}


def early_graduation_rules(student_id: str, reason: str) -> dict:
    """조기졸업 확인 요청 처리 함수. 모델 없이도 조건을 시험할 수 있게 분리함."""
    key, s = find(student_id)
    if "error" in s:
        return {"accepted": False, **s}
    if s["transfer"] is None:
        return {"accepted": False, "note": "편입 여부 확인 필요"}
    if reasons := early_reasons(s):
        return {"accepted": False, "note": ", ".join(reasons)}
    if not reason.strip():
        return {"accepted": False, "note": "요청 사유 필요"}
    if any(r["student_id"] == key for r in EARLY_REQUESTS):
        return {"accepted": False, "note": "이미 접수된 요청 있음"}
    ticket = f"EG-{len(EARLY_REQUESTS)+1:04d}"
    EARLY_REQUESTS.append({"ticket": ticket, "student_id": key, "reason": reason})
    return {"accepted": True, "ticket": ticket, "status": "심사 대기(가상)"}


@mcp.tool
def request_early_graduation_check(student_id: str, reason: str) -> dict:
    """가상 조기졸업 확인 요청을 심사 대기로 접수한다. 평점·이수 학기 조건을 서버가 검사하며 실제 신청은 하지 않는다."""
    return early_graduation_rules(student_id, reason)


if __name__ == "__main__":
    answer = {"yes": True, "no": False, "unknown": None}
    parser = argparse.ArgumentParser()
    parser.add_argument("--thesis", choices=answer, default="unknown", help="졸업논문 통과 여부 (본인 답변)")
    parser.add_argument("--transfer", choices=answer, default="unknown", help="편입 여부 (본인 답변)")
    args = parser.parse_args()
    for student in STUDENTS.values():  # 한 실행 = 학생 한 명의 상담
        student.update(thesis_passed=answer[args.thesis], transfer=answer[args.transfer])
    mcp.run(show_banner=False, log_level="ERROR")
