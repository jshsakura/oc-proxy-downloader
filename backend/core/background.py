# -*- coding: utf-8 -*-
"""Run work nobody awaits without losing it or its errors.

asyncio keeps only a weak reference to a task, so one that is merely started can
vanish halfway, and its exception is reported only when it is garbage collected.
"""
import asyncio
import threading
import traceback
from typing import Coroutine

_tasks = set()


def spawn(work: Coroutine) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(work)
    _tasks.add(task)
    task.add_done_callback(_finished)
    return task


def _finished(task: asyncio.Task) -> None:
    _tasks.discard(task)
    if not task.cancelled() and task.exception():
        _report(f"뒤에서 돌던 작업 {task.get_coro().__qualname__}", task.exception())


def _report(where: str, error: BaseException) -> None:
    print(f"[ERROR] {where}: {type(error).__name__}: {error}")
    print("[ERROR] " + "".join(traceback.format_exception(error)).replace("\n", "\n[ERROR] "))


def watch_everything(loop: asyncio.AbstractEventLoop) -> None:
    """Log what slips past every handler, from callbacks and from threads."""
    def from_loop(_loop, context: dict) -> None:
        error = context.get("exception")
        if error:
            _report(context.get("message") or "이벤트 루프", error)
        else:
            print(f"[WARNING] 이벤트 루프: {context.get('message')}")

    def from_thread(args) -> None:
        if args.exc_type is not SystemExit:
            _report(f"스레드 {args.thread.name if args.thread else '?'}", args.exc_value)

    loop.set_exception_handler(from_loop)
    threading.excepthook = from_thread
