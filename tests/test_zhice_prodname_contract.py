"""agent 调用智策的入参契约守护：prodname 不得在工具层 / 请求体层丢失。

零第三方依赖，全部用 AST 静态解析，避免「新增 zc 参数只改一条链路」的漂移：

    build_zc_query_parameter (12 项，含 time_tj)
        └─ state.zc_query_parameter → get_zhice_info_impl 的兜底来源
            └─ _ZHICE_FIELDS / ZhiceQueryArgs / get_zhice_info 签名 / params
                └─ build_zhice_payload.businessInfo (11 项，不含 time_tj)

由 xiaoxin_KQS 的「agent 调用智策的参数里也要有 prodname」需求引入。
"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL_FILE = ROOT / "app" / "agents" / "tools" / "get_zhice_info.py"
PARAMS_FILE = ROOT / "app" / "data_acquisition" / "party_interfaces" / "parameters.py"
PAYLOAD_FILE = ROOT / "app" / "domain" / "zhice_params.py"
PROMPTS_FILE = ROOT / "app" / "agents" / "prompts.py"
INJECTED_PARAMS = {"state"}


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _class_fields(tree: ast.Module, name: str) -> list[str]:
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
    return [
        n.target.id
        for n in node.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    ]


def _function(tree: ast.Module, name: str):
    # build_zc_query_parameter 是 QueryParameterBuilder 的静态方法，需全树搜索
    return next(
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name
    )


def _signature(tree: ast.Module, name: str) -> list[str]:
    return [a.arg for a in _function(tree, name).args.args if a.arg not in INJECTED_PARAMS]


def _assigned_dict_keys(func, var_name: str) -> list[str]:
    """取函数内 `var_name = {...}` 字典字面量的键。"""
    for node in ast.walk(func):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == var_name for t in node.targets)
            and isinstance(node.value, ast.Dict)
        ):
            return [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
    return []


def _return_dict_keys(func) -> list[str]:
    for node in ast.walk(func):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            return [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
    return []


def _tuple_constant(tree: ast.Module, var_name: str) -> list[str]:
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == var_name for t in node.targets)
            and isinstance(node.value, (ast.Tuple, ast.List))
        ):
            return [e.value for e in node.value.elts if isinstance(e, ast.Constant)]
    return []


class TestProdnameInAgentToolContract(unittest.TestCase):
    def setUp(self):
        self.tool = _parse(TOOL_FILE)
        self.payload = _parse(PAYLOAD_FILE)
        self.builder = _function(_parse(PARAMS_FILE), "build_zc_query_parameter")

    def test_prodname_in_every_agent_side_parameter_list(self):
        lists = {
            "ZhiceQueryArgs": _class_fields(self.tool, "ZhiceQueryArgs"),
            "get_zhice_info signature": _signature(self.tool, "get_zhice_info"),
            "_ZHICE_FIELDS": _tuple_constant(self.tool, "_ZHICE_FIELDS"),
            "params dict": _assigned_dict_keys(_function(self.tool, "get_zhice_info"), "params"),
        }
        for where, fields in lists.items():
            with self.subTest(where=where):
                self.assertIn("prodname", fields)

    def test_schema_and_signature_stay_aligned(self):
        self.assertEqual(
            _class_fields(self.tool, "ZhiceQueryArgs"),
            _signature(self.tool, "get_zhice_info"),
        )

    def test_tool_layer_matches_state_parameter_dictionary(self):
        """工具白名单与 zc_query_parameter 全量对齐：显式传参与 state 兜底都不丢字段。"""
        state_keys = _return_dict_keys(self.builder)
        fields = _tuple_constant(self.tool, "_ZHICE_FIELDS")
        self.assertEqual(set(fields), set(state_keys))
        self.assertEqual(len(fields), len(set(fields)), "_ZHICE_FIELDS 不应重复")

    def test_business_info_matches_state_parameters_except_time_tj(self):
        """归一化请求体 = zc_query_parameter 去掉只参与时间推导的 time_tj。"""
        info = _assigned_dict_keys(_function(self.payload, "build_zhice_payload"), "business_info")
        expected = set(_return_dict_keys(self.builder)) - {"time_tj"}
        self.assertEqual(set(info), expected)
        self.assertEqual(len(info), len(set(info)), "business_info 不应重复")

    def test_prompt_lists_prodname_for_get_zhice_info(self):
        text = PROMPTS_FILE.read_text(encoding="utf-8")
        line = next(
            ln for ln in text.splitlines()
            if ln.strip().startswith("*   **参数**") and "`api_code`" in ln
        )
        self.assertIn("prodname", line)


if __name__ == "__main__":
    unittest.main()
