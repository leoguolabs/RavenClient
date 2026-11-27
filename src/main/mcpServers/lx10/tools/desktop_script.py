"""Run LX10 test scripts with a limited Python environment on the workstation."""

import ast
import asyncio
import builtins
import datetime
import io
import json
import math
import random
import re
import sys
import time
import traceback
from types import SimpleNamespace

SAFE_BUILTINS = (
    "abs all any bin bool bytes chr dict divmod enumerate filter float frozenset hash hex int "
    "isinstance iter len list map max min oct ord pow range repr reversed round set slice sorted str sum tuple zip "
    "Exception ValueError TypeError KeyError IndexError AttributeError RuntimeError ImportError NameError"
).split()
PUBLIC_MEMBERS = {
    "call", "call_async", "available_tools", "parse_result", "help", "loads", "dumps",
    "search", "match", "fullmatch", "findall", "split", "sub", "escape", "compile",
    "group", "groups", "groupdict", "start", "end", "span",
    "random", "randint", "uniform", "sample", "choice", "shuffle", "seed",
    "datetime", "date", "timedelta", "timezone", "utc", "today", "now", "utcnow", "strptime",
    "fromisoformat", "isoformat", "strftime", "timestamp", "total_seconds",
    "year", "month", "day", "hour", "minute", "second", "microsecond", "replace",
    "time", "sleep", "monotonic", "run", "gather", "format_exc",
    "get", "items", "keys", "values", "copy", "update", "setdefault", "pop", "clear",
    "append", "extend", "insert", "remove", "sort", "reverse", "index", "count",
    "join", "strip", "lstrip", "rstrip", "lower", "upper", "casefold", "capitalize",
    "startswith", "endswith", "find", "rfind", "encode", "decode", "splitlines",
    "add", "discard", "union", "intersection", "difference", "issubset", "issuperset",
} | {name for name in dir(math) if not name.startswith("_")}


class ScriptDeadline(BaseException):
    pass


def _validate(source: str) -> ast.AST:
    tree = ast.parse(source, mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id.startswith("_") and node.id != "__result__":
            raise ValueError("Private names are unavailable in LX10 scripts")
        if isinstance(node, ast.Attribute) and node.attr not in PUBLIC_MEMBERS:
            raise ValueError(f"Attribute {node.attr} is unavailable in LX10 scripts")
        if isinstance(node, ast.ImportFrom) and (
            node.level or any(name.name == "*" or name.name.startswith("_") for name in node.names)
        ):
            raise ValueError("Import named public members from a supported module")
        if isinstance(node, (ast.ClassDef, ast.Global, ast.Nonlocal, ast.MatchClass)) or (
            isinstance(node, ast.ExceptHandler) and node.type is None
        ):
            raise ValueError("This Python construct is unavailable in LX10 scripts")
    return tree


def run(arguments: dict, interface) -> dict:
    output = io.StringIO()
    result = {
        "status": "success",
        "stdout": "",
        "stderr": "",
        "return_value": None,
        "error": None,
        "executed": False,
        "timeout_occurred": False,
        "timestamp": time.time(),
    }
    try:
        timeout = float(arguments.get("timeout", 30))
        if not 0 < timeout <= 300:
            raise ValueError("Timeout must be greater than zero and at most 300 seconds")
        deadline = time.monotonic() + timeout
        code = arguments.get("code", "")
        if not isinstance(code, str) or not code.strip() or len(code) > 100_000:
            raise ValueError("Provide 1 to 100,000 characters of Python code")

        def trace(frame, event, _argument):
            if frame.f_code.co_filename == "<lx10-script>":
                if time.monotonic() >= deadline:
                    raise ScriptDeadline
                return trace
            return None

        def print_output(*values, sep=" ", end="\n"):
            if output.tell() > 1_000_000:
                raise ValueError("Script output exceeded 1 MiB")
            print(*values, sep=sep, end=end, file=output)

        def sleep(seconds):
            if time.monotonic() + seconds > deadline:
                raise ScriptDeadline
            time.sleep(seconds)

        async def async_sleep(seconds):
            if time.monotonic() + seconds > deadline:
                raise ScriptDeadline
            await asyncio.sleep(seconds)

        def tool_call(name, **kwargs):
            if name not in interface.available_tools or name == "execute_python_code":
                raise ValueError(f"Tool {name} is unavailable inside scripts")
            return interface.call(name, **kwargs)

        async def tool_call_async(name, **kwargs):
            return await asyncio.to_thread(tool_call, name, **kwargs)

        modules = {
            "json": SimpleNamespace(loads=json.loads, dumps=json.dumps),
            "math": SimpleNamespace(**{name: getattr(math, name) for name in dir(math) if not name.startswith("_")}),
            "re": SimpleNamespace(**{name: getattr(re, name) for name in ("search", "match", "fullmatch", "findall", "split", "sub", "escape", "compile")}),
            "random": SimpleNamespace(**{name: getattr(random, name) for name in ("random", "randint", "uniform", "sample", "choice", "shuffle", "seed")}),
            "datetime": SimpleNamespace(datetime=datetime.datetime, date=datetime.date, timedelta=datetime.timedelta, timezone=datetime.timezone),
            "time": SimpleNamespace(time=time.time, sleep=sleep, monotonic=time.monotonic, strftime=time.strftime),
            "asyncio": SimpleNamespace(run=asyncio.run, sleep=async_sleep, gather=asyncio.gather),
            "traceback": SimpleNamespace(format_exc=traceback.format_exc),
        }
        allowed_modules = modules if arguments.get("allow_imports", True) else {}

        def import_module(name, *_args, **_kwargs):
            if name not in allowed_modules:
                raise ImportError(f"Module {name} is unavailable in LX10 scripts")
            return allowed_modules[name]

        environment = {
            **{name: modules[name] for name in ("json", "time")},
            **allowed_modules,
            "__builtins__": {
                **{name: getattr(builtins, name) for name in SAFE_BUILTINS},
                "__import__": import_module,
                "print": print_output,
            },
            "mcp_tools": SimpleNamespace(
                call=tool_call,
                call_async=tool_call_async,
                available_tools=interface.available_tools,
                parse_result=interface.parse_result,
                help=interface.help,
            ),
        }
        compiled = compile(_validate(code), "<lx10-script>", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        previous_trace = sys.gettrace()
        try:
            sys.settrace(trace)
            coroutine = eval(compiled, environment)
            if coroutine is not None:
                asyncio.run(coroutine)
        finally:
            sys.settrace(previous_trace)
        result["executed"] = True
        if "__result__" in environment:
            result["return_value"] = str(environment["__result__"])
    except ScriptDeadline:
        result.update(status="error", error_type="timeout", error="LX10 script timed out", timeout_occurred=True)
    except Exception as exc:
        result.update(status="error", error_type="syntax_error" if isinstance(exc, SyntaxError) else "runtime_error",
                      error=str(exc))
    result["stdout"] = output.getvalue()
    return result
