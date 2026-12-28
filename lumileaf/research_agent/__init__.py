"""LumiLeaf research agent."""
__all__ = ["CITATION", "RunLimit", "execute", "expand_mindmap", "space_title"]


def __getattr__(name):
    """Keep the public API without loading the research graph for reading skills."""
    if name == "execute":
        from .workflow import execute
        return execute
    if name in __all__:
        from . import operations
        return getattr(operations, name)
    raise AttributeError(name)
