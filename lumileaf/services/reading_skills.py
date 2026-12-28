"""Resolve opt-in Codex skills at the point of each reading request."""
from lumileaf.research_agent.policy import read_policy, skill_enabled


def enabled_skills(root):
    from lumileaf.research_agent.capabilities import connected_skills, effective, layers, load_profiles

    data = load_profiles(root)
    if not data.get("codex_skills"):
        return {}
    policy = read_policy(root, "")
    scope = layers(data)
    return {key: entry for key, entry in connected_skills(data).items()
            if skill_enabled(policy, key) and effective(entry, scope)["enabled"]}


def reading_prompt(root, identifier, question, *, budget=None):
    from lumileaf.research_agent.capabilities import method_profile

    entry = enabled_skills(root).get(identifier)
    if not entry:
        raise ValueError("所选 Codex 技能已停用或断开，请重新选择阅读技能。")
    prompt = method_profile(entry, question, budget=budget).instructions["answer"]
    if budget is not None and len(prompt.encode()) > budget:
        # Method budgets cover the skill body. Reserve the actual safety notice and tags too.
        wrapper = method_profile(entry, question, budget=0).instructions["answer"]
        room = budget - len(wrapper.encode())
        if room <= 0:
            raise ValueError("模型输入空间不足以同时保留阅读技能与原文，请精简阅读要求或更换模型。")
        prompt = method_profile(entry, question, budget=room).instructions["answer"]
        if prompt == wrapper or len(prompt.encode()) > budget:
            raise ValueError("阅读技能无法装入当前模型的可用空间。")
    return prompt
