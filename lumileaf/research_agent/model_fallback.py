"""Answer an offline retrieval miss in the main conversation, outside report publication."""
import re
from lumileaf.services.academic_writing import ACADEMIC_WRITING


def available(run):
    if run.get("deep_search_enabled", False) or any(run.get(k) for k in ("academic", "paper_search", "web_search")):
        return False
    # Restricting networking is compatible with using the model. An explicit evidence-only
    # request is different, and a missing document never grants access to another one.
    return not re.search(r"(?:仅|只)(?:能|允许)?(?:依据|根据|使用|用|看|读)?(?:本地|知识库|原文|所选资料)"
                         r"|(?:不要|禁止|不得)(?:使用|根据|借助)?模型(?:知识|记忆|能力)|找不到就直说",
                         run.get("question", ""))


def disclosure(count=0):
    if count:
        reason = f"本次检索范围为 {count} 份资料，未在指定知识库资料中找到与问题匹配的原文依据。"
    else:
        reason = "本轮没有可检索的本地资料。"
    return reason + "未开启深度搜索，以下依据当前模型已有知识回答。"


def empty_chat(run, sources):
    # A greeting, a follow-up about chat history or editing one's own text is not a library lookup.
    return (not sources and available(run)
            and not (run.get("conversation") and re.search(r"刚才|上次|上面|上一|这段|改写|翻译|精简|重述", run["question"]))
            and not re.fullmatch(r"(?:你好|您好|你是谁|早上好|晚上好|谢谢|嗨|hello|hi)[啊呀吗呢！。？!? ]*",
                                 run["question"], re.I))


def answer(run, state, count, emit, call):
    from .conversation import dialogue
    from .operations import CITATION
    from .citation_format import mask_unbound_markers

    state.update(mode="chat", intent="ordinary", source="model", presentation_skill="",
                 model_fallback=True, quality="模型知识回答")
    notice = disclosure(count)
    emit("trace", "本地检索未命中 · " + notice)
    emit("chunk", notice + "\n\n")
    system = ("当前没有检索到可用的本地依据，未开启深度搜索。请直接依据模型已有知识回答原问题，"
              "区分通用知识、推断和无法核实的内容。涉及特定文献、实验或最新事实时说明无法确认的部分，"
              "尽量给出有帮助的通用解释。不可声称读过原文、检索了网络或通过审核，禁止虚构来源、页码或证据编号。"
              "历史仅用于消解指代。界面已提示资料缺失，不必重复提示。" + ACADEMIC_WRITING)
    if run.get("requested_prompt"):
        system += "\n按用户指定的技能组织回答，仅使用不依赖外部证据的部分。\n" + run["requested_prompt"]
    if run.get("preferences"):
        system += "表达偏好（仅供参考）：" + run["preferences"]
    request = run.get("question") or run["query"]
    result = call(system, dialogue(run, request), lambda text: emit("chunk", text)).strip()
    if not result:
        return "失败", "模型未返回回答，请重试。"
    return "已完成", notice + "\n\n" + CITATION.sub("〔引用未核验〕", mask_unbound_markers(result))
