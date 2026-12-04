import json
from typing import Dict, Any

from langgraph.config import get_stream_writer

from app.infrastructure.history_log import get_history_log


class SkipConnectionService:
    # 1. 定义保护字段：这些字段即使在历史日志中存在，也绝不允许覆盖当前 State
    PROTECTED_KEYS = {
        "final_answer",
        "after_info_query",
        "show_attachment",
        "is_multi_api",
        "error",
        "node_durations",
        "total_duration",
        "history_id"
    }

    # 2. 定义白名单节点：只有这些节点的日志才会被用于状态恢复
    # 这确保了只恢复核心业务数据，忽略监控或调试信息
    ALLOWED_NODES = {
        "attachment_data_extract",
        "preprocess_query",
        "rag_query",
        "candidate_select",
        "info_query",
        "qa_match"
    }

    REWRITE_NODES = {
        "attachment_data_extract",
        "preprocess_query",
        "rag_query",
        "candidate_select",
        "info_query",
    }

    async def handle_historical_state(self, history_id: str) -> Dict[str, Any]:
        """
        主入口：根据 history_id 恢复状态
        """
        writer = get_stream_writer()

        talkId, _ = history_id.split("-", maxsplit=1)
        # 3. 获取原始日志字符串
        raw_logs = await get_history_log(talkId)
        # raw_logs = await self._fetch_logs(talkId)
        if not raw_logs:
            return {}

        # 4. 解析 JSON 数组
        log_entries = json.loads(raw_logs)

        update_dict = {}

        for entry in log_entries:
            if not isinstance(entry, dict):
                continue

            # --- 新增的双重校验逻辑 ---

            # 校验 1: type 必须是 "logs"
            if entry.get("type") != "logs":
                continue

            # 校验 2: current_node 必须在白名单中
            current_node = entry.get("current_node")
            if current_node not in self.ALLOWED_NODES:
                continue

            # 将需要重传的节点logs中的"node_duration", "total_duration"置为0后返回
            if current_node in self.REWRITE_NODES:
                entry.update({"node_duration": 0, "total_duration": 0})
                writer(entry)

            # --- 核心逻辑：提取并合并状态 ---
            for key, value in entry.items():
                # 跳过元数据字段
                if key in ["type", "node_duration", "total_duration", "current_node"]:
                    continue

                # 特殊映射：matched_qa → last_matched_qa
                if key == "matched_qa":
                    update_dict["last_matched_qa"] = value
                    continue

                # 核心逻辑：保护字段检查
                if key in self.PROTECTED_KEYS:
                    continue

                # 更新状态字典
                update_dict[key] = value

        return update_dict

    async def _fetch_logs(self, talkId: str) -> str:
        """
        模拟接口返回
        实际使用时请替换为 await get_history_log(talkId)
        """
        # --- Mock 数据开始 ---
        mock_json = """
        [
          {
            "type": "logs",
            "current_node": "is_spec_answer",
            "node_duration": 1.545224905014038,
            "total_duration": 1.545224905014038,
            "final_answer": "",
            "error": ""
          },
          {
            "type": "logs",
            "current_node": "attachment_data_extract",
            "node_duration": 0.0000026226043701171875,
            "total_duration": 1.5452275276184082,
            "final_answer": "",
            "error": ""
          },
          {
            "type": "logs",
            "current_node": "preprocess_query",
            "node_duration": 3.6168525218963623,
            "total_duration": 5.1620800495147705,
            "original_question": "查询19862023503包月量",
            "minimal_question": "查询包月量",
            "cleaned_question": "查询此用户的套餐",
            "extracted_info": {
              "product": [],
              "time": [],
              "phone": [
                "19862023503"
              ],
              "location": [],
              "errinfo": "",
              "prodid": "",
              "prodname": ""
            },
            "cached_phone": "19862023503"
          },
          {
            "type": "logs",
            "current_node": "rag_query",
            "node_duration": 1.9387445449829102,
            "total_duration": 7.100824594497681,
            "retrieved_qa": [
              {
                "index": 1,
                "access_key": "202607311056538982",
                "question": "查询流量优惠、流量使用情况、流量失效优惠、XX包月量",
                "answer": "if 问题内容like '流量优惠' then 获取access_key为202607231021105874中的知识，并结合客户问题回答，若智策接口编码：XXZNT_CSP_YHSXYHHDCX 返回值中优惠类型=“主套餐”  then 展示产品编码、产品名称、产品生效时间、产品结束时间字段； 若智策接口编码：XXZNT_CSP_YHSXYHHDCX 返回值中优惠类型=“普通优惠”   then 展示优惠编码、优惠名称、优惠生效时间、优惠失效时间、优惠受理渠道字段。\\nif 问题内容like '流量使用情况' then 调用智能体：流量智能体，并结合客户问题回答。\\nif 问题内容like '包月量' then 查询能开-baoyuefei接口，并结合客户问题回答。\\nif 问题内容like '流量失效优惠' then 调用智策接口：XXZNT_CSP_YHSXYHHDCX（智策接口编码），并结合客户问题回答。",
                "metadata": {
                  "生效时间": 1785837081583,
                  "多接口": "是",
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "知识级别": "省级",
                  "attachment_exists": false
                }
              },
              {
                "index": 2,
                "access_key": "202606051838254367",
                "question": "查询余额",
                "answer": "...",
                "metadata": {
                  "生效时间": 1779897600000,
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "跳转": "余额溯源",
                  "知识级别": "省级"
                }
              },
              {
                "index": 3,
                "access_key": "202606051837103647",
                "question": "查某月账单",
                "answer": "直接输出账单全部信息",
                "metadata": {
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "一级分类": "宽带业务",
                  "跳转": "账单",
                  "知识级别": "省级",
                  "二级分类": "账单"
                }
              },
              {
                "index": 4,
                "access_key": "202606091601549240",
                "question": "查看某日前后的话费余额变化情况",
                "answer": "...",
                "metadata": {
                  "生效时间": 1782206363423,
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "查询sql/接口": "接口-YESY_ZJYEBD",
                  "知识级别": "省级"
                }
              },
              {
                "index": 5,
                "access_key": "202606051838287473",
                "question": "查询...电视业务信息",
                "answer": "...",
                "metadata": {
                  "生效时间": 1779897600000,
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "跳转": "家庭宽带",
                  "知识级别": "省级"
                }
              },
              {
                "index": 6,
                "access_key": "202606051837151348",
                "question": "查询账单xxx是什么业务/费用",
                "answer": "输出用户信息中和问题对应的业务/费用的详情",
                "metadata": {
                  "生效时间": 1779984000000,
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "一级分类": "宽带业务",
                  "跳转": "账单",
                  "知识级别": "省级",
                  "二级分类": "账单"
                }
              },
              {
                "index": 7,
                "access_key": "202606051838199621",
                "question": "...的缴费记录",
                "answer": "...",
                "metadata": {
                  "生效时间": 1782349931698,
                  "归属地市": "全省",
                  "知识归属地市": "全省",
                  "查询sql/接口": "接口-YESY_JFBKJCX",
                  "知识级别": "省级"
                }
              }
            ],
            "final_answer": null
          },
          {
            "type": "logs",
            "current_node": "candidate_select",
            "node_duration": 5.703731536865234,
            "total_duration": 12.804556131362915,
            "candidate_qa": [
              {
                "candidate_index": 1,
                "reason": "问题直接涉及包月量查询，与用户问题高度一致",
                "question": "查询流量优惠、流量使用情况、流量失效优惠、XX包月量",
                "answer": "if 问题内容like '流量优惠' then 获取access_key为202607231021105874中的知识，并结合客户问题回答，若智策接口编码：XXZNT_CSP_YHSXYHHDCX 返回值中优惠类型=“主套餐”  then 展示产品编码、产品名称、产品生效时间、产品结束时间字段； 若智策接口编码：XXZNT_CSP_YHSXYHHDCX 返回值中优惠类型=“普通优惠”   then 展示优惠编码、优惠名称、优惠生效时间、优惠失效时间、优惠受理渠道字段。\\nif 问题内容like '流量使用情况' then 调用智能体：流量智能体，并结合客户问题回答。\\nif 问题内容like '包月量' then 查询能开-baoyuefei接口，并结合客户问题回答。\\nif 问题内容like '流量失效优惠' then 调用智策接口：XXZNT_CSP_YHSXYHHDCX（智策接口编码），并结合客户问题回答。"
              },
              {
                "candidate_index": 3,
                "reason": "账单信息可能包含包月量相关内容，具有辅助参考价值",
                "question": "查某月账单",
                "answer": "直接输出账单全部信息"
              },
              {
                "candidate_index": 6,
                "reason": "涉及账单业务解释，有助于理解包月量的构成",
                "question": "查询账单xxx是什么业务/费用",
                "answer": "输出用户信息中和问题对应的业务/费用的详情"
              },
              {
                "candidate_index": 2,
                "reason": "余额查询与套餐使用情况相关，可辅助判断包月量状态",
                "question": "查询余额",
                "answer": "..."
              },
              {
                "candidate_index": 7,
                "reason": "缴费记录可能反映包月量的使用和支付情况",
                "question": "...的缴费记录",
                "answer": "..."
              }
            ],
            "final_answer": null
          },
          {
            "type": "logs",
            "current_node": "qa_match",
            "node_duration": 0.7748794555664062,
            "total_duration": 13.579435586929321,
            "matched_qa": [
              {
                "matched_index": 1,
                "access_key": "202607311056538982"
              }
            ],
            "needs_info_query": false,
            "needs_redirection": false,
            "redirection_uri": null
          },
          {
            "type": "logs",
            "current_node": "info_query",
            "node_duration": 0.000499725341796875,
            "total_duration": 13.579935312271118,
            "matched_qa": [
              {
                "matched_index": 1,
                "access_key": "202607311056538982",
                "ref_info": "多接口类型",
                "api_code": "接口-多接口"
              }
            ],
            "zc_query_parameter": {
              "operid": "wangsi",
              "servnumber": "19862023503",
              "region": "999",
              "starttime": "",
              "endtime": "",
              "time_jf": "",
              "prodid": "",
              "errinfo": "",
              "prodname": ""
            },
            "nk_query_parameter": {
              "TELNUM": "19862023503",
              "CYCLE": "20260801"
            },
            "cached_phone": "19862023503",
            "after_info_query": true,
            "error": null
          },
          {
            "type": "logs",
            "current_node": "multi_api",
            "content": {
              "type": "tool_monitor",
              "tool_name": "get_nengkai_info",
              "input_args": {
                "api_name": "baoyuefei"
              },
              "duration_ms": 1114.21,
              "response_data": {
                "code": 0,
                "msg": "success",
                "data": {
                  "项目0": {
                    "套餐描述": "10元/月，包套内1GB全国流量，不可共享。",
                    "套餐名称": "10元/月，包套内1GB全国流量，不可共享（结转）",
                    "资费列表": [
                      {
                        "剩余量": "1024.00",
                        "资费政策名称": "",
                        "planType": "0",
                        "LIMITRATE": "N",
                        "flowTypeInfo": "1",
                        "超出使用量": "0.00",
                        "usageRatio": "0%",
                        "通讯类型": "GPRS",
                        "includeOnceTariff": "0",
                        "carryOver": "HCOF=1",
                        "此项目失效时间": "20260831",
                        "资费政策ID": "605117",
                        "已经使用的量": "0.00",
                        "量的单位": "流量(MB)",
                        "此项目开始时间": "20260801",
                        "romaType": "2",
                        "LIMITRES": "0",
                        "赠送的总量": "1024.00",
                        "isShare": "0",
                        "用户类型": "普通GPRS",
                        "套餐ID": "O4C3"
                      }
                    ],
                    "类型(产品包、产品、优惠)": "Privilege",
                    "套餐ID": "O4C3JZ"
                  },
                  "项目1": {
                    "套餐描述": "10元/月，包套内1GB全国流量，不可共享。",
                    "套餐名称": "10元/月，包套内1GB全国流量，不可共享",
                    "资费列表": [
                      {
                        "剩余量": "1024.00",
                        "资费政策名称": "",
                        "planType": "0",
                        "LIMITRATE": "N",
                        "flowTypeInfo": "1",
                        "超出使用量": "0.00",
                        "usageRatio": "0%",
                        "通讯类型": "GPRS",
                        "includeOnceTariff": "0",
                        "carryOver": "",
                        "此项目失效时间": "20260831",
                        "资费政策ID": "605117",
                        "已经使用的量": "0.00",
                        "量的单位": "流量(MB)",
                        "此项目开始时间": "20260801",
                        "romaType": "2",
                        "LIMITRES": "0",
                        "赠送的总量": "1024.00",
                        "isShare": "0",
                        "用户类型": "普通GPRS",
                        "套餐ID": "O4C3"
                      }
                    ],
                    "类型(产品包、产品、优惠)": "Privilege",
                    "套餐ID": "O4C3"
                  },
                  "项目2": {
                    "套餐描述": "专项流量畅享包-12个月",
                    "套餐名称": "专项流量畅享包-12个月",
                    "资费列表": [
                      {
                        "剩余量": "51200.00",
                        "资费政策名称": "",
                        "planType": "0",
                        "LIMITRATE": "N",
                        "flowTypeInfo": "1",
                        "超出使用量": "0.00",
                        "usageRatio": "0%",
                        "通讯类型": "GPRS",
                        "includeOnceTariff": "0",
                        "carryOver": "",
                        "此项目失效时间": "20260831",
                        "资费政策ID": "609964",
                        "已经使用的量": "0.00",
                        "量的单位": "流量(MB)",
                        "此项目开始时间": "20260801",
                        "romaType": "2",
                        "LIMITRES": "0",
                        "赠送的总量": "51200.00",
                        "isShare": "0",
                        "用户类型": "默认",
                        "套餐ID": "ENJ4"
                      },
                      {
                        "剩余量": "51200.00",
                        "资费政策名称": "",
                        "planType": "3",
                        "LIMITRATE": "N",
                        "flowTypeInfo": "5",
                        "超出使用量": "0.00",
                        "usageRatio": "0%",
                        "通讯类型": "GPRS",
                        "includeOnceTariff": "0",
                        "carryOver": "",
                        "此项目失效时间": "20260831",
                        "资费政策ID": "609965",
                        "已经使用的量": "0.00",
                        "量的单位": "流量(MB)",
                        "此项目开始时间": "20260801",
                        "romaType": "2",
                        "LIMITRES": "0",
                        "赠送的总量": "51200.00",
                        "isShare": "0",
                        "用户类型": "默认",
                        "套餐ID": "ENJ4"
                      }
                    ],
                    "类型(产品包、产品、优惠)": "Privilege",
                    "套餐ID": "ENJ4"
                  },
                  "项目3": {
                    "套餐描述": "9元/月，套餐内含100分钟国内通话（不含港澳台），不可共享，超出后0.19元/分钟",
                    "套餐名称": "9元/月，套餐内含100分钟国内通话（不含港澳台），不可共享，超出后0.19元/分钟",
                    "资费列表": [
                      {
                        "剩余量": "6000",
                        "资费政策名称": "",
                        "planType": "0",
                        "LIMITRATE": "N",
                        "flowTypeInfo": "0",
                        "超出使用量": "0",
                        "usageRatio": "0%",
                        "通讯类型": "GSM",
                        "includeOnceTariff": "0",
                        "carryOver": "",
                        "此项目失效时间": "20260831",
                        "资费政策ID": "639530",
                        "已经使用的量": "0",
                        "量的单位": "时长(秒)",
                        "此项目开始时间": "20260801",
                        "romaType": "",
                        "LIMITRES": "0",
                        "赠送的总量": "6000",
                        "isShare": "0",
                        "用户类型": "默认",
                        "套餐ID": "AFAL"
                      }
                    ],
                    "类型(产品包、产品、优惠)": "Privilege",
                    "套餐ID": "AFAL"
                  }
                }
              }
            }
          },
          {
            "type": "logs",
            "current_node": "multiAPI",
            "node_duration": 10.556602716445923,
            "total_duration": 24.13653802871704,
            "final_answer": "根据查询结果，用户号码 19862023503 的包月量情况如下：\\n\\n1.  **10元/月，包套内1GB全国流量，不可共享（结转）**\\n    *   **剩余量**：1024.00 MB\\n    *   **失效时间**：2026-08-31\\n\\n2.  **10元/月，包套内1GB全国流量，不可共享**\\n    *   **剩余量**：1024.00 MB\\n    *   **失效时间**：2026-08-31\\n\\n3.  **专项流量畅享包-12个月**\\n    *   **剩余量**：51200.00 MB (50GB)\\n    *   **失效时间**：2026-08-31\\n\\n4.  **9元/月，套餐内含100分钟国内通话**\\n    *   **剩余量**：6000 秒 (100分钟)\\n    *   **失效时间**：2026-08-31\\n\\n以上为当前查询到的包月量信息，所有项目均无使用记录。。",
            "needs_redirection": false,
            "redirection_uri": ""
          }
        ]
                """
        return mock_json
        # --- Mock 数据结束 ---
