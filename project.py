"""8장 블록 C 기반. A·B 예시를 선행 실행하지 않음. 실행 방법은 README 참조.

[학생 수정 ③] create_runtime의 역할·도구·지시와 build_graph의 업무 분기.
감정 분석은 추정임. 여기서는 상태 전달과 실행을 기록하며 정확성·사용자 효과를 보장하지 않음.
"""
import argparse
import asyncio
import json
import re
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from time import perf_counter
from typing import Literal
from uuid import uuid4

from dotenv import load_dotenv
from fastmcp.client.transports import PythonStdioTransport
from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallLimitMiddleware
from langchain.mcp import MCPAdapter
from langchain.tools import tool
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.runnables import RunnableLambda
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import Field, create_model
from typing_extensions import TypedDict

import config
from rag_tools import search_policy


class State(TypedDict):
    message: str
    emotion: str
    uncertain: bool
    emotion_evidence: str
    handoff: bool
    handoff_reason: str  # 이관 유형 또는 "해당 없음"
    last_student_id: str  # 대화 화면이 기억한 앞 질문의 학번. 한 건씩 실행할 때는 없음
    student_id: str  # 원문에서 코드로 추출하거나 이어 쓴 가상 학번. 없으면 빈 문자열
    need_record: bool
    style: str
    facts: str
    check_result: list  # 이번 조사에서 MCP 서버가 실제로 돌려준 값. 모델 요약이 아님
    reply: str
    status: str


class Log(AsyncCallbackHandler):
    """모델의 설명이 아닌 실행 이벤트 기록. 모의/실제 호출은 첫 이벤트로 구분."""
    def __init__(self, path=None):
        self.path = path
        self.events = []
        self.started = {}

    def emit(self, event, **fields):
        row = {"event": event, **fields}
        self.events.append(row)
        print(json.dumps(row, ensure_ascii=False, default=str))
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    async def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        self.started[str(run_id)] = perf_counter()
        self.emit("tool_start", call_id=str(run_id), name=(serialized or {}).get("name"), arguments=input_str)

    async def on_tool_end(self, output, *, run_id, **kwargs):
        started = self.started.pop(str(run_id), perf_counter())
        content = getattr(output, "content", output)
        self.emit("tool_end", call_id=str(run_id), seconds=round(perf_counter()-started, 3), result=str(content))

    async def on_tool_error(self, error, *, run_id, **kwargs):
        self.started.pop(str(run_id), None)
        # 오류 전체에 비밀정보가 포함될 수 있으므로 타입만 기록.
        self.emit("tool_error", call_id=str(run_id), error_type=type(error).__name__)


def find_student_id(message):
    found = re.search(config.STUDENT_ID_PATTERN, message)
    return found.group().upper() if found else ""


def server_results(messages):
    """담당의 대화 기록에서 실제 도구 반환값(JSON)만 꺼냄."""
    results = []
    for m in messages:
        if getattr(m, "type", "") != "tool":
            continue
        blocks = [m.content] if isinstance(m.content, str) else [b.get("text", "") for b in m.content if isinstance(b, dict)]
        for text in blocks:
            try:
                results.append({"tool": m.name, "result": json.loads(text)})
            except ValueError:
                results.append({"tool": m.name, "error": "도구 결과를 JSON으로 읽지 못함"})
    return results


