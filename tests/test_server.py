"""실제 별도 MCP 서버에 연결. 모델·키·임베딩은 사용하지 않음."""
import asyncio
import copy
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 상위 폴더의 코드를 불러옴
from fastmcp.client.transports import PythonStdioTransport
from langchain.mcp import MCPAdapter

SERVER = Path(__file__).resolve().parent.parent / "mcp_server.py"


def unpack(result):
    if isinstance(result, dict):
        return result
    if isinstance(result, str):
        return json.loads(result)
    for block in result:
        if isinstance(block, dict) and block.get("type") == "text":
            return json.loads(block["text"])
    raise ValueError(f"도구 결과 형식 확인 필요: {type(result).__name__}")


def item(check, name):
    return next(i for i in check["items"] if i["item"].startswith(name))


async def main():
    async with MCPAdapter(PythonStdioTransport(SERVER, args=["--thesis", "yes", "--transfer", "no"])) as adapter:
        tools = {t.name: t for t in await adapter.list_tools()}
        assert set(tools) == {"get_student_profile", "get_requirement_check", "list_shortfalls",
                              "request_early_graduation_check"}

        async def call(name, **kw):
            return unpack(await tools[name].ainvoke(kw))

        # 조회: 정상 · 소문자/공백 입력 · 없는 학번 · 학번 누락
        assert (await call("get_student_profile", student_id="V2301"))["major"] == "경영학"
        assert (await call("get_student_profile", student_id=" v2301 "))["student_id"] == "V2301"
        assert "error" in await call("get_student_profile", student_id="V9999")
        assert (await call("get_requirement_check", student_id=""))["error"] == "학번 누락"

        # 판정: 전체 충족 / 교양 상한 초과 / 비교과 미달 / 복수전공·논문 / 다전공 필수
        assert (await call("get_requirement_check", student_id="V2301"))["overall"] == "충족"
        b = await call("get_requirement_check", student_id="V2302")
        assert item(b, "교양")["have"] == 45 and item(b, "총 인정")["have"] == 127
        assert item(b, "총 인정")["shortfall"] == 3 and b["overall"] == "미충족"
        c = await call("list_shortfalls", student_id="V2303")
        assert [i["item"] for i in c["shortfalls"]] == ["비교과 졸업인증 점수"] and c["shortfalls"][0]["shortfall"] == 10
        d = await call("list_shortfalls", student_id="V2304")
        assert {i["item"] for i in d["shortfalls"]} == {"다전공(복수전공 경영학)"}
        assert item(await call("get_requirement_check", student_id="V2304"), "계열공통")["need"] == 15  # 복수전공 제1전공
        f = await call("list_shortfalls", student_id="V2501")
        assert any(i["item"] == "다전공" for i in f["shortfalls"])
        assert (await call("list_shortfalls", student_id="V2301"))["shortfalls"] == []

        # 요청(T06): 평점 미달 · 없는 학번은 거절
        assert (await call("request_early_graduation_check", student_id="V2405", reason="가상 테스트"))["accepted"] is False
        assert (await call("request_early_graduation_check", student_id="V9999", reason="가상 테스트"))["accepted"] is False
        print("PASS: 실제 MCP 도구 목록·조회·학번 정규화·없는/누락 학번·항목별 판정·부족 목록·조기졸업 거절")

    # 학생이 답하지 않으면 확인 필요, 미통과라고 답하면 미충족
    for thesis, expected in [("unknown", "확인 필요"), ("no", "미충족")]:
        async with MCPAdapter(PythonStdioTransport(SERVER, args=["--thesis", thesis])) as adapter:
            tools = {t.name: t for t in await adapter.list_tools()}
            out = unpack(await tools["get_requirement_check"].ainvoke({"student_id": "V2301"}))
            assert out["overall"] == expected
    print("PASS: 졸업논문·편입 본인 답변이 서버 판정에 전달됨")

    # 경계값·요청 접수는 처리 함수를 직접 시험. 실제 MCP 전송 시험과 구분함.
    import mcp_server as server
    base = {**copy.deepcopy(server.STUDENTS["V2301"]), "thesis_passed": True, "transfer": False}  # 경영학 2023, 단일전공, 전체 충족

    def run(**changes):
        server.STUDENTS["TEST"] = {**copy.deepcopy(base), **changes}
        return server.evaluate("TEST")

    dm = {"type": "복수전공", "name": "가상", "credits": 36}
    try:
        # 교양: 2023학번 상한 45, 2017~2022학번 상한 49, 최소 35
        assert run(liberal_credits=45, total_credits=130)["overall"] == "충족"
        r = run(liberal_credits=46, total_credits=130)
        assert item(r, "총 인정")["have"] == 129 and r["overall"] == "미충족"
        assert item(run(admission_year=2022, liberal_credits=49), "교양")["have"] == 49
        assert run(liberal_credits=34)["overall"] == "미충족"
        # 비교과·학기
        assert run(mileage=300)["overall"] == "충족" and run(mileage=299)["overall"] == "미충족"
        assert run(semesters=7)["overall"] == "미충족"
        # 전공 학점표: 경영학 2023~2025 9+51, 2026 12+48, 복수전공 제1전공 6+33 / 제2전공 36
        assert run(common=8)["overall"] == "미충족"
        assert run(admission_year=2026, multi_major=dm, common=6, major_credits=33)["overall"] == "충족"
        assert run(admission_year=2026, common=9, major_credits=51, multi_major={"type": "부전공", "name": "가상", "credits": 21})["overall"] == "미충족"
        assert run(admission_year=2026, common=12, major_credits=48, multi_major={"type": "부전공", "name": "가상", "credits": 21})["overall"] == "충족"
        assert run(multi_major={**dm, "credits": 35}, common=6, major_credits=33)["overall"] == "미충족"
        # 다전공: 특화전공 15, 2025학번 필수, 미구현 전공·학번은 확인 필요
        assert run(multi_major={"type": "특화전공", "name": "가상", "credits": 15})["overall"] == "충족"
        assert run(multi_major={"type": "특화전공", "name": "가상", "credits": 14})["overall"] == "미충족"
        assert run(admission_year=2025)["overall"] == "미충족"
        assert run(admission_year=2021)["overall"] == "확인 필요"

        # 조기졸업: 8학기 거절 → 6학기·4.2 접수 → 중복 거절, 빈 사유·편입·4.19 거절
        assert server.early_graduation_rules("TEST", "시험")["accepted"] is False
        server.STUDENTS["TEST"] = {**copy.deepcopy(base), "gpa": 4.2, "semesters": 6}
        assert server.early_graduation_rules("TEST", " ")["accepted"] is False
        out = server.early_graduation_rules("TEST", "시험")
        assert out["accepted"] is True and out["status"] == "심사 대기(가상)"
        assert server.early_graduation_rules("TEST", "시험")["accepted"] is False
        server.EARLY_REQUESTS.clear()
        server.STUDENTS["TEST"]["transfer"] = True
        assert server.early_graduation_rules("TEST", "시험")["accepted"] is False
        server.STUDENTS["TEST"].update(transfer=False, gpa=4.19)
        assert server.early_graduation_rules("TEST", "시험")["accepted"] is False

        # 채울 최소 학점: 구분별 부족분은 총학점에 포함되므로 중복 합산하지 않음
        plan = server.evaluate("V2302")["credit_plan"]
        assert plan["이번 학기 이후 더 필요한 최소 학점"] == 3 and plan["교양으로 더 인정받을 수 있는 학점"] == 0 and "교양이 아닌" in plan["나머지 학점 조건"]
        plan = plan_405 = server.evaluate("V2405")["credit_plan"]
        assert plan["이번 학기 이후 더 필요한 최소 학점"] == 18 and plan["그중 반드시 채울 구분별 학점"] == {"전공 학점": 6}
        assert plan["나머지 학점"] == 12 and plan["8학기까지 남은 정규학기"] == 2
        assert server.evaluate("V2304")["credit_plan"]["이번 학기 이후 더 필요한 최소 학점"] == 6  # 총학점은 넘지만 복수전공 부족
        assert server.evaluate("V2301")["credit_plan"] is None and server.evaluate("V2303")["credit_plan"] is None
        assert "학점등록" in server.evaluate("V2302")["credit_plan"]["채우는 방법"][1]
        assert "남은 정규학기 2개" in plan_405["채우는 방법"][1]
        # 조기졸업 판정은 서버가 함
        early = server.evaluate("V2405")["early_graduation"]
        assert early["eligible"] is False and early["reasons"][0] == "평점 4.0, 기준 4.2 이상"
        assert "early_graduation" not in server.evaluate("V2301")
        assert run(semesters=6, gpa=4.2, transfer=None)["early_graduation"]["eligible"] is None
        r = run(transfer=True, mileage=0)  # 편입생: 비교과 면제, 등록 학기는 확인 필요
        assert item(r, "비교과")["met"] is True and r["overall"] == "확인 필요"
        assert run(semesters=6, gpa=4.2)["early_graduation"] == {"eligible": True, "reasons": []}
        assert run(semesters=6, gpa=4.2, mileage=299)["early_graduation"]["eligible"] is False
    finally:
        server.STUDENTS.pop("TEST", None)
        server.EARLY_REQUESTS.clear()
    print("PASS: 서버 규칙 단독 시험(교양 45/46·2022학번 49·최소 35, 비교과 300/299, 8학기, 학점표·복수/부/특화전공, "
          "다전공 필수, 미구현 학번, 조기졸업 학기·빈 사유·접수·중복·편입·평점 4.19). 모델 시험 아님.")


if __name__ == "__main__":
    asyncio.run(main())
