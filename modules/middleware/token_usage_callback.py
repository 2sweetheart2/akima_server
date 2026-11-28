
import logging
import time

from langchain_core.callbacks import BaseCallbackHandler

logger = logging.getLogger(__name__)


class TokenUsageCallback(BaseCallbackHandler):

    def __init__(self):
        self.calls = []
        self.started_at = time.perf_counter()
        self.start_times = {}

    def on_llm_start(self, serialized, prompts, run_id, **kwargs):
        self.start_times[str(run_id)] = time.perf_counter()

    def on_chat_model_start(self, serialized, messages, run_id, **kwargs):
        self.start_times[str(run_id)] = time.perf_counter()

    def on_llm_end(self, response, run_id, **kwargs):

        start = self.start_times.pop(str(run_id), None)

        duration = (
            (time.perf_counter() - start) * 1000
            if start is not None else 0
        )

        for generations in response.generations:
            for generation in generations:

                msg = getattr(generation, "message", None)
                if msg is None:
                    continue

                metadata = msg.response_metadata or {}
                usage = msg.usage_metadata or {}

                # OpenRouter usage
                token_usage = metadata.get("token_usage") or {}

                prompt_details = (
                    token_usage.get("prompt_tokens_details") or {}
                )

                completion_details = (
                    token_usage.get("completion_tokens_details") or {}
                )

                cost_details = token_usage.get("cost_details") or {}

                # Tokens
                input_tokens = int(
                    usage.get("input_tokens")
                    or token_usage.get("prompt_tokens")
                    or 0
                )

                output_tokens = int(
                    usage.get("output_tokens")
                    or token_usage.get("completion_tokens")
                    or 0
                )

                total_tokens = int(
                    usage.get("total_tokens")
                    or token_usage.get("total_tokens")
                    or input_tokens + output_tokens
                )

                cached_tokens = int(
                    prompt_details.get("cached_tokens")
                    or 0
                )

                reasoning_tokens = int(
                    completion_details.get("reasoning_tokens")
                    or 0
                )

                # Costs
                cost = token_usage.get("cost")

                if cost is None:
                    cost = metadata.get("cost")

                prompt_cost = cost_details.get(
                    "upstream_inference_prompt_cost"
                )

                completion_cost = cost_details.get(
                    "upstream_inference_completions_cost"
                )

                # Model
                model = (
                    metadata.get("model_name")
                    or metadata.get("model")
                    or "unknown"
                )

                # OpenRouter generation ID
                generation_id = metadata.get("id")

                self.calls.append({
                    "model": model,
                    "provider": "OpenRouter",

                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": total_tokens,

                    "cached_tokens": cached_tokens,
                    "reasoning_tokens": reasoning_tokens,

                    "cost": float(cost) if cost is not None else None,

                    "prompt_cost": (
                        float(prompt_cost)
                        if prompt_cost is not None else None
                    ),

                    "completion_cost": (
                        float(completion_cost)
                        if completion_cost is not None else None
                    ),

                    "duration_ms": round(duration, 2),

                    "generation_id": generation_id,

                    "cost_source": (
                        "openrouter"
                        if cost is not None else "unknown"
                    )
                })

    @property
    def input_tokens(self):
        return sum(c["input_tokens"] for c in self.calls)

    @property
    def output_tokens(self):
        return sum(c["output_tokens"] for c in self.calls)

    @property
    def total_tokens(self):
        return sum(c["total_tokens"] for c in self.calls)

    @property
    def total_cost(self):
        if not self.calls or any(
            c["cost"] is None for c in self.calls
        ):
            return None

        return sum(c["cost"] for c in self.calls)

    @property
    def models(self):
        return list(dict.fromkeys(
            c["model"] for c in self.calls
        ))

    def log_summary(self):
        logger.info(
            "OPENROUTER | Calls: %s | Input: %s | "
            "Output: %s | Cost: %s",
            len(self.calls),
            self.input_tokens,
            self.output_tokens,
            self.total_cost
        )
