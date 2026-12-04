"""Скелет mcp-gitlab. Инструменты GitLab в этот слой не входят."""

from fastmcp import FastMCP

mcp = FastMCP("mcp-gitlab")


if __name__ == "__main__":
    mcp.run()
