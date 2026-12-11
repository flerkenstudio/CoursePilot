"""Restricted code runner: validated Python AST in a time-limited child process."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from typing import Any


_CHILD = r'''
import ast, json, sys
src=sys.stdin.read()
tree=ast.parse(src, mode="exec")
allowed=(ast.Module,ast.Expr,ast.Assign,ast.Name,ast.Load,ast.Store,ast.Constant,ast.BinOp,ast.Add,ast.Sub,ast.Mult,ast.Div,ast.FloorDiv,ast.Mod,ast.Pow,ast.UnaryOp,ast.USub,ast.UAdd,ast.Compare,ast.Eq,ast.NotEq,ast.Lt,ast.LtE,ast.Gt,ast.GtE,ast.If,ast.For,ast.Call,ast.List,ast.Tuple,ast.Subscript,ast.Slice,ast.BoolOp,ast.And,ast.Or,ast.Not)
nodes=list(ast.walk(tree))
if len(nodes)>1000: raise ValueError("program too large")
for n in nodes:
 if not isinstance(n,allowed): raise ValueError("unsupported syntax: "+type(n).__name__)
 if isinstance(n,ast.Name) and n.id.startswith("_"): raise ValueError("private names are blocked")
 if isinstance(n,ast.Call) and (not isinstance(n.func,ast.Name) or n.func.id not in {"print","range","len","sum","min","max","abs"}): raise ValueError("function call blocked")
 if isinstance(n,ast.BinOp) and isinstance(n.op,ast.Pow) and isinstance(n.right,ast.Constant) and isinstance(n.right.value,(int,float)) and abs(n.right.value)>100: raise ValueError("exponent limit exceeded")
out=[]
def safe_print(*args):
 s=" ".join(map(str,args))
 if sum(map(len,out))+len(s)>12000: raise ValueError("output limit exceeded")
 out.append(s)
def safe_range(*args):
 r=range(*args)
 if len(r)>10000: raise ValueError("iteration limit exceeded")
 return r
safe={"print":safe_print,"range":safe_range,"len":len,"sum":sum,"min":min,"max":max,"abs":abs}
exec(compile(tree,"<coursepilot>","exec"),{"__builtins__":safe}, {})
print(json.dumps({"output":"\n".join(out)}))
'''


def run_python(code: str, timeout_seconds: float = 2.0) -> dict[str, Any]:
    if not code.strip() or len(code) > 12000:
        return {"passed": False, "error": "Code must contain 1 to 12000 characters."}
    try:
        result = subprocess.run([sys.executable, "-I", "-S", "-c", _CHILD], input=code,
                                text=True, capture_output=True, timeout=max(.2, min(5, timeout_seconds)),
                                cwd=os.environ.get("TEMP", "C:\\Windows\\Temp"),
                                env={"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")})
    except subprocess.TimeoutExpired:
        return {"passed": False, "error": "Execution timed out."}
    if result.returncode:
        return {"passed": False, "error": result.stderr[:2000]}
    try:
        return {"passed": True, **json.loads(result.stdout)}
    except json.JSONDecodeError:
        return {"passed": False, "error": "Sandbox returned invalid output."}


def run_readonly_sql(query: str, rows: list[tuple] | None = None) -> dict[str, Any]:
    sql = query.strip()
    if not sql.lower().startswith(("select", "with")) or ";" in sql.rstrip(";"):
        return {"passed": False, "error": "Only one read-only SELECT or WITH query is allowed."}
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE demo(value TEXT, number INTEGER)")
        db.executemany("INSERT INTO demo VALUES(?,?)", rows or [("alpha", 1), ("beta", 2)])
        db.execute("PRAGMA query_only=ON")
        result = db.execute(sql).fetchmany(100)
        return {"passed": True, "rows": result}
    except sqlite3.Error as exc:
        return {"passed": False, "error": str(exc)[:1000]}
    finally:
        db.close()
