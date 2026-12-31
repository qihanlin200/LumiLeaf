"""Capacity is a provider constraint. Unknown profiles try the complete request first."""

from hashlib import sha256
import re
from threading import Lock

from lumileaf.services.analysis import ModelContextLimitError

# Only provider-reported limits are shared, never a prompt, credentials or a user's override.
_windows = {}
_windows_lock = Lock()


def provider_key(config):
    endpoint, model = config.get("endpoint"), config.get("model")
    if isinstance(endpoint, str) and endpoint and isinstance(model, str) and model:
        return sha256(endpoint.rstrip("/").encode()).digest(), model
    return None


def known_window(config):
    with _windows_lock:
        return _windows.get(provider_key(config))


class RunProfile(dict):
    """Learn from this run's provider responses without changing saved settings or model payloads."""

    def __init__(self, config):
        super().__init__(config)
        self._lock = Lock()
        self._bytes = self._tokens = 0
        self.window = known_window(config)
        self.bytes_per_token = 3

    def observe(self, messages, usage, error=None):
        reported = getattr(error, "context_window", None)
        tokens = usage.get("prompt_tokens")
        with self._lock:
            if type(reported) is int and reported > 0:
                self.window = min(self.window or reported, reported)
                key = provider_key(self)
                if key:
                    with _windows_lock:
                        _windows[key] = reported
            if error is None and type(tokens) is int and tokens > 0:
                size = sum(byte_size(m["content"]) for m in messages if isinstance(m.get("content"), str))
                if size:
                    self._bytes += size
                    self._tokens += tokens
                    self.bytes_per_token = self._bytes / self._tokens


def byte_size(text):
    return len(text.encode("utf-8"))


def input_capacity(config, *, stage=None, sample=""):
    """Approximate token settings in bytes, reserving output and chat framing once."""
    def positive(*names):
        return next((config[k] for k in names if type(config.get(k)) is int and config[k] > 0), None)

    if config is None:
        return None
    window = positive("context_window", "context_length", "max_context_tokens")
    learned = getattr(config, "window", None) or known_window(config)
    if learned:
        window = min(window or learned, learned)
    cap = positive("max_input_tokens")
    if window:
        output = positive("max_output_tokens", "max_completion_tokens") or window // {"plan": 12, "writing": 4, "audit": 8, "layout": 12}.get(stage, 8)
        cap = min(cap or window, window - output)
    rate = getattr(config, "bytes_per_token", 3)
    tokenizer = config.get("count_tokens")
    if cap is not None and sample and callable(tokenizer):
        count = tokenizer(sample)
        if type(count) is int and count > 0:
            rate = byte_size(sample) / count
    return int(max(0, cap - 32) * rate) if cap is not None else None


def optional_room(config, question, *, occupied="", history=False):
    capacity = input_capacity(config, stage="plan")
    if capacity is None:
        return None
    remaining = max(0, capacity - byte_size(question) - byte_size(occupied))
    refers = re.search(r"前面|上次|沿用|上文|继续|刚才|其中|如上|上述|previous|continue", question, re.I)
    if history:
        return remaining // (2 if refers else 5)
    return remaining // 2


def reduced_room(body, current=None):
    """Only after the provider refused this particular request, before any output."""
    size = byte_size(body)
    return min(size, current if current is not None else size) // 2


def request_with_evidence(config, prepare, send, emit, *, suffix='', stage=None, originals=None, term_sources=None):
    """Build the metadata and its visible references together on every attempt."""
    capacity = input_capacity(config, stage=stage)
    room = None
    while True:
        system, prefix, body, view = prepare(room)
        ending = view.pop("_suffix", suffix)
        fixed = byte_size(system) + byte_size(prefix) + byte_size(ending)
        if config and callable(config.get("count_tokens")):
            capacity = input_capacity(config, stage=stage, sample=system + prefix + body + ending)
        if capacity is not None and fixed + byte_size(body) > capacity:
            if room is None and fixed >= capacity:
                # The full view may include thousands of IDs and notes. Measure
                # the required metadata again before declaring the task too big.
                base, start, _, empty = prepare(0)
                fixed = byte_size(base + start + empty.get("_suffix", suffix))
            if room is not None and capacity - fixed >= room:
                raise ModelContextLimitError("当前输入无法在保留必要材料的前提下继续缩减。")
            room = capacity - fixed
            emit("trace", "超过模型配置的输入容量 · 按原文边界重新组织材料")
            if room <= 0:
                raise ModelContextLimitError("研究要求和已有发现已超过模型输入空间。")
            continue
        if not view["visible"] and view["skipped"]:
            raise ModelContextLimitError("当前模型无法容纳所需原文，未将缺失的材料视为已读。")
        # Only use space left after selecting the evidence. The source body
        # stays byte-identical for the shared PDF prefix and receipt.
        if term_sources:
            from .evidence_context import evidence_glossary
            spare = None if capacity is None else capacity - fixed - byte_size(body)
            terms = evidence_glossary(term_sources, view, room=spare)
            if terms and config and callable(config.get("count_tokens")):
                sample = system + terms + prefix + body + ending
                available = input_capacity(config, stage=stage, sample=sample)
                if available is not None and byte_size(sample) > available:
                    terms = ""
            prefix = terms + prefix
            fixed += byte_size(terms)
        shared = None
        if (originals and room is None and not view["skipped"] and not view.get("excerpts")):
            from .grounding import grounded_request
            context = prefix.removesuffix("证据：").removesuffix("原文区：\n") + ending
            shared = grounded_request(config, originals, view["visible"], system, context, body=body)
            if shared:
                sample = "".join(shared)
                available = input_capacity(config, stage=stage, sample=sample)
                if available is not None and byte_size(sample) > available:
                    shared = None
        try:
            result = send(*shared) if shared else send(system, prefix + body + ending)
        except ModelContextLimitError as exc:
            if not body or getattr(exc, "partial_output", False):
                raise
            capacity = input_capacity(config, stage=stage)
            free = capacity - fixed if capacity is not None else 0
            room = free if 0 < free < byte_size(body) else reduced_room(body, room)
            if room <= 0:
                raise
            emit("trace", "模型拒绝超长输入 · 按原文边界重新组织材料")
            continue
        view.update(evidence_bytes=byte_size(body), input_bytes=fixed + byte_size(body))
        if shared:
            view.update(input_bytes=byte_size(sample), stable_originals=True)
        return result, view
