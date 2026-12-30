"""Short-lived Streamable HTTP MCP sessions; no implicit call retries."""

import json
import re
from time import perf_counter

import httpx

from app.core.errors import AppError

METHOD_LABELS = {"initialize": "MCP 初始化", "notifications/initialized": "MCP 初始化通知", "tools/list": "读取素材工具定义", "tools/call": "调用素材工具"}


def transport_details(error, method, started):
    details = {"method": method, "errorType": type(error).__name__, "elapsedMs": round((perf_counter() - started) * 1000)}
    cause, seen = error, set()
    for _ in range(8):
        if cause is None or id(cause) in seen:
            break
        seen.add(id(cause))
        if isinstance(cause, OSError):
            for attribute in ("errno", "winerror"):
                value = getattr(cause, attribute, None)
                if isinstance(value, int):
                    details[attribute] = value
        cause = cause.__cause__ or cause.__context__
    return details


class AssetMCP:
    def __init__(self, settings, endpoint):
        self.client = httpx.Client(timeout=settings.asset_mcp_timeout_seconds, trust_env=settings.asset_mcp_trust_env, follow_redirects=False)
        self.endpoint = endpoint
        self.headers = {"Accept": "application/json, text/event-stream"}
        self.sequence = 0
        self.tools = {}

    def __enter__(self):
        try:
            initialized = self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "ppt-agent-assets", "version": "1"}})
            version = initialized.get("protocolVersion")
            if not isinstance(version, str):
                raise AppError(502, "asset_mcp_protocol", "素材服务没有返回 MCP 协议版本")
            self.headers["MCP-Protocol-Version"] = version
            self.rpc("notifications/initialized", notification=True)
            cursor, seen = None, set()
            while True:
                result = self.rpc("tools/list", {"cursor": cursor} if cursor else {})
                for tool in result.get("tools", []):
                    if not isinstance(tool, dict) or not isinstance(tool.get("name"), str) or tool["name"] in self.tools:
                        raise AppError(502, "asset_mcp_tools", "素材服务工具定义无效或重复")
                    self.tools[tool["name"]] = tool
                cursor = result.get("nextCursor")
                if not cursor:
                    break
                if cursor in seen or len(seen) >= 20:
                    raise AppError(502, "asset_mcp_tools", "素材服务工具清单分页异常")
                seen.add(cursor)
            return self
        except BaseException:
            self.client.close()
            raise

    def __exit__(self, *args):
        self.client.close()

    def rpc(self, method, params=None, *, notification=False):
        started = perf_counter()
        label = METHOD_LABELS.get(method, "MCP 请求")
        self.sequence += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        if not notification:
            payload["id"] = self.sequence
        try:
            with self.client.stream("POST", self.endpoint, headers=self.headers, json=payload) as response:
                response.raise_for_status()
                session = response.headers.get("mcp-session-id")
                if session:
                    self.headers["Mcp-Session-Id"] = session
                if notification:
                    return {}
                if "text/event-stream" in response.headers.get("content-type", ""):
                    data, size = [], 0
                    for line in response.iter_lines():
                        size += len(line)
                        if size > 96 * 1024 * 1024:
                            raise AppError(502, "asset_mcp_response", "素材服务内联响应超过传输预算，请保留任务并联系服务方取回")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip(" "))
                        elif not line and data:
                            message = json.loads("\n".join(data))
                            if not isinstance(message, dict):
                                raise ValueError("MCP response must be an object")
                            data = []
                            if message.get("id") == payload["id"]:
                                return self._result(message)
                    if data:
                        message = json.loads("\n".join(data))
                        if not isinstance(message, dict):
                            raise ValueError("MCP response must be an object")
                        if message.get("id") == payload["id"]:
                            return self._result(message)
                else:
                    body = bytearray()
                    for chunk in response.iter_bytes():
                        body.extend(chunk)
                        if len(body) > 96 * 1024 * 1024:
                            raise AppError(502, "asset_mcp_response", "素材服务内联响应超过传输预算")
                    message = json.loads(body)
                    if not isinstance(message, dict):
                        raise ValueError("MCP response must be an object")
                    if message.get("id") == payload["id"]:
                        return self._result(message)
        except AppError as error:
            error.details.setdefault("method", method)
            error.details.setdefault("elapsedMs", round((perf_counter() - started) * 1000))
            raise
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            message = f"素材服务要求重定向，请核对服务地址（{label}，HTTP {status}）" if 300 <= status < 400 else f"素材服务返回 HTTP {status}（{label}）"
            raise AppError(502, "asset_mcp_http", message, httpStatus=status, **transport_details(error, method, started)) from error
        except httpx.HTTPError as error:
            reason = "连接超时" if isinstance(error, httpx.ConnectTimeout) else "等待响应超时" if isinstance(error, httpx.ReadTimeout) else "无法建立连接" if isinstance(error, httpx.ConnectError) else "在响应完成前断开连接" if isinstance(error, httpx.RemoteProtocolError) else "通信失败"
            raise AppError(503, "asset_mcp_transport", f"素材服务{reason}（{label}）", **transport_details(error, method, started)) from error
        except (ValueError, TypeError, KeyError) as error:
            raise AppError(502, "asset_mcp_decode", f"素材服务响应不是有效的 MCP 数据（{label}）", **transport_details(error, method, started)) from error
        raise AppError(502, "asset_mcp_response", f"素材服务没有返回对应请求的结果（{label}）", method=method, elapsedMs=round((perf_counter() - started) * 1000))

    @staticmethod
    def _result(message):
        if message.get("jsonrpc") != "2.0" or "error" in message:
            rpc_error = message.get("error")
            raise AppError(502, "asset_mcp_rpc", "素材服务返回 MCP 错误", rpcCode=rpc_error.get("code") if isinstance(rpc_error, dict) else None)
        if not isinstance(message.get("result"), dict):
            raise AppError(502, "asset_mcp_response", "素材服务结果不是对象")
        return message["result"]

    def validate_arguments(self, name, arguments):
        tool = self.tools.get(name)
        schema = tool.get("inputSchema", {}) if tool else {}
        properties = schema.get("properties", {})
        if not tool or schema.get("type") != "object" or not isinstance(properties, dict):
            raise AppError(409, "asset_mcp_contract", "素材服务缺少需要的工具或工具参数结构不兼容", tool=name)
        missing = set(schema.get("required", [])) - arguments.keys()
        if missing or set(arguments) - properties.keys():
            raise AppError(409, "asset_mcp_contract", "素材服务实际参数与接入指南不一致，任务尚未提交", tool=name, missing=sorted(missing), unsupported=sorted(set(arguments) - properties.keys()))
        # These five service tools use flat scalar arguments. Unknown schema
        # structures block submission instead of guessing a new tool signature.
        for key, value in arguments.items():
            definition = properties[key]
            candidates = definition.get("anyOf", [definition])
            valid = False
            for candidate in candidates:
                kind = candidate.get("type")
                types = kind if isinstance(kind, list) else [kind]
                if "string" in types and isinstance(value, str):
                    valid = candidate.get("minLength", 0) <= len(value) <= candidate.get("maxLength", float("inf")) and (not candidate.get("pattern") or re.search(candidate["pattern"], value) is not None)
                elif "integer" in types and isinstance(value, int) and not isinstance(value, bool):
                    valid = candidate.get("minimum", -float("inf")) <= value <= candidate.get("maximum", float("inf"))
                elif "boolean" in types and isinstance(value, bool):
                    valid = True
                elif "null" in types and value is None:
                    valid = True
                if valid and "enum" in candidate:
                    valid = value in candidate["enum"]
                if valid:
                    break
            if not valid:
                raise AppError(409, "asset_mcp_contract", "素材服务实际参数约束不兼容，任务尚未提交", tool=name, field=key)
        return tool

    def call(self, name, arguments, *, before_send=None):
        """Validate once, then let the caller persist or cancel submission."""
        tool = self.validate_arguments(name, arguments)
        if before_send is not None and before_send(tool) is False:
            return None
        try:
            result = self.rpc("tools/call", {"name": name, "arguments": arguments})
        except AppError as error:
            error.details.setdefault("tool", name)
            raise
        if result.get("isError"):
            raise AppError(502, "asset_mcp_tool", "素材服务工具执行返回错误", tool=name)
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        blocks = [block for block in result.get("content", []) if block.get("type") == "text"]
        if len(blocks) == 1:
            try:
                parsed = json.loads(blocks[0]["text"])
                if isinstance(parsed, dict):
                    return parsed
            except (ValueError, TypeError, KeyError) as error:
                raise AppError(502, "asset_mcp_result", "素材服务返回了无法读取的任务数据", tool=name) from error
        raise AppError(502, "asset_mcp_result", "素材服务未提供结构化任务数据", tool=name)
