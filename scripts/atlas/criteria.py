"""Pair explicit examples with static result checks. No evaluation of source text."""

from __future__ import annotations

import ast
import re
from collections import defaultdict

_INLINE = re.compile(r"(?<!`)`([^`\n]{1,240})`(?!`)")


def _literal(node):
    if isinstance(node, ast.Constant):
        return type(node.value) in (str, bytes, int, bool, type(None))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return isinstance(node.operand, ast.Constant) and type(node.operand.value) is int
    return isinstance(node, (ast.List, ast.Tuple)) and all(_literal(x) for x in node.elts)


def inputs(call):
    if not isinstance(call, ast.Call) or not all(_literal(x) for x in call.args):
        return None
    if not all(k.arg and _literal(k.value) for k in call.keywords):
        return None
    text = ", ".join(ast.unparse(x) for x in [*call.args, *call.keywords])
    return text if len(text) <= 240 else None


def expectation(test, expr):
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or test.left is not expr:
        return None
    right = test.comparators[0]
    if isinstance(test.ops[0], ast.Is) and isinstance(right, ast.Constant) and right.value is None:
        return "is None"
    if isinstance(test.ops[0], ast.Eq) and _literal(right):
        text = ast.unparse(right)
        if len(text) <= 240:
            return "== " + text
    return None


def examples(text, name):
    """The symbol and the whole comparison must be in one inline code span."""
    for match in _INLINE.finditer(text):
        code = match[1].strip()
        if not code.startswith(name + "("):
            continue
        try:
            test = ast.parse(code, mode="eval").body
        except (ValueError, SyntaxError, RecursionError):
            continue
        if not isinstance(test, ast.Compare) or not (expected := expectation(test, test.left)):
            continue
        call = test.left
        selector = None
        if isinstance(call, ast.Attribute):
            selector, call = call.attr, call.value
        elif isinstance(call, ast.Subscript) and _literal(call.slice):
            selector, call = "[" + ast.unparse(call.slice) + "]", call.value
        args = inputs(call)
        if args is not None and isinstance(call.func, ast.Name) and call.func.id == name:
            yield dict(label=code, inputs=args, selector=selector, expected=expected)


def compare(criteria, rows, files):
    """Index by exact syntax of literal inputs. Keep each reported case independent."""
    by_input = defaultdict(list)
    body = False
    for row in rows:
        body |= "function_body" in row["roles"]
        for link in row["result_checks"]:
            if "inputs" in link:
                by_input[link["inputs"]].append((row, link))
    for criterion in criteria:
        status = "no_body" if not body else "unresolved"
        if by_input:
            status = "other_inputs"
        pairs = by_input.get(criterion["inputs"], ())
        if not pairs:
            yield dict(criterion, status=status)
        for row, link in pairs:
            path = row["source"].rsplit(":", 1)[0]
            status = "unresolved"
            if link["kind"] in ("item", "attribute", "value", "is_none"):
                if link.get("selector") != criterion["selector"]:
                    status = "other_property"
                elif "expect" in link:
                    status = "same_expectation" if link["expect"] == criterion["expected"] else "different_expectation"
            elif link["kind"] == "not_none":
                status = (
                    "different_expectation"
                    if criterion["selector"] is None and criterion["expected"] == "is None"
                    else "presence_only"
                )
            yield dict(
                criterion,
                status=status,
                run=row["run"],
                nodeid=row["nodeid"],
                result=row["result"],
                call_read=files.address(f"{path}:{link['call']}"),
                check_read=files.address(f"{path}:{link['check']}"),
                target_read=row["target_read"],
                expression=link["expression"],
                **({"helper": link["helper"]} if "helper" in link else {}),
            )
