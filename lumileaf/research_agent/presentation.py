"""Shared report composition rules for authoring and layout selection."""
from lumileaf.services.academic_writing import ACADEMIC_WRITING
from .policy import report_tools

REPORT_VOICE = (
    "报告正文使用专业、直接的书面语，按用户要求选择语言、详略和格式。"
    "按问题和交付形式选择结构。一般说明文可先写导语，清单、表格或操作方案可直接交付。首句点明原问的研究对象，直接给出核心结论，"
    "再用一两句解释关键依据、作用机制或适用边界。证据不足时说明能确定什么、什么尚无定论。"
    "读者只看题目和首段就应知道答案。避免泛指开场、复述问题、罗列流程或堆叠实现术语。"
    "全文围绕同一条论述主线。结合具体操作解释必要术语的作用，每节从前文尚未解决的具体问题出发，"
    "交代依据怎样导出判断、该判断为什么引出下一步。用连贯段落讲清推理，不按论文、任务或验收项拼接。"
    "小标题从本节正文提炼，用简洁的短语或短句概括具体做法或发现，避免将多个步骤压成一个新名词。"
    "例如将“到底是哪一步出了错”提炼为“检索失败的来源与判定依据”（仅示范措辞）。"
    "避免口语问句、对话引语、操作口令和空泛标签。通读目录应能看出各节如何共同回答原问，勿机械重复课题全名。"
    "不用角色开场、梦境、比喻或寒暄。多篇材料时每次切换来源都写论文短名或方法名，"
    "用“某方法如何做【E数字】”把依据放在动作旁。避免用“原文”“另一篇”“可见材料”代替出处。"
    "综述转述的机制注明转述关系。跨文献组合和自拟参数明确写成建议。" + ACADEMIC_WRITING
)

_COMPOSITION = (
    "内容排版规范：先回答问题，再组织必要的解释、数据和证据。"
    "需要导语时用提问中的对象和动词说清答案，让读者知道方案为什么有效。"
    "每节围绕一个具体问题展开，标题概括本节要点，正文衔接前文。短回答直接呈现。"
    "用户未指定格式时，长报告用同级 ## 标题，标题不手写编号。步骤统一用 1. 2.，并列项用 - 。"
    "将可独立阅读的内容分段，以便排版时组合。"
    "表格每列只放一种信息，表头简短，数值保留单位和实验条件，长解释放在表后，"
    "同一组数据集中在一张表中，避免单元格塞入整段论述。"
    "{diagram}"
    "多种条件需要对照时可用决策表。只有确切且同口径的指标适合对比时，写 Markdown 表格，"
    "第一列为短名称，每个数值列只放同一指标并保留原始单位和引用。{chart}"
    "条件不同的实验保留条件列，禁止拼成排名。不要为作图推算缺失数值。"
    "引用紧跟对应判断。重点提示只用于关键结论、限制或证据缺口。"
    "章节按连续正文组织，避免重复标题和装饰性编号。"
    "组件选择服从内容用途，表格、图示和证据区域保持清晰的视觉差异。"
)

_DIAGRAM = (
    "正文须能独立讲清方法。明确写出交互双方、消息方向、分支条件和处理结果，保持名称一致，"
    "按实际发生顺序描述并标出处。定稿后由排版 Agent 判断是否补流程图或时序图。"
    "只有用户要求提供 Mermaid 源码时才写独立的 ```mermaid 代码块。"
)


def report_composition(policy):
    tools = report_tools(policy)
    return _COMPOSITION.format(
        diagram=_DIAGRAM if "local.mer" in tools else "用连续正文讲清流程，不输出图示代码。",
        chart="排版 Agent 会阅读整篇报告，自主决定是否以及如何呈现图表。" if "local.visual_explainer" in tools else "")


def visual_writing_guide(outline):
    """Translate the selected relationships into evidence-bearing Markdown for the author."""
    kinds = {k for chapter in outline for k in chapter.get("visuals", [chapter["visual"]])}
    rules = [
        "按用户的交付形式组织，需要分节时可采用提纲小标题。"
        "正文须独立可读，保留完整论述、限制、反例和就近引用。"
        "有可定位的原文时可直接使用原句。使用表格时独立成块，每行有出处，前后留空行。"
        "表格配以解释，不能代替核心论述。不能输出内部字段、图名占位符或图形代码。"
        "若与用户指定格式、事实、审查意见冲突，优先满足这些约束，放弃不合适的配图。"]
    if kinds.intersection({"bars", "dots", "trend", "stack", "waffle"}):
        rules.append("数值图使用可逐字定位的同口径数值和对象，或给出同口径对比表，第一列为对象短名，其后每列一个指标，"
                     "每个数值单元格只放原始数字、单位及引用。注明比较条件，禁用自行推算或不可比的值。")
    if kinds.intersection({"sequence", "flowchart"}):
        rules.append("时序及有向流程可用逐句交互或三列表格逐行写清每次交互，列依次为发起方、接收方、消息。"
                     "每行只写一个有依据的方向，角色命名一致，消息用简短原词，区分条件和实际结果。")
    if "timeline" in kinds:
        rules.append("时间线可用连续的原文摘录或两列年表，第一列是时间或阶段，第二列是对应事件及其引用，按时间先后每行一个事件。")
    if kinds.intersection({"decision", "compare", "overview"}):
        rules.append("并列对照、条件与结果、导览各项使用短标签与完整说明，同一项写在同一行，保留否定和限制条件。")
    if kinds.intersection({"flow", "replay"}):
        rules.append("线性流程在同一有序列表中逐步写明动作，以简短动作短语开头，不把互斥条件串成步骤。")
    return "\n" + "\n".join(rules)
