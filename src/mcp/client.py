"""
MCP 客户端 —— 通过 stdio 与 MCP 服务器进程通信。

核心职责：
  1. 启动并管理 MCP 服务器子进程
  2. 通过 JSON-RPC 2.0 协议发送 initialize 握手
  3. 获取服务器暴露的工具列表
  4. 将工具调用路由到服务器并返回结果
  5. 将 MCP 工具转换为 OpenAI function-calling 格式
"""

import json
import os
import subprocess
from typing import Any


class MCPClient:
    """管理单个 MCP 服务器进程的 stdio 连接。

    Parameters
    ----------
    server_name : str
        服务器唯一标识名。
    command : str
        启动服务器的命令（如 ``npx``, ``python``）。
    args : list[str]
        命令参数。
    env : dict | None
        额外的环境变量，会与当前环境合并。
    """

    # 支持的 MCP 协议版本
    PROTOCOL_VERSION = "2024-11-05"

    def __init__(
        self,
        server_name: str,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ):
        self.server_name = server_name
        self.command = command
        self.args = args or []
        self.env = {**os.environ, **(env or {})}
        self.process: subprocess.Popen | None = None
        self._request_id = 0
        self._tools: list[dict] = []  # 缓存的工具列表
        self._connected = False

    # ------------------------------------------------------------------
    # 连接生命周期
    # ------------------------------------------------------------------

    def connect(self) -> bool:
        """启动 MCP 服务器进程并完成 initialize 握手。

        Returns
        -------
        bool
            连接是否成功。
        """
        try:
            self.process = subprocess.Popen(
                [self.command] + self.args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self.env,
                text=True,
            )
            # 发送 initialize 请求
            response = self._send_request("initialize", {
                "protocolVersion": self.PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "mini-claude-code", "version": "1.0"},
            })
            if response and "result" in response:
                # 发送 initialized 通知（无需等待响应）
                self._send_notification("notifications/initialized")
                self._connected = True
                return True
        except FileNotFoundError:
            print(f"[MCP] 服务器命令未找到: {self.command}")
        except Exception as e:
            print(f"[MCP] 连接失败: {e}")
        return False

    def disconnect(self):
        """关闭服务器进程。"""
        if self.process:
            try:
                self._send_notification("shutdown")
                self.process.terminate()
                self.process.wait(timeout=5)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
            self.process = None
            self._connected = False

    @property
    def connected(self) -> bool:
        """是否处于已连接状态且子进程仍在运行。"""
        if not self._connected or not self.process:
            return False
        return self.process.poll() is None

    # ------------------------------------------------------------------
    # 工具操作
    # ------------------------------------------------------------------

    def list_tools(self) -> list[dict]:
        """从服务器获取可用工具列表并缓存。

        Returns
        -------
        list[dict]
            MCP 格式的工具定义列表。
        """
        response = self._send_request("tools/list", {})
        if response and "result" in response:
            self._tools = response["result"].get("tools", [])
        return self._tools

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> str:
        """在服务器上执行工具。

        Parameters
        ----------
        tool_name : str
            MCP 服务器上的原始工具名（不含前缀）。
        arguments : dict
            工具参数。

        Returns
        -------
        str
            工具执行结果文本。
        """
        response = self._send_request("tools/call", {
            "name": tool_name,
            "arguments": arguments,
        })
        if response and "result" in response:
            content = response["result"].get("content", [])
            parts = []
            for c in content:
                if isinstance(c, dict):
                    parts.append(c.get("text", str(c)))
                else:
                    parts.append(str(c))
            return "\n".join(parts)
        if response and "error" in response:
            return f"MCP Error: {response['error'].get('message', 'unknown')}"
        return "MCP Error: 无响应"

    def get_agent_tools(self) -> list[dict]:
        """将缓存的 MCP 工具转换为 OpenAI function-calling 格式。

        工具名添加 ``mcp__{server_name}__{tool_name}`` 前缀，
        同时保留原始 MCP 元信息（``_mcp_server``, ``_mcp_tool``）供路由使用。

        Returns
        -------
        list[dict]
            OpenAI function-calling 格式的工具定义列表。
        """
        agent_tools = []
        for tool in self._tools:
            prefixed_name = f"mcp__{self.server_name}__{tool['name']}"
            schema = tool.get("inputSchema", {"type": "object", "properties": {}})
            agent_tools.append({
                "type": "function",
                "function": {
                    "name": prefixed_name,
                    "description": tool.get("description", ""),
                    "parameters": schema,
                },
                "_mcp_server": self.server_name,
                "_mcp_tool": tool["name"],
            })
        return agent_tools

    # ------------------------------------------------------------------
    # JSON-RPC 2.0 通信
    # ------------------------------------------------------------------

    def _next_id(self) -> int:
        """生成递增的请求 ID。"""
        self._request_id += 1
        return self._request_id

    def _send_request(self, method: str, params: dict) -> dict | None:
        """发送 JSON-RPC 请求并等待响应。"""
        return self._send({
            "method": method,
            "params": params,
        })

    def _send_notification(self, method: str, params: dict | None = None):
        """发送 JSON-RPC 通知（无需等待响应，无 id 字段）。"""
        if not self.process or self.process.poll() is not None:
            return
        envelope: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            envelope["params"] = params
        line = json.dumps(envelope) + "\n"
        try:
            self.process.stdin.write(line)
            self.process.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def _send(self, message: dict) -> dict | None:
        """发送带 id 的 JSON-RPC 请求并读取响应。"""
        if not self.process or self.process.poll() is not None:
            return None
        request_id = self._next_id()
        envelope = {"jsonrpc": "2.0", "id": request_id, **message}
        line = json.dumps(envelope) + "\n"
        try:
            self.process.stdin.write(line)
            self.process.stdin.flush()
        except (BrokenPipeError, OSError):
            return None
        return self._recv()

    def _recv(self) -> dict | None:
        """从服务器读取一行 JSON-RPC 响应。"""
        if not self.process or self.process.poll() is not None:
            return None
        try:
            line = self.process.stdout.readline()
            if line:
                return json.loads(line)
        except (json.JSONDecodeError, OSError):
            pass
        return None
