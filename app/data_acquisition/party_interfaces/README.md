# 第二部分：甲方查询接口（智策中枢 zc / 能开 nk / GBase）

## 职责与边界

- 数据来源：甲方提供的查询接口，取「用户问题里出现的用户 / 产品等信息」对应的业务数据。
- 与第一部分的分工见 [`../README.md`](../README.md)：本模块**不查 Milvus、不解析 metadata 原文**，只接收 `vector_retrieval.metadata.extract_full_code` 解析出的接口编码。
- 参数策略：
  - **zc（智策中枢）**：接口接收方会自动过滤用不到的参数，因此本项目侧只负责**尽可能正确地全量提取参数并一次性下发**，不维护「每个 apiCode 需要哪些入参」的白名单。
  - **nk（能开）**：每个业务都有专门的访问入参与处理逻辑，按业务名逐个分派、逐个实现。
  - **GBase**：甲方数据库，当前只用于按号码查 `subsid`，支撑 nk 的包月费业务。
- 出口：`matched_qa[].ref_info`（注入 SOP 的用户数据）、`GraphState.zc_query_parameter` / `nk_query_parameter`（供 `multi_api` 节点使用）。

## 文件清单

| 文件 | 职责 |
| --- | --- |
| `info_query.py` | `InfoQueryService`：按接口编码分组、并发调度 zc / nk / 多接口、回填 `ref_info` 与参数字典 |
| `parameters.py` | `QueryParameterBuilder`：号码口径、时间解析、账期、zc/nk 参数字典、特殊 api_code 时间重整、接口分组 |
| `zc.py` | `ZCClient`：智策中枢请求体组装、Redis 缓存、`YESY_ZJYEBD` 结果重整 |
| `nk.py` | `NKClient`：按 `api_name` 分派到具体能开业务 |
| `nengkai/client.py` | 能开 OAuth + 业务接口客户端：token 缓存、`query_balance` / `query_baoyuefei` 对称重试 |
| `nengkai/display.py` | 包月费数据转换：`convert_units` / `rename_keys` / `extract_busiinfos` / `to_display` |
| `nengkai/balance.py` | 能开业务「余额」：token、`qryAccBalance`、重试与返回判断 |
| `nengkai/baoyuefei.py` | 能开业务「包月费」：GBase 查 subsid、`BLARQryBillCallInfo`、`convert_units` / `rename_keys` 结果重整 |
| `gbase.py` | `GBasePool`（aiomysql 连接池） |
| `api_code_extend.py` | 按 `optionKey`（如 `接口-YESY_ZJYEBD`）查扩展说明，供 `answer_generation` 日志展示 |

## 接口编码的来源与分派

`metadata["查询sql/接口"]` 或 `metadata["多接口"]` → `extract_full_code()`：

| 编码 | 处理 |
| --- | --- |
| `接口-XXXX`（非多接口） | `pure_code = 编码去掉 "接口-"`，把全量参数字典交给 `ZCClient.query(api_code=pure_code, params=zc_query_parameter)`；按 `pure_code` 的时间重整在 `build_zhice_payload` 内部统一完成 |
| `能开-XXXX` | `pure_code = 编码去掉 "能开-"`，调 `NKClient.query(api_name=pure_code, params=nk_query_parameter)` |
| `接口-多接口` | 本侧只回填占位字符串 `"多接口类型"`，`after_info_query` 后由 `multi_api` 节点内的 Executor Agent 带参数字典取数 |
| 其它 / 无 | 回填 `"未知接口类型"` 或 `"该问题无需查询用户信息"`，不发起接口调用 |

`InfoQueryService.enrich_qa_with_info` 把所有分组放进 `asyncio.gather` 并发执行，`_safe_query` 把异常 / `success=False` 统一转成 `"查询失败: ..."` / `"执行异常: ..."` 文本，再写回 `matched_qa[].ref_info` 与 `api_code`。仅当 `session_id` 与号码都存在时，把号码写入 Redis 历史映射。

---

## 一、智策中枢接口（zc）

### 请求体（`ZCClient.query`）

```json
{
  "staffNo": "00000000",
  "apiCode": "<pure_code>",
  "businessInfo": {
    "operid": "<user_id>",
    "servnumber": "<phone>",
    "region": "<region_num>",
    "starttime": "YYYY-MM-DD HH:mm:ss",
    "endtime": "YYYY-MM-DD HH:mm:ss",
    "time_jf": "YYYYMMDD",
    "prodid": "<产品ID>",
    "prodname": "<产品名称>",
    "errinfo": "<自定义错误信息>",
    "inv_id": "<资源序号>",
    "cycle": "YYYYMM01"
  }
}
```

