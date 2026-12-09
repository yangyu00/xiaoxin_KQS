# 换服务器不再重写配置：SELF_HOST 优化说明

## 问题

`.env` 里 `134.84.27.37` 一共出现 **10 次**（`REDIS_HOST`、`MINIO_HOST`、
`RAG_SERVICE_URL`、`QUERY_KNOWLEDGE_BY_IDS_URL`、`MULTIAPI_SERVICE_URL`、
`API_CODE_EXTEND_URL`、`HISTORY_LOG_URL`、`KEYWORDS_URL`、
`KNOWLEDGE_IDS_BY_KEYWORD_URL`、`DOC2MD_URL`）。
它是 Redis / MinIO / RAG / multi_api / xxa / doc2md 所在**部署机（宿主机）的 IP**。
应用跑在 Docker bridge 容器里，容器内 `localhost` 指向容器自身，所以不能直接换 `127.0.0.1`；
于是每换一台服务器就要把这 10 行全改一遍。

其它 IP（`134.84.255.13` 大模型、`134.85.16.139` GBase、`134.80.191.196` ZC 规则）
是**外部固定上游**，不属于本机地址，本次不动。

## 做法：单一变量 + 启动注入 + 启动期校验

1. `.env` 顶部新增唯一开关 `SELF_HOST=`；10 处硬编码改成 `${SELF_HOST}`。
   配置文件里彻底不出现本机 IP。
2. `run.sh` 启动时自动探测部署机 IP，并以 `-e SELF_HOST=<ip>` 注入容器。
   探测优先级：`SELF_HOST=<IP> ./run.sh` 显式指定 > `.env` 里填的值 >
   `ip -4 route get 1.1.1.1` 的 src > `hostname -I` 第一个地址；全失败则报错退出。
3. `app/core/settings.py` 的 `load_dotenv(..., override=False)` 保证注入的环境变量优先，
   `python-dotenv>=1.0` 会展开 `.env` 中的 `${SELF_HOST}`；`_str()` 再做一次占位符解析，
   兼容 `--env-file` / `os.environ` 直接注入字面量的场景（纯 IP 旧值原样返回，向后兼容）。
4. `Settings.validate()` 增加检查：若任何本机地址仍残留 `${`、为空或变成 `http://:port/...`，
   **启动期立即报错**并提示注入 `SELF_HOST`，不会带病运行到请求期才失败。

## 换服务器怎么用

| 场景 | 操作 |
| --- | --- |
| 常规（推荐） | 直接 `./run.sh`，什么都不用改，自动探测新机器 IP |
| 多网卡 / 探测不准 | `SELF_HOST=134.84.27.39 ./run.sh` |
| 手动 `docker run` | 加 `-e SELF_HOST=134.84.27.39`（或用文档示例的自动探测写法） |
| 不用 Docker、本地 uvicorn | `export SELF_HOST=134.84.27.39` 后启动，或给 `.env` 的 `SELF_HOST` 填值 |
| 就想改一行 | 在 `.env` 里把 `SELF_HOST=` 填成实际 IP，等价于旧用法但只需 1 行 |

优先级：**`-e` / `export` > `.env` 中填值 > `run.sh` 自动探测**。

## 改动文件清单（覆盖到仓库同名路径即可，覆盖前建议备份）

| 文件 | 改动 |
| --- | --- |
| `.env` | 新增 `SELF_HOST`，10 处 IP → `${SELF_HOST}` |
| `.env.example` | 同步模板，键数 61 → 62，本机 URL 对齐实际端口 |
| `app/core/settings.py` | 占位符解析 `_render()` + `validate()` 启动期校验 |
| `run.sh` | `detect_self_host()` + `docker run -e SELF_HOST=...` + 提示文案 |
| `tests/test_settings.py` | 新增 3 个用例：插值、未注入报错、旧值兼容 |
| `README.md` / `DOCKER.md` / `how_to_run` | 配置口径与启动命令同步 |

> `.env` 内含原有明文凭据，压缩包请按原仓库口径保管。

## 已验证

- 从 `codeload` 取回的 `master` 包体：HTTP 200、gzip 合法、解压 104 个文件，全部结论基于包体内容。
- 注入 `SELF_HOST=134.84.27.39` 后，10 个地址全部解析为 `.39`，`Settings.validate() == []`。
- 不注入时 `validate()` 明确报出 `SELF_HOST` 未解析，不产生 `http://:port/...`。
- `python -m pytest tests/test_settings.py -q` 通过（含原有 8 个用例 + 新增 3 个）。
- `bash -n run.sh` 语法检查通过。

## 注意事项与备选思路

- 上游服务需监听 `0.0.0.0`（或部署机 IP）；若只绑定了旧网卡地址，换机器后仍要调整服务本身。
- `docker run --env-file .env` 会把 `${SELF_HOST}` 当字面量注入，此时 `settings.py` 的第二层解析会兜底，
  但仍需同时提供 `SELF_HOST`；README 本来就推荐挂载 `.env` 的方式。
- 若愿意改部署形态，还有一个更彻底的思路：容器改用 `--network=host`，本机地址全写 `localhost`，
  配置里连 `SELF_HOST` 都不需要。代价是与宿主机共享网络、端口冲突风险、`-p` 映射失效，
  且 Docker Desktop 不支持 host 网络；本次未采用，保持原有部署约束不变。
