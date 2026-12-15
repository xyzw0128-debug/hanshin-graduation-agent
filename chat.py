"""직접 써 보는 대화 화면. 흐름은 project.py와 같고, 화면에는 진행 단계와 답변만 보여 줌.
실행: python chat.py   (켜 둔 동안 마지막 학번과 본인 답변만 기억함. 앞 질문과 답변의 내용은 기억하지 않음)
"""
import asyncio
import logging
import os
import sys
import warnings
from argparse import Namespace
from datetime import datetime, timezone
from uuid import uuid4

warnings.showwarning = lambda *args, **kwargs: None  # 라이브러리 안내문 숨김

from langgraph.types import Command

import config
from project import Log, ask_student, create_runtime, find_student_id

logging.disable(logging.WARNING)

STUDENTS = """  V2301 요건을 모두 채운 학생      V2302 교양을 너무 많이 들은 학생
  V2303 비교과 점수가 모자란 학생  V2304 복수전공 학점이 모자란 학생
  V2405 조기졸업을 바라는 학생     V2501 다전공을 신청하지 않은 학생"""
STEPS = {
    "ask_system_agent": "성적 기록을 확인하는 중...",
    "ask_policy_agent": "졸업 규정을 찾는 중...",
}


class QuietLog(Log):
    """기록은 results/에 그대로 남기고 화면에는 진행 단계만 표시."""
    def emit(self, event, **fields):
        stdout, sys.stdout = sys.stdout, open(os.devnull, "w", encoding="utf-8")
        try:
            super().emit(event, **fields)
        finally:
            sys.stdout.close()
            sys.stdout = stdout
        if event == "analysis":
            print(f"  · 읽은 감정: {fields['emotion']}" + (" (확실하지 않음)" if fields["uncertain"] else ""), flush=True)
            if fields["carried"]:
                print(f"  · 앞에서 말한 {fields['student_id']} 학생으로 이어서 확인함", flush=True)
        elif event == "tool_start" and fields.get("name") in STEPS:
            print(f"  · {STEPS[fields['name']]}", flush=True)
        elif event == "research":
            print("  · 답변을 쓰는 중...", flush=True)


def ask_decision():
    """승인·거절을 분명히 답했을 때만 받아들임. 다른 글자는 승인으로 보지 않음."""
    while True:
        ok = input("이 안내문을 승인할까요? (Enter=승인 / n=거절) ").strip().lower()
        if ok in ("", "y", "예", "네", "승인"):
            return "approve"
        if ok in ("n", "아니오", "아니요", "거절"):
            return "reject"
        print("  승인은 Enter, 거절은 n을 눌러 주세요. 새 질문은 그다음 '질문>'에서 받습니다.")


def complete(message, waiting):
    """학번만 입력한 경우, 학번을 기다리던 질문에 잇거나 졸업 점검 질문으로 바꿈."""
    student_id = find_student_id(message)
    if student_id and message.upper() == student_id:
        message = f"학번은 {student_id}입니다. {waiting or '졸업 요건을 충족했는지 확인해 주세요.'}"
        print(f"  · 이렇게 질문함: {message}")
    return message


def self_report(message, memory):
    """본인 답변을 정하고 학번과 함께 기억함. 같은 학번이면 다시 묻지 않고, 모름이 있으면 다시 물음."""
    student_id = find_student_id(message)
    known = memory.get("answers", {})
    if student_id and (student_id != memory.get("student_id") or "unknown" in known.values()):
        known = ask_student(Namespace(case=None, message=message, thesis=None, transfer=None), message)
        memory.update(student_id=student_id, answers=known)
    elif student_id:
        print("  · 졸업논문·편입 여부는 앞에서 답한 내용을 씀")
    return known or {key: "unknown" for key in config.SELF_QUESTIONS}


async def answer(message, memory):
    """한 질문을 처리하고 종료 상태를 돌려줌. memory는 프로그램을 끄면 사라짐."""
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid4().hex[:6]
    folder = config.ROOT / "results"
    folder.mkdir(exist_ok=True)
    log = QuietLog(folder / f"{run_id}.jsonl")
    log.emit("start", mode="real_api", run_id=run_id, case="chat", model=config.MODEL, message=message)
    answers = self_report(message, memory)
    log.emit("self_report", **answers)
    print("\n  · 질문을 읽는 중...", flush=True)
    async with create_runtime(log, answers) as graph:
        cfg = {"configurable": {"thread_id": run_id}, "recursion_limit": config.GRAPH_LIMIT}
        out = await graph.ainvoke({"message": message, "last_student_id": memory.get("student_id", "")}, cfg)
        print(f"\n[답변]\n{out['reply']}\n")
        if "__interrupt__" in out:
            decision = ask_decision()
            out = await graph.ainvoke(Command(resume=decision), cfg)
            print("→ 승인으로 기록함 (실제 발송 없음)" if decision == "approve" else "→ 거절로 기록함")
        log.emit("finish", status=out["status"], reply=out["reply"])
        return out["status"]


def main():
    sys.stdout.reconfigure(errors="replace")
    print(f"\n=== {config.SERVICE} ===")
    print("수업용 가상 학생만 조회함. 실제 학번은 넣지 마세요.\n")
    print(STUDENTS)
    print("\n예: V2302인데 졸업 못 할까 봐 불안해요. 뭐가 부족한가요?")
    print("한 번 말한 학번은 기억함. 다른 학생은 새 학번을, 처음부터 다시 하려면 처음을 입력.")
    print("답변까지 약 10초~5분 걸림. 끝내려면 q 입력.")
    memory = {}  # 마지막 학번과 본인 답변
    waiting = ""  # 학번이 없어 되물은 질문
    while True:
        try:
            message = input("\n질문> ").strip()
            if message.lower() in ("q", "quit", "exit", "끝"):
                break
            if message == "처음":
                memory, waiting = {}, ""
                print("  · 기억한 학번과 답변을 지움")
                continue
            if message:
                message = complete(message, waiting)
                status = asyncio.run(answer(message, memory))
                waiting = message if status == "need_student_id" else ""
        except (KeyboardInterrupt, EOFError):
            break
        except Exception as e:  # 오류 전문에 비밀정보가 있을 수 있어 종류만 표시
            print(f"\n오류가 나서 답하지 못함: {type(e).__name__}. 잠시 뒤 다시 질문해 주세요.")
    print("종료함.")


if __name__ == "__main__":
    main()
