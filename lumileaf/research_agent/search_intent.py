"""Explicit Deep Search requests in the current user turn."""
import re


_SEARCH = r"(?:深度搜索|深度检索|deep\s+search(?![a-z]))"
_REQUEST = re.compile(
    r"(?:^|[，,。；;！？!?]|并且?|同时|然后)\s*"
    r"(?:(?:请|麻烦|帮我|为我|给我|我想|这次|本次|直接|先|再)\s*)*"
    r"(?:结合(?:本地(?:数据库|知识库|资料|论文)?|知识库)\s*)?"
    rf"(?:(?:采用|使用|启用|开启|进行|执行|利用|调用|通过|用)\s*{_SEARCH}"
    rf"|(?:请|帮我|为我|给我)\s*{_SEARCH}"
    r"|深度(?:搜索|检索)(?=一下|有关|关于|[：:\s])"
    r"|(?:结合|综合)(?:本地(?:数据库|资料|论文)?|知识库)(?:和|与|及|、)深度搜索"
    r"|(?:please\s+)?(?:use|enable|run|do|perform)\s+(?:a\s+)?deep\s+search\b)"
    r"(?!\s*(?:的|是什么|是否|有什么|有哪些|怎么样|怎么用|如何使用|会怎样|会不会|需要什么|需要哪些|吗|[?？]))", re.I)
_OFFLINE = re.compile(
    r"(?:不要|无需|不用|不需要|禁止|不得|不允许|别|不)(?:再)?(?:进行|使用|启用|开启|采用|用)?\s*"
    rf"(?:联网|上网|外部检索|网络搜索|{_SEARCH})"
    r"|(?:仅|只)(?:能|允许|限)?(?:依据|根据|基于|使用|用|看|读|查|参考)?(?:本地|知识库|原文)"
    r"|\b(?:offline only|local only|no (?:web|internet|external) (?:access|search))\b", re.I)


def requests_deep_search(question):
    """Do not infer permission from a topic, quoted example, or past conversation."""
    if not re.search(_SEARCH, question, re.I):
        return False
    text = re.sub(r'```.*?```|`[^`]*`|“[^”]*”|「[^」]*」|"[^"]*"', "…", question, flags=re.S)
    return bool(_REQUEST.search(text) and not _OFFLINE.search(text))