端点 `ZC_USER_INFO_API_URL`，超时 `INFO_QUERY_TIMEOUT`（默认 300s），`response.raise_for_status()` 后取 `result`。

### 全量参数表与提取方式

| 参数 | 业务含义 | 提取方式 | 缺省 / 特殊处理 |
| --- | --- | --- | --- |
| `staffNo` | 固定编号 | `ZHICE_STAFF_NO` 经 `AppContext` → `InfoQueryService` → `ZCClient` 注入 | 当前值 `"00000000"`，与历史默认一致；`query()` 的 `staff_no` 参数仅用于显式覆盖，项目内调用方均不传入 |
| `apiCode` | 接口编码 | `metadata["查询sql/接口"]` 去掉 `接口-` 前缀（`parameters.collect_api_groups` + `info_query` 分派） | `接口-多接口` 不调 zc |
| `operid` | 工号 | 请求体 `userId` → `GraphState.user_id`（`app/api/schemas.py` 别名） | 为空时 `""` |
| `servnumber` | 用户号码 | 见下「号码口径」：`cached_phone` → `extracted_info.phone` → 原始问题正则 | 为空时 `""` |
| `region` | 区域编码 | 请求体 `region_num` → `GraphState.region_num` | 为 `None` 时 `"999"` |
| `starttime` / `endtime` | 查询起止时间 | LLM 时间解析（`parameters.parse_time_range`），见下「时间口径」 | 默认空串；未来时间会被修正 |
| `time_jf` | 缴费时间 | LLM 输出 `YYYYMMDD`（仅明确提及时） | 空串；`YESY_JFBKJCX` 会做 8 位数字 + 合法日期校验 |
| `prodid` | 产品 ID | `PreprocessQueryService.get_prodid`：LLM 提取 `privid` / `prodid` 列表 → 合并去重 → 取在文本中最先出现的 ID（命中「无删除权限…禁止退订…6781001…优惠…自定义错误提示」特殊模式时取第二个） | 无则 `""` |
| `prodname` | 产品名称 | `PreprocessQueryService.extract_prodname`：纯硬编码正则、无提示词/LLM；按顺序 ① 取「包[]」内首个内容 ② 取**第一个**「奖品[]」内内容 ③ 取**第一个**「产品[]」内内容（如「产品[5元包电提醒+手机报]」→ `5元包电提醒+手机报`），命中即停 | 无则 `""` |
| `errinfo` | 自定义错误提示 | `PreprocessQueryService.extract_err_info`：正则匹配 `自定义错误提示：` 后的词（支持「不允许 / 不满足 / 且」组合），去除末尾非中文方括号 | 无则 `""` |
| `inv_id` | 资源序号 | `PreprocessQueryService.extract_inv_id`：正则 `资源序号\D{0,2}(\d{5,})` | 无则 `""` |
| `cycle` | 账期 | `parameters.compute_cycle`：`starttime` 所在月的 1 号（`YYYYMM01`）；`starttime` 为空时取当月 1 号 | 必填，总有值 |

**号码口径（三级回退，所有下游参数共用同一个值）**：
1. `preprocess_query` 节点透传的 `cached_phone`（模型抽取的 `phone` 列表 → `is_valid_phone` 校验 → 文本正则 `extract_first_phone` → 本轮无号码时回退 Redis `session_id` 历史映射；号码规则见 `app/infrastructure/phone.py`：11 位手机号，或白名单 3 位区号 + 9 位数字的 12 位区号号码）；
2. `parameters.resolve_phone` 再依次回退 `extracted_info.phone`（列表取第一个、strip）与原始问题正则 `extract_first_phone`；
3. 统一后回写 `extracted_info["phone"] = [号码]`，保证 zc / nk / `multi_api` 口径一致。

**时间口径**：
- `parse_time_range`：把 `extracted_info["time"]` 与原始问题、当前系统时间交给 LLMService 的 `invoke_json`，输出 `starttime` / `endtime` / `time_jf` / `time_tj`；`starttime` 固定 `00:00:00`、`endtime` 固定 `23:59:59`，`time_jf` / `time_tj` 为 `YYYYMMDD`。
- 工单时间 `create_time`（`YYYY-MM-DD HH:mm:ss`）兜底：`endtime = create_time`、`starttime = create_time - 7 天`；与 LLM 结果合并时取**最早开始 / 最晚结束**的最大范围。
- 无 `extracted_info` 或 `time` 为空：直接返回兜底，不调用 LLM；未来时间由 `validate_and_correct_time` 修正（starttime 改为当日 00:00:00，endtime 改为当前时间）。

