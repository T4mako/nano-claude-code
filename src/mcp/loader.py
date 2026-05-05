"""
插件加载器 —— 从 .claude-plugin/ 目录发现 MCP 服务器配置。

插件清单格式（.claude-plugin/plugin.json）：
{
  "name": "my-plugin",
  "mcpServers": {
    "server-name": {
      "command": "npx",
      "args": ["-y", "@example/mcp-server"],
      "env": {"API_KEY": "..."}
    }
  }
}
"""

import json
from pathlib import Path

from tools.sandbox import WORKDIR


class PluginLoader:
    """扫描 .claude-plugin/ 目录并加载插件清单。

    Parameters
    ----------
    search_dirs : list[Path] | None
        要扫描的目录列表，默认为项目根目录。
    """

    MANIFEST_NAME = "plugin.json"
    PLUGIN_DIR_NAME = ".claude-plugin"

    def __init__(self, search_dirs: list[Path] | None = None):
        self.search_dirs = search_dirs or [WORKDIR]
        self.plugins: dict[str, dict] = {}  # plugin_name -> manifest

    def scan(self) -> list[str]:
        """扫描所有搜索目录下的 .claude-plugin/plugin.json。

        Returns
        -------
        list[str]
            成功加载的插件名称列表。
        """
        found = []
        for search_dir in self.search_dirs:
            plugin_dir = Path(search_dir) / self.PLUGIN_DIR_NAME
            manifest_path = plugin_dir / self.MANIFEST_NAME
            if not manifest_path.exists():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                name = manifest.get("name", plugin_dir.parent.name)
                self.plugins[name] = manifest
                found.append(name)
            except (json.JSONDecodeError, OSError) as e:
                print(f"[Plugin] 加载失败 {manifest_path}: {e}")
        return found

    def get_mcp_servers(self) -> dict[str, dict]:
        """从已加载的插件清单中提取 MCP 服务器配置。

        返回格式：``{prefixed_server_name: {command, args, env}}``

        前缀规则：``{plugin_name}__{server_name}``

        Returns
        -------
        dict[str, dict]
            服务器名到配置的映射。
        """
        servers: dict[str, dict] = {}
        for plugin_name, manifest in self.plugins.items():
            for server_name, config in manifest.get("mcpServers", {}).items():
                prefixed = f"{plugin_name}__{server_name}"
                servers[prefixed] = config
        return servers
