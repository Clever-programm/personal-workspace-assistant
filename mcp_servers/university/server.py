"""Скелет mcp-university. Парсер личного кабинета в этот слой не входит."""

from fastmcp import FastMCP

mcp = FastMCP("mcp-university")


if __name__ == "__main__":
    mcp.run()