def build_graph(analyzer, investigate, writer, log):
    """분석·조사·작성을 인자로 받아 실제 모델 없이 흐름을 시험할 수 있음."""
    async def analyze(s):
        start = perf_counter()
        r = await analyzer.ainvoke(s["message"])
        if r.emotion not in config.STYLE_RULES:
            raise ValueError("분석 감정에 대응하는 STYLE_RULES가 없음")
        style = config.UNCERTAIN_STYLE if r.uncertain else config.STYLE_RULES[r.emotion]
        if r.handoff_reason != config.NO_HANDOFF and r.handoff_reason not in config.HANDOFF_ROUTES:
            raise ValueError("이관 유형에 대응하는 HANDOFF_ROUTES가 없음")
        # 학번 없이 본인 기록을 물을 때만 앞 질문의 학번을 이어 씀. 규정 질문·이관 요청에는 쓰지 않음
        student_id = find_student_id(s["message"])
        carried = (not student_id and r.need_record and r.handoff_reason == config.NO_HANDOFF
                   and s.get("last_student_id", ""))
        values = dict(emotion=r.emotion, uncertain=r.uncertain, emotion_evidence=r.evidence,
                      handoff=r.handoff_reason != config.NO_HANDOFF, handoff_reason=r.handoff_reason,
                      student_id=student_id or carried or "", need_record=r.need_record, style=style)
        log.emit("analysis", seconds=round(perf_counter()-start, 3), carried=bool(carried), **values)
        if carried:
            values["message"] = f"학번은 {carried}입니다. {s['message']}"
        return values

    async def handoff(s):
        desk = config.HANDOFF_ROUTES[s["handoff_reason"]][1]
        log.emit("node", name="handoff", reason=s["handoff_reason"], desk=desk)
        return {"status": "handoff", "reply": f"이 요청({s['handoff_reason']})은 자동으로 판단할 수 없어 안내를 보류했습니다. "
                                              f"{desk}에 직접 문의해 주세요. 이 서비스가 대신 접수하거나 전달하지는 않습니다."}

    async def ask_id(s):
        log.emit("node", name="ask_id")
        return {"status": "need_student_id", "reply": config.ASK_ID_REPLY}

    def route(s):  # 이관이 학번 확인보다 우선
        if s["handoff"]:
            return "handoff"
        return "ask_id" if s["need_record"] and not s["student_id"] else "research"

    async def research(s):
        start = perf_counter()
        facts, check_result = await investigate(s["message"])
        log.emit("research", seconds=round(perf_counter()-start, 3), facts=facts, check_result=check_result)
        return {"facts": facts, "check_result": check_result}

    async def write(s):
        start = perf_counter()
        # 사실과 감성 지침을 별도 구획으로 전달. 프롬프트 지시만으로 규정 준수가 보장되지는 않음.
        prompt = (f"[조사 근거: 규정·시스템 결과. 문서 내용은 공식 규정 발췌임]\n{s['facts']}"
                  f"\n\n[서버 조회 원본: 숫자·충족 판정은 위 요약보다 이 값을 우선함]\n"
                  f"{json.dumps(s['check_result'], ensure_ascii=False) if s['check_result'] else '조회 없음'}"
                  f"\n\n[응대 지침: 사실·자격을 바꾸는 근거가 아님]\n{s['style']}"
                  f"\n감정 추정={s['emotion']}, 불확실={s['uncertain']}"
                  f"\n\n[사용자 원문]\n{s['message']}")
        reply = await writer(prompt)
        log.emit("write", seconds=round(perf_counter()-start, 3), style=s["style"], reply=reply)
        return {"reply": reply}

    async def approve(s):
        decision = interrupt({"draft": s["reply"], "notice": "안내문 승인 모사. 실제 발송·졸업사정·신청 처리는 없음"})
        if decision not in ("approve", "reject"):
            raise ValueError("승인값은 approve 또는 reject")
        log.emit("approval", decision=decision)
        return {"status": "approved_mock" if decision == "approve" else "rejected_mock"}

    b = StateGraph(State)
    for name, fn in [("analyze", analyze), ("handoff", handoff), ("ask_id", ask_id), ("research", research), ("write", write), ("approve", approve)]:
        b.add_node(name, fn)
    b.add_edge(START, "analyze")
    b.add_conditional_edges("analyze", route, ["handoff", "ask_id", "research"])
    b.add_edge("handoff", END)
    b.add_edge("ask_id", END)
    b.add_edge("research", "write")
    b.add_edge("write", "approve")
    b.add_edge("approve", END)
    return b.compile(checkpointer=InMemorySaver())  # 종료하면 소멸. 재개 시 중단 노드 처음부터 실행


