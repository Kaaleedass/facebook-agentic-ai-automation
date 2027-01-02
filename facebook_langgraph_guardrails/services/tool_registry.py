"""Small allow-list registry for application/MCP tools."""
from dataclasses import dataclass
@dataclass(frozen=True)
class ToolSpec:
    name: str
    roles: tuple
    mutating: bool = False

TOOLS={
 'search_similar_posts':ToolSpec('search_similar_posts',('admin','operator','viewer')),
 'get_post_history':ToolSpec('get_post_history',('admin','operator','viewer')),
 'get_audit_events':ToolSpec('get_audit_events',('admin',)),
 'save_published_post':ToolSpec('save_published_post',('admin',),True),
}
def authorize_tool(name, role):
    spec=TOOLS.get(name)
    if not spec: raise PermissionError('Tool is not registered')
    if role not in spec.roles: raise PermissionError(f'Role {role!r} cannot execute {name}')
    return spec
