"""Эталон FastMCP-сервера. Новый домен — копия этого каталога в mcp_servers/."""

from fastmcp import FastMCP

mcp = FastMCP("template")


if __name__ == "__main__":
    mcp.run()
