# Midea API Router

把美的 AIMP 本地部署的 DeepSeek Chat Completions 接口转换为：

- Codex CLI 需要的 OpenAI Responses API：`POST /v1/responses`
- Claude Code 需要的 Anthropic Messages API：`POST /v1/messages`

网关负责注入 `AIGC-USER` 和 `Authorization: Bearer <美的 API Key>`，并处理 Responses/Messages 与 Chat Completions 之间的流式文本、推理内容和工具调用转换。Codex 和 Claude Code 只连接本机网关，不直接接触美的 API Key。

本工具只负责 API 协议和鉴权转发对齐，不会自动修改 `~/.codex/config.toml` 或其他客户端配置。

## 架构

```text
Codex CLI ── Responses API ──┐
                             ├──> 127.0.0.1:8787 ──> Midea AIMP
Claude Code ── Messages API ─┘       │
                                      ├── AIGC-USER 注入
                                      ├── Bearer API Key 注入
                                      └── 协议与工具调用转换
```

## 快速启动（新机器一键安装）

### 1. 配置 router-config.yml

美的接口需要两个值：

- `midea.aigc_user`：你的美的 mip 账号
- `midea.api_key`：申请到的 `mskv2-...` API Key

项目使用可见的 YAML 配置文件，推荐从模板创建本地配置：

```bash
cp router-config.example.yml router-config.yml
```

然后编辑 `router-config.yml`，至少填写 `midea.aigc_user` 和 `midea.api_key`。`router-config.yml` 已加入 `.gitignore`，不会被提交到版本库：

```yaml
server:
  host: 127.0.0.1
  port: 8787

midea:
  api_url: https://aimpapi.midea.com/t-aigc/aimp-deepseek-v4-flash/v1/chat/completions
  model: deepseek_v4
  aigc_user: your_mip_account
  api_key: mskv2-...
```

完整字段和默认值见 `router-config.example.yml`。也可以把 Key 放进单独文件，然后在 `router-config.yml` 中设置 `midea.api_key_file`。该文件可以是单行 Key，或：

```json
{"api_key": "mskv2-...", "aigc_user": "your_mip_account"}
```

环境变量仍然可用，适合临时覆盖或 CI 注入敏感值：

```bash
export MIDEA_AIGC_USER="your_mip_account"
export MIDEA_API_KEY="mskv2-..."
```

配置优先级从高到低为：命令行参数 > 环境变量 > `router-config.yml` > 默认值。

### 2. 一键安装依赖并在后台启动

如果脚本是从压缩包复制过来的，先确保有执行权限：

```bash
chmod +x start-router.sh stop-router.sh
```

直接运行启动脚本：

```bash
./start-router.sh
```

脚本默认读取项目根目录的 `router-config.yml`。如需使用其他配置文件，可指定 `--config` 或设置 `MIDEA_ROUTER_CONFIG`：

```bash
./start-router.sh --config /path/to/router-config.yml
```

脚本会自动完成以下步骤，缺少什么就安装什么，已经满足就跳过：

- 检查系统是否有可用的 `uv`，没有时优先通过 `pip --user` 安装，失败后使用 uv 官方安装脚本。
- 检查系统是否有 Python >= 3.10；没有时由 `uv` 下载托管 Python 3.12。
- 在项目目录创建 `.venv`，并使用 `uv` 安装 `requirements.txt` 中的依赖。
- 当 `requirements.txt` 未变化且依赖可正常导入时，跳过重复安装。
- 在后台启动网关，等待健康检查通过后输出 PID、访问地址和日志路径。

首次启动需要能访问 PyPI 或公司内部镜像，后续启动会直接复用 `.venv`。如果公司网络无法直连 PyPI，可设置内网源后重试：

```bash
export UV_INDEX_URL="https://your-internal-pypi/simple"
./start-router.sh
```

启动后检查服务：

```bash
curl http://127.0.0.1:8787/health
```

停止后台服务：

```bash
./stop-router.sh
```

重复执行停止脚本是安全的；服务未运行时只会提示未运行。后台运行状态保存在项目目录：

- PID 文件：`.midea-router/midea-router.pid`
- 日志文件：`.midea-router/midea-router.log`

查看实时日志：

```bash
tail -f .midea-router/midea-router.log
```

其他常用入口：

```bash
./start-router.sh --install-only   # 只安装或检查依赖，不启动服务
./start-router.sh --foreground     # 前台运行，便于调试或交给 systemd 管理
./start-router.sh --check          # 只检查配置，不启动服务
./start-router.sh --probe          # 发送一次真实美的接口探测请求
./start-router.sh --config /path/to/router-config.yml  # 指定 YAML 配置文件
./start-router.sh --port 9000      # 其他网关参数会原样传递给 midea_api_router
```

