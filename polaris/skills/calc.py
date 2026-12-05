import ast
import math
import operator
from polaris.skills.base import Skill, Result

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.FloorDiv: operator.floordiv, ast.USub: operator.neg, ast.UAdd: operator.pos}

def _eval(node):
    """Sadece sayılar, + - * / ** % ve sqrt: başka hiçbir şeyi çalıştırmaz."""
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > 100 or (abs(left) > 1 and
                                                abs(right) * math.log10(abs(left)) > 300)):
            raise ValueError("result too large")
        return _check(_OPS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "sqrt" and len(node.args) == 1 and not node.keywords):
        return math.sqrt(_eval(node.args[0]))
    raise ValueError("unsupported expression")

def _check(v):
    if abs(v) > 1e300:
        raise ValueError("result too large")
    return v

def _fmt(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return str(int(v))
    if isinstance(v, int):
        return str(v)
    return f"{v:.6g}"

class Calculator(Skill):
    name = "math.calc"
    description = "Calculate an arithmetic expression (+ - * / ** % sqrt), e.g. 9**2 or sqrt(144)"
    risk = "none"
    params = {"expression": "arithmetic expression", "label": "optional spoken description"}

    def run(self, args):
        expr = str(args.get("expression", "")).strip()
        try:
            value = _fmt(_eval(ast.parse(expr, mode="eval")))
        except Exception:
            return Result(False, "I couldn't work that out.")
        label = str(args.get("label") or "").strip()
        say = f"{label[0].upper() + label[1:]} is {value}." if label else f"The answer is {value}."
        card = {"kind": "stat", "title": (label or "Result"), "value": value, "text": expr}
        return Result(True, say, card)