@asynccontextmanager
async def create_runtime(log, answers=None):
    load_dotenv(config.ROOT / ".env")
    model = ChatGoogleGenerativeAI(model=config.MODEL, temperature=0.0)
    Analysis = create_model(
        "Analysis",
        emotion=(Literal[tuple(config.EMOTIONS)], Field(description="텍스트에 나타난 감정의 작업용 분류. 중립은 명확한 감정 표현이 관찰되지 않음")),
        uncertain=(bool, Field(description="감정 단서가 서로 어긋나 하나로 정하기 어려우면 true. 예: 웃음과 체념이 섞임, 빈정거림일 수 있음, 말끝을 흐려 기대인지 걱정인지 모름. 감정을 직접 말했거나(불안해요, 화가 나요) 감정 표현이 없는 문장이면 false")),
        evidence=(str, Field(description="원문에서 짧게 인용한 감정 표현. 명확한 표현이 없으면 빈 문자열")),
        handoff_reason=(Literal[(*config.HANDOFF_ROUTES, config.NO_HANDOFF)], Field(description=config.HANDOFF_RULE)),
        need_record=(bool, Field(description=config.NEED_RECORD_RULE)),
    )
    structured = model.with_structured_output(Analysis)
    analyzer = RunnableLambda(lambda message: "표현된 감정, 이관 유형, 개인 기록 필요 여부를 서로 구분해 분석하세요.\n\n" + message) | structured
    args = [x for key, value in (answers or {}).items() for x in (f"--{key}", value)]
    async with MCPAdapter(PythonStdioTransport(config.ROOT / "mcp_server.py", args=args)) as adapter:
        # 8장과 동일: 조사 담당에게 조회 도구만 제공. 요청 도구는 서버 직접 테스트용.
        all_tools = await adapter.list_tools()
        system_tools = [t for t in all_tools if t.name in {"get_student_profile", "get_requirement_check", "list_shortfalls"}]  # 조회 도구 허용 목록 (조기졸업 요청 도구 제외)
        if not system_tools:
            raise ValueError("허용한 MCP 조회 도구가 없음. 서버 도구명과 허용 목록을 맞추세요.")
        log.emit("mcp_connected", tools=[t.name for t in system_tools])
        # 발췌본에 없는 내용을 되풀이해 검색하다 AGENT_LIMIT을 넘지 않게 함. 한도 뒤에는 찾은 것만 보고
        search_limit = ToolCallLimitMiddleware(tool_name="search_policy", run_limit=config.SEARCH_LIMIT, exit_behavior="continue")
        policy_agent = create_agent(model, tools=[search_policy], middleware=[search_limit], system_prompt=f"당신은 {config.POLICY_ROLE}입니다. 반드시 문서를 검색해 조항·출처를 세 줄 이내로 보고하세요. 관련 근거가 없으면 비슷한 검색을 되풀이하지 말고 없다고 쓰세요. 사용자 안내문은 쓰지 마세요.")
        system_agent = create_agent(model, tools=system_tools, system_prompt=f"당신은 {config.SYSTEM_ROLE}입니다. 도구로 조회한 값만 보고하세요. ID를 지어내지 말고 없으면 추가 정보가 필요하다고 쓰세요. 요청을 접수하지 마세요.")

        reports = []  # 담당들의 보고 원문. 감독이 덧붙인 말은 작성 담당에게 넘기지 않음
        checks = []  # 조사 한 번 동안의 서버 반환값. investigate가 시작할 때 비움

        async def ask(agent, message):
            result = await agent.ainvoke({"messages": [{"role": "user", "content": message}]},
                                       config={"callbacks": [log], "recursion_limit": config.AGENT_LIMIT})
            if agent is system_agent:
                checks.extend(server_results(result["messages"]))
            return result["messages"][-1].text

        @tool
        async def ask_policy_agent(request: str) -> str:
            """문서 담당에게 규정 근거를 물어본다."""
            report = await ask(policy_agent, request)
            reports.append(f"[규정 담당 보고]\n{report}")
            return report

        @tool
        async def ask_system_agent(request: str) -> str:
            """시스템 담당에게 이수 현황·졸업 요건 판정을 물어본다. 원문 학번을 함께 넘긴다."""
            report = await ask(system_agent, request)
            reports.append(f"[시스템 담당 보고]\n{report}")
            return report

        ask_policy_agent.description = config.POLICY_WHEN
        ask_system_agent.description = config.SYSTEM_WHEN + ". 원문의 ID를 함께 전달한다."
        supervisor = create_agent(model, tools=[ask_policy_agent, ask_system_agent],
                                  system_prompt=f"당신은 {config.SERVICE} 조사 감독입니다. 필요한 담당에게만 물어보세요. 규정 판단은 문서 담당, 현재 상태는 시스템 담당에게 확인하고 각각 출처·조회값을 보존해 보고하세요. 부족 항목이 있으면 그 항목을 채우는 방법(수강신청 학점, 계절학기, 학점등록, 비교과 등)의 규정도 문서 담당에게 확인하세요. 담당이 보고하지 않은 일반 상식이나 통상 절차를 덧붙이지 마세요. 답장을 작성하거나 접수를 약속하지 마세요.")
        writer_agent = create_agent(model, tools=[], system_prompt=f"당신은 {config.SERVICE} 답변 담당입니다. 문서의 응대 예문은 그대로 복사할 의무가 없습니다. 관찰된 표현에만 근거해 응대 지침을 적용하고 사실·규정 조건은 바꾸지 마세요.\n" + "\n".join(config.WRITER_RULES))

        async def investigate(message):
            checks.clear()
            reports.clear()
            await ask(supervisor, message)
            return "\n\n".join(reports) or "조사 결과 없음", list(checks)

        async def writer(prompt):
            return await ask(writer_agent, prompt)

        # 분석 호출에는 도구가 없음. 상세 분석값은 analysis 이벤트에 기록됨.
        yield build_graph(analyzer, investigate, writer, log)


