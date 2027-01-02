"""MCP tools for RAG lookup/history. No Facebook publishing tool is exposed."""
from fastmcp import FastMCP
from services.vector_store import search_similar_posts, get_post_history
from services.tool_registry import authorize_tool
import os
mcp=FastMCP('facebook-post-rag')
@mcp.tool()
def search_similar_posts_tool(query: str, limit: int=5) -> list:
    """Search published Facebook posts by semantic similarity."""
    authorize_tool('search_similar_posts',os.getenv('MCP_ROLE','viewer'))
    if not query.strip() or len(query)>10000: raise ValueError('query must be 1-10,000 characters')
    return search_similar_posts(query,max(1,min(int(limit),10)))
@mcp.tool()
def get_post_history_tool(limit: int=10) -> list:
    """Return recent published Facebook post history."""
    authorize_tool('get_post_history',os.getenv('MCP_ROLE','viewer'))
    return get_post_history(max(1,min(int(limit),50)))
if __name__=='__main__': mcp.run()
