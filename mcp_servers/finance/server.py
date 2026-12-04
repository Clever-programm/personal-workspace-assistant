"""Скелет mcp-finance. Приём пушей и разбор выписок в этот слой не входят."""

from fastmcp import FastMCP

mcp = FastMCP("mcp-finance")


if __name__ == "__main__":
    mcp.run()
