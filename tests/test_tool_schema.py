"""工具入参一致性守护：args_schema 字段与函数签名必须逐字段对齐。

用 AST 静态检查，不需要安装 langchain / pydantic，避免「加字段只改一处」的漂移。
"""
import ast
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1] / "app" / "agents" / "tools"
INJECTED_PARAMS = {"state", "tool_call_id"}

CASES = [
    ("get_knowledge.py", "KnowledgeQueryArgs", "get_knowledge"),
    ("get_nengkai_info.py", "NengkaiQueryArgs", "get_nengkai_info"),
    ("get_zhice_info.py", "ZhiceQueryArgs", "get_zhice_info"),
    ("invoke_agent.py", "InvokeAgentArgs", "invoke_agent"),
    ("report_decision_basis.py", "ReportDecisionBasisArgs", "report_decision_basis"),
]


def _schema_fields(tree: ast.Module, class_name: str) -> list[str]:
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return [
        n.target.id
        for n in node.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    ]


def _function_params(tree: ast.Module, func_name: str) -> list[str]:
    node = next(
        n
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == func_name
    )
    return [a.arg for a in node.args.args]


class TestToolSchemaContract(unittest.TestCase):
    def test_schema_matches_signature(self):
        for filename, class_name, func_name in CASES:
            with self.subTest(filename=filename):
                tree = ast.parse((TOOLS_DIR / filename).read_text(encoding="utf-8"))
                schema = _schema_fields(tree, class_name)
                params = [
                    p for p in _function_params(tree, func_name) if p not in INJECTED_PARAMS
                ]
                self.assertEqual(
                    schema,
                    params,
                    f"{filename}: args_schema 字段与函数签名不一致，加字段时请两处同步",
                )

    def test_impl_functions_are_separate_from_tool_shells(self):
        """确定性分发依赖 impl 与 @tool 薄壳分离，防止后续合并回退。"""
        for filename, _, _ in CASES:
            if filename == "invoke_agent.py":
                continue
            tree = ast.parse((TOOLS_DIR / filename).read_text(encoding="utf-8"))
            names = {
                n.name for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            self.assertIn(filename.replace(".py", "_impl"), names, filename)


if __name__ == "__main__":
    unittest.main()