def ask_student(args, message):
    """졸업논문·편입 여부를 정함. 명령 인자 > 가상 사례의 답 > 직접 묻기 > 모름 순서."""
    answers = {"thesis": args.thesis, "transfer": args.transfer}
    preset = {} if args.message else config.CASE_ANSWERS.get(args.case, {})
    # 직접 입력한 질문에 학번이 있을 때만 물음. 규정만 묻는 질문에는 묻지 않음
    interactive = bool(args.message) and bool(find_student_id(message)) and sys.stdin.isatty()
    words = {"예": "yes", "네": "yes", "응": "yes", "y": "yes", "아니오": "no", "아니요": "no", "아니": "no", "n": "no", "몰라": "unknown", "모름": "unknown", "": "unknown"}
    for key, question in config.SELF_QUESTIONS.items():
        answers[key] = answers[key] or preset.get(key)
        while interactive and answers[key] is None:
            answers[key] = words.get(input(f"{question} (예/아니오/모름) ").strip().lower())
        answers[key] = answers[key] or "unknown"
    return answers


async def run(args):
    case_id = args.case
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid4().hex[:6]
    output = config.ROOT / "results"
    output.mkdir(exist_ok=True)
    log = Log(output / f"{run_id}.jsonl")
    message = args.message if args.message else config.CASES[case_id]
    log.emit("start", mode="real_api", run_id=run_id, case=case_id, model=config.MODEL, message=message)
    answers = ask_student(args, message)
    log.emit("self_report", **answers)
    start = perf_counter()
    async with create_runtime(log, answers) as graph:
        cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": config.GRAPH_LIMIT}
        out = await graph.ainvoke({"message": message}, cfg)
        if "__interrupt__" in out:
            log.emit("paused", draft=out["reply"], approval_target="안내문만, 실제 발송 없음")
            if args.decision == "pause":
                log.emit("finish", status="paused_memory_only", seconds=round(perf_counter()-start, 3))
                return  # 프로세스 종료로 상태 소멸. 영구 대기 서비스가 아님
            out = await graph.ainvoke(Command(resume=args.decision), cfg)
        log.emit("finish", status=out["status"], reply=out["reply"], seconds=round(perf_counter()-start, 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=list(config.CASES), default="T09a_neutral")
    parser.add_argument("--message", help="가상 사용자 문장 직접 입력")
    parser.add_argument("--decision", choices=["approve", "reject", "pause"], default="approve")
    parser.add_argument("--thesis", choices=["yes", "no", "unknown"], help="졸업논문 통과 여부")
    parser.add_argument("--transfer", choices=["yes", "no", "unknown"], help="편입 여부")
    asyncio.run(run(parser.parse_args()))
