"""Скелет mcp-marketplaces. Адаптеры площадок в этот слой не входят."""

from fastmcp import FastMCP

mcp = FastMCP("mcp-marketplaces")


if __name__ == "__main__":
    mcp.run()