服务已经在运行时再次执行 `./start-router.sh` 会直接报告现有 PID，不会重复启动。如需更换参数，请先执行 `./stop-router.sh` 再启动。

### 3. 接入 Codex CLI（手动配置）

项目根目录的 `config.toml` 是 Codex 参考配置。启动脚本不会自动复制或覆盖 `~/.codex/config.toml`；请确认并修改其中的 `model` 等字段后手动复制。若已有配置，先备份：

```bash
mkdir -p ~/.codex
cp ~/.codex/config.toml ~/.codex/config.toml.bak 2>/dev/null || true
cp ./config.toml ~/.codex/config.toml
codex
```

`config.toml` 中的 `experimental_bearer_token = "midea-local-router"` 只是本机网关密钥，不是美的真实 API Key。网关默认只监听 `127.0.0.1`，因此该值不能用于访问外网。

如需改用环境变量保存本机密钥，可把 provider 配置改为：

```toml
env_key = "MIDEA_GATEWAY_KEY"
```

并在启动 Codex 的 shell 中导出同名环境变量，同时设置网关的 `MIDEA_ROUTER_API_KEY` 为相同值。

### 4. 接入 Claude Code

```bash
export ANTHROPIC_BASE_URL="http://127.0.0.1:8787"
export ANTHROPIC_AUTH_TOKEN="midea-local-router"
export ANTHROPIC_MODEL="deepseek_v4"
claude
```

网关同时兼容 `Authorization: Bearer ...` 和 `x-api-key` 两种本机鉴权方式。

## 常用配置

默认读取项目根目录的 `router-config.yml`，也可以用 `--config` 或 `MIDEA_ROUTER_CONFIG` 指定其他 YAML 文件。优先级为：命令行参数 > 环境变量 > `router-config.yml` > 默认值。

| 命令行参数 | 环境变量 | `router-config.yml` | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `--config` | `MIDEA_ROUTER_CONFIG` | - | `router-config.yml` | YAML 配置文件路径 |
| `--host` | `ROUTER_HOST` | `server.host` | `127.0.0.1` | 监听地址 |
| `--port` | `ROUTER_PORT` | `server.port` | `8787` | 监听端口 |
| `--api-url` | `MIDEA_API_URL` | `midea.api_url` | 美的 AIMP DeepSeek URL | 完整上游 `/chat/completions` 地址 |
| `--model` | `MIDEA_MODEL` | `midea.model` | `deepseek_v4` | 默认客户端模型名 |
| `--aigc-user` | `MIDEA_AIGC_USER` | `midea.aigc_user` | 无 | `AIGC-USER` Header |
| `--api-key` | `MIDEA_API_KEY` | `midea.api_key` | 无 | 美的 API Key |
| `--api-key-file` | `MIDEA_API_KEY_FILE` | `midea.api_key_file` | 无 | Key 文件或 JSON 凭证文件 |
| `--gateway-key` | `MIDEA_ROUTER_API_KEY` | `server.gateway_key` | `midea-local-router` | Codex/Claude Code 访问本机网关的密钥 |
| `--reasoning-effort` | `MIDEA_REASONING_EFFORT` | `midea.reasoning_effort` | 不设置 | 顶层推理强度：`none/low/high/xhigh/max` |
| `--max-tokens` | `MIDEA_MAX_TOKENS` | `midea.max_tokens` | 上游默认值 | 请求未指定时的 `max_tokens` |
| `--expose-reasoning` | `MIDEA_EXPOSE_REASONING` | `midea.expose_reasoning` | `true` | 把 `reasoning_content` 转成 Codex reasoning summary |
| `--timeout` | `MIDEA_TIMEOUT_SECONDS` | `midea.timeout_seconds` | `300` | 上游读取超时 |
| `--connect-timeout` | `MIDEA_CONNECT_TIMEOUT_SECONDS` | `midea.connect_timeout_seconds` | `15` | 上游连接超时 |
| `--no-trust-env` | `MIDEA_TRUST_ENV=false` | `midea.trust_env` | `true` | 是否使用 `HTTPS_PROXY/NO_PROXY` |
| `--no-verify-tls` | `MIDEA_VERIFY_TLS=false` | `midea.verify_tls` | `true` | 是否校验上游证书 |
| `--tls-ca-file` | `MIDEA_TLS_CA` | `midea.tls_ca_file` | 无 | 自定义 CA 文件 |
| `--header` | `MIDEA_EXTRA_HEADERS` | `midea.extra_headers` | 无 | 额外上游 Header；环境变量使用 JSON 对象 |
| `--model-map` | `MIDEA_MODEL_MAP` | `midea.model_map` | 无 | 客户端模型名映射；环境变量使用 JSON 对象 |
| `--log-level` | `ROUTER_LOG_LEVEL` | `logging.level` | `INFO` | 日志级别 |

