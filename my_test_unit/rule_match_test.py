from app.services.rule_match_service import RuleMatchService

# 初始化服务
service = RuleMatchService()


def run_test(test_name, user_query, qa_list):
    print(f"\n{'=' * 60}")
    print(f"测试用例: {test_name}")
    print(f"用户输入: {user_query}")
    print(f"{'-' * 60}")

    # 1. 单独测试 _parse_condition 的解析逻辑
    # 假设我们只测试第一个QA的"关键匹配"字段
    if qa_list:
        sample_condition = qa_list[0]["metadata"].get("关键匹配", "")
        parsed_result = service._parse_condition(sample_condition)
        print(f"解析结果 (_parse_condition):")
        print(f"  规则字符串: {sample_condition}")
        print(f"  结构化对象: {parsed_result}")
        print(f"{'-' * 60}")

        sample_condition = qa_list[0]["metadata"].get("停止匹配", "")
        parsed_result = service._parse_condition(sample_condition)
        print(f"解析结果 (_parse_condition):")
        print(f"  规则字符串: {sample_condition}")
        print(f"  结构化对象: {parsed_result}")
        print(f"{'-' * 60}")

    # 2. 测试完整的 rule_match 流程
    try:
        # 由于 rule_match 是 async，这里需要模拟异步调用
        # 如果你是在非异步环境中运行，可以使用 asyncio.run
        import asyncio
        result = asyncio.run(service.rule_match(qa_list, user_query))
        print(f"匹配结果 (rule_match):")
        print(f"  完整返回: {result}")
        # 简化输出：只打印匹配到的 index
        matched_indices = [item['index'] for item in result]
        print(f"  匹配到的索引: {matched_indices}")
    except Exception as e:
        print(f"  执行错误: {e}")


# =============================================
# 开始执行测试用例
# =============================================

if __name__ == "__main__":
    qa = [{
        "index": 0,
        "metadata": {
            "关键匹配": "(短信，方案编号)，2224",
            "停止匹配": ""
        }
    }]
    run_test("复杂嵌套逻辑", "13244 短信的2344方编号 2224", qa)