**特殊 api_code 的时间重整**（唯一实现 `app/domain/zhice_params.py` 的 `normalize_time_params`，由 `build_zhice_payload` 在组装请求体时调用；返回副本，不改写 `zc_query_parameter`，主链路与 Agent 链路共用）：

| pure_code | 规则 |
| --- | --- |
| `YESY_ZJYEBD`（余额变动） | `endtime` 为空则取当前时间；`starttime = endtime - 30 天`，格式 `YYYY-MM-DD 00:00:00` |
| `YYSY_QFBTJCX`（欠费不停机） | `time_tj` 为 8 位数字且能解析为合法日期时：起止时间改为该日 `00:00:00` ~ `23:59:59`；否则 `starttime` / `endtime` 置空串 |
| `YESY_JFBKJCX`（缴费不开机） | `time_jf` 为 8 位数字且是合法日期才保留；否则清空 `time_jf` 并把起止时间置空串 |

### 两份参数字典的差异（维护时请注意）

`GraphState.zc_query_parameter`（由 `build_zc_query_parameter` 构造，写进 SSE logs、交给 `multi_api` 节点，也是 `ZCClient.query` 的入参）共 **12 项**：
`operid` / `servnumber` / `region` / `starttime` / `endtime` / **`time_tj`** / `time_jf` / `prodid` / `prodname` / `errinfo` / `inv_id` / `cycle`。这份是**未归一化的原始口径**，保持不变。

`ZCClient.query` 经 `build_zhice_payload` 实际下发的 `businessInfo` 共 **11 项**：与上面相同，但**不含 `time_tj`**（`time_tj` 只参与 `YYSY_QFBTJCX` 的时间重整与多接口参数传递），且 `starttime` / `endtime` / `time_jf` 已按 api_code 归一化。按「zc 全量下发、接收方自动过滤」的策略。

### 缓存与结果重整

- 缓存键：`info_query:{md5(json.dumps(payload, sort_keys=True, ensure_ascii=False))}`（`ZCClient._cache_key`，按**最终请求体**取摘要）。归一化后的时间窗、`staffNo`、`operid` 全部参与，`time_tj` 仍不直接入键（只经时间窗间接影响）。主链路与 Agent 链路共用同一份键；切换后旧格式键自然过期，无需清理脚本。
- 上游 `body.code == "-1"` 统一判为业务失败（`{"success": false, ...}`），两条链路一致；`_safe_query` 会转成「查询失败: ...」文本回填 `ref_info`。这是收敛后的**行为修正点**。
- 查询前 `redis_client.get(cache_key)` 命中即直接返回；查询成功后 `redis_client.set(cache_key, response_data)`（JSON 序列化、默认过期 `REDIS_DEFAULT_EXPIRE`）；读写缓存异常只记日志，降级为直接调接口 / 不影响主流程。
- `YESY_ZJYEBD` 结果重整由 `InfoQueryService._reshape_result` 调用 `app/domain/zhice_params.py` 的 `chart_of`（内部 `build_balance_chart`，唯一实现）：把 `result.CHANGE_BALANCE` 列表转成 `charts`（`x` = 各行的 `日期`，`y[0].data` = 各行的 `期初余额`，名称「余额趋势变化图」）并保留 `api_data.CHANGE_BALANCE`；`answer_generation` 随后发 `formTable`（`answerType=2`）。Agent 链路的工具层自行 `chart_of` 发 `formTable`，不受此处影响。

---

## 二、能开接口（nk）

### 路由层入参

`NKClient.query(api_name, params)` 的 `params` 由 `build_nk_query_parameter` 构造，当前只有两项：

| 参数 | 含义 | 来源 |
| --- | --- | --- |
| `TELNUM` | 用户号码 | 与 zc `servnumber` 完全相同的统一号码口径 |
| `CYCLE` | 账期 `YYYYMM01` | 与 zc `cycle` 相同（`compute_cycle`） |

与 zc 不同：路由层不把「全量参数」灌给每个业务，而是每个业务在自己的实现里挑选、补充所需入参。

### 业务一览（当前 2 个）

