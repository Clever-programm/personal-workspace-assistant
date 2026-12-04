"""Скелет mcp-vault. Шифрование профиля и документов в этот слой не входит."""

from fastmcp import FastMCP

mcp = FastMCP("mcp-vault")


if __name__ == "__main__":
    mcp.run()