`router-config.example.yml` 是完整模板；不要提交包含真实凭证的 `router-config.yml`。

## 已处理的协议细节

- Codex `wire_api = "responses"` 请求转换为 Chat Completions，包括 developer/system/user/assistant/tool 消息。
- Codex `function_call` / `function_call_output` 与 Chat Completions `tool_calls` / `tool` 消息双向转换。
- Codex 命名空间工具（例如 `goals` 下的 `get_goal`）会映射为扁平函数名，返回时恢复 `namespace` 字段。
- 上游流式 `content`、`reasoning_content`、增量工具参数和末尾 `usage` 转换为 Codex Responses SSE 事件。
- Claude Code 的 `system`、文本、图片、`tool_use`、`tool_result`、工具定义和流式事件转换为 Chat Completions 并还原。
- Claude Code 的 `/v1/messages/count_tokens` 提供近似 token 计数。
- 上游未在 `choices` 中流式返回、而是直接返回 JSON 时，会自动生成对应的 SSE 事件。

美的模型不支持 Codex 的 `web_search` 工具，因此该工具不会转发给上游；核心的终端、文件读写、补丁和命名空间工具不受影响。

## 模型名说明

美的接口的实际模型由 URL 路径中的服务名决定，例如：

```text
/t-aigc/aimp-deepseek-v4-flash/v1/chat/completions
```

实测表明，请求体中的 `model` 字段不会被上游用于模型选择：传入 `deepseek_v4`、`aimp-deepseek-v4-flash` 甚至无效名称都会返回 200，并原样回显到响应的 `model` 字段。该服务也没有提供 `/v1/models` 查询接口。

因此：

- 对外部展示时，使用服务路径名 `aimp-deepseek-v4-flash` 更准确。
- 根目录 `config.toml` 中的 `model` 可由使用者自行填写，仅影响 Codex 显示和传给网关的名称；上游实际服务由 `MIDEA_API_URL` 路径决定。
- 如需把客户端模型名统一映射到上游请求体中的值，可在网关设置模型映射：

```bash
export MIDEA_MODEL_MAP='{"deepseek-flash":"deepseek_v4"}'
```

如果计费或审计需要确认官方模型 ID，应向 AIMP 平台管理员核实；它无法从当前接口的响应中直接推断。

## 推理设置

参考配置 `config.toml` 使用 `model_reasoning_effort = "high"`。如果希望更快、更省 Token，可以改为：

```toml
model_reasoning_effort = "low"
```

或设为 `"none"` 关闭思考模式。网关会将 Codex 的 `minimal` 映射为上游 `low`、`medium` 映射为上游 `high`。

## 故障排查

- **401**：检查 `MIDEA_API_KEY` 和 `MIDEA_AIGC_USER`。
- **403**：美的文档说明配置代理时可能出现 403。确认 `aimpapi.midea.com` 在 `NO_PROXY` 中，或启动时加 `--no-trust-env`。
- **419**：美的不接受该 Token，检查 API Key 是否过期或需要重新申请。
- **429**：触发频率限制。
- **模型可以聊天但不能改文件**：确认上游支持工具调用；本网关已把 Codex 的工具定义转换为 OpenAI `tools` 格式。
- **Codex 提示 Model metadata not found**：这是未知模型 ID 的本地能力提示，不影响连接和工具调用；必要时可在 Codex 配置中显式设置上下文窗口。

## 安全说明

- 网关默认只监听 `127.0.0.1`。监听非回环地址时必须显式设置 `MIDEA_ROUTER_API_KEY`，否则拒绝启动。
- 美的真实 API Key 只在网关进程中使用，不写入 Codex 配置，也不转发给 Codex/Claude Code。
- 上游错误信息返回前会移除 API Key；日志不记录请求 Header 和完整请求体。
- 不要提交 `router-config.yml` 或任何真实凭证；仓库只保留 `router-config.example.yml` 模板。

## 项目结构

- `midea_api_router/`：Responses API、Anthropic Messages API 与 Chat Completions 的转换和网关实现。
- `tests/`：协议转换、配置和 HTTP 网关测试。
- `start-router.sh` / `stop-router.sh`：环境安装、后台启动和停止脚本。
- `config.toml`：供手动复制到 `~/.codex/config.toml` 的 Codex 参考配置。
- `router-config.example.yml`：网关 YAML 配置模板；复制为 `router-config.yml` 后填写本地配置。
- `router-config.yml`：本地实际配置（已加入 `.gitignore`，不会提交）。

## 测试

```bash
python3 -m pytest -q
```