| api_name | 专属入参 | 前置依赖 | 请求 | 返回与后处理 |
| --- | --- | --- | --- | --- |
| `balance` | `TELNUM` | 取 token（`restOauth2Server/access_token`，client_credentials） | `method=qryAccBalance&format=json`，payload `{"TELNUM": str(tel), "VERSION": "1.0.0"}`，`charset=gbk`，`NengkaiClient.query_balance` 最多 3 次尝试（`MAX_ATTEMPTS=3`，请求超时 5.0 秒，指数退避） | `res_code='0'` 且 `res_desc='Success'` 时返回 `result`；`res_code='966085'` 且描述含「销户」时原样返回响应；否则返回 `{"error": ...}`。无特殊结果重整 |
| `baoyuefei` | `TELNUM`、`CYCLE` | ① GBase 查 `subsid`（见下）；② 取 token（另一套地址与凭据） | `method=BLARQryBillCallInfo`，payload `{"TELNUM": str(tel), "SUBSID": str(subsid), "CYCLE": str(CYCLE)}`，`charset=UTF-8` | `res_desc == "SUCCESS"` 时返回 `result.BUSIINFOS`；否则 `{"error": ...}`。`answer_generation` 对 `ref_info` 做 `convert_units`（attrType `2` 秒→`101` 分钟、量 /60；`5` MB→`102` GB、量 /1024，含 `shareinfoList[].usedRes`）+ `rename_keys`（字段中文化、量的单位 / 用户类型 / 是否包含叠加套餐映射）后注入 LLM 提示词，并发 `formTable`（`answerType=3`） |

**subsid 缺失处理**：`baoyuefei` 先调 `get_subsid_by_tel(tel, gbase_pool)`；查不到时直接返回 `{"success": False, "data": None, "error": "未能根据手机号 ... 查询到有效的 subsid"}`，不会发起能开请求。

### 新增一个 nk 业务的步骤

1. 在 `nengkai/` 下新增业务文件，实现专属 token / 入参 / 返回判断 / 结果重整；
2. 在 `nk.py` 的 `query` 中新增 `if api_name == "新业务"` 分支；
3. 若需要新参数，先在 `parameters.py` 的 `build_nk_query_parameter` 补充并在本表登记；
4. 在 `vector_retrieval/README.md` 的 metadata 口径下确认 `查询sql/接口` 使用 `能开-新业务` 编码；
5. 涉及前端表格 / 单位转换时，同步 `app/services/answer_generation.py` 的 `formTable` 分支。

---

## 三、GBase

`GBasePool`（`gbase.py`，aiomysql + `DictCursor`，autocommit）由 `app/core/context.py` 装配、`AppContext.startup()` 尝试建连（失败非阻断）、`aclose()` 释放；`connect()` 幂等且并发安全，请求期 `get_subsid_by_tel` 与 `/ready` 的 `probe()` 会惰性重连。连接参数来自 `settings.GBASE`（`GBASE_HOST` / `PORT` / `USER` / `PASSWORD` / `DB`，默认 db `opera`、charset `utf8mb4`）。

当前唯一使用点：`nengkai/baoyuefei.py::get_subsid_by_tel`

```sql
SELECT subsid FROM subscriber WHERE servnumber=%s AND active='1'
```

查 `subsid` 供包月费接口使用；查不到或连接池未注入时返回 `None`（不抛异常到主流程）。

---

## 四、多接口分支（消费方，非甲方接口本体）

`multi_api` 节点直接跑
`app/agents/runner.py::ExecutorAgentRunner`，工具经 `app/agents/gateway.py` 复用 B 侧
产出的 `zc_query_parameter` / `nk_query_parameter` 与既有 `RAGService` / `ZCClient` /
`NKClient`。`app/agents/event_adapter.py` 把 agent 事件翻成冻结的 `/ask` 事件口径：
`messages` / `warning` / `error` → `answer_chunk`，`tool_monitor` / `redirection` → `logs`，
`formTable` 直发；`redirection` 里的 `agent_name` 归一化到
`{"账单", "流量", "家庭宽带", "余额溯源"}` 之一后置 `needs_redirection`。
`info_query.py` 遇 `接口-多接口` 仍短路为 `"多接口类型"`、不实调接口，避免重复取数。

---

## 维护约定

`InfoQueryService` 只做编排，调用直接落到 `ZCClient.query` / `NKClient.query`。

- 改 zc 入参：只动 `parameters.py`（提取 / 组装）与 `zc.py`（`businessInfo` 全量下发），不在 `info_query.py` 里按 apiCode 写入参白名单。
- 改 nk 业务：只动 `nengkai/` 对应文件与 `nk.py` 分派，并把入参 / 处理逻辑登记到本 README。
- 两类取数模块共享 `app/core/settings.py` 中声明的端点配置与 `app/infrastructure/redis_client.py` 的缓存实例；能开各业务的 OpenAPI 地址与凭据由 `nengkai/client.py` 从 `Settings` 读取（不再内嵌），由 `AppContext` 装配共享 `httpx` 客户端。上述地址与凭据属外部依赖：获取渠道 / 责任人：待部署方填写（仓库不提供取值）；缺失行为：该业务请求无法到达上游，`InfoQueryService._safe_query` 把异常转成「查询失败: ...」/「执行异常: ...」文本回填 `ref_info`（推断）。不要在模块内新写 `os.getenv` 或自建 Redis 客户端。
