"""실제 LangGraph + 정해진 모의 응답 시험. API·RAG·모델 품질 검증이 아님."""
import asyncio
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # 상위 폴더의 코드를 불러옴
from types import SimpleNamespace
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableLambda
from langgraph.types import Command
from project import build_graph, find_student_id, server_results, Log
import config

CHECK = [{"tool": "get_requirement_check", "result": {"student_id": "V2302", "overall": "미충족"}}]


def analysis(**changes):
    values = dict(emotion="중립", uncertain=False, evidence="", handoff_reason=config.NO_HANDOFF, need_record=True)
    return RunnableLambda(lambda _: SimpleNamespace(**{**values, **changes}))


def cfg(name):
    return {"configurable": {"thread_id": name}, "recursion_limit": config.GRAPH_LIMIT}


async def forbidden(_):
    raise AssertionError("이 경로에서 조사·작성은 실행되면 안 됨")


async def main():
    tests = 0
    # 조사 → 작성 → 승인/거절. 감정이 달라도 같은 사실·서버값이 작성 담당에 전달되는지 확인
    for emotion, uncertain in [("중립", False), ("불안", False), ("분노", True)]:
        for decision in ["approve", "reject"]:
            captured = []

            async def research(_):
                return "[모의 문서] 교양 상한 45학점", CHECK

            async def writer(prompt):
                captured.append(prompt)
                return "모의 답변. 실제 모델 결과 아님."

            graph = build_graph(analysis(emotion=emotion, uncertain=uncertain), research, writer, Log())
            c = cfg(f"{emotion}-{decision}")
            out = await graph.ainvoke({"message": "v2302인데 졸업 가능한가요?"}, c)
            assert "__interrupt__" in out
            assert out["style"] == (config.UNCERTAIN_STYLE if uncertain else config.STYLE_RULES[emotion])
            assert out["emotion"] == emotion and out["uncertain"] is uncertain
            assert out["student_id"] == "V2302" and out["check_result"] == CHECK
            assert all(x in captured[0] for x in [out["style"], out["facts"], '"overall": "미충족"'])
            end = await graph.ainvoke(Command(resume=decision), c)
            assert end["status"] == ("approved_mock" if decision == "approve" else "rejected_mock")
            tests += 1

    # 이관 4유형: 사유별 창구 안내. 학번이 없어도 이관이 우선
    for reason, (_, desk) in config.HANDOFF_ROUTES.items():
        graph = build_graph(analysis(handoff_reason=reason), forbidden, forbidden, Log())
        out = await graph.ainvoke({"message": "모의 이관"}, cfg(reason))
        assert out["status"] == "handoff" and out["handoff_reason"] == reason and desk in out["reply"]
        tests += 1

    # 학번 누락: 조사 없이 추가 질문
    graph = build_graph(analysis(), forbidden, forbidden, Log())
    out = await graph.ainvoke({"message": "졸업 요건 다 채웠나요?"}, cfg("missing"))
    assert out["status"] == "need_student_id" and out["reply"] == config.ASK_ID_REPLY
    tests += 1

    # 규정만 묻는 질문: 학번 없이도 조사 진행
    async def policy_only(_):
        return "[모의 문서]", []

    async def echo(prompt):
        return prompt

    graph = build_graph(analysis(need_record=False), policy_only, echo, Log())
    out = await graph.ainvoke({"message": "교양 상한은?"}, cfg("policy"))
    assert "__interrupt__" in out and "조회 없음" in out["reply"]
    tests += 1

    # 앞 학번 이어 쓰기: 본인 기록 질문에만 쓰고, 새 학번·규정 질문·이관에는 쓰지 않음
    for need, reason, message, expected in [(True, config.NO_HANDOFF, "졸업 못 할까 봐 불안해요", "V2302"),
                                            (True, config.NO_HANDOFF, "V2303인데 졸업 가능한가요?", "V2303"),
                                            (False, config.NO_HANDOFF, "교양 상한은?", ""),
                                            (True, next(iter(config.HANDOFF_ROUTES)), "번복해 주세요", "")]:
        asked = []

        async def record(text):
            asked.append(text)
            return "[모의 문서]", []

        graph = build_graph(analysis(need_record=need, handoff_reason=reason), record, echo, Log())
        out = await graph.ainvoke({"message": message, "last_student_id": "V2302"}, cfg(f"carry-{message}"))
        assert out["student_id"] == expected
        assert asked == ([] if reason != config.NO_HANDOFF else
                         [f"학번은 V2302입니다. {message}"] if expected == "V2302" else [message])
        tests += 1

    # 학번 추출과 도구 반환값 추출
    assert find_student_id("학번은 v2301입니다") == "V2301"
    assert find_student_id("V23011") == find_student_id("202400000") == find_student_id("없음") == ""
    messages = [AIMessage("요약"), ToolMessage('{"a": 1}', name="x", tool_call_id="1"),
                ToolMessage([{"type": "text", "text": '{"b": 2}'}], name="y", tool_call_id="2")]
    assert server_results(messages) == [{"tool": "x", "result": {"a": 1}}, {"tool": "y", "result": {"b": 2}}]
    tests += 1
    print(f"PASS {tests}건: 실제 그래프의 상태 전달·승인·거절·이관 4유형·학번 누락·규정 질문·앞 학번 이어 쓰기·값 추출. 실제 API 검증 아님.")


if __name__ == "__main__":
    asyncio.run(main())
