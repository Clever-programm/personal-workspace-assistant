"""Скелет mcp-browser-agent. Playwright и подтверждение отправки в этот слой не входят."""

from fastmcp import FastMCP

mcp = FastMCP("mcp-browser-agent")


if __name__ == "__main__":
    mcp.run()
